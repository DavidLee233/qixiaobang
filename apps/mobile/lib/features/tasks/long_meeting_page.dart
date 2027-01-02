import 'dart:async';
import 'package:flutter/foundation.dart' show kIsWeb;

// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import '../../core/resource.dart';
import 'long_meeting_model.dart';
import 'long_meeting_repository.dart';
import 'meeting_audio_page.dart' show audioTime;
import 'meeting_audio_repository.dart';

/// 长会议页仅显示清单与明确意图，不读取路径或持有整场PCM。返回有序ready来源，
/// 创建任务、ASR授权及预算仍由原会议流程负责，退出保留已落盘分段。
class LongMeetingPage extends StatefulWidget {
  final Repository repository;
  final LongMeetingModel? model;
  const LongMeetingPage({super.key, required this.repository, this.model});
  @override
  State<LongMeetingPage> createState() => _LongMeetingPageState();
}

class _LongMeetingPageState extends State<LongMeetingPage>
    with WidgetsBindingObserver {
  late final model = widget.model ??
      LongMeetingModel(
          device: NativeMeetingAudio(),
          backend: LongMeetingRepository(widget.repository),
          scope: recordingDraftScope(widget.repository.api) ?? '');
  Timer? ticker;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(model.initialize());
    ticker = Timer.periodic(
        const Duration(seconds: 1), (_) => unawaited(model.tick()));
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(model.tick());
      return;
    }
    unawaited(model.suspend(
        background: state == AppLifecycleState.hidden ||
            state == AppLifecycleState.paused ||
            state == AppLifecycleState.detached,
        detached: state == AppLifecycleState.detached));
  }

  @override
  void dispose() {
    ticker?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  Future<bool> confirm(String title, String body) async =>
      await showDialog<bool>(
          context: context,
          builder: (c) =>
              AlertDialog(title: Text(title), content: Text(body), actions: [
                TextButton(
                    onPressed: () => Navigator.pop(c, false),
                    child: const Text('取消')),
                FilledButton(
                    onPressed: () => Navigator.pop(c, true),
                    child: const Text('确认')),
              ])) ??
      false;

  Future<void> leave() async {
    if (model.importing) {
      if (await confirm('取消本次导入？', '停止转换并清理未完成的临时音频，原录音文件不变。')) {
        await model.suspend(detached: true);
        if (mounted) Navigator.pop(context);
      }
      return;
    }
    if (model.busy) {
      if (kIsWeb && await confirm('取消音频操作并离开？', '停止本页录音、试听和上传，保留已提交的草稿。')) {
        await model.suspend(detached: true);
        if (mounted) Navigator.pop(context);
      }
      return;
    }
    if (model.recording || model.status?.available == true) {
      if (!await confirm(
          '停止并离开长会议？', '将停止录音、试听和自动上传。保留本机草稿与服务器已收分片，下次恢复后可继续上传。')) {
        return;
      }
      if (!mounted) return;
      await model.setAutoUpload(false);
      if (!mounted) return;
      if (model.recording) await model.stop();
      if (model.error != null) return;
    }
    if (mounted) Navigator.pop(context);
  }

  Future<void> chooseUpload(bool enable) async {
    final session = model.status?.sessionId;
    if (enable &&
        !await confirm(
            '开启本次自动上传？',
            kIsWeb
                ? '仅在前台按顺序上传已录完的分段，失焦时停止。上传占用服务器容量，不自动转写。'
                : '已录完的分段将按顺序发往当前账号的服务器，结束后补传最后一段。切换应用或锁屏时也会尝试上传，可能使用移动流量并占用服务器容量。不会自动转写。')) {
      return;
    }
    if (!mounted || !model.active || session != model.status?.sessionId) return;
    await model.setAutoUpload(enable);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (c, _) {
        final active = model.active;
        final state = model.status;
        return PopScope<List<Json>>(
            canPop: false,
            onPopInvokedWithResult: (popped, _) {
              if (!popped) unawaited(leave());
            },
            child: Scaffold(
                appBar: AppBar(title: const Text('长会议分段录音')),
                body: ListView(padding: const EdgeInsets.all(20), children: [
                  const Text(kIsWeb
                      ? '请先告知参会人员并取得同意。仅限前台，失焦或断流将停止，不自动续录。最长 2 小时，每段最多 5 分钟，最多 24 段。$webMeetingFallback'
                      : '先告知参会人员并取得同意。可使用本机麦克风录音，或导入已有录音。最长 2 小时，每段最多 5 分钟，最多 24 段。系统中断或结束进程后不自动续录。'),
                  const SizedBox(height: 16),
                  if (!kIsWeb)
                    SwitchListTile(
                        value: model.backgroundAllowed,
                        title: const Text('允许本次会议在后台录音'),
                        subtitle: const Text(
                            '需在本页主动开始。Android 使用常驻录音通知；系统、来电或权限变更仍可能中断。退出此页面会停止录音。'),
                        onChanged: !active ||
                                model.busy ||
                                model.recording ||
                                model.restored
                            ? null
                            : (value) async {
                                if (!value ||
                                    await confirm('允许本次后台录音？',
                                        '录音可能在切换应用或锁屏后继续，直到停止、系统打断或达到上限；不自动上传。')) {
                                  if (active) {
                                    await model.chooseBackground(value);
                                  }
                                }
                              }),
                  if (!model.initialized)
                    OutlinedButton(
                        onPressed:
                            !active || model.busy ? null : model.initialize,
                        child: const Text('重新检查长会议草稿')),
                  if (model.canImport)
                    OutlinedButton.icon(
                        onPressed: () async {
                          if (await confirm('导入并分段录音？',
                              '从系统文件选择器选择 M4A、AAC、MP3 或 WAV。原文件最多 100 MiB、音频最多 2 小时；在本机转换为五分钟分段，完成后请试听并确认上传。系统不支持或文件损坏时会拒绝导入。')) {
                            if (mounted) await model.importAudio();
                          }
                        },
                        icon: const Icon(Icons.audio_file),
                        label: const Text('导入录音并自动分段')),
                  if (model.importing) const Text('正在处理音频，请稍候；可返回取消。'),
                  if (state?.available == true &&
                      !model.restored &&
                      !model.recording)
                    FilledButton(
                        onPressed: !active || model.busy ? null : model.restore,
                        child: const Text('恢复本机长会议分段')),
                  Card(
                      child: Padding(
                          padding: const EdgeInsets.all(24),
                          child: Column(children: [
                            const Icon(Icons.mic, size: 40),
                            Text(audioTime(state?.durationMs ?? 0),
                                style: Theme.of(c).textTheme.headlineMedium),
                            Text(!active
                                ? '身份已变化，请返回重进'
                                : state?.paused == true
                                    ? '已暂停'
                                    : state?.recording == true
                                        ? '正在录音'
                                        : '录音已停止'),
                            Text('已封口分段：${state?.segments.length ?? 0} / 24'),
                          ]))),
                  if (microphoneSupported || model.recording)
                    FilledButton.icon(
                        onPressed: model.canStart
                            ? model.start
                            : model.recording && !model.busy && active
                                ? model.stop
                                : null,
                        icon: Icon(model.recording ? Icons.stop : Icons.mic),
                        label: Text(model.recording ? '结束长会议录音' : '开始长会议录音')),
                  if (model.recording)
                    OutlinedButton(
                        onPressed:
                            !active || model.busy ? null : model.pauseOrResume,
                        child: Text(
                            state?.paused == true ? '继续长会议录音' : '暂停长会议录音')),
                  if (active && model.restored) ...[
                    if (model.completedSources == null)
                      SwitchListTile(
                        value: model.autoUpload,
                        title: const Text('本次自动上传分段'),
                        subtitle: const Text(kIsWeb
                            ? '仅在前台上传，失焦后需手动重新开启。'
                            : '切到后台也会尝试续传。关闭后保留已收分片，不影响录音。'),
                        onChanged: model.autoUpload ||
                                (!model.busy &&
                                    !model.uploadReserved &&
                                    !model.previewPlaying)
                            ? chooseUpload
                            : null,
                      ),
                    if (model.uploadReserved || model.readyCount > 0) ...[
                      Text('已就绪 ${model.readyCount} 段'),
                      if (model.autoUploading &&
                          model.uploadMessage == null) ...[
                        Text('正在上传分段 ${model.uploadingIndex + 1}'),
                        LinearProgressIndicator(value: model.progress),
                      ] else if (model.autoUpload &&
                          model.uploadMessage == null)
                        const Text('等待下一段录完'),
                    ],
                    if (model.uploadMessage case final message?) Text(message),
                  ],
                  if (model.restored &&
                      !model.recording &&
                      !model.uploadReserved) ...[
                    for (final segment in state?.segments ?? [])
                      ListTile(
                          title: Text(
                              '分段 ${segment.index + 1} · ${audioTime(segment.durationMs)}'),
                          trailing: !playbackSupported
                              ? null
                              : TextButton(
                                  onPressed: !active || model.busy
                                      ? null
                                      : () => model.preview(segment.index),
                                  child: Text(model.previewPlaying &&
                                          model.previewIndex == segment.index
                                      ? '暂停试听'
                                      : '试听'))),
                    if (model.completedSources == null) ...[
                      CheckboxListTile(
                          value: model.uploadConfirmed,
                          title: const Text('确认按顺序上传以上全部分段'),
                          subtitle: const Text(
                              '需要服务器可用容量。上传不开始转写；全部就绪后再独立确认创建同一会议任务。'),
                          onChanged: !active || model.busy
                              ? null
                              : (value) => model.confirmUpload(value == true)),
                      if (model.busy) ...[
                        Text('正在处理分段 ${model.uploadingIndex + 1}'),
                        LinearProgressIndicator(value: model.progress),
                      ],
                      FilledButton(
                          onPressed: model.canUpload ? model.upload : null,
                          child: const Text('上传或核对原有分段')),
                    ],
                    if (model.completedSources case final sources?)
                      FilledButton(
                          onPressed: () => Navigator.pop(context, sources),
                          child: const Text('返回并选择这些分段')),
                  ],
                  if (model.notice != null) Text(model.notice!),
                  if (model.error != null)
                    Text(model.error!,
                        style: TextStyle(color: Theme.of(c).colorScheme.error)),
                  if (!model.recording)
                    TextButton(
                        onPressed: !active || model.busy || model.uploadReserved
                            ? null
                            : () async {
                                if (await confirm('删除本机长会议草稿？',
                                    '删除后不能恢复。仅删除本机当前分区，不删除服务器已上传文件、会议或其他账号数据。')) {
                                  await model.deleteDraft();
                                }
                              },
                        child: const Text('删除本机长会议草稿')),
                ])));
      });
}
