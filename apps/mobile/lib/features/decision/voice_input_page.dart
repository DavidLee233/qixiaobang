// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import '../../core/resource.dart';
import '../tasks/meeting_audio_page.dart';
import '../tasks/task_usage_page.dart';
import 'voice_input_model.dart';

/// 录制/上传、转写确认与编辑回填分开；回填从不创建或发送聊天消息。
class VoiceInputPage extends StatefulWidget {
  final Repository repository;
  final VoiceInputModel? model;
  final String purpose, targetLabel;
  final bool companyField;
  final int maxResultLength;
  const VoiceInputPage(
      {super.key,
      required this.repository,
      this.model,
      this.purpose = 'decision',
      this.targetLabel = '问题输入框',
      this.companyField = false,
      this.maxResultLength = 20000});
  @override
  State<VoiceInputPage> createState() => _VoiceInputState();
}

class _VoiceInputState extends State<VoiceInputPage> {
  late final model = widget.model ??
      VoiceInputModel.persistent(widget.repository, purpose: widget.purpose);
  final edit = TextEditingController();
  String? _shown;
  String? editError;
  @override
  void initState() {
    super.initState();
    model.initialize();
  }

  Future<void> forgetRecovery() async {
    final confirmed = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
                title: const Text('清除本机转写恢复记录？'),
                content: const Text(
                    '只清除这条本机定位，不会取消服务器任务、删除原音或退还额度。原任务仍可能执行；请先查询并核对，避免重复转写。'),
                actions: [
                  TextButton(
                      onPressed: () => Navigator.pop(c, false),
                      child: const Text('保留')),
                  FilledButton(
                      onPressed: () => Navigator.pop(c, true),
                      child: const Text('确认清除本机记录'))
                ]));
    if (confirmed == true && mounted && model.active) await model.forget();
  }

  @override
  void dispose() {
    model.dispose();
    edit.dispose();
    super.dispose();
  }

  Future<void> record() async {
    final source = await Navigator.push<Json>(
        context,
        MaterialPageRoute(
            builder: (_) => MeetingAudioPage(
                repository: widget.repository,
                shortVoice: true,
                draftNamespace: widget.companyField ? widget.purpose : null)));
    if (mounted && source != null && model.active) model.select(source);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) {
        if (_shown != model.text) {
          _shown = model.text;
          edit.text = model.text ?? '';
        }
        final row = model.task;
        final data = row?['data'];
        return Scaffold(
          appBar: AppBar(
              title: Text(widget.companyField
                  ? '${widget.targetLabel} · 语音输入'
                  : '短语音输入')),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            Text(widget.companyField
                ? '录音最多 60 秒。先试听并上传，再单独确认转写；核对编辑后只返回“${widget.targetLabel}”，不自动保存或发布档案。拒绝麦克风权限仍可返回打字。'
                : '录音最多 60 秒。先试听并上传，再单独确认转写；结果可编辑，只回填问题输入框，不自动发送。拒绝麦克风权限仍可返回打字。'),
            const SizedBox(height: 16),
            if (!microphoneSupported)
              const Text('浏览器无法安全录音，请返回手动填写。已有转写仍可在此核对。'),
            if (model.source == null && audioDraftsSupported)
              FilledButton.icon(
                  onPressed: model.canRecord ? record : null,
                  icon: const Icon(Icons.mic_none),
                  label: Text(microphoneSupported ? '录制并选择短语音' : '检查本机语音草稿')),
            if (model.hasRecovery) ...[
              Text(model.recoveryReady
                  ? '本机保留了一条转写恢复记录。查询原任务后核对结果，不会自动重新提交。'
                  : '本机转写恢复状态待核对，已阻止新转写。请先重查本机恢复记录。'),
              TextButton(
                  onPressed:
                      model.busy || !model.active ? null : forgetRecovery,
                  child: const Text('清除本机转写恢复记录')),
            ],
            if (!model.recoveryReady)
              OutlinedButton(
                  onPressed:
                      model.busy || !model.active ? null : model.initialize,
                  child: const Text('重查本机恢复记录')),
            if (model.source != null && row == null) ...[
              const Text('已选择上传的原音；该文件可在文件管理中核对和删除。'),
              CheckboxListTile(
                  value: model.confirmed,
                  onChanged: model.busy || model.uncertain || !model.active
                      ? null
                      : (value) =>
                          setState(() => model.confirmed = value ?? false),
                  title: const Text('确认将这段语音用于转写'),
                  subtitle: const Text('转写可能占用额度；不会生成会议纪要或发送问题。')),
              FilledButton(
                  onPressed: model.confirmed &&
                          !model.busy &&
                          !model.uncertain &&
                          model.active
                      ? model.submit
                      : null,
                  child: const Text('确认转写')),
            ],
            if (row != null) ...[
              Text('转写状态：${switch (row['status']) {
                'succeeded' => '已完成',
                'queued' => '等待处理',
                'running' => '处理中',
                'failed' => '未完成',
                'cancelled' => '已取消',
                _ => '暂不可执行'
              }}'),
              if (row['status'] == 'blocked')
                Text(data is Map && data['execution_status'] == 'unknown'
                    ? '执行结果待核对，请勿重复转写。'
                    : '转写服务或授权尚未就绪；不会编造文字。请稍后刷新或返回文字输入。'),
              TextButton(
                  onPressed: !model.active
                      ? null
                      : () => Navigator.push(
                          context,
                          MaterialPageRoute<void>(
                              builder: (_) => TaskUsagePage(
                                  repository: widget.repository,
                                  taskId: '${row['id']}'))),
                  child: const Text('查看转写用量')),
            ],
            if (row != null || model.uncertain)
              OutlinedButton(
                  onPressed: model.busy || !model.active ? null : model.refresh,
                  child: const Text('查询转写结果')),
            if (row != null && data is Map && data['retry_allowed'] == true)
              TextButton(
                  onPressed: model.busy || model.uncertain || !model.active
                      ? null
                      : () async {
                          final confirmed = await showDialog<bool>(
                              context: context,
                              builder: (c) => AlertDialog(
                                      title: const Text('重试短语音转写？'),
                                      content: const Text(
                                          '仅重试服务端允许重试的原阶段，可能占用额度；不会自动发送问题。'),
                                      actions: [
                                        TextButton(
                                            onPressed: () =>
                                                Navigator.pop(c, false),
                                            child: const Text('取消')),
                                        FilledButton(
                                            onPressed: () =>
                                                Navigator.pop(c, true),
                                            child: const Text('确认重试'))
                                      ]));
                          if (confirmed == true && model.active) {
                            await model.action('retry');
                          }
                        },
                  child: const Text('重试原转写任务')),
            if (row != null &&
                {'blocked', 'queued', 'running'}.contains(row['status']))
              TextButton(
                  onPressed: model.busy || model.uncertain || !model.active
                      ? null
                      : () => model.action('cancel'),
                  child: const Text('取消转写任务')),
            if (model.text != null) ...[
              TextField(
                  controller: edit,
                  minLines: 4,
                  maxLines: 12,
                  maxLength: widget.maxResultLength,
                  maxLengthEnforcement: MaxLengthEnforcement.none,
                  decoration: InputDecoration(
                      labelText: '核对并编辑转写文字', errorText: editError)),
              FilledButton(
                  onPressed: model.busy || !model.active
                      ? null
                      : () async {
                          final value = edit.text.trim();
                          if (value.isNotEmpty &&
                              value.runes.length <= widget.maxResultLength) {
                            if (widget.companyField) {
                              // 字段还有第二次确认；取消须能找回原任务，不能先forget。
                              Navigator.pop(
                                  context,
                                  VoiceFieldResult(
                                      value,
                                      widget.purpose,
                                      model.requestKey,
                                      model.task?['id'] as String?));
                              return;
                            }
                            final cleared = await model.forget(consuming: true);
                            if (cleared && context.mounted && model.active) {
                              Navigator.pop(context, value);
                            }
                          } else {
                            setState(() => editError =
                                '请核对为1到${widget.maxResultLength}字后再使用；原文未截断。');
                          }
                        },
                  child: Text(
                      widget.companyField ? '使用文字，返回核对字段' : '使用文字，返回编辑问题')),
            ],
            if (model.error != null)
              Text(model.error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error)),
            if (!model.active) const Text('登录身份或服务地址已变化，请返回后重新进入。'),
            if (model.busy) const Center(child: CircularProgressIndicator()),
          ]),
        );
      });
}
