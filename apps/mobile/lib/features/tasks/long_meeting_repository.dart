import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import '../../core/resource.dart';
import 'meeting_audio_repository.dart';

abstract interface class LongMeetingBackend {
  bool get active;
  Future<Json> uploadSegment(String sessionId, int index, WavClip clip,
      void Function(double) progress);
  void close();
}

/// 撤销本次网络请求但不销毁仓储。中断后必须重查服务端，不能推断末片未到。
abstract interface class LongUploadCancellation {
  void cancelUpload();
}

/// 一段一仓储、一段一稳定申请键；重开后仍查询原文件，不重复占容量。
/// 不合并整场WAV、不创建转写/会议。分段完成后及时释放其字节。
class LongMeetingRepository
    implements LongMeetingBackend, LongUploadCancellation {
  final Repository repository;
  final String? _token, _identity;
  final String _endpoint;
  MeetingAudioRepository? _upload;
  bool _closed = false;
  LongMeetingRepository(this.repository)
      : _token = repository.api.token,
        _identity = repository.api.recordingIdentity,
        _endpoint = repository.api.dio.options.baseUrl;

  @override
  bool get active =>
      !_closed &&
      _token != null &&
      _token.isNotEmpty &&
      repository.api.token == _token &&
      repository.api.recordingIdentity == _identity &&
      repository.api.dio.options.baseUrl == _endpoint;

  @override
  Future<Json> uploadSegment(String sessionId, int index, WavClip clip,
      void Function(double) progress) async {
    if (!active ||
        _upload != null ||
        !RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
            .hasMatch(sessionId) ||
        index < 0 ||
        index >= 24 ||
        clip.durationMs > WavClip.recordingLimitMs) {
      throw const AudioFailure('分段上传状态已变化，请重新检查本机草稿。');
    }
    final transfer = MeetingAudioRepository(repository,
        uploadKey: 'long-meeting-$sessionId-$index');
    _upload = transfer;
    try {
      final source = await transfer.upload(clip, progress);
      if (!active) throw const AudioFailure('登录身份或服务地址已变化。');
      return {...source, 'label': '会议分段 ${index + 1}'};
    } finally {
      transfer.close();
      if (identical(_upload, transfer)) _upload = null;
    }
  }

  @override
  void cancelUpload() {
    _upload?.close();
  }

  @override
  void close() {
    _closed = true;
    _upload?.close();
    _upload = null;
  }
}
