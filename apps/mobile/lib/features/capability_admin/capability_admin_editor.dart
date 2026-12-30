import 'dart:convert';

// 当前项目沿用标准 Flutter Material 入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import 'capability_admin_repository.dart';
import 'capability_session_boundary.dart';

/// 仅在路由存活期间持有正文；返回或身份切换销毁控制器，不落盘、不记录日志。
/// 创建、追加版本和编辑草稿共用填写界面，提交字段由 Repository 白名单收口。
class CapabilityDraftEditor extends StatefulWidget {
  final CapabilityKind kind;
  final CapabilityRevision? revision;
  final bool creating;
  final Future<bool> Function(Json metadata, Json content) submit;
  final String? Function() errorMessage;
  const CapabilityDraftEditor({
    super.key,
    required this.kind,
    required this.creating,
    required this.submit,
    required this.errorMessage,
    this.revision,
  });

  @override
  State<CapabilityDraftEditor> createState() => _CapabilityDraftEditorState();
}

class _CapabilityDraftEditorState extends State<CapabilityDraftEditor> {
  final form = GlobalKey<FormState>();
  final slug = TextEditingController();
  final title = TextEditingController();
  final description = TextEditingController();
  late final TextEditingController prompt, connector, tools;
  bool busy = false, refreshRequired = false;
  String? error;

  @override
  void initState() {
    super.initState();
    prompt = TextEditingController(text: widget.revision?.prompt ?? '');
    connector = TextEditingController(text: widget.revision?.connector ?? '');
    tools = TextEditingController(
        text: widget.revision == null
            ? ''
            : const JsonEncoder.withIndent('  ')
                .convert(widget.revision!.tools));
  }

  @override
  void dispose() {
    for (final controller in [
      slug,
      title,
      description,
      prompt,
      connector,
      tools
    ]) {
      controller.dispose();
    }
    super.dispose();
  }

  String? requiredText(String? value, int maximum) => value == null ||
          value.trim().isEmpty ||
          value.runes.length > maximum ||
          value.contains('\u0000')
      ? '请填写非空文字，最多 $maximum 字，不含空字符'
      : null;

  Future<void> save() async {
    if (busy || refreshRequired || !form.currentState!.validate()) return;
    Json content;
    if (widget.kind == CapabilityKind.skill) {
      content = {'plain_prompt': prompt.text};
    } else {
      dynamic parsed;
      try {
        parsed = jsonDecode(tools.text);
      } catch (_) {
        setState(() => error = '工具清单不是有效 JSON，请检查引号、逗号与方括号。');
        return;
      }
      content = {'connector_key': connector.text, 'tools': parsed};
    }
    try {
      validateCapabilityContent(widget.kind, content);
    } on FormatException catch (e) {
      setState(() => error = e.message);
      return;
    }
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final saved = await widget.submit({
        'slug': slug.text,
        'title': title.text,
        'description': description.text
      }, content);
      if (!mounted) return;
      if (saved) {
        Navigator.pop(context, true);
      } else {
        setState(() {
          refreshRequired = true;
          error = widget.errorMessage() ?? '操作未确认完成，请返回刷新后核对。';
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          refreshRequired = true;
          error = '操作未确认完成，请返回刷新后核对；未自动重投。';
        });
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Widget field(String label, TextEditingController controller,
          {int lines = 1,
          int maximum = 2000,
          String? hint,
          String? Function(String?)? validator}) =>
      Padding(
        padding: const EdgeInsets.only(bottom: 16),
        child: TextFormField(
          controller: controller,
          enabled: !busy && !refreshRequired,
          minLines: lines,
          maxLines: lines == 1 ? 1 : lines + 6,
          autocorrect: false,
          enableSuggestions: false,
          decoration: InputDecoration(
              labelText: label,
              hintText: hint,
              border: const OutlineInputBorder(),
              alignLabelWithHint: true),
          validator: validator ?? (value) => requiredText(value, maximum),
        ),
      );

  @override
  Widget build(BuildContext context) => PopScope(
        canPop: !busy,
        child: Scaffold(
          appBar: AppBar(
              title: Text(widget.creating
                  ? '新建${widget.kind.label}草稿'
                  : widget.revision == null
                      ? '新增草稿版本'
                      : '编辑草稿 v${widget.revision!.revision}')),
          body: Form(
            key: form,
            child: ListView(padding: const EdgeInsets.all(20), children: [
              if (widget.creating) ...[
                field('目录标识', slug,
                    maximum: 100,
                    hint: '小写字母开头，如 business_review',
                    validator: (value) => value != null &&
                            RegExp(r'^[a-z][a-z0-9_-]{0,99}$').hasMatch(value)
                        ? null
                        : '使用小写字母开头，后接字母、数字、下划线或短横线，最多 100 位'),
                field('名称', title, maximum: 200),
                field('用途说明', description, lines: 3),
              ],
              if (widget.kind == CapabilityKind.skill) ...[
                const Padding(
                    padding: EdgeInsets.only(bottom: 16),
                    child: Text(
                        '填写可阅读的纯文本提示词，最多 24000 字。文字不会作为脚本或模板表达式执行，也不会授予工具权限。')),
                field('纯文本提示词', prompt, lines: 10, maximum: 24000),
              ] else ...[
                const Padding(
                    padding: EdgeInsets.only(bottom: 16),
                    child: Text(
                        '仅登记受控连接器的只读工具清单。连接器标识是符号名；请勿填写地址、命令、启动参数或私密 Key。登记和审核不会连接服务或执行工具。')),
                field('连接器标识', connector,
                    maximum: 100,
                    hint: '如 approved_catalog',
                    validator: (value) => value != null &&
                            RegExp(r'^[a-z][a-z0-9_.-]{0,99}$').hasMatch(value)
                        ? null
                        : '填写小写字母开头的受控符号名，最多 100 位'),
                const Text(
                    '清单填写 1 至 20 个工具。每项仅含 name、description、read_only:true、input_schema、output_schema。输入输出为 object 架构，不允许引用。'),
                const SizedBox(height: 8),
                ExpansionTile(title: const Text('查看可复制的架构示例'), children: [
                  Padding(
                      padding: const EdgeInsets.all(12),
                      child: SelectableText(
                        const JsonEncoder.withIndent('  ').convert([
                          {
                            'name': 'list_catalog',
                            'description': '只读查询已授权目录',
                            'read_only': true,
                            'input_schema': {
                              'type': 'object',
                              'properties': <String, dynamic>{}
                            },
                            'output_schema': {
                              'type': 'object',
                              'properties': <String, dynamic>{}
                            }
                          }
                        ]),
                      )),
                ]),
                const SizedBox(height: 16),
                field('只读工具清单（JSON）', tools, lines: 12, maximum: 64000),
              ],
              if (error != null) ...[
                Text(error!,
                    style:
                        TextStyle(color: Theme.of(context).colorScheme.error)),
                const SizedBox(height: 12),
              ],
              if (refreshRequired)
                const Text('请返回列表或版本页，刷新核对持久状态后重新打开草稿。当前文本未自动保存或重投。'),
              const SizedBox(height: 12),
              FilledButton(
                  onPressed: busy || refreshRequired ? null : save,
                  child: Text(busy ? '正在保存…' : '保存草稿')),
            ]),
          ),
        ),
      );
}

Future<bool> capabilityConfirm(
        BuildContext context, String title, String description, String action,
        {Session? session}) async =>
    await showDialog<bool>(
      context: context,
      builder: (c) => CapabilitySessionBoundary(
          session: session,
          child: AlertDialog(
            title: Text(title),
            content: SingleChildScrollView(child: Text(description)),
            actions: [
              TextButton(
                  onPressed: () => Navigator.pop(c, false),
                  child: const Text('取消')),
              FilledButton(
                  onPressed: () => Navigator.pop(c, true), child: Text(action)),
            ],
          )),
    ) ??
    false;

/// 审核需逐项核对，但勾选仅记录操作者确认，不能证明外部服务实际行为只读。
/// 返回值只含 API 规定的 reason；清单不冒充服务端权限或执行许可。
Future<String?> capabilityReason(BuildContext context, String title,
        {bool reviewing = false, Session? session}) =>
    showDialog<String>(
      context: context,
      builder: (_) => CapabilitySessionBoundary(
          session: session,
          child: _ReasonDialog(title: title, reviewing: reviewing)),
    );

class _ReasonDialog extends StatefulWidget {
  final String title;
  final bool reviewing;
  const _ReasonDialog({required this.title, required this.reviewing});
  @override
  State<_ReasonDialog> createState() => _ReasonDialogState();
}

class _ReasonDialogState extends State<_ReasonDialog> {
  final form = GlobalKey<FormState>();
  final reason = TextEditingController();
  final checks = [false, false, false];
  @override
  void dispose() {
    reason.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.title),
        content: SizedBox(
            width: 520,
            child: Form(
                key: form,
                child: SingleChildScrollView(
                  child: Column(mainAxisSize: MainAxisSize.min, children: [
                    if (widget.reviewing) ...[
                      const Text(
                          '请先在版本页阅读每个工具和输入输出架构。审核只记录登记依据，不连接服务、不执行工具，也不证明外部行为只读。'),
                      for (final (index, label) in const [
                        '已核对受控连接器标识与工具用途',
                        '已核对所有工具的只读声明和输入输出架构',
                        '已核对清单未登记凭据、任意命令或连接地址',
                      ].indexed)
                        CheckboxListTile(
                            contentPadding: EdgeInsets.zero,
                            title: Text(label),
                            value: checks[index],
                            onChanged: (value) =>
                                setState(() => checks[index] = value == true)),
                    ],
                    TextFormField(
                        controller: reason,
                        minLines: 3,
                        maxLines: 6,
                        decoration: InputDecoration(
                            labelText: widget.reviewing ? '审核依据' : '原因',
                            helperText: '请勿填写私密 Key 或凭据'),
                        validator: (text) => text == null ||
                                text.trim().isEmpty ||
                                text.runes.length > 2000 ||
                                text.contains('\u0000')
                            ? '请填写 1 至 2000 字的依据或原因'
                            : null),
                  ]),
                ))),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context), child: const Text('取消')),
          FilledButton(
              onPressed: widget.reviewing && checks.contains(false)
                  ? null
                  : () {
                      if (form.currentState!.validate()) {
                        Navigator.pop(context, reason.text);
                      }
                    },
              child: const Text('确认提交')),
        ],
      );
}
