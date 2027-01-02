import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'long_meeting_audio.dart';
import 'browser_audio_stub.dart'
    if (dart.library.js_interop) 'browser_audio.dart' as browser;

bool get audioDraftsSupported => !kIsWeb || browser.canStore;
bool get microphoneSupported => !kIsWeb || browser.canRecord;
bool get playbackSupported => !kIsWeb || browser.canPlay;
const webMeetingFallback =
    '可在「我的 → 文件与上传管理」选择「会议音频」上传 PCM WAV（每段最多 10 MiB），再在创建会议时选择来源。';

/// 音频端口仅接受内存中的 PCM WAV，不接受路径、URL 或登录凭据。
/// 设备实现不负责上传、转写或计费；麦克风授权只由主动 startRecording 触发。
abstract interface class MeetingAudioDevice {
  Future<void> startRecording();

  /// 只暂停当前会话的采集，保留有效 PCM；不封口、不释放页面设备租约。
  Future<void> pauseRecording();

  /// 只能由用户主动继续；后台、中断或权限失效后的会话不能恢复。
  Future<void> resumeRecording();
  Future<RecordedAudio> stopRecording();
  Future<RecordingStatus> recordingStatus();
  Future<void> discardRecording();
  Future<int> loadPlayback(WavClip clip);
  Future<void> play();
  Future<void> pause();
  Future<void> seek(int positionMs);
  Future<PlaybackStatus> playbackStatus();
  Future<void> clear();
}

/// 可选的持久草稿端口，远程回听和旧设备不需要实现。原生只在应用私有目录
/// 保存有界检查点；绑定/查询不申请麦克风权限，也不触发上传或模型处理。
abstract interface class RecordingDraftDevice {
  Future<RecordingDraftInfo> bindRecordingDraft(
      {required String scope, required bool shortVoice});
  Future<RecordedAudio> restoreRecordingDraft();
  Future<void> deleteRecordingDraft();
}

class RecordingDraftInfo {
  final bool available;
  final int durationMs, updatedAtMs;
  const RecordingDraftInfo(
      {required this.available,
      required this.durationMs,
      required this.updatedAtMs});
}

class AudioFailure implements Exception {
  final String message;
  const AudioFailure(this.message);
  @override
  String toString() => message;
}

/// 本地格式检查只用于安全预览与上传提示；服务端仍独立核对真实帧和时长。
/// 防止将截断、伪造长度或任意格式交给系统解码器；不信任原生自报时长。
class WavClip {
  static const maxBytes = 10 * 1024 * 1024;
  static const recordingLimitMs = 300000;
  final Uint8List bytes;
  final int durationMs;
  WavClip._(this.bytes, this.durationMs);

  factory WavClip.checked(Uint8List input) {
    const invalid = AudioFailure('音频格式不支持或文件不完整，请使用不超过 10 MiB 的 PCM WAV。');
    if (input.length < 44 || input.length > maxBytes) throw invalid;
    final data = ByteData.sublistView(input);
    bool tag(int at, String value) =>
        at + 4 <= input.length &&
        String.fromCharCodes(input.sublist(at, at + 4)) == value;
    if (!tag(0, 'RIFF') ||
        !tag(8, 'WAVE') ||
        data.getUint32(4, Endian.little) + 8 != input.length) {
      throw invalid;
    }
    int? rate, align, pcmSize;
    var offset = 12;
    while (offset + 8 <= input.length) {
      final size = data.getUint32(offset + 4, Endian.little);
      final start = offset + 8, end = start + size;
      if (end > input.length) throw invalid;
      if (tag(offset, 'fmt ')) {
        if (rate != null || size < 16) throw invalid;
        final channels = data.getUint16(start + 2, Endian.little);
        final bits = data.getUint16(start + 14, Endian.little);
        rate = data.getUint32(start + 4, Endian.little);
        align = data.getUint16(start + 12, Endian.little);
        if (data.getUint16(start, Endian.little) != 1 ||
            channels < 1 ||
            channels > 8 ||
            ![8, 16, 24, 32].contains(bits) ||
            rate <= 0 ||
            align != channels * (bits ~/ 8) ||
            data.getUint32(start + 8, Endian.little) != rate * align) {
          throw invalid;
        }
      } else if (tag(offset, 'data')) {
        if (pcmSize != null || rate == null) throw invalid;
        pcmSize = size;
      }
      offset = end + (size.isOdd ? 1 : 0);
    }
    if (offset != input.length ||
        rate == null ||
        align == null ||
        pcmSize == null ||
        pcmSize == 0 ||
        pcmSize % align != 0) {
      throw invalid;
    }
    final frames = pcmSize ~/ align;
    final duration = (frames * 1000 + rate - 1) ~/ rate;
    if (duration > 86400000) throw invalid;
    return WavClip._(Uint8List.fromList(input).asUnmodifiableView(), duration);
  }
}

class RecordedAudio {
  final WavClip clip;
  final bool interrupted;
  const RecordedAudio(this.clip, {this.interrupted = false});
}

/// paused 为 true 时会话仍开放、available 为 false；有效时长不计暂停间隔。
/// 默认 false 兼容旧平台回复和假设备；调用方应优先检查 paused，不能据
/// recording 为 false 就推断暂停会话已经封口（平台采集态可能不同）。
class RecordingStatus {
  final bool recording, available, interrupted, paused;
  final int durationMs;
  const RecordingStatus(
      {required this.recording,
      required this.available,
      required this.durationMs,
      this.interrupted = false,
      this.paused = false});
}

class PlaybackStatus {
  final int positionMs, durationMs;
  final bool playing, completed;
  const PlaybackStatus(
      {required this.positionMs,
      required this.durationMs,
      required this.playing,
      this.completed = false});
}

class NativeMeetingAudio
    implements
        MeetingAudioDevice,
        RecordingDraftDevice,
        LongMeetingDevice,
        LongMeetingImportDevice {
  static const channel = MethodChannel('qxb/meeting_audio');
  static NativeMeetingAudio? _owner;
  Future<void>? _clearing;
  int _generation = 0;
  bool get supported => kIsWeb
      ? browser.canStore || browser.canPlay
      : [TargetPlatform.android, TargetPlatform.iOS]
          .contains(defaultTargetPlatform);

  Future<dynamic> _call(String method,
      [Map<String, dynamic>? arguments]) async {
    if (!supported) throw const AudioFailure('当前平台暂不支持录音与回听，可使用手机上传会议音频。');
    if (method != 'clear' && _clearing != null) {
      throw const AudioFailure('音频设备正在释放，请稍候重试。');
    }
    if (method == 'startRecording' ||
        method == 'loadPlayback' ||
        method == 'bindRecordingDraft' ||
        method == 'bindLongMeeting') {
      if (_owner != null && !identical(_owner, this)) {
        throw const AudioFailure('另一个音频页面仍在释放设备，请稍候重试。');
      }
      _owner = this;
    } else if (method != 'clear' && !identical(_owner, this)) {
      throw const AudioFailure('音频页面已失效，请重新加载。');
    }
    final generation = _generation;
    try {
      final value = kIsWeb
          ? await browser.invoke(method, arguments)
          : await channel.invokeMethod<dynamic>(method, arguments);
      // 清理使本页在途暂停/继续与状态回执失效。旧 pause/resume/status 不能在新页面取得
      // 设备后发布成功，也不能借继续录音重新取得租约；原生另行撤销采集代次。
      if (((kIsWeb && method != 'clear') ||
              method.contains('LongMeeting') ||
              method == 'longMeetingStatus' ||
              method == 'bindRecordingDraft' ||
              method == 'restoreRecordingDraft' ||
              method == 'deleteRecordingDraft' ||
              method == 'pauseRecording' ||
              method == 'resumeRecording' ||
              method == 'recordingStatus') &&
          (generation != _generation || !identical(_owner, this))) {
        throw const AudioFailure('音频页面已失效，请重新加载。');
      }
      return value;
    } on MissingPluginException {
      throw const AudioFailure('当前安装版本尚未包含音频能力，请等待新版安装包。');
    } on PlatformException catch (e) {
      throw AudioFailure(switch (e.code) {
        'audio_import_unsupported' => '无法解码此录音，请选择 M4A、AAC、MP3 或 WAV 音频。',
        'audio_import_limit' => '录音超过导入限制：原文件最多 100 MiB、有效音频最多 2 小时。',
        'audio_import_timeout' => '录音转换超时，请拆分文件后重试。',
        'audio_import_invalid' => '录音文件损坏、截断或含不支持的音轨，请重新选择。',
        'background_unavailable' => '后台录音未获系统允许，请开启企小帮通知权限，或关闭本次后台录音后重试。',
        'permission_denied' => kIsWeb
            ? '麦克风权限未开启，可在浏览器网站设置中允许，或返回手填、上传会议 WAV。'
            : '麦克风权限未开启，请在系统设置中允许后再试。',
        'busy' => '音频正在处理，请稍候。',
        'invalid_audio' => '音频格式不支持或文件不完整。',
        'unsupported' => '当前回听支持 16bit PCM WAV、单/双声道、8–192kHz，请使用受支持音频。',
        'not_recording' => '没有可保存的录音，请重新开始。',
        'not_loaded' => '请重新加载音频后播放。',
        'audio_interrupted' => '音频被系统中断，请检查后手动继续。',
        'draft_exists' => '本机已有录音草稿，请先恢复或明确删除。',
        'draft_corrupt' => '本机录音草稿不完整，无法恢复；可明确删除后重新录制。',
        'draft_unavailable' => '录音草稿未能保存，请检查本机可用空间后重试。',
        'draft_quota' => '本机录音草稿空间已满，请先处理已有草稿。',
        _ => '设备音频暂不可用，请检查麦克风或音频输出后重试。',
      });
    }
  }

  @override
  Future<LongMeetingStatus> bindLongMeeting(
      String scope, bool background) async {
    if (scope.isEmpty || scope.length > 2048) {
      throw const AudioFailure('录音草稿身份尚未就绪，请重新登录。');
    }
    return LongMeetingStatus.checked(await _call(
        'bindLongMeeting', {'scope': scope, 'background': background}));
  }

  @override
  Future<void> startLongMeeting() async {
    await _call('startLongMeeting');
  }

  @override
  Future<void> importLongMeeting() async {
    await _call('importLongMeeting');
  }

  @override
  Future<void> pauseLongMeeting() async {
    await _call('pauseLongMeeting');
  }

  @override
  Future<void> resumeLongMeeting() async {
    await _call('resumeLongMeeting');
  }

  @override
  Future<LongMeetingStatus> stopLongMeeting() async {
    await _call('stopLongMeeting');
    return longMeetingStatus();
  }

  @override
  Future<LongMeetingStatus> longMeetingStatus() async =>
      LongMeetingStatus.checked(await _call('longMeetingStatus'));

  @override
  Future<RecordedAudio> readLongMeetingSegment(int index) async {
    if (index < 0 || index >= LongMeetingStatus.maxSegments) {
      throw const AudioFailure('录音分段编号无效。');
    }
    final value = _map(await _call('readLongMeetingSegment', {'index': index}));
    if (value['bytes'] is! Uint8List || value['interrupted'] is! bool) {
      throw const AudioFailure('录音分段响应不完整。');
    }
    final clip = WavClip.checked(value['bytes'] as Uint8List);
    if (clip.durationMs > WavClip.recordingLimitMs ||
        _number(value['durationMs']) != clip.durationMs) {
      throw const AudioFailure('录音分段时长不符合要求。');
    }
    return RecordedAudio(clip, interrupted: value['interrupted'] as bool);
  }

  @override
  Future<void> deleteLongMeeting() async {
    await _call('deleteLongMeeting');
  }

  @override
  Future<RecordingDraftInfo> bindRecordingDraft(
      {required String scope, required bool shortVoice}) async {
    if (scope.isEmpty || scope.length > 2048) {
      throw const AudioFailure('录音草稿身份无效，请重新登录后重试。');
    }
    final value = _map(await _call('bindRecordingDraft', {
      'scope': scope,
      'purpose': shortVoice ? 'short_voice' : 'meeting',
      'limitMs': shortVoice ? 60000 : WavClip.recordingLimitMs,
    }));
    final available = value['available'];
    final duration = _number(value['durationMs']);
    final updated = value['updatedAtMs'];
    if (available is! bool ||
        updated is! int ||
        updated < 0 ||
        updated > 8640000000000000 ||
        duration > (shortVoice ? 60000 : WavClip.recordingLimitMs) ||
        (available && (duration <= 0 || updated <= 0)) ||
        (!available && (duration != 0 || updated != 0))) {
      throw const AudioFailure('录音草稿状态无效，请重新检查。');
    }
    return RecordingDraftInfo(
        available: available, durationMs: duration, updatedAtMs: updated);
  }

  @override
  Future<RecordedAudio> restoreRecordingDraft() async {
    final value = _map(await _call('restoreRecordingDraft'));
    if (value['bytes'] is! Uint8List || value['interrupted'] != true) {
      throw const AudioFailure('录音草稿响应无效，请重新检查。');
    }
    final clip = WavClip.checked(value['bytes'] as Uint8List);
    if (_number(value['durationMs']) != clip.durationMs ||
        clip.durationMs > WavClip.recordingLimitMs) {
      throw const AudioFailure('录音草稿长度不符合要求。');
    }
    return RecordedAudio(clip, interrupted: true);
  }

  @override
  Future<void> deleteRecordingDraft() async {
    await _call('deleteRecordingDraft');
  }

  int _number(dynamic value) {
    if (value is! int || value < 0 || value > 86400000) {
      throw const AudioFailure('设备音频状态无效，请重新打开页面。');
    }
    return value;
  }

  Map<dynamic, dynamic> _map(dynamic value) {
    if (value is! Map) throw const AudioFailure('设备音频响应无效，请重试。');
    return value;
  }

  @override
  Future<void> startRecording() async {
    await _call('startRecording');
  }

  @override
  Future<void> pauseRecording() async {
    await _call('pauseRecording');
  }

  @override
  Future<void> resumeRecording() async {
    await _call('resumeRecording');
  }

  @override
  Future<RecordedAudio> stopRecording() async {
    final value = _map(await _call('stopRecording'));
    if (value['bytes'] is! Uint8List || value['interrupted'] is! bool) {
      throw const AudioFailure('设备录音响应无效，请重新录制。');
    }
    final clip = WavClip.checked(value['bytes'] as Uint8List);
    if (clip.durationMs > WavClip.recordingLimitMs ||
        _number(value['durationMs']) != clip.durationMs) {
      throw const AudioFailure('录音长度不符合要求，请分段录制。');
    }
    return RecordedAudio(clip, interrupted: value['interrupted'] as bool);
  }

  @override
  Future<RecordingStatus> recordingStatus() async {
    final value = _map(await _call('recordingStatus'));
    if (value['recording'] is! bool ||
        value['available'] is! bool ||
        value['interrupted'] is! bool ||
        (value.containsKey('paused') && value['paused'] is! bool) ||
        (value['paused'] == true && value['available'] == true)) {
      throw const AudioFailure('设备录音状态无效。');
    }
    return RecordingStatus(
        recording: value['recording'] as bool,
        available: value['available'] as bool,
        interrupted: value['interrupted'] as bool,
        paused: value['paused'] as bool? ?? false,
        durationMs: _number(value['durationMs']));
  }

  @override
  Future<void> discardRecording() async {
    _generation++;
    await _call('discardRecording');
  }

  @override
  Future<int> loadPlayback(WavClip clip) async =>
      _number(_map(await _call('loadPlayback', {
        'bytes': clip.bytes,
        if (kIsWeb) 'durationMs': clip.durationMs
      }))['durationMs']);
  @override
  Future<void> play() async {
    await _call('play');
  }

  @override
  Future<void> pause() async {
    await _call('pause');
  }

  @override
  Future<void> seek(int positionMs) async {
    _number(positionMs);
    await _call('seek', {'positionMs': positionMs});
  }

  @override
  Future<PlaybackStatus> playbackStatus() async {
    final value = _map(await _call('playbackStatus'));
    if (value['playing'] is! bool || value['completed'] is! bool) {
      throw const AudioFailure('设备播放状态无效。');
    }
    final position = _number(value['positionMs']),
        duration = _number(value['durationMs']);
    if (position > duration) throw const AudioFailure('设备播放位置无效。');
    return PlaybackStatus(
        positionMs: position,
        durationMs: duration,
        playing: value['playing'] as bool,
        completed: value['completed'] as bool);
  }

  @override
  Future<void> clear() {
    if (!identical(_owner, this)) return Future.value();
    if (_clearing != null) return _clearing!;
    _generation++;
    return _clearing ??= _release();
  }

  Future<void> _release() async {
    // 旧页面迟到回执不得清理新页面已取得的设备。原生clear也使待授权启动失效。
    try {
      await _call('clear');
    } on AudioFailure {/* 清理不阻止退出或页面卸载。 */} finally {
      if (identical(_owner, this)) _owner = null;
      _clearing = null;
    }
  }

  static Future<void> clearAll() async {
    final owner = _owner;
    if (owner != null) await owner.clear();
  }
}
