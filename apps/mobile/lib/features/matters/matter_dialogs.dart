// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'matter_card.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';

/// 候选列表仅在发起提交时读取，不默认选择本人或第一项。弹窗展示服务端
/// 脱敏标签，确定后仅回传 approver_id。服务端在提交事务中再次核验资格。
class SubmitDialog extends StatefulWidget {
  final MatterRepository repository;
  final MatterDetail detail;
  const SubmitDialog(this.repository, this.detail, {super.key});

  @override
  State<SubmitDialog> createState() => _SubmitDialogState();
}

class _SubmitDialogState extends State<SubmitDialog> {
  late Future<List<Approver>> people = widget.repository.approvers();
  String? selected;
  bool accepted = false;

  @override
  Widget build(BuildContext context) => AlertDialog(
        scrollable: true,
        title: const Text('提交审批'),
        content: SizedBox(
            width: 460,
            child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text('${widget.detail.title} · v${widget.detail.version}'),
                  const SizedBox(height: 14),
                  FutureBuilder<List<Approver>>(
                      future: people,
                      builder: (_, snapshot) {
                        if (snapshot.connectionState != ConnectionState.done) {
                          return const LinearProgressIndicator();
                        }
                        if (snapshot.hasError) {
                          return MatterError(readError(snapshot.error),
                              retry: () => setState(() =>
                                  people = widget.repository.approvers()));
                        }
                        if (snapshot.data!.isEmpty) {
                          return const Text('暂无可选的在职企业管理员，请稍后再试。');
                        }
                        return DropdownButtonFormField<String>(
                          decoration: const InputDecoration(labelText: '指定审批人'),
                          isExpanded: true,
                          itemHeight: null,
                          items: [
                            for (final person in snapshot.data!)
                              DropdownMenuItem(
                                  value: person.id,
                                  child: Text(
                                      '${person.label}${person.self ? '（本人）' : ''}'))
                          ],
                          onChanged: (value) =>
                              setState(() => selected = value),
                        );
                      }),
                  CheckboxListTile(
                      contentPadding: EdgeInsets.zero,
                      controlAffinity: ListTileControlAffinity.leading,
                      value: accepted,
                      onChanged: (v) => setState(() => accepted = v == true),
                      title: const Text('我确认向指定审批人共享填入的整张决策卡'),
                      subtitle:
                          const Text('包括手填的事实、出处和方案。不共享原始私聊或文件，关联来源编号仅本人可见。')),
                ])),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context), child: const Text('取消')),
          FilledButton(
              onPressed: !accepted || selected == null
                  ? null
                  : () => Navigator.pop(context, selected),
              child: const Text('确认提交')),
        ],
      );
}

typedef Decision = ({String outcome, String reason, String? optionId});

/// 采纳必须由审批人显式选中该版本的方案，建议不会自动成为决定。
/// 切换到其他结果立即清空选择，避免残留的方案编号被一并提交。
class DecideDialog extends StatefulWidget {
  final MatterDetail detail;
  const DecideDialog(this.detail, {super.key});

  @override
  State<DecideDialog> createState() => _DecideDialogState();
}

class _DecideDialogState extends State<DecideDialog> {
  String? outcome, optionId;
  String reason = '';

  @override
  Widget build(BuildContext context) {
    final approving = outcome == 'approved';
    final valid = outcome != null &&
        (!approving || optionId != null) &&
        reason.trim().isNotEmpty &&
        reason.trim().runes.length <= 2000;
    return AlertDialog(
      scrollable: true,
      title: const Text('审批决策卡'),
      content: SizedBox(
          width: 460,
          child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text('${widget.detail.title} · v${widget.detail.version}'),
                const SizedBox(height: 14),
                Wrap(spacing: 6, runSpacing: 6, children: [
                  for (final entry in outcomes.entries)
                    ChoiceChip(
                        label: Text(entry.value),
                        selected: outcome == entry.key,
                        onSelected: (_) => setState(() {
                              outcome = entry.key;
                              if (outcome != 'approved') optionId = null;
                            })),
                ]),
                if (approving) ...[
                  const SizedBox(height: 14),
                  DropdownButtonFormField<String>(
                    isExpanded: true,
                    itemHeight: null,
                    decoration: const InputDecoration(labelText: '批准方案'),
                    items: [
                      for (final option in widget.detail.card.options)
                        DropdownMenuItem<String>(
                            value: option['id'], child: Text(option['name']))
                    ],
                    onChanged: (v) => setState(() => optionId = v),
                  ),
                ],
                const SizedBox(height: 14),
                TextField(
                    minLines: 2,
                    maxLines: 6,
                    maxLength: 2000,
                    decoration: const InputDecoration(labelText: '审批理由'),
                    onChanged: (v) => setState(() => reason = v)),
                if (approving && optionId != null)
                  Text('确认批准「${widget.detail.card.optionName(optionId)}」'),
              ])),
      actions: [
        TextButton(
            onPressed: () => Navigator.pop(context), child: const Text('取消')),
        FilledButton(
            onPressed: !valid
                ? null
                : () => Navigator.pop<Decision>(context, (
                      outcome: outcome!,
                      reason: reason.trim(),
                      optionId: optionId
                    )),
            child: Text('确认${outcomes[outcome] ?? '审批'}')),
      ],
    );
  }
}
