import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import 'meeting_audio_repository.dart';

/// 页面级音频状态机。录制/试听不联网，明确确认才上传，上传不创建会议。
/// 对异步权限、下载、上传回执使用代次校验；退出/后台不会自动续录或续播。
class MeetingAudioModel extends ChangeNotifier {
  final MeetingAudioDevice device;
  final MeetingAudioBackend backend;
  final String? taskId;
  final int recordingLimitMs;
  final String? draftScope;
  RecordingDraftInfo? pendingDraft;
  String? draftMessage;
  bool draftReady;
  bool _draftBound = false;
  WavClip? clip;
  Json? uploadedSource;
  bool recording = false, playing = false, busy = false;
  bool recordingPaused = false;
  bool interrupted = false, uploadConfirmed = false;
  int durationMs = 0, positionMs = 0;
  double progress = 0;
  String? error;
  bool _closed = false, _polling = false, _authorizing = false, _loaded = false;
  bool _identityInvalidated = false;
  bool _starting = false,
      _loadingPlayback = false,
      _recordingTransition = false;
  int _generation = 0;
  MeetingAudioModel(
      {required this.device,
      required this.backend,
      this.taskId,
      this.recordingLimitMs = WavClip.recordingLimitMs,
      this.draftScope})
      : draftReady = draftScope == null || taskId != null;
  bool get remote => taskId != null;
  bool get awaitingMicrophone => _starting;
  bool get persistentDraft => draftScope != null && !remote;
  RecordingDraftDevice get _draftDevice {
    final selected = device;
    if (selected is! RecordingDraftDevice) {
      throw const AudioFailure('当前安装版本不支持持久录音草稿，请更新后重试。');
    }
    return selected as RecordingDraftDevice;
  }

  bool get active {
    if (!_closed && backend.active) return true;
    if (!_closed && !_identityInvalidated) {
      _identityInvalidated = true;
      // 页面重建可能先于下一次tick。清除UI状态时同步发起设备释放，否则
      // tick看见recording=false便早退，原生麦克风反而失去后续清理机会。
      // 这里只是尽力清理，无操作回执/授权升级；在途操作仍会再次await清理。
      unawaited(_clearDevice().catchError((Object _) {}));
    }
    // 迟到设备回执被拒绝时，UI会话同样必须失效，不能只关闭麦克风却仍
    // 显示“正在录音”。身份变化不允许保留旧音频供新账号试听或上传。
    recording = recordingPaused = playing = false;
    clip = null;
    uploadedSource = null;
    pendingDraft = null;
    draftMessage = null;
    draftReady = !persistentDraft;
    _loaded = false;
    uploadConfirmed = false;
    return false;
  }

  bool get canSeek =>
      active && !busy && !recording && _loaded && durationMs > 0;

  void _signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> _clearDevice() {
    _draftBound = false;
    if (persistentDraft) draftReady = false;
    return device.clear();
  }

  bool _current(int generation) => active && generation == _generation;
  void _check() {
    if (!active) throw const AudioFailure('登录身份或服务地址已变化，请返回后重新进入。');
  }

  String _message(Object e) =>
      e is AudioFailure || e is ApiFailure ? '$e' : '音频操作未完成，请检查后手动重试。';

  /// 先绑定经过登录签发的稳定身份，再只读查询草稿。页面打开不会开麦或自动
  /// 加载私有音频字节；查询失败不能按“没有草稿”处理，避免下一次 start 覆盖。
  Future<void> initializeDraft() async {
    if (!persistentDraft ||
        busy ||
        recording ||
        (clip != null && _draftBound) ||
        !active) {
      return;
    }
    final generation = ++_generation;
    busy = true;
    draftReady = false;
    error = null;
    _signal();
    try {
      _check();
      if (draftScope!.isEmpty) {
        throw const AudioFailure('录音草稿身份尚未就绪，请退出后重新登录。');
      }
      final info = await _draftDevice.bindRecordingDraft(
          scope: draftScope!, shortVoice: recordingLimitMs == 60000);
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      _draftBound = true;
      // 设备被系统释放后重新绑定，只信任磁盘上已提交的检查点。旧内存片段和
      // 上传勾选不能替代这次恢复确认，避免清理未确认的尾段或复用旧授权。
      clip = null;
      uploadedSource = null;
      uploadConfirmed = false;
      _loaded = playing = false;
      durationMs = positionMs = 0;
      pendingDraft = info.available ? info : null;
      draftReady = true;
      draftMessage = info.available
          ? '发现本账号的本机录音草稿。请选择恢复或删除；不会自动开麦或上传。'
          : '录音将保存为本机私有草稿，上传成功或明确删除后清理。';
    } catch (e) {
      if (_current(generation)) error = _message(e);
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  Future<void> restoreDraft() async {
    if (!persistentDraft || busy || recording || clip != null || !active) {
      return;
    }
    final generation = ++_generation;
    busy = true;
    error = null;
    _signal();
    try {
      _check();
      if (!_draftBound) throw const AudioFailure('请先重新检查录音草稿。');
      final restored = await _draftDevice.restoreRecordingDraft();
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      if (restored.clip.durationMs > recordingLimitMs) {
        throw const AudioFailure('草稿超过当前录音长度限制，不能恢复。');
      }
      clip = restored.clip;
      durationMs = clip!.durationMs;
      positionMs = 0;
      interrupted = true;
      recording = recordingPaused = playing = uploadConfirmed = false;
      _loaded = false;
      pendingDraft = null;
      draftReady = true;
      draftMessage = '已恢复最后保存的音频，请先试听。中断前未保存的尾段可能缺失；上传仍需确认。';
    } catch (e) {
      if (_current(generation)) error = _message(e);
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  /// 仅明确删除；失败时保留现有界面和阻塞状态，不假装容量已回收或允许覆盖。
  /// bind 校验报损坏时原生仍绑定这个分区，因此本人可清理损坏草稿。
  Future<void> discardDraft() async {
    if (!persistentDraft || busy || recording || !active) return;
    final generation = ++_generation;
    busy = true;
    error = null;
    _signal();
    try {
      _check();
      await _stopPlayback(clearRemote: false);
      if (!_current(generation)) return;
      await _draftDevice.deleteRecordingDraft();
      if (!_current(generation)) return;
      pendingDraft = null;
      clip = null;
      uploadedSource = null;
      durationMs = positionMs = 0;
      uploadConfirmed = interrupted = _loaded = playing = false;
      progress = 0;
      backend.resetUpload();
      draftReady = true;
      _draftBound = true;
      draftMessage = '本机草稿已删除，可重新录制。';
    } catch (e) {
      if (_current(generation)) error = _message(e);
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  Future<void> start() async {
    if (remote ||
        busy ||
        recording ||
        clip != null ||
        !draftReady ||
        pendingDraft != null) {
      return;
    }
    final generation = ++_generation;
    busy = true;
    _starting = true;
    error = null;
    interrupted = false;
    _signal();
    try {
      _check();
      await device.startRecording();
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      recording = true;
      recordingPaused = false;
      durationMs = 0;
      positionMs = 0;
    } catch (e) {
      if (_current(generation)) {
        error = _message(e);
        if (persistentDraft) draftReady = false;
      }
    } finally {
      _starting = false;
      if (!_closed) {
        busy = false;
        _signal();
      }
    }
  }

  /// 暂停仍持有本页录音会话，不能试听、上传或重新开始。原生按实际PCM帧
  /// 累计时长，暂停间隔不计入限额；只有本人点击继续才重新启用麦克风。
  Future<void> pauseRecording() async => _changeRecording(paused: true);
  Future<void> resumeRecording() async => _changeRecording(paused: false);

  Future<void> _changeRecording({required bool paused}) async {
    if (remote || busy || !recording || recordingPaused == paused) return;
    final generation = ++_generation;
    busy = _recordingTransition = true;
    error = null;
    _signal();
    try {
      _check();
      if (paused) {
        await device.pauseRecording();
      } else {
        await device.resumeRecording();
      }
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      // 回执不明不能假设麦克风已停；再读取设备事实，失败时释放设备。
      final state = await device.recordingStatus();
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      durationMs = state.durationMs.clamp(0, recordingLimitMs);
      if ((!state.recording && !state.paused) || state.interrupted) {
        busy = false;
        await stop(systemInterrupted: state.interrupted);
        return;
      }
      if (state.paused != paused) {
        throw const AudioFailure('录音暂停状态未确认，请重新录制。');
      }
      recordingPaused = paused;
    } catch (e) {
      if (!_closed && generation == _generation) {
        recording = recordingPaused = false;
        error = _message(e);
        await _clearDevice();
      }
    } finally {
      _recordingTransition = false;
      if (!_closed) {
        busy = false;
        _signal();
      }
    }
  }

  Future<void> stop({bool systemInterrupted = false}) async {
    if (remote || busy || !recording) return;
    final generation = ++_generation;
    busy = true;
    playing = false;
    error = null;
    _signal();
    try {
      _check();
      final result = await device.stopRecording();
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      if (result.clip.durationMs > recordingLimitMs) {
        throw AudioFailure(recordingLimitMs == 60000
            ? '短语音最多 60 秒，请重新录制较短的一段。'
            : '录音超过五分钟，请分段录制。');
      }
      clip = result.clip;
      durationMs = result.clip.durationMs;
      recording = false;
      recordingPaused = false;
      interrupted = result.interrupted || systemInterrupted;
      uploadConfirmed = false;
    } catch (e) {
      if (!_closed && generation == _generation) {
        recording = false;
        recordingPaused = false;
        error = _message(e);
        await _clearDevice();
      }
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  Future<void> discard() async {
    if (busy || recording || remote) return;
    if (persistentDraft) return discardDraft();
    ++_generation;
    playing = false;
    _loaded = false;
    clip = null;
    uploadedSource = null;
    durationMs = positionMs = 0;
    uploadConfirmed = false;
    interrupted = false;
    recordingPaused = false;
    progress = 0;
    error = null;
    backend.resetUpload();
    await _clearDevice();
    _signal();
  }

  Future<void> play() async {
    if (busy || recording || playing) return;
    final generation = ++_generation;
    busy = true;
    _loadingPlayback = true;
    error = null;
    _signal();
    try {
      _check();
      if (remote) {
        // 恢复也重新下载鉴权；不把曾取得的内存副本当永久访问能力。
        final downloaded = await backend.download(taskId!);
        if (!_current(generation)) return;
        clip = downloaded;
        _loaded = false;
      }
      final selected = clip;
      if (selected == null) throw const AudioFailure('请先结束录音再试听。');
      if (!_loaded) {
        await device.loadPlayback(selected);
        if (!_current(generation)) {
          await _clearDevice();
          return;
        }
        _loaded = true;
      }
      durationMs = selected.durationMs;
      // Web 下载可能在原件被删除后才完成。播放前复核同一分段，再开始定时复核。
      if (kIsWeb && remote) {
        await backend.authorize(taskId!);
        if (!_current(generation)) return;
      }
      if (positionMs >= durationMs) positionMs = 0;
      await device.seek(positionMs);
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      await device.play();
      if (!_current(generation)) {
        await _clearDevice();
        return;
      }
      playing = true;
    } catch (e) {
      if (!_closed && generation == _generation) {
        error = _message(e);
        await _stopPlayback(clearRemote: true);
      }
    } finally {
      _loadingPlayback = false;
      if (!_closed) {
        busy = false;
        _signal();
      }
    }
  }

  Future<void> _stopPlayback({required bool clearRemote}) async {
    playing = false;
    try {
      await device.pause();
    } catch (_) {/* 仍需继续清理。 */}
    if (remote && clearRemote) {
      clip = null;
      _loaded = false;
      await _clearDevice();
    }
  }

  Future<void> pause() async {
    if (busy || !playing) return;
    ++_generation;
    await _stopPlayback(clearRemote: true);
    _signal();
  }

  Future<void> seek(int milliseconds) async {
    if (busy || recording || !_loaded || durationMs <= 0) return;
    final generation = _generation;
    busy = true;
    error = null;
    _signal();
    try {
      _check();
      if (remote) await backend.authorize(taskId!);
      if (!_current(generation)) return;
      final position = milliseconds.clamp(0, durationMs);
      await device.seek(position);
      if (_current(generation)) positionMs = position;
    } catch (e) {
      if (!_closed && generation == _generation) {
        error = _message(e);
        await _stopPlayback(clearRemote: true);
      }
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  /// 播放期间定时轻量复核；网络失败同样停播，禁止离线沿用受限原音。
  Future<void> verifyRemote() async {
    if (!remote || !playing || busy || _authorizing || _closed) return;
    _authorizing = true;
    final generation = _generation;
    try {
      _check();
      await backend.authorize(taskId!);
      _check();
    } catch (e) {
      if (!_closed && generation == _generation) {
        ++_generation;
        busy = false;
        error = _message(e);
        await _stopPlayback(clearRemote: true);
        _signal();
      }
    } finally {
      _authorizing = false;
    }
  }

  /// 原生状态只用于进度和中断，不用于计费或构造服务器时长参数。
  Future<void> tick() async {
    if (_closed || busy || _polling || (!recording && !playing)) return;
    _polling = true;
    final generation = _generation;
    try {
      _check();
      if (recording) {
        final state = await device.recordingStatus();
        if (!_current(generation)) return;
        durationMs = state.durationMs.clamp(0, recordingLimitMs);
        // 短语音预留轮询收尾时间；真实帧长仍在 stop/upload/服务端独立核对。
        final stopAt =
            !kIsWeb && recordingLimitMs == 60000 ? 59000 : recordingLimitMs;
        recordingPaused = state.paused;
        if ((!state.recording && !state.paused) ||
            state.interrupted ||
            state.durationMs >= stopAt) {
          await stop(systemInterrupted: state.interrupted);
        }
      } else {
        final state = await device.playbackStatus();
        if (!_current(generation)) return;
        positionMs = state.positionMs.clamp(0, durationMs);
        playing = state.playing && !state.completed;
        if (!playing && remote) await _stopPlayback(clearRemote: true);
      }
      _signal();
    } catch (e) {
      if (!_closed && generation == _generation) {
        ++_generation;
        error = _message(e);
        recording = recordingPaused = playing = false;
        clip = null;
        _loaded = false;
        await _clearDevice();
        _signal();
      }
    } finally {
      _polling = false;
    }
  }

  Future<Json?> upload() async {
    if (remote || busy || recording || clip == null || !uploadConfirmed) {
      return null;
    }
    final generation = ++_generation;
    busy = true;
    error = null;
    _signal();
    try {
      _check();
      if (clip!.durationMs > recordingLimitMs) {
        throw const AudioFailure('这段录音超过当前长度限制，请重新录制。');
      }
      await _stopPlayback(clearRemote: false);
      final result = await backend.upload(clip!, (value) {
        if (_current(generation)) {
          progress = value.clamp(0, 1);
          _signal();
        }
      });
      if (!_current(generation)) return null;
      uploadedSource = result;
      // 服务端 ready 已由仓储确认。清理失败不将已成功上传伪装为失败，不重传；
      // 原本机草稿仍可在下次进入时明确删除。身份变化禁止迟到清理别人的草稿。
      if (persistentDraft && _current(generation)) {
        try {
          await _draftDevice.deleteRecordingDraft();
          if (!_current(generation)) return null;
          draftMessage = '上传已确认，本机录音草稿已清理。';
        } catch (_) {
          if (!_current(generation)) return null;
          draftMessage = '文件已上传，本机草稿清理未确认，可下次进入后手动删除。';
        }
      }
      return result;
    } catch (e) {
      if (!_closed && generation == _generation) error = _message(e);
      return null;
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  /// inactive可能只是系统授权弹框：仅停止已开始录音。paused/hidden则废弃待授权
  /// 启动；录音中断后保留本页字节供本人检查，不自动上传或继续录制。
  Future<void> suspend({bool background = false}) async {
    if (_closed) return;
    if (_recordingTransition) {
      // 暂停/继续还在等待时进入后台，不能让迟到回执恢复麦克风。
      // 没有已确认的收口音频时采用清理，保留busy直到旧操作返回。
      ++_generation;
      recording = recordingPaused = false;
      interrupted = true;
      error = '录音操作已被系统中断，请返回前台后重新录制。';
      await _clearDevice();
      _signal();
      return;
    }
    if (recording && !busy) {
      await stop(systemInterrupted: true);
      return;
    }
    if (background && busy && (_starting || _loadingPlayback)) {
      ++_generation;
      // 保持 busy 直到旧权限/解码请求真正结束，避免迟到清理终止新一次录音。
      _loaded = false;
      if (!remote && clip == null) error = '录音启动已中断，请返回前台后手动重试。';
      await _clearDevice();
    }
    await _stopPlayback(clearRemote: true);
    _signal();
  }

  @override
  void dispose() {
    _closed = true;
    ++_generation;
    recording = recordingPaused = playing = false;
    clip = null;
    uploadedSource = null;
    backend.close();
    unawaited(_clearDevice());
    super.dispose();
  }
}
