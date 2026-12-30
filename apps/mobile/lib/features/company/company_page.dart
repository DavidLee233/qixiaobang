// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/desktop.dart';
import '../../core/resource.dart';
import '../decision/voice_input_page.dart';
import '../decision/voice_input_model.dart';
import '../decision/voice_recovery_repository.dart';
import 'company_editor_model.dart';
import 'company_editor_repository.dart';
import 'company_fields.dart';
export 'company_fields.dart' show companySteps;

/// View只管理控件和确认框；保存、版本和字段绑定由Model/Repository处理。
class CompanyWizard extends StatefulWidget {
  final Repository repository;
  final Vault vault;
  final CompanyEditorModel? model;
  final Widget Function(BuildContext, String, String)? voiceBuilder;
  final VoiceRecoveryStorage voiceRecoveryStorage;
  const CompanyWizard(
      {super.key,
      required this.repository,
      required this.vault,
      this.model,
      this.voiceBuilder,
      this.voiceRecoveryStorage = const SecureVoiceRecoveryStorage()});
  @override
  State<CompanyWizard> createState() => _WizardState();
}

class _WizardState extends State<CompanyWizard> {
  late final model = widget.model ??
      CompanyEditorModel(
          CompanyEditorRepository(widget.repository.api, widget.vault));
  final controls = <String, TextEditingController>{
    for (final group in companySteps)
      for (final key in group.keys) key: TextEditingController(),
  };
  @override
  void initState() {
    super.initState();
    model.load();
  }

  @override
  void dispose() {
    model.dispose();
    for (final c in controls.values) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> reload() async {
    final confirmed = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
                title: const Text('重新读取服务端资料？'),
                content: const Text('当前页面未保存的编辑将被服务端资料替换，本机旧草稿保留。不会自动重试保存或发布。'),
                actions: [
                  TextButton(
                      onPressed: () => Navigator.pop(c, false),
                      child: const Text('取消')),
                  FilledButton(
                      onPressed: () => Navigator.pop(c, true),
                      child: const Text('确认重新读取'))
                ]));
    if (confirmed == true && mounted && model.active) {
      await model.load(useLocal: false);
    }
  }

  Future<void> voice(String field) async {
    final ticket = model.beginVoice(field);
    if (ticket == null) return;
    final label = companyFieldLabel(field)!;
    try {
      final result = await Navigator.push<VoiceFieldResult>(
          context,
          MaterialPageRoute(
              builder: (c) =>
                  widget.voiceBuilder?.call(c, field, label) ??
                  VoiceInputPage(
                      repository: widget.repository,
                      companyField: true,
                      targetLabel: label,
                      purpose: 'company.$field',
                      maxResultLength: companyFieldLimit)));
      if (!mounted ||
          !model.active ||
          result == null ||
          result.purpose != 'company.$field' ||
          result.text.trim().isEmpty) {
        return;
      }
      final text = result.text;
      final action = await showDialog<String>(
          context: context,
          builder: (c) => AlertDialog(
                  title: Text('将语音文字填入“$label”？'),
                  scrollable: true,
                  content: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text('只回填本字段，不保存、不发布。请核对识别结果。'),
                        const SizedBox(height: 12),
                        Text(text),
                        if (ticket.original.isNotEmpty) ...[
                          const SizedBox(height: 12),
                          const Text('原字段：'),
                          Text(ticket.original)
                        ],
                      ]),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c),
                        child: const Text('取消')),
                    if (ticket.original.isNotEmpty)
                      TextButton(
                          onPressed: '${ticket.original}\n${text.trim()}'
                                      .runes
                                      .length <=
                                  companyFieldLimit
                              ? () => Navigator.pop(c, 'append')
                              : null,
                          child: const Text('追加到原文字')),
                    FilledButton(
                        onPressed: () => Navigator.pop(c, 'replace'),
                        child: Text(ticket.original.isEmpty ? '确认回填' : '替换本字段'))
                  ]));
      if (mounted && model.active && action != null) {
        if (model.applyVoice(ticket, text, append: action == 'append')) {
          final consumed = await consumeCompanyVoice(
              widget.repository.api, field, result,
              active: () => mounted && model.active,
              storage: widget.voiceRecoveryStorage);
          if (!consumed && mounted && model.active) {
            model.voiceCleanupUncertain();
          }
        }
      }
    } finally {
      model.finishVoice(ticket);
    }
  }

  Future<void> restorePosition() async {
    final pending = model.positionRecovery;
    if (pending == null || !model.canSave) return;
    final confirmed = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
                title: const Text('恢复本机岗位草稿？'),
                scrollable: true,
                content: Text(
                    '当前岗位：${model.values['position']}\n本机草稿：$pending\n仅恢复编辑，保存后才更新个人资料。'),
                actions: [
                  TextButton(
                      onPressed: () => Navigator.pop(c, false),
                      child: const Text('取消')),
                  FilledButton(
                      onPressed: () => Navigator.pop(c, true),
                      child: const Text('确认恢复岗位编辑'))
                ]));
    if (confirmed == true &&
        mounted &&
        model.canSave &&
        model.positionRecovery == pending) {
      setState(() => model.edit('position', pending));
    }
  }

  Future<void> save({bool publish = false}) async {
    if (publish) {
      final confirmed = await showDialog<bool>(
          context: context,
          builder: (c) => AlertDialog(
                  title: const Text('发布企业资料？'),
                  content: const Text(
                      '发布后企业成员及获准的决策流程可使用这些资料。您的岗位只保存到个人资料，不会写入共享档案或私人记忆。'),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c, false),
                        child: const Text('取消')),
                    FilledButton(
                        onPressed: () => Navigator.pop(c, true),
                        child: const Text('确认发布'))
                  ]));
      if (confirmed != true || !mounted || !model.active) return;
    }
    await model.save(publish: publish);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) {
        final values = model.values;
        for (final entry in controls.entries) {
          final text = values[entry.key] ?? '';
          if (entry.value.text != text) entry.value.text = text;
        }
        return Scaffold(
            appBar: AppBar(title: const Text('商业主体资料')),
            body: model.loading
                ? const Center(child: CircularProgressIndicator())
                : ListView(padding: const EdgeInsets.all(20), children: [
                    LinearProgressIndicator(value: (model.step + 1) / 4),
                    const SizedBox(height: 16),
                    Text(
                        '第 ${model.step + 1} / 4 步 · ${[
                          '基础信息',
                          '产品服务',
                          '市场客群',
                          '品牌公信'
                        ][model.step]}',
                        style: const TextStyle(fontSize: 24)),
                    const Text('草稿保存在安全存储和服务端；退出登录将清理本地草稿。'),
                    for (final e in companySteps[model.step].entries)
                      Padding(
                          padding: const EdgeInsets.symmetric(vertical: 12),
                          child: TextField(
                              controller: controls[e.key],
                              maxLines: 3,
                              enabled: model.active &&
                                  model.loaded &&
                                  !model.busy &&
                                  !model.voicePending,
                              onChanged: (text) => model.edit(e.key, text),
                              decoration: InputDecoration(
                                  labelText: e.value,
                                  suffixIcon: nativeDesktop
                                      ? null
                                      : IconButton(
                                          tooltip: '语音录入${e.value}',
                                          onPressed: model.canSave
                                              ? () => voice(e.key)
                                              : null,
                                          icon: const Icon(Icons.mic_none))))),
                    if (!model.active) const Text('登录身份或服务地址已变化，请返回重新进入。'),
                    if (model.error != null)
                      Text(model.error!,
                          style: TextStyle(
                              color: Theme.of(context).colorScheme.error)),
                    if (model.notice != null) Text(model.notice!),
                    if (model.positionRecovery != null)
                      TextButton(
                          onPressed: model.canSave ? restorePosition : null,
                          child: const Text('核对本机岗位草稿')),
                    if (model.error != null || model.uncertain)
                      TextButton(
                          onPressed:
                              model.active && !model.busy ? reload : null,
                          child: const Text('重新读取服务端资料')),
                    Row(children: [
                      TextButton(
                          onPressed: model.canSave && model.step > 0
                              ? () => model.move(model.step - 1)
                              : null,
                          child: const Text('上一步')),
                      TextButton(
                          onPressed: model.canSave ? () => save() : null,
                          child: const Text('保存草稿')),
                      const Spacer(),
                      FilledButton(
                          onPressed: !model.canSave
                              ? null
                              : () async {
                                  if (model.step < 3) {
                                    if (await model.save() && mounted) {
                                      model.move(model.step + 1);
                                    }
                                  } else {
                                    await save(publish: true);
                                  }
                                },
                          child: Text(model.step < 3 ? '下一步' : '发布资料'))
                    ]),
                  ]));
      });
}
