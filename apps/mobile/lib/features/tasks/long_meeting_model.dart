import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/long_meeting_audio.dart';
import '../../core/long_upload_lease.dart';
import '../../core/meeting_audio.dart';
import 'long_meeting_repository.dart';
import 'long_meeting_upload.dart';

/// 页面→状态机→设备/上传端口。原生负责连续PCM分段，模型只持有清单及当前一段。
/// 后台许可不是自动上传/ASR许可；退出或身份失效停麦并保留私有草稿。
class LongMeetingModel extends ChangeNotifier {
  final LongMeetingDevice device;
  final LongMeetingBackend backend;
  final String scope;
  LongMeetingStatus? status;
  late final LongMeetingUpload _queue;
  Map<int, Json> get _readySources => _queue.ready;
  bool get autoUpload => _queue.enabled;
  bool get autoUploading => _queue.working;
  bool get uploadReserved => _queue.reserved;
  String? get uploadMessage => _queue.message;
  int get readyCount => _readySources.length;
  bool busy = false, initialized = false, restored = false;
  bool backgroundAllowed = false, uploadConfirmed = false;
  bool _closed = false, _invalidated = false, _polling = false;
  bool _stopping = false, _importing = false;
  bool get importing => _importing;
  int _generation = 0;
  String? error, notice;
  int get uploadingIndex => _queue.index;
  double get progress => _queue.progress;
  int? previewIndex;
  bool previewPlaying = false;
  LongMeetingModel(
      {required this.device,
      required this.backend,
      required this.scope,
      LongUploadLease? uploadLease}) {
    _queue = LongMeetingUpload(
        device: device,
        backend: backend,
        lease: uploadLease ??
            (kIsWeb ? ForegroundUploadLease() : NativeLongUploadLease()),
        current: () => status,
        valid: () => active,
        changed: _signal);
  }

  bool get active {
    if (!_closed && !_invalidated && backend.active) return true;
    if (!_closed && !_invalidated) {
      _invalidated = true;
      ++_generation;
      unawaited(_queue.stop());
      unawaited(device.clear().catchError((Object _) {}));
    }
    status = null;
    _readySources.clear();
    previewIndex = null;
    previewPlaying = false;
    initialized = restored = uploadConfirmed = false;
    return false;
  }

  bool get recording => status?.recording == true || status?.paused == true;
  bool get canStart =>
      active && initialized && !busy && !recording && status?.available != true;

  // _run 的结束通知早于 importAudio 的 finally；此时仍不可重入，
  // 否则上一轮收尾会清掉新选择器的导入标志，导致切后台时被误取消。
  bool get canImport =>
      !kIsWeb &&
      device is LongMeetingImportDevice &&
      !_importing &&
      canStart &&
      !uploadReserved &&
      !previewPlaying &&
      status?.sessionId == '';

  /// 文件权限、解码及持久分段由原生处理。导入仅产生本人私有草稿；
  /// 成功后仍需本人试听及选择上传方式，失败释放设备但不删除现有数据。
  Future<void> importAudio() async {
    if (!canImport) return;
    _importing = true;
    notice = null;
    try {
      await _run((generation) async {
        await (device as LongMeetingImportDevice).importLongMeeting();
        if (!_current(generation)) return;
        final value = await device.longMeetingStatus();
        if (!_current(generation)) return;
        if (value.recording || value.paused || value.interrupted) {
          throw const AudioFailure('导入未完整确认，请重新检查本机草稿。');
        }
        status = value;
        restored = value.available;
        uploadConfirmed = false;
        _readySources.clear();
        notice = value.available ? '已在本机完成分段；请试听并确认上传。' : '未选择录音文件。';
      }, captureChange: true);
    } finally {
      _importing = false;
      _signal();
    }
  }

  bool get canUpload =>
      active &&
      initialized &&
      restored &&
      !busy &&
      !uploadReserved &&
      !recording &&
      (status?.segments.isNotEmpty ?? false) &&
      uploadConfirmed;
  List<Json>? get completedSources {
    if (!active ||
        !restored ||
        recording ||
        busy ||
        uploadReserved ||
        status == null ||
        status!.segments.isEmpty ||
        _readySources.length != status!.segments.length) {
      return null;
    }
    return List.unmodifiable([
      for (final segment in status!.segments)
        Map<String, dynamic>.from(_readySources[segment.index]!)
    ]);
  }

  void _signal() {
    if (!_closed && !_invalidated) notifyListeners();
  }

  bool _current(int generation) => active && generation == _generation;
  String _message(Object e) =>
      e is AudioFailure ? '$e' : '长会议操作未确认，请手动检查本机草稿后重试。';

  Future<void> _run(Future<void> Function(int generation) work,
      {bool captureChange = false}) async {
    if (!active || busy) return;
    final generation = ++_generation;
    busy = true;
    error = null;
    _signal();
    try {
      await work(generation);
    } catch (e) {
      if (_current(generation)) {
        error = _message(e);
        if (captureChange) {
          unawaited(_queue.stop());
          initialized = false;
          status = null;
          restored = uploadConfirmed = false;
          try {
            await device.clear();
          } catch (_) {/* Retain the original actionable failure. */}
        }
      }
    } finally {
      if (!_closed) {
        busy = false;
        _queue.pump();
        _signal();
      }
    }
  }

  /// 只绑定/查清单。已有分段须本人“恢复”，禁止绑定即上传或重开麦克风。
  Future<void> initialize() => _run((generation) async {
        if (recording || uploadReserved) return;
        initialized = false;
        final value = await device.bindLongMeeting(scope, backgroundAllowed);
        if (!_current(generation)) return;
        status = value;
        initialized = true;
        restored = false;
        uploadConfirmed = false;
        _readySources.clear();
        _queue.message = null;
      });

  Future<void> chooseBackground(bool value) async {
    if (!active || busy || recording || restored) return;
    backgroundAllowed = value;
    await initialize();
  }

  void restore() {
    if (!active ||
        busy ||
        restored ||
        !initialized ||
        status?.available != true ||
        recording) {
      return;
    }
    restored = true;
    uploadConfirmed = false;
    notice = '已恢复最后持久分段；未落盘尾段可能缺失。不会自动续录、上传或转写。';
    _signal();
  }

  Future<void> start() async {
    if (!canStart) return;
    await _run((generation) async {
      await _pausePreview();
      await device.startLongMeeting();
      if (!_current(generation)) {
        await device.clear();
        return;
      }
      final value = await device.longMeetingStatus();
      if (!_current(generation)) {
        await device.clear();
        return;
      }
      if (!value.recording) throw const AudioFailure('录音启动未确认，请重新检查草稿。');
      status = value;
      restored = true;
      uploadConfirmed = false;
      _readySources.clear();
    }, captureChange: true);
  }

  Future<void> pauseOrResume() async {
    if (!active || busy || !recording) return;
    final paused = status!.paused;
    await _run((generation) async {
      if (paused) {
        await device.resumeLongMeeting();
      } else {
        await device.pauseLongMeeting();
      }
      if (!_current(generation)) {
        await device.clear();
        return;
      }
      final value = await device.longMeetingStatus();
      if (_current(generation)) _acceptStatus(value);
    }, captureChange: true);
  }

  Future<void> stop() async {
    if (!active || busy || !recording) return;
    _stopping = true;
    try {
      await _run((generation) async {
        final value = await device.stopLongMeeting();
        if (_current(generation)) {
          _acceptStatus(value);
          restored = true;
          uploadConfirmed = false;
        }
      }, captureChange: true);
    } finally {
      _stopping = false;
    }
  }

  void _acceptStatus(LongMeetingStatus value) {
    final old = status!;
    // 整段一经交给上传队列，其字节已可能在服务端。即使还没收到回执，
    // 也不能用同一申请键去续传更短的另一段；暂停时末段仍可继续追加。
    final sealed = old.segments
        .takeWhile((s) =>
            s.durationMs == WavClip.recordingLimitMs &&
            (!old.paused || s.index < old.segments.length - 1))
        .length;
    final protectedCount = sealed > readyCount ? sealed : readyCount;
    if (value.sessionId != old.sessionId ||
        value.durationMs < old.durationMs ||
        value.segments.length < protectedCount ||
        old.segments.take(protectedCount).any((segment) =>
            segment.durationMs != value.segments[segment.index].durationMs)) {
      throw const AudioFailure('录音会话发生变化，请停止并重新检查本机草稿。');
    }
    status = value;
    if (value.interrupted && autoUpload) {
      unawaited(_queue.stop('录音中断，上传已暂停，请核对剩余分段后继续。'));
    }
  }

  Future<void> tick() async {
    if (!active ||
        busy ||
        !initialized ||
        _polling ||
        (!recording && !previewPlaying)) {
      return;
    }
    final generation = _generation;
    _polling = true;
    try {
      if (!recording) {
        final playback = device;
        if (playback is MeetingAudioDevice) {
          final playing =
              await (playback as MeetingAudioDevice).playbackStatus();
          if (_current(generation)) previewPlaying = playing.playing;
        }
        return;
      }
      final value = await device.longMeetingStatus();
      if (!_current(generation)) return;
      _acceptStatus(value);
      _queue.pump();
      if (!recording && value.interrupted) notice = '系统已中断录音，已提交分段保留；请核对后处理。';
    } catch (e) {
      if (_current(generation)) {
        unawaited(_queue.stop());
        error = _message(e);
        initialized = false;
        status = null;
        restored = uploadConfirmed = false;
        await device.clear();
      }
    } finally {
      _polling = false;
      _signal();
    }
  }

  void confirmUpload(bool value) {
    if (!active || busy || recording || !restored || uploadReserved) return;
    uploadConfirmed = value;
    _signal();
  }

  /// 仅对本页已开始或主动恢复的本机会话有效，授权不随草稿持久化。
  Future<void> setAutoUpload(bool value) async {
    if (!value) {
      await _queue.stop('已关闭自动上传，已接收的分片保留。');
      return;
    }
    final snapshot = status;
    if (!active ||
        busy ||
        uploadReserved ||
        !initialized ||
        !restored ||
        snapshot == null ||
        previewPlaying ||
        scope.isEmpty ||
        (!recording && snapshot.segments.length <= readyCount)) {
      return;
    }
    uploadConfirmed = false;
    notice = error = null;
    await _queue.start(snapshot.sessionId);
  }

  /// 只对停止后的完整有序清单上传。每次读取一段；错误即停，主动重试仍用
  /// 同一session/index申请键。全部ready之前不向创建会议页交付残缺来源。
  Future<void> upload() async {
    if (!canUpload) return;
    _queue.message = null;
    final snapshot = status!;
    await _run((generation) async {
      await _pausePreview();
      for (final segment in snapshot.segments) {
        if (!_current(generation)) return;
        if (_readySources.containsKey(segment.index)) continue;
        await _queue.sendOne(snapshot, segment, () => _current(generation));
      }
      if (_current(generation)) notice = '全部分段已就绪；本机草稿保留。返回后仍需单独确认创建会议，不会自动转写。';
    });
  }

  Future<void> deleteDraft() async {
    if (!active || busy || recording || uploadReserved) return;
    await _run((generation) async {
      await _pausePreview();
      await device.deleteLongMeeting();
      if (!_current(generation)) return;
      status = null;
      restored = uploadConfirmed = initialized = false;
      _readySources.clear();
      notice = '本机长会议草稿已删除；服务器已有文件与会议不受影响。';
    });
    if (active && error == null) await initialize();
  }

  Future<void> suspend({bool background = false, bool detached = false}) async {
    if (!active) return;
    if (kIsWeb) {
      unawaited(_queue.stop('已离开前台，自动上传已关闭。'));
      if (!detached && _stopping) return;
    }
    await _pausePreview();
    // 系统文件选择器会让页面收到 inactive/paused；它持有的本次选择
    // 仍有效。仅销毁或身份变化取消导入，不能把选择器当成离页录音。
    if (_importing && !detached && active) return;
    // 同一次离开可能连续收到 inactive、hidden 和 paused。主动停麦已在进行时
    // 仍要等系统交付已封口的尾段，不能把它当作迟到的启动/恢复请求丢弃。
    if (!active || (!detached && _stopping && autoUpload)) return;
    if (detached || busy) {
      ++_generation;
      unawaited(_queue.stop());
      if (backend is LongUploadCancellation) {
        (backend as LongUploadCancellation).cancelUpload();
      }
      initialized = false;
      status = null;
      restored = uploadConfirmed = false;
      await device.clear();
      _signal();
      return;
    }
    if (!backgroundAllowed && recording && !busy) await stop();
    // 已明确启用且已在前台取得原生采集的会话交系统后台机制持续；不重启采集。
  }

  Future<void> _pausePreview() async {
    final playback = device;
    if (previewPlaying && playback is MeetingAudioDevice) {
      await (playback as MeetingAudioDevice).pause();
    }
    previewPlaying = false;
  }

  Future<void> preview(int index) async {
    if (!active ||
        busy ||
        uploadReserved ||
        recording ||
        !restored ||
        index < 0 ||
        index >= (status?.segments.length ?? 0)) {
      return;
    }
    await _run((generation) async {
      final playback = device;
      if (playback is! MeetingAudioDevice) {
        throw const AudioFailure('当前设备暂不支持分段试听。');
      }
      final port = playback as MeetingAudioDevice;
      if (previewPlaying && previewIndex == index) {
        await _pausePreview();
        return;
      }
      await _pausePreview();
      final audio = await device.readLongMeetingSegment(index);
      if (!_current(generation)) return;
      if (audio.clip.durationMs != status!.segments[index].durationMs) {
        throw const AudioFailure('录音分段已变化，请重新核对草稿。');
      }
      final duration = await port.loadPlayback(audio.clip);
      if (!_current(generation)) {
        await device.clear();
        return;
      }
      if (duration != audio.clip.durationMs) {
        throw const AudioFailure('试听时长核对失败。');
      }
      await port.play();
      if (!_current(generation)) {
        await device.clear();
        return;
      }
      previewIndex = index;
      previewPlaying = true;
    });
  }

  @override
  void dispose() {
    _closed = true;
    unawaited(_queue.stop());
    ++_generation;
    status = null;
    _readySources.clear();
    backend.close();
    unawaited(device.clear().catchError((Object _) {}));
    super.dispose();
  }
}
