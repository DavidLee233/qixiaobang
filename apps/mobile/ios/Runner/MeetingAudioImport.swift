import AVFoundation
import AudioToolbox
import UIKit
import UniformTypeIdentifiers

/// 选择器和唯一的完成回调归主线程所有。文件权限、私有副本、解码器和未发布的
/// 分段归后台工作所有。取消先撤销回调，迟到的工作结果只能清理自己的临时目录。
final class MeetingAudioImport: NSObject, UIDocumentPickerDelegate, UIAdaptivePresentationControllerDelegate {
  typealias Outcome = Result<ImportWorkspace?, Error>
  private var completion: ((Outcome) -> Void)?
  private var picker: UIDocumentPickerViewController?
  private var worker: Task<Void, Never>?
  private var timeout: DispatchWorkItem?

  func present(from host: UIViewController, completion: @escaping (Outcome) -> Void) {
    self.completion = completion
    let panel = UIDocumentPickerViewController(forOpeningContentTypes: [.audio], asCopy: false)
    panel.allowsMultipleSelection = false
    panel.delegate = self
    picker = panel
    host.present(panel, animated: true)
    panel.presentationController?.delegate = self
    if panel.presentingViewController == nil { finish(.failure(MeetingWav.Failure("unavailable"))) }
  }

  func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {
    guard controller === picker else { return }
    finish(.success(nil))
  }

  func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
    guard presentationController.presentedViewController === picker else { return }
    finish(.success(nil))
  }

  func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
    guard controller === picker else { return }
    controller.delegate = nil
    controller.presentationController?.delegate = nil
    picker = nil
    guard urls.count == 1, let url = urls.first, url.isFileURL else {
      finish(.failure(MeetingWav.Failure("audio_import_invalid")))
      return
    }
    // 用户挑选文件的时间不计入转换。计时器与完成消息在主线程竞争同一个回调。
    let timer = DispatchWorkItem { [weak self] in
      self?.finish(.failure(MeetingWav.Failure("audio_import_timeout")))
    }
    timeout = timer
    DispatchQueue.main.asyncAfter(deadline: .now() + 600, execute: timer)
    worker = Task.detached(priority: .userInitiated) { [weak self] in
      let outcome: Outcome
      do {
        let workspace = try ImportWorkspace()
        try await workspace.convert(url)
        try Task.checkCancellation()
        outcome = .success(workspace)
      } catch {
        outcome = .failure((error as? MeetingWav.Failure) ?? MeetingWav.Failure("audio_import_invalid"))
      }
      await MainActor.run { [weak self] in self?.finish(outcome) }
    }
  }

  func cancel() {
    let panel = picker
    finish(.failure(MeetingWav.Failure("audio_interrupted")))
    panel?.dismiss(animated: false)
  }

  private func finish(_ outcome: Outcome) {
    guard let reply = completion else { return }
    completion = nil
    picker?.delegate = nil
    picker?.presentationController?.delegate = nil
    picker = nil
    timeout?.cancel()
    timeout = nil
    worker?.cancel()
    worker = nil
    reply(outcome)
  }

  deinit { worker?.cancel(); timeout?.cancel() }
}

/// 临时名称不包含原始文件名或身份。解码前先复制有界快照，避免外部文件在预检后
/// 被替换、增长，或让解码器持续持有文档提供方权限。只删除本次创建的目录。
final class ImportWorkspace {
  static let maxInputBytes = 100 * 1024 * 1024
  private let directory: URL
  let draft: MeetingLongStore

  init() throws {
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent("qxb-import-" + UUID().uuidString, isDirectory: true)
    try fm.createDirectory(at: dir, withIntermediateDirectories: false,
      attributes: [.posixPermissions: 0o700, .protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
    directory = dir
    draft = MeetingLongStore(importDirectory: dir)
  }

  deinit {
    draft.closeImport()
    try? FileManager.default.removeItem(at: directory)
  }

  func convert(_ picked: URL) async throws {
    try Task.checkCancellation()
    let ext = picked.pathExtension.lowercased()
    guard ["m4a", "aac", "mp3", "wav"].contains(ext) else { throw MeetingWav.Failure("audio_import_unsupported") }
    let source = directory.appendingPathComponent("input." + ext)
    defer { try? FileManager.default.removeItem(at: source) }
    try await snapshot(picked, to: source)
    try Task.checkCancellation()
    try ImportContainer.validate(source, ext: ext)
    try await ImportDecoder.decode(source, ext: ext, draft: draft)
    try Task.checkCancellation()
    try draft.finish(interrupted: false)
  }

  private func snapshot(_ picked: URL, to output: URL) async throws {
    guard picked.startAccessingSecurityScopedResource() else { throw MeetingWav.Failure("audio_import_invalid") }
    defer { picked.stopAccessingSecurityScopedResource() }
    let coordinator = NSFileCoordinator(filePresenter: nil)
    try await withTaskCancellationHandler(operation: {
      try Task.checkCancellation()
      var coordinationError: NSError?
      var copied: Result<Void, Error>?
      coordinator.coordinate(readingItemAt: picked, options: .withoutChanges, error: &coordinationError) { readable in
        copied = Result { try self.copyBounded(readable, to: output) }
      }
      guard coordinationError == nil, let result = copied else { throw MeetingWav.Failure("audio_import_invalid") }
      try result.get()
    }, onCancel: { coordinator.cancel() })
  }

  private func copyBounded(_ url: URL, to output: URL) throws {
    guard url.isFileURL else { throw MeetingWav.Failure("audio_import_invalid") }
    let attrs = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
    guard attrs.isRegularFile == true, attrs.isSymbolicLink != true else {
      throw MeetingWav.Failure("audio_import_invalid")
    }
    if let size = attrs.fileSize, size > Self.maxInputBytes { throw MeetingWav.Failure("audio_import_limit") }
    let input = try FileHandle(forReadingFrom: url)
    defer { try? input.close() }
    try Task.checkCancellation()
    guard FileManager.default.createFile(atPath: output.path, contents: nil, attributes: [
      .posixPermissions: 0o600, .protectionKey: FileProtectionType.completeUntilFirstUserAuthentication
    ]) else { throw MeetingWav.Failure("draft_unavailable") }
    let target = try FileHandle(forWritingTo: output)
    defer { try? target.close() }
    var copied = 0
    while true {
      try Task.checkCancellation()
      let block = try input.read(upToCount: min(64 * 1024, Self.maxInputBytes - copied + 1)) ?? Data()
      if block.isEmpty { break }
      copied += block.count
      guard copied <= Self.maxInputBytes else { throw MeetingWav.Failure("audio_import_limit") }
      if let size = attrs.fileSize, copied > size { throw MeetingWav.Failure("audio_import_invalid") }
      try target.write(contentsOf: block)
    }
    guard copied > 0, attrs.fileSize == nil || attrs.fileSize == copied else {
      throw MeetingWav.Failure("audio_import_invalid")
    }
    try Task.checkCancellation()
    try target.synchronize()
  }
}

/// 部分系统解码器会把最后半个压缩帧当成正常 EOF。先按容器声明逐项检查
/// 边界，再交给系统解析音轨。只缓存一小段头部，不按外来长度分配内存。
enum ImportContainer {
  private static let invalid = MeetingWav.Failure("audio_import_invalid")

  static func validate(_ url: URL, ext: String) throws {
    let input = try FileHandle(forReadingFrom: url)
    defer { try? input.close() }
    let length = try input.seekToEnd()
    guard length > 0, length <= UInt64(ImportWorkspace.maxInputBytes) else { throw invalid }
    let end = Int(length)
    var offset = 0
    var base = -1
    var cache = [UInt8]()
    func header(_ count: Int) throws -> [UInt8] {
      guard offset >= 0, count <= end - offset else { throw invalid }
      if base < 0 || offset < base || offset + count > base + cache.count {
        try input.seek(toOffset: UInt64(offset))
        cache = Array(try input.read(upToCount: 64 * 1024) ?? Data())
        base = offset
      }
      let start = offset - base
      guard start + count <= cache.count else { throw invalid }
      return Array(cache[start..<(start + count)])
    }
    func little(_ bytes: ArraySlice<UInt8>) -> Int {
      bytes.reversed().reduce(0) { ($0 << 8) | Int($1) }
    }
    if ext == "wav" {
      let riff = try header(12)
      guard riff.prefix(4).elementsEqual("RIFF".utf8), riff.suffix(4).elementsEqual("WAVE".utf8),
        little(riff[4..<8]) == end - 8 else { throw invalid }
      offset = 12
      var alignment = 0
      var dataFound = false
      while offset < end {
        try Task.checkCancellation()
        let chunk = try header(8)
        let size = little(chunk[4..<8])
        if chunk.prefix(4).elementsEqual("fmt ".utf8) {
          guard size >= 16, alignment == 0 else { throw invalid }
          let format = try header(24)
          alignment = little(format[20..<22])
        } else if chunk.prefix(4).elementsEqual("data".utf8) {
          guard alignment > 0, size > 0, size % alignment == 0, !dataFound else { throw invalid }
          dataFound = true
        }
        offset += 8 + size + size % 2
      }
      guard dataFound, offset == end else { throw invalid }
    } else if ext == "m4a" {
      var movie = false
      var media = false
      while offset < end {
        try Task.checkCancellation()
        let atom = try header(8)
        let kind = String(decoding: atom[4..<8], as: UTF8.self)
        if offset == 0 && kind != "ftyp" { throw invalid }
        var size = atom.prefix(4).reduce(0) { ($0 << 8) | Int($1) }
        if size == 1 {
          let wide = try header(16)
          guard wide[8..<12].allSatisfy({ $0 == 0 }) else { throw invalid }
          size = wide[12..<16].reduce(0) { ($0 << 8) | Int($1) }
          guard size >= 16 else { throw invalid }
        } else if size == 0 { size = end - offset }
        guard size >= 8, size <= end - offset else { throw invalid }
        if kind == "moov" { movie = true }
        if kind == "mdat" { media = true }
        offset += size
      }
      guard movie, media else { throw invalid }
    } else {
      // 允许一个前置 ID3v2 标签及一个尾部 ID3v1 标签。拒绝游离字节、
      // ADTS 半帧和不支持的 MP3 自由码率，禁止跳过坏帧寻找下一个同步字。
      let first = try header(10)
      if first.prefix(3).elementsEqual("ID3".utf8) {
        guard first[6..<10].allSatisfy({ $0 < 128 }) else { throw invalid }
        offset = 10 + first[6..<10].reduce(0) { ($0 << 7) | Int($1) }
        if first[3] == 4 && first[5] & 0x10 != 0 { offset += 10 }
      }
      var frames = 0
      while offset < end {
        try Task.checkCancellation()
        let h = try header(7).map(Int.init)
        if end - offset == 128 && h.prefix(3).elementsEqual([84, 65, 71]) { offset = end; break }
        guard h[0] == 255 else { throw invalid }
        let size: Int
        if ext == "aac" {
          guard h[1] & 0xf6 == 0xf0, (h[2] >> 2) & 15 < 13 else { throw invalid }
          size = ((h[3] & 3) << 11) | (h[4] << 3) | (h[5] >> 5)
          guard size > (h[1] & 1 == 0 ? 9 : 7) else { throw invalid }
        } else {
          let version = (h[1] >> 3) & 3
          let rate = (h[2] >> 2) & 3
          let bitrate = h[2] >> 4
          guard h[1] & 0xe6 == 0xe2, version != 1, rate < 3, (1...14).contains(bitrate) else { throw invalid }
          let rates = version == 3 ? [0,32,40,48,56,64,80,96,112,128,160,192,224,256,320]
            : [0,8,16,24,32,40,48,56,64,80,96,112,128,144,160]
          let divisor = version == 3 ? 1 : (version == 2 ? 2 : 4)
          let hz = [44100,48000,32000][rate] / divisor
          size = (version == 3 ? 144000 : 72000) * rates[bitrate] / hz + ((h[2] >> 1) & 1)
        }
        guard size <= end - offset else { throw invalid }
        offset += size
        frames += 1
      }
      guard frames > 0, offset == end else { throw invalid }
    }
  }
}

/// AVAssetReader 负责系统解码，保留源采样率和声道；同一 AVAudioConverter
/// 跨所有样本缓冲连续混音、重采样。文件导入从不启动音频会话、采集或上传。
enum ImportDecoder {
  private static let invalid = MeetingWav.Failure("audio_import_invalid")
  private static let unsupported = MeetingWav.Failure("audio_import_unsupported")
  private static let limit = MeetingWav.Failure("audio_import_limit")

  static func decode(_ url: URL, ext: String, draft: MeetingLongStore) async throws {
    // 只解码私有快照。禁止容器引用其他本地或远程媒体。
    let asset = AVURLAsset(url: url, options: [
      AVURLAssetPreferPreciseDurationAndTimingKey: true,
      AVURLAssetReferenceRestrictionsKey: AVAssetReferenceRestrictions.forbidAll.rawValue
    ])
    try await withTaskCancellationHandler(operation: {
      try Task.checkCancellation()
      let (protected, readable, duration, tracks) = try await asset.load(
        .hasProtectedContent, .isReadable, .duration, .tracks)
      let audio = tracks.filter { $0.mediaType == .audio }
      guard !protected, readable, !tracks.contains(where: { $0.mediaType == .video }),
        audio.count == 1, let track = audio.first else { throw invalid }
      let seconds = duration.seconds
      guard seconds.isFinite, seconds > 0 else { throw invalid }
      guard seconds <= 7200 else { throw limit }
      let descriptions = try await track.load(.formatDescriptions)
      guard descriptions.count == 1, let format = descriptions.first,
        let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee,
        (8000...192000).contains(asbd.mSampleRate), (1...2).contains(asbd.mChannelsPerFrame)
        else { throw unsupported }
      let codec = asbd.mFormatID
      let aac = [kAudioFormatMPEG4AAC, kAudioFormatMPEG4AAC_HE, kAudioFormatMPEG4AAC_HE_V2,
                 kAudioFormatMPEG4AAC_LD, kAudioFormatMPEG4AAC_ELD].contains(codec)
      guard (ext == "wav" && codec == kAudioFormatLinearPCM) ||
        (ext == "mp3" && codec == kAudioFormatMPEGLayer3) ||
        (ext == "aac" && aac) || (ext == "m4a" && (aac || codec == kAudioFormatAppleLossless))
        else { throw unsupported }
      try Task.checkCancellation()
      let reader = try AVAssetReader(asset: asset)
      let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
        AVFormatIDKey: kAudioFormatLinearPCM, AVLinearPCMBitDepthKey: 16,
        AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false,
        AVLinearPCMIsNonInterleaved: false
      ])
      output.alwaysCopiesSampleData = false
      guard reader.canAdd(output) else { throw unsupported }
      reader.add(output)
      try draft.begin()
      try await withTaskCancellationHandler(operation: {
        try readAll(reader, output: output, seconds: seconds, draft: draft)
      }, onCancel: { reader.cancelReading() })
    }, onCancel: { asset.cancelLoading() })
  }

  private static func readAll(_ reader: AVAssetReader, output: AVAssetReaderTrackOutput,
                              seconds: Double, draft: MeetingLongStore) throws {
    try Task.checkCancellation()
    guard reader.startReading() else { throw unsupported }
    defer { if reader.status == .reading { reader.cancelReading() } }
    var stream: PCMStream?
    while true {
      try Task.checkCancellation()
      // 每次循环释放系统样本及临时 Foundation 对象，避免长录音累积到任务结束。
      let more = try autoreleasepool { () throws -> Bool in
        guard let sample = output.copyNextSampleBuffer() else { return false }
        guard CMSampleBufferIsValid(sample), CMSampleBufferDataIsReady(sample),
          let description = CMSampleBufferGetFormatDescription(sample),
          let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee,
          asbd.mFormatID == kAudioFormatLinearPCM, asbd.mBitsPerChannel == 16,
          asbd.mFormatFlags & kAudioFormatFlagIsSignedInteger != 0,
          asbd.mFormatFlags & (kAudioFormatFlagIsNonInterleaved | kAudioFormatFlagIsBigEndian) == 0,
          (8000...192000).contains(asbd.mSampleRate), (1...2).contains(asbd.mChannelsPerFrame),
          asbd.mBytesPerFrame == 2 * asbd.mChannelsPerFrame else { throw invalid }
        if stream == nil { stream = try PCMStream(asbd, draft: draft) }
        guard let converter = stream else { throw unsupported }
        try converter.consume(sample, format: asbd)
        return true
      }
      if !more { break }
    }
    try Task.checkCancellation()
    guard reader.status == .completed, reader.error == nil, let stream = stream else { throw invalid }
    try stream.drain()
    // 容器时间可能有编解码填充。仅容忍小幅取整/延迟，拒绝提前 EOF 或丢帧后的假成功。
    let actual = Double(draft.totalBytes) / 32_000
    guard draft.totalBytes > 0, abs(actual - seconds) <= min(0.15, seconds * 0.1),
      abs(actual - stream.inputSeconds) <= 0.01 else { throw invalid }
  }

  private final class PCMStream {
    private let draft: MeetingLongStore
    private let converter: AVAudioConverter
    private let input: AVAudioFormat
    private let output: AVAudioPCMBuffer
    private var pending = Data()
    private var inputFrames = 0
    private var startTime: Double?
    var inputSeconds: Double { Double(inputFrames) / input.sampleRate }

    init(_ source: AudioStreamBasicDescription, draft: MeetingLongStore) throws {
      guard let from = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: source.mSampleRate,
              channels: source.mChannelsPerFrame, interleaved: true),
        let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
              channels: 1, interleaved: true),
        let transform = AVAudioConverter(from: from, to: to),
        let buffer = AVAudioPCMBuffer(pcmFormat: to, frameCapacity: 8192) else { throw unsupported }
      if from.channelCount > 1 { transform.downmix = true }
      self.draft = draft
      input = from
      converter = transform
      output = buffer
    }

    func consume(_ sample: CMSampleBuffer, format: AudioStreamBasicDescription) throws {
      let frames = CMSampleBufferGetNumSamples(sample)
      let stride = Int(format.mBytesPerFrame)
      let pts = CMSampleBufferGetPresentationTimeStamp(sample).seconds
      guard format.mSampleRate == input.sampleRate, format.mChannelsPerFrame == input.channelCount,
        pts.isFinite, (1...262_144).contains(frames),
        let block = CMSampleBufferGetDataBuffer(sample),
        CMBlockBufferGetDataLength(block) == frames * stride else { throw invalid }
      if let origin = startTime {
        guard abs(pts - origin - inputSeconds) <= 0.05 else { throw invalid }
      } else { startTime = pts }
      inputFrames += frames
      guard inputSeconds <= 7200 else { throw limit }
      var position = 0
      var failed = false
      // 按转换器实际请求量切片。每个输入帧至多提交一次，不能在多个回调重复投喂整块。
      while position < frames {
        try Task.checkCancellation()
        let before = position
        let state = try convert { [input] requested, status in
          guard position < frames else { status.pointee = .noDataNow; return nil }
          let count = min(Int(requested), frames - position, 4096)
          guard count > 0, let part = AVAudioPCMBuffer(pcmFormat: input, frameCapacity: AVAudioFrameCount(count)),
            let dst = part.mutableAudioBufferList.pointee.mBuffers.mData,
            CMBlockBufferCopyDataBytes(block, atOffset: position * stride, dataLength: count * stride,
              destination: dst) == kCMBlockBufferNoErr else {
            failed = true
            status.pointee = .noDataNow
            return nil
          }
          part.frameLength = AVAudioFrameCount(count)
          position += count
          status.pointee = .haveData
          return part
        }
        guard !failed, state != .endOfStream, position > before || output.frameLength > 0 else { throw invalid }
      }
    }

    func drain() throws {
      // 读取器正常结束后单独排空重采样器；未收到转换 EOS 不允许封口。
      for _ in 0..<32 {
        try Task.checkCancellation()
        let state = try convert { _, status in status.pointee = .endOfStream; return nil }
        if state == .endOfStream {
          if !pending.isEmpty { try draft.append(pending); pending.removeAll() }
          return
        }
        guard output.frameLength > 0 else { throw invalid }
      }
      throw invalid
    }

    private func convert(_ supply: @escaping AVAudioConverterInputBlock) throws -> AVAudioConverterOutputStatus {
      output.frameLength = 0
      var error: NSError?
      let state = converter.convert(to: output, error: &error, withInputFrom: supply)
      guard state != .error, error == nil else { throw invalid }
      let bytes = Int(output.frameLength) * 2
      if bytes > 0 {
        guard bytes <= MeetingLongStore.maxBytes - draft.totalBytes - pending.count else { throw limit }
        guard let data = output.audioBufferList.pointee.mBuffers.mData else { throw invalid }
        // 统一按 100 ms 日志块提交，避免小包音频耗尽元数据限额。
        // 最多暂存 8192 帧加一个不足 100 ms 的尾块，计入两小时上限。
        pending.append(data.assumingMemoryBound(to: UInt8.self), count: bytes)
        let complete = pending.count / 3200 * 3200
        if complete > 0 {
          try draft.append(Data(pending.prefix(complete)))
          pending = Data(pending.dropFirst(complete))
        }
      }
      return state
    }
  }
}
