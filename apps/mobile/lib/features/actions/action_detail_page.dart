// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../matters/matter_widgets.dart';
import 'action_form.dart';
import 'action_model.dart';
import 'action_repository.dart';
import 'actions_page.dart';
import 'evidence_widgets.dart';
import 'review_page.dart';

class ActionDetailPage extends StatefulWidget {
  final ActionRepository repository;
  final String? id;
  final ActionOrigin? origin;
  const ActionDetailPage.dispatch(this.repository, ActionOrigin source,
      {super.key})
      : origin = source,
        id = null;
  const ActionDetailPage.existing(this.repository, String actionId, {super.key})
      : id = actionId,
        origin = null;

  @override
  State<ActionDetailPage> createState() => _ActionDetailPageState();
}

class _ActionDetailPageState extends State<ActionDetailPage>
    with WidgetsBindingObserver {
  late final model = widget.origin == null
      ? ActionModel.existing(widget.repository, widget.id!)
      : ActionModel.dispatch(widget.repository, widget.origin!);
  ({int version, String operation})? editing;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model.load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed ||
        ModalRoute.of(context)?.isCurrent != true) {
      return;
    }
    if (!model.active) {
      setState(() => editing = null);
    } else if (!model.creating && _operation == null && !model.retryable) {
      model.load();
    }
  }

  String? get _operation {
    final form = editing;
    final item = model.detail;
    if (item == null ||
        form == null ||
        form.version != item.version ||
        !item.operations.contains(form.operation)) {
      return null;
    }
    return form.operation;
  }

  Future<void> _edit(ActionDetail item, String? op) async {
    if (!model.ready || item != model.detail) return;
    if (op == 'reassign' && !await model.loadReplacements()) return;
    if (!mounted || !model.ready || item != model.detail) return;
    setState(() {
      model.error = null;
      editing = op == null ? null : (version: item.version, operation: op);
    });
  }

  Widget _dispatch() {
    if (model.people.isNotEmpty) return ActionForm(model, 'create');
    if (model.busy) return const LinearProgressIndicator();
    return MatterSection('派发行动', [
      MatterError(model.error ?? '暂无可选的在职成员',
          retry: model.conflict ? null : model.load),
      if (model.conflict) ...[
        const Text('请返回事项刷新决策版本，或先查看是否已有相同行动。'),
        TextButton(
            onPressed: () => Navigator.pushReplacement(
                context,
                MaterialPageRoute<void>(
                    builder: (_) => ActionsPage(widget.repository,
                        matterId: widget.origin!.id))),
            child: const Text('查看关联行动')),
      ],
    ]);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (_, __) {
        if (!model.active) {
          return Scaffold(
              appBar: AppBar(),
              body: const Center(child: Text('登录已变化，请重新打开行动中心')));
        }
        final item = model.detail;
        final op = _operation;
        return PopScope(
            canPop: !model.busy || !model.retryable,
            child: Scaffold(
              appBar: AppBar(
                  title: Text(model.creating ? '转为行动' : '行动详情'),
                  actions: [
                    if (!model.creating && op == null)
                      IconButton(
                          tooltip: '刷新行动',
                          onPressed: model.busy ? null : model.load,
                          icon: const Icon(Icons.refresh)),
                  ]),
              body: MatterBody([
                if (model.creating)
                  _dispatch()
                else if (item == null) ...[
                  if (model.busy)
                    const LinearProgressIndicator()
                  else
                    MatterError(model.error ?? '行动不可用', retry: model.load),
                ] else ...[
                  ActionHeading(item),
                  const SizedBox(height: 12),
                  if (item.canReview)
                    MatterSection('验收已完成', [
                      const Text('对照批准时的目标和实际结果，判断经营指标是否达成。'),
                      const SizedBox(height: 10),
                      Align(
                          alignment: Alignment.centerLeft,
                          child: FilledButton.icon(
                            onPressed: () async {
                              if (!model.active) return;
                              await Navigator.push(
                                  context,
                                  MaterialPageRoute<void>(
                                    builder: (_) => ReviewPage.action(
                                        widget.repository, item),
                                  ));
                              // 返回时重新核验派发资格，避免仍显示已失权的操作入口。
                              if (mounted) await model.load();
                            },
                            icon: const Icon(Icons.insights_outlined),
                            label: const Text('经营复盘'),
                          )),
                    ]),
                  MatterSection('验收标准', [
                    Text(item.criteria),
                    if (item.evidence case final evidence?) ...[
                      const Divider(height: 24),
                      const Text('最近一次完成凭证',
                          style: TextStyle(fontWeight: FontWeight.w600)),
                      Text(evidence),
                    ],
                  ]),
                  if (op != null)
                    ActionForm(model, op,
                        key: ValueKey(editing), close: () => _edit(item, null))
                  else ...[
                    if (model.busy) const LinearProgressIndicator(),
                    if (model.error case final message?) MatterError(message),
                    Wrap(spacing: 8, runSpacing: 8, children: [
                      for (final (index, operation) in item.operations.indexed)
                        if (index == 0 &&
                            !{'cancel', 'extend'}.contains(operation))
                          FilledButton(
                              onPressed: model.ready
                                  ? () => _edit(item, operation)
                                  : null,
                              child: Text(actionOperations[operation]!))
                        else
                          OutlinedButton(
                              onPressed: model.ready
                                  ? () => _edit(item, operation)
                                  : null,
                              child: Text(actionOperations[operation]!)),
                    ]),
                  ],
                  const SizedBox(height: 14),
                  MatterSection('行动信息', [
                    Text(
                        '派发人　${item.dispatcher ? '本人' : memberNumber(item.dispatcherId)}'),
                    Text('事项编号　${memberNumber(item.origin.id)}'),
                    Text('批准版本　v${item.origin.version}'),
                    Text('行动版本　v${item.version}'),
                  ]),
                  MatterSection('执行记录', [
                    for (final row in item.history) ...[
                      Text(
                          'v${row['version']} · ${actionOperations[row['operation']] ?? '更新'}',
                          style: Theme.of(context).textTheme.titleMedium),
                      Text(
                          '${memberNumber(row['actor_id'])}　${localTime(DateTime.parse(row['at']))}'),
                      Text(
                          '${actionStates[row['status']] ?? '未知状态'} · ${row['progress']}% · 截止 ${row['due_date']}'),
                      Text(row['note']),
                      if (row
                          case {
                            'operation': 'reassign',
                            'previous_assignee_id': String before,
                            'new_assignee_id': String after
                          })
                        Text(
                            '负责人　${memberNumber(before)} → ${memberNumber(after)}'),
                      if (row['operation'] == 'submit' &&
                          row['evidence'] != null)
                        Text('凭证　${row['evidence']}'),
                      if (item.attachment(row) case final file?)
                        EvidenceTile(widget.repository, item.id, file,
                            model.checkSession,
                            key: ValueKey((item.id, file.version))),
                      const Divider(height: 22),
                    ],
                  ]),
                ],
              ]),
            ));
      });
}
