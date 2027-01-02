import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart' show kIsWeb;

// 项目当前沿用官方 Flutter Material 兼容入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import '../../core/resource.dart';
import 'meeting_audio_model.dart';
import 'meeting_audio_repository.dart';

String audioTime(int milliseconds) {
  final seconds = milliseconds ~/ 1000;
  return '${seconds ~/ 60}:${(seconds % 60).toString().padLeft(2, '0')}';
}

/// 仅前台采集。持久草稿由设备端口保存于本机私有分区，页面不读写原生路径。
/// 恢复、试听、上传均独立确认；离页释放设备，明确删除才清理草稿。
class MeetingAudioPage extends StatefulWidget {
  final Repository repository;
  final String? taskId;
  final MeetingAudioModel? model;
  final bool shortVoice;
  final String? draftNamespace;
  final int segmentIndex;
  const MeetingAudioPage(
      {super.key,
      required this.repository,
      this.taskId,
      this.model,
      this.draftNamespace,
      this.segmentIndex = 0,
      this.shortVoice = false});
  @override
  State<MeetingAudioPage> createState() => _MeetingAudioPageState();
}

class _MeetingAudioPageState extends State<MeetingAudioPage>
    with WidgetsBindingObserver {
  late final model = widget.model ??
      MeetingAudioModel(
          device: NativeMeetingAudio(),
          backend: MeetingAudioRepository(widget.repository,
              segmentIndex: widget.segmentIndex),
          taskId: widget.taskId,
          draftScope: widget.taskId == null ? _draftScope() : null,
          recordingLimitMs:
              widget.shortVoice ? 60000 : WavClip.recordingLimitMs);
  String _draftScope() {
    final scope = recordingDraftScope(widget.repository.api);
    if (scope == null) return '';
    final namespace = widget.draftNamespace;
    if (namespace == null) return scope;
    if (!RegExp(r'^[a-z][a-z0-9_.]{0,63}$').hasMatch(namespace)) return '';
    return jsonEncode([scope, namespace]);
  }

  Timer? ticker, authorization;
  double? scrubbingPosition;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(model.initializeDraft());
    ticker = Timer.periodic(
        const Duration(milliseconds: 500), (_) => unawaited(model.tick()));
    authorization = Timer.periodic(
        const Duration(seconds: 5), (_) => unawaited(model.verifyRemote()));
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.inactive) {
      unawaited(model.suspend(background: kIsWeb));
    }
    if ([
      AppLifecycleState.paused,
      AppLifecycleState.hidden,
      AppLifecycleState.detached
    ].contains(state)) {
      unawaited(model.suspend(background: true));
    }
  }

  @override
  void dispose() {
    ticker?.cancel();
    authorization?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  Future<bool> leave() async {
    if (kIsWeb && model.awaitingMicrophone) {
      await model.suspend(background: true);
      return true;
    }
    if (model.persistentDraft && model.active) {
      if (!model.recording && model.clip == null && !model.busy) return true;
      final choice = await showDialog<String>(
          context: context,
          builder: (c) => AlertDialog(
                title: const Text('离开音频页面？'),
                content: const Text('停止录音和回听。保留的本机草稿可由同一账号重新进入后恢复，不会自动上传。'),
                actions: [
                  TextButton(
                      onPressed: () => Navigator.pop(c),
                      child: const Text('继续处理')),
                  TextButton(
                      onPressed:
                          model.busy ? null : () => Navigator.pop(c, 'delete'),
                      child: const Text('删除草稿并离开')),
                  FilledButton(
                      onPressed:
                          model.busy ? null : () => Navigator.pop(c, 'keep'),
                      child: const Text('保留草稿并离开')),
                ],
              ));
      if (choice == null || model.busy) return false;
      if (model.recording) {
        await model.stop();
        if (model.error != null && choice == 'keep') return false;
      }
      if (!model.active) return true;
      if (choice == 'delete') {
        await model.discardDraft();
        if (model.error != null) return false;
      }
      return !model.recording && !model.busy;
    }
    if (!model.recording && model.clip == null && !model.busy) return true;
    return await showDialog<bool>(
            context: context,
            builder: (c) => AlertDialog(
                  title: const Text('离开音频页面？'),
                  content:
                      const Text('将停止录音和回听，并清理本机临时音频。未选择的部分上传可在文件管理中核对和清理。'),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c, false),
                        child: const Text('继续处理')),
                    FilledButton(
                        onPressed: () => Navigator.pop(c, true),
                        child: const Text('离开并清理'))
                  ],
                )) ??
        false;
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (c, _) {
        // 在读取草稿标题、时长或音频状态前清理失效身份，不能等到按钮构建
        // 才触发 active 检查，导致旧账号私有片段短暂显示在新账号页面。
        final active = model.active;
        return PopScope<Json>(
            canPop: false,
            onPopInvokedWithResult: (didPop, _) async {
              if (didPop) return;
              if (await leave() && context.mounted) Navigator.pop(context);
            },
            child: Scaffold(
              appBar: AppBar(
                  title: Text(model.remote
                      ? '会议原音回听${widget.segmentIndex == 0 ? '' : ' · 分段 ${widget.segmentIndex + 1}'}'
                      : widget.shortVoice
                          ? '录制短语音'
                          : '录制会议音频')),
              body: ListView(padding: const EdgeInsets.all(20), children: [
                Text(model.remote
                    ? '仅回听当前有权限的会议原音，不触发转写或模型调用。'
                    : widget.shortVoice
                        ? '主动授权后录制前台麦克风，短语音最多 60 秒。可先试听；上传后还需单独确认转写，不会自动发送问题。'
                        : '请先告知参会人员并取得同意，再开始录音。只录制本机前台麦克风，单段最长 5 分钟；较长会议请分段录制。'),
                if (kIsWeb && !model.remote)
                  Text(widget.shortVoice
                      ? '拒绝授权或无法录音时，可返回手动填写。'
                      : webMeetingFallback),
                if (!playbackSupported) const Text('浏览器不支持 WAV 试听。'),
                const SizedBox(height: 20),
                if (!model.remote && model.persistentDraft) ...[
                  if (model.draftMessage != null) Text(model.draftMessage!),
                  if (model.pendingDraft case final draft?) ...[
                    Text('可恢复录音：${audioTime(draft.durationMs)}'),
                    FilledButton(
                        onPressed: model.busy || !model.active
                            ? null
                            : model.restoreDraft,
                        child: const Text('恢复本机录音草稿')),
                  ],
                  if (!model.draftReady)
                    OutlinedButton(
                        onPressed: model.busy || !model.active
                            ? null
                            : model.initializeDraft,
                        child: const Text('重新检查录音草稿')),
                  if (model.pendingDraft != null || !model.draftReady)
                    TextButton(
                        onPressed: model.busy || !model.active
                            ? null
                            : () async {
                                final confirmed = await showDialog<bool>(
                                    context: c,
                                    builder: (d) => AlertDialog(
                                            title: const Text('删除本机录音草稿？'),
                                            content: const Text(
                                                '仅删除当前账号、服务地址和录音用途的本机草稿，无法撤销。服务端文件不受影响。'),
                                            actions: [
                                              TextButton(
                                                  onPressed: () =>
                                                      Navigator.pop(d, false),
                                                  child: const Text('取消')),
                                              FilledButton(
                                                  onPressed: () =>
                                                      Navigator.pop(d, true),
                                                  child: const Text('确认删除'))
                                            ]));
                                if (confirmed == true && model.active) {
                                  await model.discardDraft();
                                }
                              },
                        child: const Text('删除本机录音草稿')),
                ],
                Card(
                    child: Padding(
                        padding: const EdgeInsets.all(24),
                        child: Column(children: [
                          Icon(
                              model.recording
                                  ? Icons.mic
                                  : model.playing
                                      ? Icons.graphic_eq
                                      : Icons.headphones,
                              size: 48,
                              color: Theme.of(c).colorScheme.primary),
                          const SizedBox(height: 12),
                          Text(
                              model.recording
                                  ? audioTime(model.durationMs)
                                  : '${audioTime(model.positionMs)} / ${audioTime(model.durationMs)}',
                              style: Theme.of(c).textTheme.headlineMedium),
                          Text(model.recording
                              ? model.recordingPaused
                                  ? '录音已暂停 · 点击继续才会录入声音'
                                  : '正在录音 · 保留在本机'
                              : model.playing
                                  ? '正在回听'
                                  : model.clip != null
                                      ? '录音已收口，可先试听'
                                      : '尚未加载音频'),
                        ]))),
                if (model.interrupted)
                  const Padding(
                      padding: EdgeInsets.symmetric(vertical: 12),
                      child: Text('录音已因系统中断或离开前台而停止。请试听检查，确认后再上传；不会自动续录。')),
                if (!model.remote &&
                    model.clip == null &&
                    (microphoneSupported || model.recording))
                  FilledButton.icon(
                      onPressed: model.busy ||
                              !model.active ||
                              !model.draftReady ||
                              model.pendingDraft != null
                          ? null
                          : model.recording
                              ? model.stop
                              : model.start,
                      icon: Icon(model.recording ? Icons.stop : Icons.mic),
                      label: Text(model.recording ? '结束录音' : '开始录音')),
                if (!model.remote && model.recording)
                  OutlinedButton.icon(
                      onPressed: model.busy || !model.active
                          ? null
                          : model.recordingPaused
                              ? model.resumeRecording
                              : model.pauseRecording,
                      icon:
                          Icon(model.recordingPaused ? Icons.mic : Icons.pause),
                      label: Text(model.recordingPaused ? '继续录音' : '暂停录音')),
                if (!model.remote)
                  const Text('暂停期间不录入声音，也不计入录音时长；仅本页前台支持继续。离开前台会结束录音，不会自动恢复。'),
                if (!model.recording &&
                    (model.remote || model.clip != null)) ...[
                  if (playbackSupported)
                    Slider(
                        value:
                            (scrubbingPosition ?? model.positionMs.toDouble())
                                .clamp(0, model.durationMs.toDouble()),
                        min: 0,
                        max: model.durationMs > 0
                            ? model.durationMs.toDouble()
                            : 1,
                        onChanged: !model.canSeek
                            ? null
                            : (value) =>
                                setState(() => scrubbingPosition = value),
                        onChangeEnd: !model.canSeek
                            ? null
                            : (value) async {
                                await model.seek(value.round());
                                if (mounted) {
                                  setState(() => scrubbingPosition = null);
                                }
                              }),
                  if (playbackSupported)
                    FilledButton.icon(
                        onPressed: model.busy || !model.active
                            ? null
                            : model.playing
                                ? model.pause
                                : model.play,
                        icon: Icon(
                            model.playing ? Icons.pause : Icons.play_arrow),
                        label: Text(model.playing
                            ? '暂停回听'
                            : model.remote
                                ? '加载并回听原音'
                                : '本地试听')),
                  if (!model.remote) ...[
                    CheckboxListTile(
                        value: model.uploadConfirmed,
                        title: Text(
                            widget.shortVoice ? '确认上传这段短语音' : '确认上传这段录音作为会议来源'),
                        subtitle: Text(widget.shortVoice
                            ? '上传消耗文件容量；转写需要另行确认。'
                            : '上传消耗文件容量；不会立即生成纪要。返回创建页面后需另行确认处理。'),
                        onChanged: model.busy
                            ? null
                            : (value) => setState(
                                () => model.uploadConfirmed = value == true)),
                    if (model.progress > 0)
                      LinearProgressIndicator(value: model.progress),
                    FilledButton(
                        onPressed: model.busy ||
                                !model.uploadConfirmed ||
                                !model.active
                            ? null
                            : () async {
                                final source = await model.upload();
                                if (c.mounted &&
                                    model.active &&
                                    source != null) {
                                  Navigator.pop(c, source);
                                }
                              },
                        child: const Text('上传并选择这段录音')),
                    TextButton(
                        onPressed: model.busy || !active ? null : model.discard,
                        child: const Text('放弃本机录音并重新录制')),
                  ],
                ],
                if (model.remote)
                  const Text(
                      '播放期间每 5 秒复核一次权限；断网、来源删除或授权失效会停止回听。暂停或离开页面清理缓存，恢复时重新鉴权下载。'),
                if (model.busy)
                  const Padding(
                      padding: EdgeInsets.all(16),
                      child: Center(child: CircularProgressIndicator())),
                if (model.error != null)
                  Padding(
                      padding: const EdgeInsets.symmetric(vertical: 16),
                      child: Text(model.error!,
                          style:
                              TextStyle(color: Theme.of(c).colorScheme.error))),
              ]),
            ));
      });
}
