import 'meeting_audio.dart';

/// 长会议只交换有界分段清单，原生路径不离开设备端口。打开、查询及恢复均不
/// 申请麦克风或自动上传；后台许可仅对本次明确开启的采集有效。
abstract interface class LongMeetingDevice {
  Future<LongMeetingStatus> bindLongMeeting(String scope, bool background);
  Future<void> startLongMeeting();
  Future<void> pauseLongMeeting();
  Future<void> resumeLongMeeting();
  Future<LongMeetingStatus> stopLongMeeting();
  Future<LongMeetingStatus> longMeetingStatus();
  Future<RecordedAudio> readLongMeetingSegment(int index);
  Future<void> deleteLongMeeting();
  Future<void> clear();
}

/// 可选本地导入端口。系统选择器持有文件权限，不向 Dart 传路径或整场音频。
/// 成功和取消都由调用方重新读取私有清单判断，不能将空回执当作上传同意。
abstract interface class LongMeetingImportDevice {
  Future<void> importLongMeeting();
}

class LongMeetingSegment {
  final int index, durationMs;
  const LongMeetingSegment(this.index, this.durationMs);
}

class LongMeetingStatus {
  static const maxSegments = 24, maxDurationMs = 7200000;
  final String sessionId;
  final List<LongMeetingSegment> segments;
  final bool available, recording, paused, interrupted;
  final int durationMs;
  const LongMeetingStatus(
      {required this.sessionId,
      required this.segments,
      required this.available,
      required this.recording,
      required this.paused,
      required this.interrupted,
      required this.durationMs});

  static LongMeetingStatus checked(dynamic value) {
    const invalid = AudioFailure('长会议状态不完整，请返回后重新检查本机草稿。');
    if (value is! Map ||
        value['sessionId'] is! String ||
        value['segments'] is! List ||
        value['available'] is! bool ||
        value['recording'] is! bool ||
        value['paused'] is! bool ||
        value['interrupted'] is! bool ||
        value['durationMs'] is! int) {
      throw invalid;
    }
    final id = value['sessionId'] as String;
    final duration = value['durationMs'] as int;
    final rows = value['segments'] as List;
    final recording = value['recording'] as bool;
    final paused = value['paused'] as bool;
    final available = value['available'] as bool;
    if ((id.isNotEmpty &&
            !RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
                .hasMatch(id)) ||
        rows.length > maxSegments ||
        duration < 0 ||
        duration > maxDurationMs ||
        (recording && paused) ||
        ((duration > 0 || recording || paused || available) && id.isEmpty)) {
      throw invalid;
    }
    final segments = <LongMeetingSegment>[];
    var total = 0;
    for (var i = 0; i < rows.length; i++) {
      final row = rows[i];
      if (row is! Map ||
          row['index'] is! int ||
          row['index'] != i ||
          row['durationMs'] is! int ||
          row['durationMs'] <= 0 ||
          row['durationMs'] > WavClip.recordingLimitMs) {
        throw invalid;
      }
      final millis = row['durationMs'] as int;
      total += millis;
      segments.add(LongMeetingSegment(i, millis));
    }
    if (total > duration ||
        (!recording && !paused && total != duration) ||
        (available && segments.isEmpty && !recording && !paused)) {
      throw invalid;
    }
    return LongMeetingStatus(
        sessionId: id,
        segments: List.unmodifiable(segments),
        available: available,
        recording: recording,
        paused: paused,
        interrupted: value['interrupted'] as bool,
        durationMs: duration);
  }
}
