import 'dart:async';

import '../../core/api.dart';
import '../../core/long_meeting_audio.dart';
import '../../core/long_upload_lease.dart';
import '../../core/meeting_audio.dart';
import 'long_meeting_repository.dart';
import 'meeting_audio_repository.dart';

/// 与采集按钮分开的串行发送队列。只持有当前录音清单和已确认引用；
/// 进程丢失后以原生会话号和服务端分片记录恢复，不另存授权或复制音频。
class LongMeetingUpload {
  final LongMeetingDevice device;
  final LongMeetingBackend backend;
  final LongUploadLease lease;
  final LongMeetingStatus? Function() current;
  final bool Function() valid;
  final void Function() changed;
  final Map<int, Json> ready = {};
  static const _delays = [2, 5, 15, 30, 60];
  Timer? _retry;
  int _epoch = 0, _attempt = 0;
  String? _session;
  bool _starting = false, _sending = false;
  int index = 0;
  double progress = 0;
  String? message;

  LongMeetingUpload(
      {required this.device,
      required this.backend,
      required this.lease,
      required this.current,
      required this.valid,
      required this.changed});

  bool get enabled => _session != null;
  bool get working => _sending || _starting;
  bool get reserved => enabled || working;

  bool _authorized(int epoch) =>
      epoch == _epoch && enabled && valid() && current()?.sessionId == _session;

  Future<void> start(String session) async {
    if (reserved || !valid() || session.isEmpty) return;
    final epoch = ++_epoch;
    _session = session;
    _starting = true;
    _attempt = 0;
    message = lease is ForegroundUploadLease ? '正在准备前台上传…' : '正在申请后台上传…';
    changed();
    var allowed = false;
    try {
      allowed = await lease.begin(() {
        if (_epoch == epoch) {
          unawaited(stop('系统已结束后台上传时间，回到前台后可继续上传。'));
        }
      });
    } catch (_) {
      allowed = false;
    } finally {
      _starting = false;
    }
    if (!_authorized(epoch)) {
      if (epoch == _epoch) await stop();
      changed();
      return;
    }
    if (!allowed) {
      await stop('未获后台上传许可，请检查系统通知与后台权限，或结束录音后手动上传。');
      return;
    }
    message = null;
    changed();
    pump();
  }

  /// 同步取消发送资格，异步释放平台资源。在途提交可能已到达服务端，
  /// 只取消本机操作，不删除对端数据，不让迟到的回执进入新会话。
  Future<void> stop([String? reason]) async {
    if (!enabled) return;
    ++_epoch;
    _session = null;
    _retry?.cancel();
    _retry = null;
    message = reason;
    final transport = backend;
    if (_sending && transport is LongUploadCancellation) {
      (transport as LongUploadCancellation).cancelUpload();
    }
    changed();
    try {
      await lease.end();
    } catch (_) {
      // 即便系统已撤销运行时间，也不允许新请求继续发送。
    }
  }

  /// 录音中只发送已封口的整段。暂停时末段即便向上取整达到 300000ms
  /// 仍可能追加帧；必须等恢复后由原生确认整段，或停止后再读取。
  void pump() {
    if (!enabled || working || _retry != null) return;
    final epoch = _epoch;
    if (!_authorized(epoch)) {
      unawaited(stop('录音会话已变化，上传已停止。'));
      return;
    }
    final snapshot = current()!;
    final capturing = snapshot.recording || snapshot.paused;
    final next = ready.length;
    if (next >= snapshot.segments.length) {
      if (!capturing) {
        unawaited(
            stop(next == 0 ? '没有可上传的分段。' : '全部分段已就绪，本机草稿保留。返回后仍需确认创建会议。'));
      }
      return;
    }
    final segment = snapshot.segments[next];
    if (capturing &&
        (segment.durationMs != WavClip.recordingLimitMs ||
            (snapshot.paused && next == snapshot.segments.length - 1))) {
      return;
    }
    _sending = true;
    message = null;
    unawaited(_send(epoch, snapshot, segment));
  }

  Future<void> _send(
      int epoch, LongMeetingStatus snapshot, LongMeetingSegment segment) async {
    try {
      await sendOne(snapshot, segment, () => _authorized(epoch));
      if (_authorized(epoch)) _attempt = 0;
    } on RetryableAudioFailure {
      if (!_authorized(epoch)) return;
      if (_attempt == _delays.length) {
        await stop('多次未能连接，自动上传已暂停。网络恢复后重新开启即可续传。');
        return;
      }
      final seconds = _delays[_attempt++];
      message = '网络暂不可用，$seconds 秒后重新核对分片。';
      _retry = Timer(Duration(seconds: seconds), () {
        _retry = null;
        if (_authorized(epoch)) pump();
      });
    } catch (error) {
      if (_authorized(epoch)) {
        await stop(
            error is AudioFailure ? '上传已停止：$error' : '上传未确认，请核对草稿和服务器文件。');
      }
    } finally {
      _sending = false;
      changed();
      if (_authorized(epoch)) pump();
    }
  }

  /// 手动与后台共用一个来源校验点。只有连续且不同的 ready 文件才能交付；
  /// 网络失败时没有进度落盘猜测，重试仍走原申请键查询真实已收分片。
  Future<void> sendOne(LongMeetingStatus snapshot, LongMeetingSegment segment,
      bool Function() authorized) async {
    index = segment.index;
    progress = 0;
    changed();
    if (!authorized()) return;
    final audio = await device.readLongMeetingSegment(index);
    if (!authorized()) return;
    if (audio.clip.durationMs != segment.durationMs) {
      throw const AudioFailure('本机分段已变化，已停止上传，请重新核对。');
    }
    final result = await backend
        .uploadSegment(snapshot.sessionId, index, audio.clip, (value) {
      if (authorized() && value.isFinite) {
        progress = value.clamp(0, 1);
        changed();
      }
    });
    if (!authorized()) return;
    final id = result['id'];
    if (result['kind'] != 'audio' ||
        result['version'] is! int ||
        result['version'] != 1 ||
        id is! String ||
        !RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
            .hasMatch(id) ||
        ready.values.any((source) =>
            (source['id'] as String).toLowerCase() == id.toLowerCase())) {
      throw const AudioFailure('上传分段来源无效，请在文件管理中核对。');
    }
    ready[segment.index] = Map<String, dynamic>.from(result);
  }
}
