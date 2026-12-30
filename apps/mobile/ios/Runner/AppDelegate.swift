import CoreFoundation
import Flutter
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    if let registrar = engineBridge.pluginRegistry.registrar(forPlugin: "QxbMeetingAudioBridge") {
      MeetingAudioBridge.register(with: registrar)
    }
    if let registrar = engineBridge.pluginRegistry.registrar(forPlugin: "QxbLongMeetingUpload") {
      LongMeetingUploadBridge.register(with: registrar)
    }
  }
}

/// Flutter 在前台确认后申请有限的运行时间。此桥不访问录音、草稿或网络，
/// 不持久化租约，也不在切换前后台时发起、恢复或续期任何工作。
/// 默认平台通道、UIKit 过期回调和生命周期通知都在主线程串行处理。
final class LongMeetingUploadBridge: NSObject, FlutterPlugin {
  private final class Lease {
    let generation: Int64
    var task: UIBackgroundTaskIdentifier = .invalid
    init(_ generation: Int64) { self.generation = generation }
  }

  private var current: Lease?
  private var disposed = false
  private var channel: FlutterMethodChannel?
  private let foreground: () -> Bool
  private let start: (@escaping () -> Void) -> UIBackgroundTaskIdentifier
  private let finish: (UIBackgroundTaskIdentifier) -> Void
  private let expired: (Int64) -> Void

  static func register(with registrar: FlutterPluginRegistrar) {
    let channel = FlutterMethodChannel(name: "qxb/long_meeting_upload", binaryMessenger: registrar.messenger())
    let instance = LongMeetingUploadBridge(
      foreground: { UIApplication.shared.applicationState == .active },
      start: { UIApplication.shared.beginBackgroundTask(withName: "qxb.long-meeting.upload", expirationHandler: $0) },
      finish: { UIApplication.shared.endBackgroundTask($0) },
      expired: { [weak channel] in channel?.invokeMethod("expired", arguments: $0) }
    )
    instance.channel = channel
    registrar.addMethodCallDelegate(instance, channel: channel)
    // publish 后引擎分离才会回调 detachFromEngine。
    registrar.publish(instance)
    let center = NotificationCenter.default
    center.addObserver(instance, selector: #selector(LongMeetingUploadBridge.disconnect(_:)),
      name: UIScene.didDisconnectNotification, object: nil)
    center.addObserver(instance, selector: #selector(LongMeetingUploadBridge.terminate(_:)),
      name: UIApplication.willTerminateNotification, object: nil)
  }

  init(foreground: @escaping () -> Bool,
       start: @escaping (@escaping () -> Void) -> UIBackgroundTaskIdentifier,
       finish: @escaping (UIBackgroundTaskIdentifier) -> Void,
       expired: @escaping (Int64) -> Void) {
    self.foreground = foreground
    self.start = start
    self.finish = finish
    self.expired = expired
    super.init()
  }

  // 标准编解码器把 Dart int 解为有符号 32/64 位 NSNumber。
  // 显式拒绝布尔和浮点，防止 true 或 1.0 误结束代号为 1 的任务。
  private func generation(_ argument: Any?) -> Int64? {
    guard let number = argument as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
      ["i", "q"].contains(String(cString: number.objCType)), number.int64Value > 0 else { return nil }
    return number.int64Value
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "begin":
      guard !disposed, let id = generation(call.arguments) else { result(false); return }
      result(begin(id))
    case "end":
      if let id = generation(call.arguments), current?.generation == id { endCurrent() }
      result(nil)
    default: result(FlutterMethodNotImplemented)
    }
  }

  private func begin(_ id: Int64) -> Bool {
    if current?.generation == id { return true }
    guard foreground() else { expired(id); return false }
    endCurrent()
    let lease = Lease(id)
    current = lease
    // 除代号外还核对对象身份，隔离结束后复用代号、UIKit 复用任务号和迟到回调。
    let task = start { [weak self, weak lease] in
      guard let self = self, let lease = lease, self.current === lease else { return }
      self.endCurrent(notify: true)
    }
    // 即使申请过程中已收到过期/销毁，也要归还刚取得的有效任务。
    guard current === lease else {
      if task != .invalid { finish(task) }
      return false
    }
    guard task != .invalid else { endCurrent(notify: true); return false }
    lease.task = task
    return true
  }

  private func endCurrent(notify: Bool = false) {
    guard let lease = current else { return }
    current = nil
    if lease.task != .invalid { finish(lease.task) }
    if notify { expired(lease.generation) }
  }

  // 单场景断开时引擎可能仍存活。普通锁屏、切后台不撤销运行时间。
  @objc private func disconnect(_ notification: Notification) { endCurrent(notify: true) }
  @objc private func terminate(_ notification: Notification) { dispose() }
  func detachFromEngine(for registrar: FlutterPluginRegistrar) { dispose() }
  func dispose() {
    guard !disposed else { return }
    disposed = true
    NotificationCenter.default.removeObserver(self)
    endCurrent()
    channel?.setMethodCallHandler(nil)
    channel = nil
  }

  deinit { endCurrent() }
}
