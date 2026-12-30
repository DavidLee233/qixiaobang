// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../matters/matter_widgets.dart';
import 'action_evidence.dart';
import 'action_model.dart';
import 'action_repository.dart';
import 'evidence_widgets.dart';

/// 派发与执行共用一份表单。父页面按操作及数据版本重新建表，切换操作
/// 不沿用上一次进度、凭证或确认。输入只在本页内存中保留。
class ActionForm extends StatefulWidget {
  final ActionModel model;
  final String operation;
  final VoidCallback? close;
  const ActionForm(this.model, this.operation, {super.key, this.close});

  @override
  State<ActionForm> createState() => _ActionFormState();
}

class _ActionFormState extends State<ActionForm> {
  final due = TextEditingController();
  String title = '', criteria = '', note = '', evidence = '', progress = '';
  String? assignee;
  EvidenceDocument? attachment;
  bool confirmed = false;
  ActionModel get model => widget.model;
  String get op => widget.operation;

  @override
  void dispose() {
    due.dispose();
    super.dispose();
  }

  void _changed() {
    // 确认后再改正文、负责人或日期，必须对实际发出的新内容重新确认。
    if (confirmed) setState(() => confirmed = false);
  }

  Future<void> _date() async {
    final min = earliestDue(model.detail?.dueDate);
    final first = DateTime(min.year, min.month, min.day);
    final day = await showDatePicker(
        context: context,
        firstDate: first,
        lastDate: DateTime(9999, 12, 31),
        initialDate: validDue(due.text, min) ? DateTime.parse(due.text) : first,
        helpText: '选择截止日期（北京时间）',
        cancelText: '取消',
        confirmText: '确定',
        fieldLabelText: '截止日期');
    if (day != null && mounted && model.ready) {
      _changed();
      due.text = dateText(day);
    }
  }

  Future<void> _chooseFile() async {
    if (!model.ready) {
      model.checkSession();
      return;
    }
    FocusScope.of(context).unfocus();
    final file = await showDialog<EvidenceDocument>(
        context: context, builder: (_) => EvidencePicker(model.repository));
    if (!mounted) return;
    model.checkSession();
    if (file != null && model.ready) _replace(file);
  }

  void _replace(EvidenceDocument? file) => setState(() {
        attachment = file;
        confirmed = false;
        model.error = null;
      });

  Future<void> _send() async {
    FocusScope.of(context).unfocus();
    if (!model.ready) return;
    if (op == 'create') {
      await model.dispatch(
          title: title,
          assigneeId: assignee ?? '',
          criteria: criteria,
          dueDate: due.text.trim(),
          confirmed: confirmed);
    } else {
      final ok = await model.event(op,
          version: model.detail!.version,
          assigneeId: assignee,
          attachment: attachment,
          note: note,
          progress: int.tryParse(progress.trim(), radix: 10),
          evidence: evidence,
          dueDate: due.text.trim(),
          confirmed: confirmed);
      if (!ok && mounted && model.ready && confirmed) _changed();
    }
  }

  Widget _input(String label, ValueChanged<String> update,
          {int limit = 2000, bool numeric = false}) =>
      Padding(
          padding: const EdgeInsets.only(bottom: 14),
          child: TextField(
            enabled: model.ready,
            maxLines: numeric || limit == 100 ? 1 : 5,
            minLines: numeric || limit == 100 ? 1 : 2,
            keyboardType: numeric ? TextInputType.number : null,
            decoration: InputDecoration(
                labelText: label, suffixText: numeric ? '%' : null),
            // 超过范围应明确报错，避免将输入的 100 截断为 10 后提交。
            maxLength: numeric ? null : limit,
            onChanged: (value) {
              _changed();
              update(value);
            },
          ));

  @override
  Widget build(BuildContext context) {
    final create = op == 'create';
    final requires = create || confirmedEvents.contains(op);
    final label = actionOperations[op]!;
    return MatterSection(label, [
      if (create) ...[
        Text('依据已批准的决策 v${model.origin!.version}'),
        const Text('负责人将看到行动标题、验收标准和后续记录。请只填写执行所需信息。'),
        const SizedBox(height: 14),
        _input('行动标题', (v) => title = v, limit: 100),
      ],
      if (op == 'reassign') ...[
        Text(
            '当前负责人：${model.detail!.assigneeLabel}。转派保留进度和截止日，新负责人可读历史文字，不继承前任附件权限。'),
        if (model.detail!.status == 'pending_review')
          const Text('转派后回到进行中，新负责人须重新提交验收。'),
        const SizedBox(height: 14),
      ],
      if (create || op == 'reassign') ...[
        DropdownButtonFormField<String>(
            decoration: InputDecoration(labelText: create ? '负责人' : '新负责人'),
            isExpanded: true,
            itemHeight: null,
            items: [
              for (final person in model.people)
                DropdownMenuItem(
                    value: person.id,
                    child: Text('${person.label}${person.self ? '（本人）' : ''}'))
            ],
            onChanged: !model.ready
                ? null
                : (id) {
                    _changed();
                    assignee = id;
                  }),
        const SizedBox(height: 14),
      ],
      if (create || op == 'extend')
        Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: TextField(
              controller: due,
              enabled: model.ready,
              keyboardType: TextInputType.datetime,
              decoration: InputDecoration(
                  labelText: create ? '截止日期' : '新截止日期',
                  hintText: 'YYYY-MM-DD',
                  helperText:
                      '北京时间，最早 ${dateText(earliestDue(model.detail?.dueDate))}',
                  helperMaxLines: 2,
                  suffixIcon: IconButton(
                      tooltip: '选择日期',
                      onPressed: model.ready ? _date : null,
                      icon: const Icon(Icons.calendar_month_outlined))),
              onChanged: (_) => _changed(),
            )),
      if (create)
        _input('验收标准', (v) => criteria = v)
      else ...[
        if (op == 'progress')
          _input('当前进度（1 至 99）', (v) => progress = v, numeric: true),
        if (op == 'submit') ...[
          _input('完成凭证', (v) => evidence = v),
          const Text('文字凭证必填，可另附一份本人文档（≤10 MiB）。派发人可查看并下载附件，删除原文件后将无法下载。'),
          if (attachment case final file?)
            Text('${file.name} · ${evidenceSize(file.size)}'),
          Wrap(children: [
            TextButton.icon(
                onPressed: model.ready ? _chooseFile : null,
                icon: const Icon(Icons.attach_file),
                label: Text(attachment == null ? '选择附件' : '更换附件')),
            if (attachment != null)
              TextButton(
                  onPressed: model.ready ? () => _replace(null) : null,
                  child: const Text('移除附件')),
          ]),
          const SizedBox(height: 10),
        ],
        _input('操作说明', (v) => note = v),
      ],
      if (requires)
        CheckboxListTile(
            contentPadding: EdgeInsets.zero,
            controlAffinity: ListTileControlAffinity.leading,
            title: Text(switch (op) {
              'create' => '我确认将此行动派发给所选负责人',
              'accept' => '已核对完成凭证，确认验收并结束行动',
              'return' => '确认退回负责人继续执行',
              'reassign' => '确认将行动转派给所选新负责人',
              'cancel' => '确认取消行动，取消后无法继续执行',
              'submit' => '确认提交凭证，等待派发人验收',
              _ => '确认延期至所填日期',
            }),
            value: confirmed,
            onChanged: model.ready
                ? (v) => setState(() => confirmed = v == true)
                : null),
      if (model.error case final message?) MatterError(message),
      if (model.busy) const LinearProgressIndicator(),
      if (model.retryable)
        FilledButton(
            onPressed: model.busy ? null : model.retry,
            child: const Text('按原请求重试'))
      else
        Wrap(
            alignment: WrapAlignment.end,
            spacing: 8,
            runSpacing: 8,
            children: [
              if (widget.close != null)
                TextButton(
                    onPressed: model.ready ? widget.close : null,
                    child: const Text('放弃填写')),
              FilledButton(
                  onPressed:
                      !model.ready || (requires && !confirmed) ? null : _send,
                  child: Text(requires ? '确认$label' : label)),
            ]),
    ]);
  }
}
