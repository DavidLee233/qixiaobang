// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/widgets.dart';
import 'matter_card.dart';
import 'matter_model.dart';
import 'matter_repository.dart';
import 'matter_source_dialog.dart';
import 'matter_widgets.dart';

/// 一次编辑只操作独立副本。使用常驻表单和稳定行键，滚动、删除中间行
/// 或展开键盘都不串写相邻字段。用户取消编辑时丢弃副本，原回执仍可查看。
class MatterEditor extends StatefulWidget {
  final MatterModel model;
  final List<MatterSource> sources;
  final VoidCallback saved;
  const MatterEditor(this.model,
      {super.key, required this.saved, this.sources = const []});

  @override
  State<MatterEditor> createState() => _MatterEditorState();
}

class _MatterEditorState extends State<MatterEditor> {
  MatterModel get model => widget.model;
  late final draft = MatterCard(model.detail?.card.toJson() ?? {})
    ..sources.addAll(widget.sources);
  late final revision = model.detail != null && model.detail!.status != 'draft';
  final form = GlobalKey<FormState>();
  bool dirty = false;
  String? warning;

  void _change(VoidCallback change) => setState(() {
        dirty = true;
        warning = null;
        change();
      });

  Future<void> _source() async {
    final choice = await showDialog<SourceChoice>(
        context: context,
        builder: (_) => MatterSourceDialog(model.repository, draft.sources));
    if (mounted && model.canEdit && choice != null) {
      _change(() {
        draft.sources.add(choice.source);
        model.sourceTitles[choice.source] = choice.title;
      });
    }
  }

  Future<void> _save() async {
    FocusScope.of(context).unfocus();
    if (!model.canEdit) return;
    final issue = draft.validate();
    if (!form.currentState!.validate() || issue != null) {
      setState(() => warning = issue);
      return;
    }
    if (revision &&
        !await confirm(context, '保存修订', '将生成新草稿，原审批保留在历史中。新版本需重新提交并获批。')) {
      return;
    }
    if (!mounted || !model.canEdit) return;
    setState(() => warning = null);
    if (await model.save(draft) && mounted) widget.saved();
  }

  Widget _field(Json row, String key, String label, {bool required = false}) {
    final limit = MatterCard.limits[key] ?? 2000;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 7),
      child: TextFormField(
        key: ValueKey((row, key)),
        initialValue: row[key] ?? '',
        enabled: model.canEdit,
        decoration:
            InputDecoration(labelText: label, hintText: required ? '必填' : null),
        minLines: 1,
        maxLines: limit == 100 ? 1 : 6,
        validator: (v) {
          final value = v?.trim() ?? '';
          if (required && value.isEmpty) return '请填写$label';
          if (value.runes.length > limit) return '最多 $limit 字';
          return null;
        },
        onChanged: (value) {
          if (!dirty) setState(() => dirty = true);
          row[key] = value;
        },
      ),
    );
  }

  Widget _remove(String name, VoidCallback remove) => IconButton(
        tooltip: '移除$name',
        icon: const Icon(Icons.delete_outline),
        onPressed: model.canEdit ? () => _change(remove) : null,
      );

  Widget _add(String label, bool allowed, VoidCallback add) =>
      OutlinedButton.icon(
        onPressed: model.canEdit && allowed ? () => _change(add) : null,
        icon: const Icon(Icons.add),
        label: Text(label),
      );

  @override
  Widget build(BuildContext context) {
    final editable = model.canEdit;
    return Scaffold(
      appBar: AppBar(
          title: Text(model.id == null && model.detail == null
              ? '新建经营事项'
              : revision
                  ? '修订决策卡'
                  : '编辑决策卡')),
      body: Form(
        key: form,
        canPop: !model.busy && !dirty && !model.retryable,
        onPopInvokedWithResult: (popped, _) async {
          if (popped || model.busy) return;
          final leave = await confirm(
              context,
              '离开编辑',
              model.retryable
                  ? '保存结果尚未确认，离开后请先查看事项列表再决定是否新建。'
                  : '未保存的修改会丢失，确定离开吗？');
          if (context.mounted && leave) Navigator.pop(context);
        },
        child: MatterBody([
          MatterSection('经营问题与目标', [
            Text(revision
                ? '修订将生成新草稿，原审批仅保留在历史中。'
                : '填写标题、问题和目标即可保存草稿，草稿仅自己可见。'),
            for (final entry in MatterCard.core.entries)
              _field(draft.text, entry.key, entry.value, required: true),
          ]),
          MatterSection('关联来源 · ${draft.sources.length}/12', [
            const Text('可选择已完成的会议、报告或情报。消息请从对话勾选带入。手填事实和出处会随卡片共享。'),
            for (final source in draft.sources)
              Row(children: [
                Expanded(child: MatterSourceLabel(source, model)),
                _remove('来源', () => draft.sources.remove(source)),
              ]),
            TextButton.icon(
                onPressed:
                    editable && draft.sources.length < 12 ? _source : null,
                icon: const Icon(Icons.add_link),
                label: const Text('添加来源')),
          ]),
          MatterSection('事实与推断', [
            const Text('请注明数据期间、口径及出处。未经核验的事实请保留待核验状态。'),
            for (final (i, fact) in draft.facts.indexed)
              Column(key: ObjectKey(fact), children: [
                const Divider(),
                Row(children: [
                  Expanded(child: Text('事实 ${i + 1}')),
                  _remove('事实 ${i + 1}', () => draft.facts.removeAt(i)),
                ]),
                _field(fact, 'statement', '事实描述', required: true),
                _field(fact, 'source', '事实出处', required: true),
                CheckboxListTile(
                    contentPadding: EdgeInsets.zero,
                    title: const Text('已核验'),
                    value: fact['verified'] == true,
                    onChanged: !editable
                        ? null
                        : (v) => _change(() => fact['verified'] = v == true)),
              ]),
            _add(
                '添加事实',
                draft.facts.length < 12,
                () => draft.facts
                    .add({'statement': '', 'source': '', 'verified': false})),
            for (final entry in MatterCard.analysis.entries)
              _field(draft.text, entry.key, entry.value),
          ]),
          MatterSection('备选方案 · ${draft.options.length}/5', [
            const Text('提交前至少列出两个不同名的方案，分别写清收益、风险和成本。'),
            for (final (i, option) in draft.options.indexed)
              Column(key: ObjectKey(option), children: [
                const Divider(),
                Row(children: [
                  Expanded(child: Text('方案 ${i + 1}')),
                  _remove('方案 ${i + 1}', () => draft.options.removeAt(i)),
                ]),
                for (final entry in MatterCard.optionFields.entries)
                  _field(option, entry.key, entry.value,
                      required: entry.key == 'name'),
              ]),
            _add(
                '添加方案',
                draft.options.length < 5,
                () => draft.options.add({
                      'id': matterKey(),
                      for (final key in MatterCard.optionFields.keys) key: '',
                    })),
          ]),
          MatterSection('建议与跟进', [
            for (final entry in MatterCard.conclusion.entries)
              _field(draft.text, entry.key, entry.value),
          ]),
          if (model.busy) const LinearProgressIndicator(),
          if (warning ?? model.error case final String message)
            MatterError(message,
                retry: model.retryable && !model.busy
                    ? () async {
                        if (await model.retry() && mounted) widget.saved();
                      }
                    : null,
                label: '按原内容重试保存'),
          if (model.stale) const Text('请返回并刷新事项后核对最新版本。'),
          FilledButton(
              onPressed: editable ? _save : null,
              child: Text(revision ? '保存为新草稿' : '保存草稿')),
        ]),
      ),
    );
  }
}
