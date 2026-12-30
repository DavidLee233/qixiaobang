import AVFoundation
import CryptoKit
import Flutter
import Testing
import UIKit
@testable import Runner

struct RunnerTests {
  /// 下列导入用例只使用临时目录中的合成 PCM，需在 Xcode 执行。
  /// 不触发选择器、账号草稿目录、麦克风、上传或任何网络服务。
  @Test func importSyntheticWavSplitsAndRecovers() async throws {
    let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: root) }
    let source = root.appendingPathComponent("synthetic.wav")
    // 300 秒整段加 100 ms 尾段，跨越真实存储的分段边界。
    let frames = 4_801_600
    try syntheticWav(frames: frames, rate: 16_000, channels: 1).write(to: source)
    try ImportContainer.validate(source, ext: "wav")
    let draft = MeetingLongStore(importDirectory: root)
    try await ImportDecoder.decode(source, ext: "wav", draft: draft)
    try draft.finish(interrupted: false)
    #expect(draft.totalBytes == frames * 2)
    let restored = MeetingLongStore(importDirectory: root)
    try restored.recover()
    let status = restored.status(recording: false, paused: false, activeBackground: false)
    let segments = try #require(status["segments"] as? [[String: Any]])
    #expect(segments.count == 2)
    #expect(segments[0]["durationMs"] as? Int == 300_000)
    #expect(segments[1]["durationMs"] as? Int == 100)
    #expect(!restored.interrupted)
  }

  @Test func importResamplesStereoAndRejectsPartialContainer() async throws {
    let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: root) }
    let source = root.appendingPathComponent("synthetic.wav")
    let wav = syntheticWav(frames: 44_100, rate: 44_100, channels: 2)
    try wav.write(to: source)
    try ImportContainer.validate(source, ext: "wav")
    let draft = MeetingLongStore(importDirectory: root)
    try await ImportDecoder.decode(source, ext: "wav", draft: draft)
    try draft.finish(interrupted: false)
    #expect(abs(draft.totalBytes - 32_000) <= 2)
    try Data(wav.dropLast()).write(to: source)
    #expect(throws: MeetingWav.Failure.self) { try ImportContainer.validate(source, ext: "wav") }
  }

  @Test func importRejectsIncompleteCompressedFrames() throws {
    let source = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: source) }
    // 仅测试容器边界。填充载荷不是可播放音频，不代表实际 AAC/MP3 解码。
    let adts = Data([0xff, 0xf1, 0x50, 0x80, 0x01, 0x5f, 0xfc, 0, 0, 0])
    let mp3 = Data([0xff, 0xfb, 0x90, 0]) + Data(repeating: 0, count: 413)
    for (ext, frame) in [("aac", adts), ("mp3", mp3)] {
      try frame.write(to: source)
      try ImportContainer.validate(source, ext: ext)
      try Data(frame.dropLast()).write(to: source)
      #expect(throws: MeetingWav.Failure.self) { try ImportContainer.validate(source, ext: ext) }
    }
  }

  private func syntheticWav(frames: Int, rate: Int, channels: Int) -> Data {
    let bytes = frames * channels * 2
    var result = Data()
    func word(_ value: Int, _ count: Int) {
      for index in 0..<count { result.append(UInt8(truncatingIfNeeded: value >> (index * 8))) }
    }
    result.append(contentsOf: "RIFF".utf8); word(bytes + 36, 4)
    result.append(contentsOf: "WAVEfmt ".utf8); word(16, 4); word(1, 2); word(channels, 2)
    word(rate, 4); word(rate * channels * 2, 4); word(channels * 2, 2); word(16, 2)
    result.append(contentsOf: "data".utf8); word(bytes, 4)
    result.append(Data(repeating: 0, count: bytes))
    return result
  }

  /// 使用合成任务号并保留旧回调，模拟 UIKit 拒绝、同步过期和跨代迟到。
  private final class Tasks {
    var active = true
    var deny = false
    var expireImmediately = false
    var callbacks: [() -> Void] = []
    var ended: [UIBackgroundTaskIdentifier] = []
    var expired: [Int64] = []
    lazy var bridge = LongMeetingUploadBridge(
      foreground: { [unowned self] in self.active },
      start: { [unowned self] callback in
        self.callbacks.append(callback)
        if self.expireImmediately { callback() }
        return self.deny ? .invalid : UIBackgroundTaskIdentifier(rawValue: 7)
      },
      finish: { [weak self] in self?.ended.append($0) },
      expired: { [weak self] in self?.expired.append($0) }
    )

    func call(_ method: String, _ argument: Any?) -> Any? {
      var replies: [Any?] = []
      bridge.handle(FlutterMethodCall(methodName: method, arguments: argument)) { replies.append($0) }
      #expect(replies.count == 1)
      return replies.first ?? nil
    }
  }

  @Test @MainActor func integerOnlyAndForeground() {
    let tasks = Tasks()
    let invalid: [Any?] = [nil, 0, -1, true, 1.0, "1", ["id": 1]]
    for value in invalid {
      #expect(tasks.call("begin", value) as? Bool == false)
    }
    tasks.active = false
    #expect(tasks.call("begin", 2) as? Bool == false)
    #expect(tasks.callbacks.isEmpty)
    #expect(tasks.expired == [2])
    tasks.active = true
    #expect(tasks.call("begin", 1) as? Bool == true)
    for value in invalid { #expect(tasks.call("end", value) == nil) }
    #expect(tasks.ended.isEmpty)
    #expect(tasks.call("end", 1) == nil)
    #expect(tasks.call("end", 1) == nil)
    #expect(tasks.ended.count == 1)
  }

  @Test @MainActor func lateEndAndExpiryAreIsolated() throws {
    let tasks = Tasks()
    let id = Int64.max
    #expect(tasks.call("begin", 1) as? Bool == true)
    #expect(tasks.call("begin", 1) as? Bool == true)
    #expect(tasks.call("begin", id) as? Bool == true)
    try #require(tasks.callbacks.count == 2)
    #expect(tasks.call("end", 1) == nil)
    tasks.callbacks[0]()
    #expect(tasks.expired.isEmpty)
    #expect(tasks.ended.count == 1)
    tasks.callbacks[1]()
    tasks.callbacks[1]()
    #expect(tasks.expired == [id])
    #expect(tasks.ended.count == 2)
    #expect(tasks.call("begin", id) as? Bool == true)
    tasks.callbacks[1]()
    #expect(tasks.ended.count == 2)
    tasks.bridge.dispose()
    tasks.bridge.dispose()
    tasks.callbacks.last?()
    #expect(tasks.call("begin", 3) as? Bool == false)
    #expect(tasks.ended.count == 3)
    #expect(tasks.expired == [id])
  }

  @Test @MainActor func deniedAndSynchronousExpiry() {
    let tasks = Tasks()
    tasks.deny = true
    #expect(tasks.call("begin", 4) as? Bool == false)
    tasks.callbacks.last?()
    #expect(tasks.ended.isEmpty)
    tasks.deny = false
    tasks.expireImmediately = true
    #expect(tasks.call("begin", 5) as? Bool == false)
    #expect(tasks.ended.count == 1)
    #expect(tasks.expired == [4, 5])
  }

  // 仅在独立临时文件中构造 100 ms 的 PCM 日志记录，不绑定或枚举应用草稿。
  private func record() -> Data {
    let pcm = Data(repeating: 0x35, count: 3200)
    var bytes = Data([0x80, 0x0c, 0, 0])
    bytes.append(contentsOf: SHA256.hash(data: pcm))
    bytes.append(pcm)
    bytes.append(contentsOf: [0x31, 0x43, 0x4c, 0x51])
    return bytes
  }

  @Test func fullSegmentAndPausedSnapshot() throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: url) }
    let frame = record()
    try frame.write(to: url)
    let paused = try MeetingLongStore.SegmentInput(url: url)
    let writer = try FileHandle(forWritingTo: url)
    defer { try? writer.close() }
    try writer.seekToEnd()
    var rest = Data()
    for _ in 1..<3000 { rest.append(frame) }
    try writer.write(contentsOf: rest)
    let tail = try MeetingLongStore.read(paused, expectedBytes: 3200)
    #expect(tail.count == 3244)
    let full = try MeetingLongStore.read(.init(url: url), expectedBytes: 9_600_000)
    let info = try MeetingWav.inspect(full)
    #expect(info.durationMs == 300_000)
    #expect(info.dataBytes == 9_600_000)
    #expect(full.dropFirst(44).allSatisfy { $0 == 0x35 })
  }

  @Test func corruptAndTruncatedRecordsFailClosed() throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: url) }
    let frame = record()
    for offset in [0, 4, 36, frame.count - 1] {
      var invalid = frame
      invalid[offset] ^= 1
      try invalid.write(to: url)
      #expect(throws: MeetingWav.Failure.self) {
        try MeetingLongStore.read(.init(url: url), expectedBytes: 3200)
      }
    }
    try (frame + frame.dropLast()).write(to: url)
    let committed = try MeetingLongStore.read(.init(url: url), expectedBytes: 3200)
    #expect(committed.count == 3244)
    #expect(throws: MeetingWav.Failure.self) {
      try MeetingLongStore.read(.init(url: url), expectedBytes: 6400)
    }
  }
}
