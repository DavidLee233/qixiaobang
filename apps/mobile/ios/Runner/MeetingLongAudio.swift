import AVFoundation
import CryptoKit
import CoreFoundation
import Darwin
import Flutter
import UIKit

/// Optional long-meeting port. Control/permission replies belong to the main thread; a
/// bounded serial writer owns conversion and journal commits. No task, URL, network,
/// credentials or scope text is persisted. System interruption always closes the lease;
/// neither route recovery, foreground activation nor engine reconstruction restarts input.
final class MeetingLongAudio {
  private let session = AVAudioSession.sharedInstance()
  private let writer = DispatchQueue(label: "qxb.long-meeting.pcm")
  private let reader = DispatchQueue(label: "qxb.long-meeting.read", qos: .utility)
  private var reading = false
  var presenter: (() -> UIViewController?)?
  private var importing: MeetingAudioImport?
  private let slots = DispatchSemaphore(value: 8)
  private let ingress = NSLock()
  private var accepting = false
  private var store: MeetingLongStore?
  private var engine: AVAudioEngine?
  private var converter: AVAudioConverter?
  private var permission: FlutterResult?
  private var permissionInFlight = false
  private var permissionGranted = false
  private var epoch: UInt64 = 0
  private var visible = UIApplication.shared.applicationState == .active
  private var inBackground = UIApplication.shared.applicationState == .background
  private var backgroundSelected = false
  private(set) var paused = false
  private var open = false
  private var failure: String?
  var busy: Bool { open || permission != nil || permissionInFlight || importing != nil }
  var continuationAllowed: Bool { open && backgroundSelected && engine != nil }

  /// Sharing a channel does not merge ownership: old short/meeting methods retain their
  /// limits and stores. Bind/status/read never acquire an AVAudioSession or microphone.
  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult, legacyBusy: Bool) -> Bool {
    let methods = ["bindLongMeeting", "startLongMeeting", "pauseLongMeeting", "resumeLongMeeting",
      "stopLongMeeting", "longMeetingStatus", "readLongMeetingSegment", "deleteLongMeeting",
      "importLongMeeting"]
    guard methods.contains(call.method) else { return false }
    do {
      switch call.method {
      case "bindLongMeeting":
        cancelImport()
        guard !busy, !legacyBusy else { throw MeetingWav.Failure("busy") }
        store = nil
        guard let args = call.arguments as? [String: Any], args.count == 2,
          let scope = args["scope"] as? String,
          let flag = args["background"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID()
          else { throw MeetingWav.Failure("invalid_audio") }
        backgroundSelected = flag.boolValue
        let next = try MeetingLongStore(scope: scope)
        store = next
        try writer.sync { try next.recover() }
        failure = nil; result(try status())
      case "importLongMeeting":
        try noArguments(call)
        guard !busy, !legacyBusy, !reading else { throw MeetingWav.Failure("busy") }
        guard visible, !inBackground, UIApplication.shared.applicationState == .active,
          let host = presenter?(), host.viewIfLoaded?.window?.windowScene?.activationState == .foregroundActive,
          host.presentedViewController == nil, !host.isBeingDismissed else {
          throw MeetingWav.Failure("audio_interrupted")
        }
        guard let store = store else { throw MeetingWav.Failure("draft_unavailable") }
        guard !store.exists else { throw MeetingWav.Failure("draft_exists") }
        let request = MeetingAudioImport()
        importing = request
        // 请求对象代表一次选择。只在主线程核对原绑定后发布，后台任务没有目标目录写权。
        request.present(from: host) { [weak self, weak request] outcome in
          guard let self = self, let request = request, self.importing === request,
            self.store === store else {
            result(FlutterError(code: "audio_interrupted", message: "audio_interrupted", details: nil))
            return
          }
          self.importing = nil
          do {
            if let staged = try outcome.get() {
              try store.publishImport(staged.draft)
              self.failure = nil
            }
            result(nil)
          } catch {
            let code = (error as? MeetingWav.Failure)?.code ?? "draft_unavailable"
            result(FlutterError(code: code, message: code, details: nil))
          }
        }
      case "startLongMeeting":
        try noArguments(call)
        guard !busy, !legacyBusy else { throw MeetingWav.Failure("busy") }
        guard visible, !inBackground else { throw MeetingWav.Failure("audio_interrupted") }
        guard let store = store else { throw MeetingWav.Failure("draft_unavailable") }
        guard !store.exists else { throw MeetingWav.Failure("draft_exists") }
        epoch &+= 1; failure = nil; permission = result
        switch session.recordPermission {
        case .granted: permissionGranted = true; beginIfReady()
        case .denied: finishPermission("permission_denied")
        case .undetermined:
          permissionInFlight = true
          let requested = epoch
          session.requestRecordPermission { [weak self] granted in
            DispatchQueue.main.async {
              guard let self = self else { return }
              self.permissionInFlight = false
              guard self.epoch == requested, self.permission != nil else { return }
              self.permissionGranted = granted
              if granted { self.beginIfReady() } else { self.finishPermission("permission_denied") }
            }
          }
        @unknown default: finishPermission("unavailable")
        }
      case "pauseLongMeeting":
        try noArguments(call)
        guard open else { throw MeetingWav.Failure("not_recording") }
        if !paused { stopInput(); paused = true }
        result(nil)
      case "resumeLongMeeting":
        try noArguments(call)
        guard open else { throw MeetingWav.Failure("not_recording") }
        guard visible, !inBackground, session.recordPermission == .granted else {
          finish(interrupted: true); throw MeetingWav.Failure("audio_interrupted")
        }
        if paused {
          do { try startInput(); paused = false }
          catch { finish(interrupted: true); throw error }
        }
        result(nil)
      case "stopLongMeeting":
        try noArguments(call); cancelPermission(); finish(interrupted: false)
        if let failure = failure { throw MeetingWav.Failure(failure) }; result(nil)
      case "longMeetingStatus": try noArguments(call); result(try status())
      case "readLongMeetingSegment":
        guard !legacyBusy, let args = call.arguments as? [String: Any], args.count == 1,
          let number = args["index"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
          ["i", "q"].contains(String(cString: number.objCType)), (0...23).contains(number.intValue),
          let store = store else { throw MeetingWav.Failure("invalid_audio") }
        guard !reading else { throw MeetingWav.Failure("busy") }
        // 写队列只快照已同步落盘的字节数。完整段不会再追加；下一帧即使尚未
        // 切换文件，也不能让整段读盘、逐条校验和 WAV 拼装占住采集的 8 个槽位。
        let index = number.intValue
        let size = try writer.sync { try store.readSize(index, allowPartial: !open || paused) }
        let input = try store.openSegment(index)
        readSegment(input, size: size, store: store, result: result)
      case "deleteLongMeeting":
        try noArguments(call)
        guard !busy, !legacyBusy, !reading else { throw MeetingWav.Failure("busy") }
        guard let store = store else { throw MeetingWav.Failure("draft_unavailable") }
        try writer.sync { try store.delete() }; failure = nil; result(nil)
      default: break
      }
    } catch { result(FlutterError(code: (error as? MeetingWav.Failure)?.code ?? "draft_unavailable",
      message: (error as? MeetingWav.Failure)?.code ?? "draft_unavailable", details: nil)) }
    return true
  }
  /// 主线程在允许下一次绑定前固定已检查的只读句柄。读队列不再解析路径，
  /// 不访问可变清单或采集锁。清理、换绑后即使同一路径重建，也不回传旧数据。
  private func readSegment(_ input: MeetingLongStore.SegmentInput, size: Int, store: MeetingLongStore,
                           result: @escaping FlutterResult) {
    reading = true
    reader.async { [weak self] in
      let clip = Result { try MeetingLongStore.read(input, expectedBytes: size) }
      DispatchQueue.main.async { [weak self] in
        self?.reading = false
        guard let self = self, self.store === store else {
          result(FlutterError(code: "audio_interrupted", message: "audio_interrupted", details: nil))
          return
        }
        switch clip {
        case .success(let value):
          result(["bytes": FlutterStandardTypedData(bytes: value),
            "durationMs": (value.count - 44 + 31) / 32, "interrupted": store.interrupted])
        case .failure(let error):
          let code = (error as? MeetingWav.Failure)?.code ?? "draft_unavailable"
          result(FlutterError(code: code, message: code, details: nil))
        }
      }
    }
  }
  private func noArguments(_ call: FlutterMethodCall) throws {
    guard call.arguments == nil else { throw MeetingWav.Failure("invalid_audio") }
  }
  private func status() throws -> [String: Any] {
    if let failure = failure { throw MeetingWav.Failure(failure) }
    return writer.sync { store?.status(recording: open && !paused, paused: paused,
      activeBackground: continuationAllowed) ?? ["sessionId": "", "available": false,
      "segments": [], "recording": false, "paused": false, "interrupted": false,
      "durationMs": 0, "activeBackground": false] }
  }
  private func finishPermission(_ code: String?) {
    let callback = permission; permission = nil; permissionGranted = false
    if let code = code { callback?(FlutterError(code: code, message: code, details: nil)) }
    else { callback?(nil) }
  }
  private func cancelPermission() { epoch &+= 1; if permission != nil { finishPermission("audio_interrupted") } }
  private func beginIfReady() {
    guard permission != nil, permissionGranted, visible, !inBackground else { return }
    do {
      guard let store = store else { throw MeetingWav.Failure("draft_unavailable") }
      try writer.sync { try store.begin() }
      try startInput(); open = true; paused = false; finishPermission(nil)
    } catch {
      stopInput(); try? writer.sync { try store?.finish(interrupted: true) }
      finishPermission((error as? MeetingWav.Failure)?.code ?? "unavailable")
    }
  }
  /// One continuous hardware tap/converter spans all 5-minute boundaries. Conversion has a
  /// single consumer per buffer and retains sample-rate state until explicit pause/stop.
  /// A full queue is a terminal interruption, never unbounded buffering or silent dropping.
  private func startInput() throws {
    guard session.recordPermission == .granted else { throw MeetingWav.Failure("permission_denied") }
    try session.setCategory(.record, mode: .measurement, options: [])
    try session.setPreferredSampleRate(16_000); try session.setActive(true)
    let next = AVAudioEngine()
    let input = next.inputNode
    let format = input.outputFormat(forBus: 0)
    guard format.sampleRate > 0, format.channelCount > 0,
      let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
        channels: 1, interleaved: true),
      let convert = AVAudioConverter(from: format, to: target) else { throw MeetingWav.Failure("unsupported") }
    let generation = epoch
    ingress.lock(); accepting = true; ingress.unlock()
    input.installTap(onBus: 0, bufferSize: 1600, format: format) { [weak self] buffer, _ in
      guard let self = self else { return }
      self.ingress.lock()
      defer { self.ingress.unlock() }
      guard self.accepting else { return }
      guard self.slots.wait(timeout: .now()) == .success else {
        DispatchQueue.main.async { [weak self] in
          guard let self = self, self.epoch == generation else { return }; self.finish(interrupted: true)
        }; return
      }
      // AVAudioEngine owns the input buffer and may reuse it after the tap returns.
      guard let copy = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: buffer.frameLength) else {
        self.slots.signal(); DispatchQueue.main.async { self.finish(interrupted: true) }; return
      }
      copy.frameLength = buffer.frameLength
      let source = UnsafeMutableAudioBufferListPointer(buffer.mutableAudioBufferList)
      let destination = UnsafeMutableAudioBufferListPointer(copy.mutableAudioBufferList)
      for i in 0..<source.count {
        if let src = source[i].mData, let dst = destination[i].mData {
          memcpy(dst, src, Int(source[i].mDataByteSize))
        }
      }
      self.writer.async { [weak self] in
        guard let self = self else { return }
        defer { self.slots.signal() }
        do {
          let capacity = AVAudioFrameCount(ceil(Double(copy.frameLength) * 16_000 / format.sampleRate) + 64)
          guard let output = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else {
            throw MeetingWav.Failure("unavailable")
          }
          var consumed = false
          var error: NSError?
          let state = convert.convert(to: output, error: &error) { _, state in
            if consumed { state.pointee = .noDataNow; return nil }
            consumed = true; state.pointee = .haveData; return copy
          }
          guard error == nil, state != .error else { throw MeetingWav.Failure("audio_interrupted") }
          if output.frameLength > 0 {
            let audio = output.audioBufferList.pointee.mBuffers
            guard let pointer = audio.mData else { throw MeetingWav.Failure("unsupported") }
            try self.store?.append(Data(bytes: pointer, count: Int(output.frameLength) * 2))
          }
          let limited = self.store?.totalBytes == MeetingLongStore.maxBytes
          if limited { DispatchQueue.main.async { [weak self] in
            guard let self = self, self.epoch == generation else { return }; self.finish(interrupted: false)
          } }
        } catch {
          DispatchQueue.main.async { [weak self] in
            guard let self = self, self.epoch == generation else { return }
            self.failure = (error as? MeetingWav.Failure)?.code ?? "draft_unavailable"
            self.finish(interrupted: true)
          }
        }
      }
    }
    engine = next; converter = convert
    do { next.prepare(); try next.start() }
    catch { stopInput(); throw error }
  }
  private func stopInput() {
    ingress.lock(); accepting = false; ingress.unlock()
    if let engine = engine { engine.inputNode.removeTap(onBus: 0); engine.stop() }
    engine = nil
    writer.sync {} // Drain accepted frames before exposing a stable pause/terminal status.
    converter = nil
  }
  private func finish(interrupted: Bool) {
    guard open || engine != nil else { return }
    stopInput(); open = false; paused = false; epoch &+= 1
    do { try writer.sync { try store?.finish(interrupted: interrupted) } }
    catch { failure = "draft_unavailable" }
    try? session.setActive(false, options: [.notifyOthersOnDeactivation])
  }
  func lifecycle(active: Bool, background: Bool) {
    visible = active; inBackground = background
    if background { cancelPermission() }
    if !active && !continuationAllowed { finish(interrupted: true) }
    if active {
      if open && session.recordPermission != .granted { finish(interrupted: true) }
      beginIfReady()
    }
  }
  func interrupt(cancelPending: Bool) {
    if cancelPending { cancelPermission() }; finish(interrupted: true)
  }
  // 选择器可使场景暂时 inactive/paused。普通音频中断不撤销文件选择。
  func cancelImport() { importing?.cancel() }
  func clear() { cancelImport(); interrupt(cancelPending: true); store = nil; failure = nil }
}

/// Separate long-format store: immutable manifest UUID plus ordered checksummed PCM journals.
/// Existing draft files are neither imported nor changed. File protection permits explicitly
/// opted-in recording after screen lock (after first unlock); all files remain private and
/// excluded from backup. Recovery is terminal, bounded, local and never repairs corrupt data.
final class MeetingLongStore {
  static let segmentBytes = 9_600_000
  static let maxBytes = segmentBytes * 24
  static let maxJournalBytes = segmentBytes + 4_000_000
  static let storageReserveBytes = maxJournalBytes * 24 + 8_000_000
  private struct Manifest: Codable { let sessionId: String; var sealed: Bool; var interrupted: Bool }
  private let root: URL
  private let staging: Bool
  private var manifest: Manifest?
  private var sizes: [Int] = []
  private var handle: FileHandle?
  private var broken = false
  private let fm = FileManager.default
  var exists: Bool { fm.fileExists(atPath: root.path) }
  var interrupted: Bool { manifest?.interrupted ?? false }
  var totalBytes: Int { sizes.reduce(0, +) }
  init(scope: String) throws {
    staging = false
    guard !scope.isEmpty, scope.utf8.count <= 2048 else { throw MeetingWav.Failure("invalid_audio") }
    let base = try fm.url(for: .applicationSupportDirectory, in: .userDomainMask,
      appropriateFor: nil, create: true).resolvingSymlinksInPath()
    let namespace = base.appendingPathComponent("qxb_long_meetings", isDirectory: true)
    if !fm.fileExists(atPath: namespace.path) { try fm.createDirectory(at: namespace,
      withIntermediateDirectories: false, attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication,
        .posixPermissions: 0o700]) }
    let attrs = try namespace.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
    guard attrs.isDirectory == true, attrs.isSymbolicLink != true,
      namespace.resolvingSymlinksInPath() == namespace.standardizedFileURL else { throw MeetingWav.Failure("draft_unavailable") }
    var excluded = namespace; var values = URLResourceValues(); values.isExcludedFromBackup = true
    try excluded.setResourceValues(values)
    let hash = SHA256.hash(data: Data(("qxb-long-v1:" + scope).utf8)).map { String(format: "%02x", $0) }.joined()
    root = namespace.appendingPathComponent(hash, isDirectory: true)
  }
  /// 仅由原生私有临时目录创建，选择器来源绝不能用作输出。临时目录无作用域，
  /// 即使进程在转换中退出，正式草稿的恢复入口也看不到任何半成品。
  init(importDirectory: URL) {
    staging = true
    root = importDirectory.appendingPathComponent("draft", isDirectory: true)
  }

  func publishImport(_ staged: MeetingLongStore) throws {
    guard !staging, staged.staging, staged.handle == nil, !staged.broken,
      staged.manifest?.sealed == true, !staged.interrupted,
      (1...Self.maxBytes).contains(staged.totalBytes),
      root.deletingLastPathComponent().resolvingSymlinksInPath() == root.deletingLastPathComponent().standardizedFileURL
      else { throw MeetingWav.Failure("draft_unavailable") }
    guard !exists else { throw MeetingWav.Failure("draft_exists") }
    let siblings = try fm.contentsOfDirectory(at: root.deletingLastPathComponent(), includingPropertiesForKeys: nil)
    guard siblings.count < 4 else { throw MeetingWav.Failure("draft_quota") }
    // 同一应用容器内一次排他改名。即使目标在检查之后被创建，也绝不覆盖或跨卷复制。
    guard renamex_np(staged.root.path, root.path, UInt32(RENAME_EXCL)) == 0 else {
      throw MeetingWav.Failure(errno == EEXIST ? "draft_exists" : "draft_unavailable")
    }
    manifest = staged.manifest
    sizes = staged.sizes
    broken = false
  }
  private func checked(_ name: String) throws -> URL {
    guard root.resolvingSymlinksInPath() == root.standardizedFileURL,
      name == "manifest" || name.range(of: "^[0-9]{2}\\.pcm$", options: .regularExpression) != nil
      else { throw MeetingWav.Failure("draft_unavailable") }
    let url = root.appendingPathComponent(name)
    do {
      let attr = try fm.attributesOfItem(atPath: url.path)
      guard attr[.type] as? FileAttributeType == .typeRegular,
        (attr[.referenceCount] as? NSNumber)?.intValue == 1 else { throw MeetingWav.Failure("draft_corrupt") }
    } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileNoSuchFileError { }
    return url
  }
  private func segment(_ index: Int) throws -> URL { try checked(String(format: "%02d.pcm", index)) }
  private func saveManifest() throws {
    let url = try checked("manifest")
    let bytes = try JSONEncoder().encode(manifest)
    try bytes.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    let file = try FileHandle(forWritingTo: url); defer { try? file.close() }; try file.synchronize()
  }
  func begin() throws {
    guard !exists else { throw MeetingWav.Failure("draft_exists") }
    let siblings = try fm.contentsOfDirectory(at: root.deletingLastPathComponent(), includingPropertiesForKeys: nil)
    let volume = try fm.attributesOfFileSystem(forPath: root.deletingLastPathComponent().path)
    guard siblings.count < 4, (volume[.systemFreeSize] as? NSNumber)?.int64Value ?? 0 >= Int64(Self.storageReserveBytes)
      else { throw MeetingWav.Failure("draft_quota") }
    try fm.createDirectory(at: root, withIntermediateDirectories: false,
      attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication, .posixPermissions: 0o700])
    manifest = Manifest(sessionId: UUID().uuidString.lowercased(), sealed: false, interrupted: false)
    try saveManifest()
  }
  private static func word(_ number: Int) -> Data {
    var value = UInt32(number).littleEndian; return withUnsafeBytes(of: &value) { Data($0) }
  }
  private static func integer(_ bytes: Data) -> Int {
    bytes.enumerated().reduce(0) { $0 | (Int($1.element) << ($1.offset * 8)) }
  }
  func recover() throws {
    guard exists else { return }
    let entries = try fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
    guard entries.count <= 25 else { throw MeetingWav.Failure("draft_corrupt") }
    for entry in entries { _ = try checked(entry.lastPathComponent) }
    let file = try FileHandle(forReadingFrom: checked("manifest")); defer { try? file.close() }
    let bytes = try file.read(upToCount: 1025) ?? Data()
    guard bytes.count <= 1024 else { throw MeetingWav.Failure("draft_corrupt") }
    var restored = try JSONDecoder().decode(Manifest.self, from: bytes)
    guard UUID(uuidString: restored.sessionId) != nil else { throw MeetingWav.Failure("draft_corrupt") }
    restored.interrupted = restored.interrupted || !restored.sealed; restored.sealed = true
    manifest = restored; sizes = []
    for index in 0..<24 {
      guard fm.fileExists(atPath: try segment(index).path) else { break }
      guard sizes.isEmpty || sizes.last == Self.segmentBytes else { throw MeetingWav.Failure("draft_corrupt") }
      sizes.append(try Self.scan(openSegment(index), consume: { _ in }))
    }
    guard entries.count == sizes.count + 1 else { throw MeetingWav.Failure("draft_corrupt") }
  }
  /// 只读句柄与写入句柄独立。暂停时可回听未满段，恢复采集后追加的
  /// 记录属于下次读取，不能混入这次快照或被误报为文件损坏。
  struct SegmentInput {
    let file: FileHandle
    let length: UInt64
    init(url: URL) throws {
      let input = try FileHandle(forReadingFrom: url)
      do {
        length = try input.seekToEnd()
        try input.seek(toOffset: 0)
        file = input
      } catch {
        try? input.close()
        throw error
      }
    }
  }
  func openSegment(_ index: Int) throws -> SegmentInput {
    try SegmentInput(url: segment(index))
  }
  /// Incomplete final record is uncommitted. A wrong digest/marker, gap, oversize or a short
  /// nonfinal segment is corruption, never silently reinterpreted as a shorter valid meeting.
  private static func scan(_ segment: SegmentInput, consume: (Data) -> Void) throws -> Int {
    let input = segment.file
    defer { try? input.close() }
    guard segment.length <= UInt64(Self.maxJournalBytes) else { throw MeetingWav.Failure("draft_corrupt") }
    var remaining = Int(segment.length)
    var total = 0
    while remaining >= 4 {
      let length = try input.read(upToCount: 4) ?? Data()
      if length.count < 4 { break }
      let count = integer(length)
      guard (2...3200).contains(count), count % 2 == 0 else { throw MeetingWav.Failure("draft_corrupt") }
      guard remaining >= 40 + count else { break }
      remaining -= 40 + count
      let record = try input.read(upToCount: 32 + count + 4) ?? Data()
      if record.count < 32 + count + 4 { break }
      let pcm = record.subdata(in: 32..<(32 + count))
      guard record.prefix(32) == Data(SHA256.hash(data: pcm)),
        record.suffix(4) == word(0x514c4331), total + count <= Self.segmentBytes
        else { throw MeetingWav.Failure("draft_corrupt") }
      total += count; consume(pcm)
    }
    return total
  }
  func append(_ pcm: Data) throws {
    guard !broken, manifest?.sealed == false, pcm.count % 2 == 0 else { throw MeetingWav.Failure("draft_unavailable") }
    // 实时录音在上限处停采，导入必须整份成功，不能按上限裁剪后发布。
    if staging && pcm.count > Self.maxBytes - totalBytes { throw MeetingWav.Failure("audio_import_limit") }
    var offset = 0
    do {
      while offset < pcm.count && totalBytes < Self.maxBytes {
        if sizes.isEmpty || sizes.last == Self.segmentBytes {
          try handle?.close(); handle = nil
          let url = try segment(sizes.count)
          guard fm.createFile(atPath: url.path, contents: nil,
            attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication,
              .posixPermissions: 0o600]) else { throw MeetingWav.Failure("draft_unavailable") }
          handle = try FileHandle(forWritingTo: url); sizes.append(0)
        }
        let index = sizes.count - 1
        let count = min(3200, pcm.count - offset, Self.segmentBytes - sizes[index])
        let data = pcm.subdata(in: offset..<(offset + count))
        var record = Self.word(count); record.append(contentsOf: SHA256.hash(data: data)); record.append(data)
        record.append(Self.word(0x514c4331))
        guard let handle = handle else { throw MeetingWav.Failure("draft_unavailable") }
        let boundary = try handle.offset()
        // Converted buffers may be shorter than 100 ms (for example 48 kHz input).
        // Reserve/check metadata too; never create a journal recovery would reject.
        guard boundary + UInt64(record.count) <= UInt64(Self.maxJournalBytes) else {
          throw MeetingWav.Failure("draft_quota")
        }
        // 录音每条同步以便中断恢复。未发布的导入只需在每个整段及最终尾段同步。
        do {
          try handle.write(contentsOf: record)
          if !staging || sizes[index] + count == Self.segmentBytes { try handle.synchronize() }
        }
        catch { try? handle.truncate(atOffset: boundary); try? handle.synchronize(); throw error }
        sizes[index] += count; offset += count
      }
    } catch { broken = true; throw MeetingWav.Failure("draft_unavailable") }
  }
  func finish(interrupted: Bool) throws {
    if staging { try handle?.synchronize() }
    try handle?.close(); handle = nil
    guard manifest != nil else { return }
    manifest?.sealed = true
    manifest?.interrupted = self.interrupted || interrupted || broken
    try saveManifest()
  }
  func closeImport() {
    guard staging else { return }
    try? handle?.close()
    handle = nil
  }
  func status(recording: Bool, paused: Bool, activeBackground: Bool) -> [String: Any] {
    let segments: [[String: Any]] = sizes.enumerated().compactMap { index, size in
      if size == 0 || (recording && size < Self.segmentBytes) { return nil }
      return ["index": index, "durationMs": (size + 31) / 32]
    }
    return ["sessionId": manifest?.sessionId ?? "", "available": totalBytes > 0,
      "segments": segments, "recording": recording, "paused": paused,
      "interrupted": interrupted, "durationMs": (totalBytes + 31) / 32, "activeBackground": activeBackground]
  }
  func readSize(_ index: Int, allowPartial: Bool) throws -> Int {
    guard sizes.indices.contains(index), sizes[index] > 0,
      allowPartial || sizes[index] == Self.segmentBytes else { throw MeetingWav.Failure("not_recording") }
    return sizes[index]
  }
  static func read(_ input: SegmentInput, expectedBytes: Int) throws -> Data {
    var result = try MeetingWav.header(expectedBytes)
    result.reserveCapacity(44 + expectedBytes)
    let count = try scan(input) { result.append($0) }
    guard count == expectedBytes else { throw MeetingWav.Failure("draft_corrupt") }
    return result
  }
  func delete() throws {
    guard handle == nil else { throw MeetingWav.Failure("busy") }
    if exists {
      let entries = try fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
      for entry in entries { _ = try checked(entry.lastPathComponent) }
      for entry in entries { try fm.removeItem(at: entry) }
      try fm.removeItem(at: root)
    }
    manifest = nil; sizes = []; broken = false
  }
}
