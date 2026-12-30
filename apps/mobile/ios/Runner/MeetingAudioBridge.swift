import AVFoundation
import CoreFoundation
import CryptoKit
import Flutter
import UIKit

/// 本地音频桥。音频仅接受内存 WAV；草稿只接受上层冻结的不可解释作用域，
/// 不接收文件路径、URL、令牌或服务配置，也不把作用域原文写入文件或日志。
/// Flutter 控制、权限回复、通知及 delegate 状态均收敛到主线程；独立长会议端口管理显式后台采集。
/// 录音停止后按实际 PCM 帧数封口并缓存同一结果；后台/通话中断保留待取录音，
/// clear、discard、engine detach 撤销代次，迟到授权不能重新打开麦克风。
final class MeetingAudioBridge: NSObject, FlutterPlugin, AVAudioRecorderDelegate, AVAudioPlayerDelegate {
  private final class Reply {
    private var callback: FlutterResult?
    init(_ callback: @escaping FlutterResult) { self.callback = callback }
    func success(_ value: Any?) {
      let target = callback
      callback = nil
      target?(value)
    }
    func error(_ code: String) { success(FlutterError(code: code, message: code, details: nil)) }
  }
  private struct Recording {
    let bytes: Data
    let durationMs: Int
    let interrupted: Bool
  }
  private let session = AVAudioSession.sharedInstance()
  private let longAudio = MeetingLongAudio()
  private var channel: FlutterMethodChannel?
  private var directory: URL?
  private var observers: [NSObjectProtocol] = []
  private var destroyed = false
  private var active = false
  private var background = false
  private var epoch: UInt64 = 0
  private var permissionEpoch: UInt64 = 0
  private var permissionReply: Reply?
  private var permissionInFlight = false
  private var permissionGranted = false
  private var recorder: AVAudioRecorder?
  private var recordingURL: URL?
  private var recordingTimer: Timer?
  private var recording: Recording?
  private var recordingError: String?
  // 暂停时先封存当前系统 WAV，再保存有界 PCM；继续创建新采集段，不插入静音。
  // 会话所有权独立于 recorder，故暂停后仍阻止播放/新 start，也可直接 stop。
  private var recordingPaused = false
  private var recordingPCM = Data()
  private var draftStore: MeetingRecordingDraftStore?
  // A durable write failure is terminal for this recording. Never promote uncommitted
  // in-memory PCM to a successful recording or hide it behind an interruption notice.
  private var draftWriteFailed = false
  private var player: AVAudioPlayer?
  private var playbackURL: URL?
  private var playbackDurationMs = 0
  private var playbackCompleted = false

  static func register(with registrar: FlutterPluginRegistrar) {
    let instance = MeetingAudioBridge()
    // 隐式引擎注册时界面可能尚未就绪。只在用户调用导入时获取本引擎的控制器。
    instance.longAudio.presenter = { [weak registrar] in registrar?.viewController }
    let channel = FlutterMethodChannel(name: "qxb/meeting_audio", binaryMessenger: registrar.messenger())
    instance.channel = channel
    registrar.addMethodCallDelegate(instance, channel: channel)
    // publish 是收到 detachFromEngine 回调的前提，避免 engine 销毁后留下麦克风/播放器。
    registrar.publish(instance)
  }

  override init() {
    super.init()
    active = UIApplication.shared.applicationState == .active
    background = UIApplication.shared.applicationState == .background
    do {
      let root = try FileManager.default.url(for: .cachesDirectory, in: .userDomainMask,
                                            appropriateFor: nil, create: true)
        .appendingPathComponent("qxb_meeting_audio", isDirectory: true)
      try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
        attributes: [.protectionKey: FileProtectionType.complete, .posixPermissions: 0o700])
      var protectedRoot = root
      var values = URLResourceValues()
      values.isExcludedFromBackup = true
      try protectedRoot.setResourceValues(values)
      directory = root
      // 只删本桥固定命名空间的过期普通文件，不递归，不碰其他缓存或用户材料。
      let files = try FileManager.default.contentsOfDirectory(at: root,
        includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey])
      for file in files where Self.ownedName(file.lastPathComponent) {
        let attributes = try file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
        if attributes.isRegularFile == true && attributes.isSymbolicLink != true {
          try FileManager.default.removeItem(at: file)
        }
      }
    } catch { directory = nil }
    observe(UIApplication.willResignActiveNotification) { bridge, _ in
      bridge.active = false
      // 系统权限弹窗会触发 inactive；只停止已启动采集，不撤销弹窗中的点击意图。
      bridge.longAudio.lifecycle(active: false, background: false)
      bridge.interrupt(cancelPending: false, preserveLong: true)
    }
    observe(UIApplication.didEnterBackgroundNotification) { bridge, _ in bridge.enterBackground() }
    observe(UIApplication.didBecomeActiveNotification) { bridge, _ in bridge.becomeActive() }
    // 工程使用 UIScene 生命周期，不能只依赖 AppDelegate 的旧生命周期回调。
    observe(UIScene.willDeactivateNotification) { bridge, _ in
      bridge.active = false
      bridge.longAudio.lifecycle(active: false, background: false)
      bridge.interrupt(cancelPending: false, preserveLong: true)
    }
    observe(UIScene.didEnterBackgroundNotification) { bridge, _ in bridge.enterBackground() }
    observe(UIScene.didActivateNotification) { bridge, _ in bridge.becomeActive() }
    observe(UIScene.didDisconnectNotification) { bridge, _ in bridge.longAudio.cancelImport() }
    observe(UIApplication.protectedDataWillBecomeUnavailableNotification) { bridge, _ in
      // Long files use after-first-unlock protection so an explicitly selected background
      // recording can continue through screen lock. Legacy complete-protection drafts stop.
      bridge.interrupt(cancelPending: true, preserveLong: true)
    }
    observe(.AVAudioEngineConfigurationChange) { bridge, _ in bridge.interrupt(cancelPending: true) }
    observe(AVAudioSession.interruptionNotification) { bridge, notification in
      let value = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? NSNumber
      if value?.uintValue == AVAudioSession.InterruptionType.began.rawValue {
        bridge.interrupt(cancelPending: true)
      }
      // 中断结束不自动恢复，用户必须再次点击录音或播放。
    }
    observe(AVAudioSession.routeChangeNotification) { bridge, notification in
      let reason = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? NSNumber
      if reason?.uintValue == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue {
        bridge.interrupt(cancelPending: true)
      }
    }
    observe(AVAudioSession.mediaServicesWereResetNotification) { bridge, _ in
      bridge.interrupt(cancelPending: true)
      bridge.releasePlayback()
    }
    observe(UIApplication.willTerminateNotification) { bridge, _ in bridge.dispose() }
  }

  private static func ownedName(_ name: String) -> Bool {
    (name.hasPrefix("record-") || name.hasPrefix("play-")) && name.hasSuffix(".wav")
  }
  private func observe(_ name: Notification.Name,
                       _ action: @escaping (MeetingAudioBridge, Notification) -> Void) {
    observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) {
      [weak self] notification in
      guard let self = self, !self.destroyed else { return }
      action(self, notification)
    })
  }
  private func privateURL(_ prefix: String) throws -> URL {
    guard let directory = directory else { throw MeetingWav.Failure("unavailable") }
    return directory.appendingPathComponent("\(prefix)\(UUID().uuidString).wav", isDirectory: false)
  }
  private func protect(_ url: URL) throws {
    try FileManager.default.setAttributes([.protectionKey: FileProtectionType.complete,
      .posixPermissions: 0o600], ofItemAtPath: url.path)
    var target = url
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try target.setResourceValues(values)
  }
  private func remove(_ url: URL?) {
    if let url = url { try? FileManager.default.removeItem(at: url) }
  }
  private func deactivateSession() {
    try? session.setActive(false, options: .notifyOthersOnDeactivation)
  }
  private var recordingBusy: Bool {
    recorder != nil || recordingPaused || permissionReply != nil || permissionInFlight || longAudio.busy
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    if !destroyed, directory != nil,
      longAudio.handle(call, result: result, legacyBusy: recorder != nil || recordingPaused ||
        permissionReply != nil || permissionInFlight || player?.isPlaying == true ||
        (call.method == "importLongMeeting" && (player != nil || recording != nil))) { return }
    let reply = Reply(result)
    guard !destroyed, directory != nil else { reply.error("unavailable"); return }
    do {
      switch call.method {
      case "bindRecordingDraft": try bindRecordingDraft(call.arguments, reply)
      case "restoreRecordingDraft":
        guard call.arguments == nil else { throw MeetingWav.Failure("invalid_audio") }
        try restoreRecordingDraft(reply)
      case "deleteRecordingDraft":
        guard call.arguments == nil else { throw MeetingWav.Failure("invalid_audio") }
        guard !recordingBusy, player?.isPlaying != true else { throw MeetingWav.Failure("busy") }
        guard let store = draftStore else { throw MeetingWav.Failure("draft_not_bound") }
        try store.delete()
        reply.success(nil)
      case "startRecording": startRecording(reply)
      case "pauseRecording": pauseRecording(reply)
      case "resumeRecording": resumeRecording(reply)
      case "stopRecording":
        if permissionReply != nil { cancelPermission() }
        finishRecording(interrupted: false)
        sendRecording(reply)
      case "recordingStatus":
        if draftWriteFailed { throw MeetingWav.Failure("draft_unavailable") }
        // 系统 currentTime 是当前段的采集帧时钟，不使用日期或页面 tick。
        // 已暂停的段使用封口后真实 PCM 帧；先合并帧数再向上取整，避免逐段累计误差。
        let frames = recordingPCM.count / 2 + Int(((recorder?.currentTime ?? 0) * 16_000).rounded(.down))
        let duration = recordingBusy ? min(MeetingWav.maxDurationMs, (frames + 15) / 16)
          : recording?.durationMs ?? 0
        reply.success(["recording": recorder != nil || recordingPaused, "paused": recordingPaused,
          "durationMs": duration,
          "interrupted": recording?.interrupted ?? (recordingError != nil), "available": recording != nil])
      case "discardRecording":
        // 明确丢弃在停采集之后删除当前作用域；clear/dispose 则保留持久副本。
        if draftStore != nil {
          guard !recordingBusy, player?.isPlaying != true else { throw MeetingWav.Failure("busy") }
          try draftStore?.delete()
        }
        discardRecording(); reply.success(nil)
      case "loadPlayback": try loadPlayback(call.arguments, reply)
      case "play":
        guard !recordingBusy else { reply.error("busy"); return }
        guard let player = player else { reply.error("not_loaded"); return }
        guard active, !background else { reply.error("audio_interrupted"); return }
        do {
          try session.setCategory(.playback, mode: .spokenAudio, options: [])
          try session.setActive(true)
          if playbackCompleted { player.currentTime = 0 }
          guard player.play() else { throw MeetingWav.Failure("audio_interrupted") }
          playbackCompleted = false
          reply.success(nil)
        } catch { deactivateSession(); reply.error("audio_interrupted") }
      case "pause":
        guard player != nil else { reply.error("not_loaded"); return }
        pausePlayback(); reply.success(nil)
      case "seek":
        guard let player = player else { reply.error("not_loaded"); return }
        guard let args = call.arguments as? [String: Any], args.count == 1,
          let number = args["positionMs"] as? NSNumber,
          CFGetTypeID(number) != CFBooleanGetTypeID(),
          ["i", "q"].contains(String(cString: number.objCType)),
          number.int64Value >= 0, number.int64Value <= Int64(playbackDurationMs)
          else { reply.error("invalid_audio"); return }
        player.currentTime = Double(number.int64Value) / 1000
        playbackCompleted = number.int64Value == Int64(playbackDurationMs)
        if playbackCompleted { pausePlayback() }
        reply.success(nil)
      case "playbackStatus":
        let position = playbackCompleted ? playbackDurationMs : Int((player?.currentTime ?? 0) * 1000)
        reply.success(["positionMs": min(playbackDurationMs, max(0, position)),
          "durationMs": playbackDurationMs, "playing": player?.isPlaying ?? false,
          "completed": playbackCompleted])
      case "clear": clear(); reply.success(nil)
      default: reply.success(FlutterMethodNotImplemented)
      }
    } catch let failure as MeetingWav.Failure { reply.error(failure.code) }
    catch { reply.error("unavailable") } // 禁止输出底层 NSError/文件路径。
  }

  private func startRecording(_ reply: Reply) {
    guard !recordingBusy, player?.isPlaying != true else { reply.error("busy"); return }
    guard active, !background else { reply.error("audio_interrupted"); return }
    do {
      // 已存在（包括损坏）的草稿不得因新 start 覆盖；先由用户恢复或明确删除。
      if try draftStore?.read() != nil { reply.error("draft_exists"); return }
    } catch { reply.error((error as? MeetingWav.Failure)?.code ?? "draft_unavailable"); return }
    epoch &+= 1
    draftWriteFailed = false
    recording = nil
    recordingError = nil
    recordingPCM = Data()
    recordingPaused = false
    releasePlayback()
    permissionReply = reply
    permissionEpoch = epoch
    switch session.recordPermission {
    case .granted: permissionGranted = true; beginIfReady()
    case .denied: finishPermission("permission_denied")
    case .undetermined:
      permissionInFlight = true
      let requestedEpoch = epoch
      // 兼容最低 iOS 15；仅此用户操作路径调用系统权限 API。无 init/状态查询探针。
      session.requestRecordPermission { [weak self] allowed in
        DispatchQueue.main.async {
          guard let self = self else { return }
          self.permissionInFlight = false
          guard !self.destroyed, self.epoch == requestedEpoch,
            self.permissionEpoch == requestedEpoch, self.permissionReply != nil else { return }
          self.permissionGranted = allowed
          if allowed { self.beginIfReady() } else { self.finishPermission("permission_denied") }
        }
      }
    @unknown default: finishPermission("unavailable")
    }
  }
  private func finishPermission(_ error: String?) {
    let reply = permissionReply
    permissionReply = nil
    permissionGranted = false
    if let error = error { reply?.error(error) } else { reply?.success(nil) }
  }
  private func cancelPermission() {
    epoch &+= 1
    finishPermission("audio_interrupted")
    // 保留 inFlight 到系统回调结束，不能把旧授权结果交给下一次 start。
  }
  private func beginIfReady() {
    guard !destroyed, active, !background, permissionGranted,
      permissionEpoch == epoch, permissionReply != nil else { return }
    do {
      try beginSegment()
      finishPermission(nil)
    } catch {
      finishPermission((error as? MeetingWav.Failure)?.code ?? "unavailable")
    }
  }

  /// 只由首次明确授权或手动 resume 调用。每段上限取累计 PCM 后的剩余帧数；
  /// 后台通知、delegate 和权限迟到回调都没有恢复暂停段的入口。
  private func beginSegment(checkpoint: Bool = false) throws {
    var candidate: AVAudioRecorder?
    var url: URL?
    do {
      if checkpoint {
        // 仅延续尚在前台的本次采集；不是生命周期恢复或草稿恢复入口。
        guard draftStore != nil, active, !background, !destroyed,
          session.recordPermission == .granted else { throw MeetingWav.Failure("audio_interrupted") }
      }
      var remaining = MeetingWav.maxPCMBytes - recordingPCM.count
      remaining = min(remaining, recordingLimitPCM - recordingPCM.count)
      guard remaining > 0 else { throw MeetingWav.Failure("not_recording") }
      try session.setCategory(.record, mode: .default, options: [])
      try session.setPreferredSampleRate(16_000)
      try session.setActive(true)
      let destination = try privateURL("record-")
      url = destination
      let next = try AVAudioRecorder(url: destination, settings: [
        AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16_000,
        AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16,
        AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false,
        AVLinearPCMIsNonInterleaved: false])
      candidate = next
      guard next.prepareToRecord() else { throw MeetingWav.Failure("unsupported") }
      try protect(destination)
      next.delegate = self
      guard next.record(forDuration: Double(remaining) / 32_000) else {
        throw MeetingWav.Failure("unavailable")
      }
      recorder = next
      recordingURL = destination
      recordingPaused = false
      recordingTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
        guard let self = self, let recorder = self.recorder, recorder === next else { return }
        // 系统 forDuration 是首道硬上限；额外检查时长/文件大小，不依赖 UI 计时器。
        let attributes = self.recordingURL.flatMap {
          try? FileManager.default.attributesOfItem(atPath: $0.path)
        }
        let size = (attributes?[.size] as? NSNumber)?.intValue ?? 0
        if recorder.currentTime >= Double(remaining) / 32_000 || size >= MeetingWav.maxBytes - 4096 {
          self.finishRecording(interrupted: false)
        } else if self.draftStore != nil && recorder.currentTime >= 1.0 {
          self.checkpointRecording()
        }
      }
    } catch {
      candidate?.delegate = nil
      candidate?.stop()
      remove(url)
      deactivateSession()
      throw error
    }
  }

  /// 停止设备并只提取真实 PCM，不把 WAV 头、系统元数据或暂停间隔拼入音频。
  /// 文件先关闭/校验再删除；校验失败不覆盖此前已封存的有效片段。
  private func sealSegment() throws {
    guard let current = recorder else { return }
    recorder = nil // 先置空，stop 导致的 delegate 重入不能发布第二次结果。
    recordingTimer?.invalidate()
    recordingTimer = nil
    current.delegate = nil
    current.stop()
    let url = recordingURL
    recordingURL = nil
    defer {
      remove(url)
      // 暂停只停采集，保留会话以继续接收系统中断；后台/stop 统一停用。
      if !recordingPaused { deactivateSession() }
    }
    guard let url = url else { throw MeetingWav.Failure("unavailable") }
    let file = try FileHandle(forReadingFrom: url)
    defer { try? file.close() }
    // 不信文件元数据；最多读上限+1，避免故障文件无界占用内存。
    let raw = try file.read(upToCount: MeetingWav.maxBytes + 1) ?? Data()
    // 首帧前暂停允许 data 块为空，但仍完整校验 RIFF/PCM/帧对齐；不能靠已停止
    // recorder 的 currentTime 判断有无音频（系统停止后该时钟可能归零）。
    let info = try MeetingWav.inspect(raw, allowEmpty: true)
    guard info.sampleRate == 16_000, info.channels == 1 else { throw MeetingWav.Failure("unsupported") }
    var size = min(info.dataBytes, MeetingWav.maxPCMBytes - recordingPCM.count)
    size = min(size, recordingLimitPCM - recordingPCM.count)
    recordingPCM.append(raw.subdata(in: info.offset..<(info.offset + size)))
    if !recordingPCM.isEmpty {
      do { try draftStore?.commit(recordingPCM) }
      catch {
        draftWriteFailed = true
        recordingError = "draft_unavailable"
        throw MeetingWav.Failure("draft_unavailable")
      }
    }
  }

  private var recordingLimitPCM: Int {
    (draftStore?.limitMs ?? MeetingWav.maxDurationMs) * 32
  }

  /// AVAudioRecorder 的当前 WAV 尚未封口，不能宣称它已持久化。每约一秒关闭
  /// 当前段、原子提交累计 PCM，再继续当前明确开启的采集。突然终止只恢复上次
  /// 提交；未封口尾段可能丢失，轮换间隙也不伪造静音或有效采集帧。
  private func checkpointRecording() {
    guard recorder != nil, !recordingPaused, draftStore != nil else { return }
    let expectedEpoch = epoch
    do {
      try sealSegment()
      if recordingPCM.count >= recordingLimitPCM {
        recordingPaused = true
        finishRecording(interrupted: false)
        return
      }
      guard epoch == expectedEpoch, active, !background, !destroyed else {
        recordingPaused = true
        finishRecording(interrupted: true)
        return
      }
      try beginSegment(checkpoint: true)
    } catch {
      // 写盘/配额/设备失败时停止，保留磁盘完整快照；不能继续采集却谎称可恢复。
      recordingPaused = true
      finishRecording(interrupted: true)
    }
  }

  private func bindRecordingDraft(_ arguments: Any?, _ reply: Reply) throws {
    guard !recordingBusy, player == nil, recording == nil else { throw MeetingWav.Failure("busy") }
    guard let args = arguments as? [String: Any], args.count == 3,
      let scope = args["scope"] as? String, !scope.isEmpty, scope.utf8.count <= 2048,
      let purpose = args["purpose"] as? String, ["meeting", "short_voice"].contains(purpose),
      let number = args["limitMs"] as? NSNumber,
      CFGetTypeID(number) != CFBooleanGetTypeID(),
      ["i", "q"].contains(String(cString: number.objCType)),
      number.int64Value == (purpose == "meeting" ? 300_000 : 60_000)
      else {
        // 非法上下文不得沿用先前绑定；失败后的显式 delete 不能误删上一账号草稿。
        draftStore = nil
        throw MeetingWav.Failure("invalid_audio")
      }
    let store = try MeetingRecordingDraftStore(scope: scope, purpose: purpose, limitMs: number.intValue)
    // 合法作用域先绑定；损坏草稿仍只能由此作用域的明确 delete 清除，绝不覆盖。
    draftStore = store
    let snapshot = try store.read()
    reply.success(["available": snapshot != nil, "durationMs": snapshot?.durationMs ?? 0,
      "updatedAtMs": snapshot?.updatedAtMs ?? 0])
  }

  private func restoreRecordingDraft(_ reply: Reply) throws {
    guard !recordingBusy, player == nil else { throw MeetingWav.Failure("busy") }
    guard let store = draftStore else { throw MeetingWav.Failure("draft_not_bound") }
    guard let snapshot = try store.read() else { throw MeetingWav.Failure("draft_not_found") }
    var bytes = try MeetingWav.header(snapshot.pcm.count)
    bytes.append(snapshot.pcm)
    let info = try MeetingWav.inspect(bytes)
    recording = Recording(bytes: bytes, durationMs: info.durationMs, interrupted: true)
    recordingError = nil
    sendRecording(reply) // 不启动权限/麦克风，不删除文件；上传确认后由上层明确删除。
  }

  private func pauseRecording(_ reply: Reply) {
    guard recorder != nil || recordingPaused else { reply.error("not_recording"); return }
    if recordingPaused { reply.success(nil); return }
    recordingPaused = true
    do {
      try sealSegment()
      if recordingPCM.count >= recordingLimitPCM { finishRecording(interrupted: false) }
      reply.success(nil)
    } catch {
      finishRecording(interrupted: true)
      reply.error((error as? MeetingWav.Failure)?.code ?? "unavailable")
    }
  }

  private func resumeRecording(_ reply: Reply) {
    guard recorder != nil || recordingPaused else { reply.error("not_recording"); return }
    guard active, !background else {
      finishRecording(interrupted: true); reply.error("audio_interrupted"); return
    }
    // 继续时只核对权限，不重新弹窗；权限已撤销必须收口，不能自动采集。
    guard session.recordPermission == .granted else {
      finishRecording(interrupted: true); reply.error("permission_denied"); return
    }
    if !recordingPaused { reply.success(nil); return }
    do { try beginSegment(); reply.success(nil) }
    catch {
      finishRecording(interrupted: true)
      reply.error((error as? MeetingWav.Failure)?.code ?? "audio_interrupted")
    }
  }

  /// 手动 stop、后台和系统中断共用唯一收口；暂停时无 recorder 也必须完成。
  /// 若新段失败仍返回先前有效 PCM，并标 interrupted；不会自动重开采集。
  private func finishRecording(interrupted: Bool) {
    guard recorder != nil || recordingPaused else { return }
    var wasInterrupted = interrupted
    do { try sealSegment() }
    catch { wasInterrupted = true; recordingError = (error as? MeetingWav.Failure)?.code ?? "unavailable" }
    recordingPaused = false
    defer { recordingPCM = Data(); deactivateSession() }
    if draftWriteFailed {
      recording = nil
      recordingError = "draft_unavailable"
      return
    }
    do {
      var canonical = try MeetingWav.header(recordingPCM.count)
      canonical.append(recordingPCM)
      let info = try MeetingWav.inspect(canonical)
      recording = Recording(bytes: canonical, durationMs: info.durationMs, interrupted: wasInterrupted)
      recordingError = nil
    } catch {
      recording = nil
      recordingError = interrupted ? "audio_interrupted" : ((error as? MeetingWav.Failure)?.code ?? "unavailable")
    }
  }
  private func sendRecording(_ reply: Reply) {
    guard let recording = recording else { reply.error(recordingError ?? "not_recording"); return }
    reply.success(["bytes": FlutterStandardTypedData(bytes: recording.bytes),
      "durationMs": recording.durationMs, "interrupted": recording.interrupted])
  }
  private func loadPlayback(_ arguments: Any?, _ reply: Reply) throws {
    guard !recordingBusy else { reply.error("busy"); return }
    guard let args = arguments as? [String: Any], args.count == 1,
      let typed = args["bytes"] as? FlutterStandardTypedData, typed.elementSize == 1
      else { reply.error("invalid_audio"); return }
    let info = try MeetingWav.inspect(typed.data)
    releasePlayback()
    let url = try privateURL("play-")
    do {
      try typed.data.write(to: url, options: [.atomic, .completeFileProtection])
      try protect(url)
      let next = try AVAudioPlayer(contentsOf: url)
      guard next.prepareToPlay() else { throw MeetingWav.Failure("invalid_audio") }
      next.delegate = self
      player = next
      playbackURL = url
      playbackDurationMs = info.durationMs
      playbackCompleted = false
      reply.success(["durationMs": info.durationMs])
    } catch {
      remove(url)
      reply.error("invalid_audio")
    }
  }
  private func pausePlayback() { player?.pause(); if recorder == nil && !longAudio.busy { deactivateSession() } }
  private func releasePlayback() {
    player?.delegate = nil
    player?.stop()
    player = nil
    remove(playbackURL)
    playbackURL = nil
    playbackDurationMs = 0
    playbackCompleted = false
    if recorder == nil && !longAudio.busy { deactivateSession() }
  }
  private func discardRecording() {
    cancelPermission()
    recordingTimer?.invalidate()
    recordingTimer = nil
    let current = recorder
    recorder = nil
    current?.delegate = nil
    current?.stop()
    remove(recordingURL)
    recordingURL = nil
    recording = nil
    recordingError = nil
    draftWriteFailed = false
    recordingPaused = false
    recordingPCM = Data()
    if player?.isPlaying != true { deactivateSession() }
  }
  private func clear() {
    // 正常离页/引擎分离尽力封口最后一段；已提交的草稿不受瞬时缓存清理影响。
    longAudio.clear()
    finishRecording(interrupted: true)
    discardRecording()
    releasePlayback()
    draftStore = nil
  }
  private func interrupt(cancelPending: Bool, preserveLong: Bool = false) {
    if !preserveLong || !longAudio.continuationAllowed { longAudio.interrupt(cancelPending: cancelPending) }
    if cancelPending && permissionReply != nil { cancelPermission() }
    finishRecording(interrupted: true)
    pausePlayback()
  }
  private func enterBackground() {
    active = false; background = true
    longAudio.lifecycle(active: false, background: true)
    interrupt(cancelPending: true, preserveLong: true)
  }
  private func becomeActive() { active = true; background = false; longAudio.lifecycle(active: true, background: false); beginIfReady() }

  func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
    guard self.recorder === recorder else { return }
    finishRecording(interrupted: !flag)
  }
  func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: Error?) {
    guard self.recorder === recorder else { return }
    finishRecording(interrupted: true)
  }
  func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
    guard self.player === player else { return }
    playbackCompleted = flag
    deactivateSession()
  }
  func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
    if self.player === player { releasePlayback() }
  }
  func detachFromEngine(for registrar: FlutterPluginRegistrar) { dispose() }
  private func dispose() {
    guard !destroyed else { return }
    destroyed = true
    channel?.setMethodCallHandler(nil)
    channel = nil
    longAudio.presenter = nil
    clear()
    observers.forEach { NotificationCenter.default.removeObserver($0) }
    observers.removeAll()
  }
}

/// 应用私有、单文件原子快照仓储。原文作用域只用于一次 SHA-256 派生；磁盘仅有
/// 固定头、提交时间、长度、PCM 摘要和有界音频，不含账号/端点/令牌或原始作用域。
/// 主线程桥串行调用；原子替换失败保留前一个快照，替换后同步失败不宣称提交成功；
/// 有效草稿不按年龄过期，不因配额淘汰；仅明确删除或上层确认 ready 后清理。
/// 此处摘要用于发现截断/损坏，不是加密；隐私依赖 iOS 私有容器及 complete 保护。
private final class MeetingRecordingDraftStore {
  struct Snapshot {
    let pcm: Data
    let updatedAtMs: Int64
    var durationMs: Int { (pcm.count / 2 + 15) / 16 }
  }
  let limitMs: Int
  private let root: URL
  private let url: URL
  private let fileManager = FileManager.default
  private static let magic = Data("QXBDRF01".utf8)
  private static let headerBytes = 56 // magic8 + timestamp8 + limit4 + length4 + SHA256(PCM)32
  private static let maxFiles = 8
  private static let maxTotalBytes = 40 * 1024 * 1024

  init(scope: String, purpose: String, limitMs: Int) throws {
    self.limitMs = limitMs
    let base = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
      appropriateFor: nil, create: true).resolvingSymlinksInPath()
    let destinationRoot = base.appendingPathComponent("qxb_recording_drafts", isDirectory: true)
    root = destinationRoot
    // 长度前缀避免不同字段组合产生相同串；文件名只使用固定长度十六进制摘要。
    let identity = Data("qxb-recording-draft-v1:\(scope.utf8.count):\(scope):\(purpose)".utf8)
    let name = SHA256.hash(data: identity).map { String(format: "%02x", $0) }.joined()
    url = destinationRoot.appendingPathComponent(name + ".draft", isDirectory: false)
    if fileManager.fileExists(atPath: root.path) {
      try checkRoot()
    } else {
      // createDirectory 不递归跨越用户提供路径，目录名和父级均来自应用 API。
      try fileManager.createDirectory(at: root, withIntermediateDirectories: false,
        attributes: [.protectionKey: FileProtectionType.complete, .posixPermissions: 0o700])
      try checkRoot()
    }
    try fileManager.setAttributes([.protectionKey: FileProtectionType.complete,
      .posixPermissions: 0o700], ofItemAtPath: root.path)
    var protectedRoot = root
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try protectedRoot.setResourceValues(values)
  }

  private func checkRoot() throws {
    let values = try root.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
    guard values.isDirectory == true, values.isSymbolicLink != true,
      root.resolvingSymlinksInPath().path == root.standardizedFileURL.path
      else { throw MeetingWav.Failure("draft_unavailable") }
  }

  /// attributesOfItem 使用 lstat 语义；禁止符号链接、目录与硬链接，不跟随未知目标。
  /// 不用 fileExists 判定文件缺失，因为它会把断开的符号链接误当成不存在。
  private func checkedAttributes(_ target: URL) throws -> [FileAttributeKey: Any]? {
    do {
      let attributes = try fileManager.attributesOfItem(atPath: target.path)
      guard attributes[.type] as? FileAttributeType == .typeRegular,
        (attributes[.referenceCount] as? NSNumber)?.intValue == 1
        else { throw MeetingWav.Failure("draft_corrupt") }
      return attributes
    } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileNoSuchFileError {
      return nil
    }
  }

  func read() throws -> Snapshot? {
    try checkRoot()
    guard let attributes = try checkedAttributes(url) else { return nil }
    let maximum = Self.headerBytes + limitMs * 32
    guard let size = (attributes[.size] as? NSNumber)?.intValue,
      (Self.headerBytes + 2...maximum).contains(size)
      else { throw MeetingWav.Failure("draft_corrupt") }
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    let raw = try handle.read(upToCount: maximum + 1) ?? Data()
    guard raw.count == size, raw.prefix(8) == Self.magic else { throw MeetingWav.Failure("draft_corrupt") }
    let bytes = [UInt8](raw)
    func word(_ start: Int, _ count: Int) -> UInt64 {
      (0..<count).reduce(UInt64(0)) { $0 | (UInt64(bytes[start + $1]) << (8 * $1)) }
    }
    let timestamp = word(8, 8)
    let storedLimit = word(16, 4)
    let length = word(20, 4)
    guard timestamp <= UInt64(Int64.max), storedLimit == UInt64(limitMs),
      length == UInt64(raw.count - Self.headerBytes), length % 2 == 0
      else { throw MeetingWav.Failure("draft_corrupt") }
    let updatedAtMs = Int64(timestamp)
    let now = Self.nowMs()
    guard updatedAtMs > 0, updatedAtMs <= now + 300_000 else { throw MeetingWav.Failure("draft_corrupt") }
    let pcm = raw.subdata(in: Self.headerBytes..<raw.count)
    guard Data(SHA256.hash(data: pcm)) == raw.subdata(in: 24..<Self.headerBytes)
      else { throw MeetingWav.Failure("draft_corrupt") }
    return Snapshot(pcm: pcm, updatedAtMs: updatedAtMs)
  }

  func commit(_ pcm: Data) throws {
    try checkRoot()
    guard !pcm.isEmpty, pcm.count % 2 == 0, pcm.count <= limitMs * 32
      else { throw MeetingWav.Failure("invalid_audio") }
    // 即便旧快照损坏也不允许覆盖；恢复写入只由本次已启动的采集会话触发。
    let old = try checkedAttributes(url)
    if old != nil { _ = try read() }
    var raw = Self.magic
    func appendWord(_ value: UInt64, _ count: Int) {
      for i in 0..<count { raw.append(UInt8(truncatingIfNeeded: value >> (8 * i))) }
    }
    appendWord(UInt64(Self.nowMs()), 8)
    appendWord(UInt64(limitMs), 4)
    appendWord(UInt64(pcm.count), 4)
    raw.append(contentsOf: SHA256.hash(data: pcm))
    raw.append(pcm)
    let entries = try fileManager.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
    guard entries.count <= Self.maxFiles,
      old != nil || entries.count < Self.maxFiles else { throw MeetingWav.Failure("draft_quota") }
    var occupied = 0
    for entry in entries {
      guard let attributes = try checkedAttributes(entry),
        let size = (attributes[.size] as? NSNumber)?.intValue,
        size >= 0, size <= Self.maxTotalBytes else { throw MeetingWav.Failure("draft_quota") }
      occupied += size
    }
    let previousSize = (old?[.size] as? NSNumber)?.intValue ?? 0
    guard occupied - previousSize + raw.count <= Self.maxTotalBytes else { throw MeetingWav.Failure("draft_quota") }
    let volume = try fileManager.attributesOfFileSystem(forPath: root.path)
    guard let free = (volume[.systemFreeSize] as? NSNumber)?.int64Value,
      free >= Int64(raw.count + 1024 * 1024) else { throw MeetingWav.Failure("draft_quota") }
    // complete 保护从创建临时文件时即生效；Foundation 的同目录原子替换不发布半个快照。
    // 同步新文件后才报告已提交。突然断电/系统存储故障仍须设备验收，不能仅靠源码断言。
    try raw.write(to: url, options: [.atomic, .completeFileProtection])
    let handle = try FileHandle(forWritingTo: url)
    defer { try? handle.close() }
    try handle.synchronize()
    try fileManager.setAttributes([.protectionKey: FileProtectionType.complete,
      .posixPermissions: 0o600], ofItemAtPath: url.path)
    var target = url
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try target.setResourceValues(values)
  }

  func delete() throws {
    try checkRoot()
    if try checkedAttributes(url) != nil { try fileManager.removeItem(at: url) }
  }

  private static func nowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
}

/// 纯内存 WAV 校验，不使用 AVFoundation；与 Android 接受同一 PCM16 范围。
/// 头部 size、每个 RIFF 块、byteRate 和帧对齐都必须一致；拒绝压缩/浮点/扩展编码。
enum MeetingWav {
  static let maxBytes = 10 * 1024 * 1024
  static let maxDurationMs = 300_000
  static let maxPCMBytes = 16_000 * 2 * 300
  struct Failure: Error { let code: String; init(_ code: String) { self.code = code } }
  struct Info {
    let durationMs: Int
    let offset: Int
    let dataBytes: Int
    let sampleRate: Int
    let channels: Int
  }
  static func inspect(_ data: Data, allowEmpty: Bool = false) throws -> Info {
    guard (44...maxBytes).contains(data.count) else { throw Failure("invalid_audio") }
    let bytes = [UInt8](data)
    func tag(_ offset: Int, _ text: String) -> Bool {
      bytes[offset..<(offset + 4)].elementsEqual(text.utf8)
    }
    func u16(_ offset: Int) -> Int { Int(bytes[offset]) | (Int(bytes[offset + 1]) << 8) }
    func u32(_ offset: Int) -> Int {
      (0..<4).reduce(0) { $0 | (Int(bytes[offset + $1]) << (8 * $1)) }
    }
    guard tag(0, "RIFF"), tag(8, "WAVE"), u32(4) + 8 == bytes.count else { throw Failure("invalid_audio") }
    var cursor = 12
    var formatted = false
    var offset = -1
    var length = 0
    var rate = 0
    var channels = 0
    var alignment = 0
    while cursor < bytes.count {
      guard bytes.count - cursor >= 8 else { throw Failure("invalid_audio") }
      let size = u32(cursor + 4)
      let start = cursor + 8
      let end = start + size
      let padded = end + size % 2
      guard padded <= bytes.count else { throw Failure("invalid_audio") }
      if tag(cursor, "fmt ") {
        guard !formatted, size >= 16 else { throw Failure("invalid_audio") }
        guard u16(start) == 1 else { throw Failure("unsupported") }
        channels = u16(start + 2)
        rate = u32(start + 4)
        guard (1...2).contains(channels), u16(start + 14) == 16, (8000...192000).contains(rate)
          else { throw Failure("unsupported") }
        alignment = channels * 2
        guard u16(start + 12) == alignment, u32(start + 8) == rate * alignment
          else { throw Failure("invalid_audio") }
        formatted = true
      } else if tag(cursor, "data") {
        guard offset < 0, size > 0 || allowEmpty else { throw Failure("invalid_audio") }
        offset = start
        length = size
      }
      cursor = padded
    }
    guard formatted, offset >= 0, length % alignment == 0 else { throw Failure("invalid_audio") }
    // 与 Dart/后端统一为 ceil(frames * 1000 / sampleRate)，只使用有界整数。
    // 16001 帧/16kHz 必须是 1001ms；非空不足一毫秒的完整帧仍报告 1ms。
    let frames = length / alignment
    let duration = (frames * 1000 + rate - 1) / rate
    guard duration > 0 || allowEmpty else { throw Failure("invalid_audio") }
    return Info(durationMs: duration, offset: offset, dataBytes: length, sampleRate: rate, channels: channels)
  }
  static func header(_ pcmBytes: Int) throws -> Data {
    guard (2...maxPCMBytes).contains(pcmBytes), pcmBytes % 2 == 0 else { throw Failure("invalid_audio") }
    var result = Data()
    func word(_ value: Int, _ count: Int) {
      for i in 0..<count { result.append(UInt8(truncatingIfNeeded: value >> (8 * i))) }
    }
    result.append(contentsOf: "RIFF".utf8); word(pcmBytes + 36, 4)
    result.append(contentsOf: "WAVEfmt ".utf8); word(16, 4); word(1, 2); word(1, 2)
    word(16_000, 4); word(32_000, 4); word(2, 2); word(16, 2)
    result.append(contentsOf: "data".utf8); word(pcmBytes, 4)
    return result
  }
  static func recording(_ raw: Data) throws -> Data {
    let info = try inspect(raw)
    guard info.sampleRate == 16_000, info.channels == 1 else { throw Failure("unsupported") }
    // 系统停止边界可能多交付少量帧；仅保留前五分钟完整帧，不报告越界时长。
    let size = min(info.dataBytes, maxPCMBytes)
    var canonical = try header(size)
    canonical.append(raw.subdata(in: info.offset..<(info.offset + size)))
    return canonical
  }
}
