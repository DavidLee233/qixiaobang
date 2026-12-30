// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/widgets.dart';
import '../actions/actions_page.dart';
import '../actions/action_detail_page.dart';
import 'matter_card.dart';
import 'matter_dialogs.dart';
import 'matter_editor.dart';
import 'matter_model.dart';
import 'matter_reading.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';
import 'summary_page.dart';

class MatterDetailPage extends StatefulWidget {
  final MatterRepository repository;
  final String? id;
  final int? version;
  final List<MatterSource> sources;
  const MatterDetailPage(this.repository,
      {super.key, this.id, this.version, this.sources = const []});

  @override
  State<MatterDetailPage> createState() => _MatterDetailPageState();
}

class _MatterDetailPageState extends State<MatterDetailPage>
    with WidgetsBindingObserver {
  late final model =
      MatterModel(widget.repository, id: widget.id, snapshot: widget.version);
  late bool creating = widget.id == null;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    if (!creating) model.load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // 尤其是审批人，回到前台时原作者可能已撤回或修订。弹窗、编辑器和
    // 结果未知的操作必须保留原版本，写入时由服务端比较版本并重新授权。
    if (state == AppLifecycleState.resumed &&
        !creating &&
        !model.retryable &&
        ModalRoute.of(context)?.isCurrent == true) {
      model.load();
    }
  }

  Future<void> _actions({bool dispatch = false}) async {
    final origin = model.dispatchOrigin;
    if (!model.writable || (dispatch && origin == null)) return;
    final service = widget.repository.actions;
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (_) => dispatch
              ? ActionDetailPage.dispatch(service, origin!)
              : ActionsPage(service, matterId: model.id),
        ));
    if (mounted) await model.load();
  }

  Future<void> _edit() async {
    if (!model.canEdit) return;
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (c) => ListenableBuilder(
              listenable: model,
              builder: (_, __) => !model.active
                  ? const Scaffold(body: Center(child: Text('登录已变化')))
                  : MatterEditor(model, saved: () => Navigator.pop(c))),
        ));
    if (mounted && model.stale) await model.load();
  }

  Future<void> _history(int version) async {
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => MatterDetailPage(widget.repository,
                id: model.id, version: version)));
    if (mounted) await model.load();
  }

  Future<void> _submit(MatterDetail item) async {
    final id = await showDialog<String>(
        context: context,
        builder: (_) => SubmitDialog(widget.repository, item));
    if (mounted && id != null && identical(item, model.detail)) {
      await model.submit(id, confirmed: true);
    }
  }

  Future<void> _decide(MatterDetail item) async {
    final decision = await showDialog<Decision>(
        context: context, builder: (_) => DecideDialog(item));
    if (mounted && decision != null && identical(item, model.detail)) {
      await model.decide(decision.outcome, decision.reason,
          optionId: decision.optionId, confirmed: true);
    }
  }

  Future<void> _withdraw(MatterDetail item) async {
    final confirmed =
        await confirm(context, '撤回审批', '撤回后恢复为仅本人可见的草稿，原审批人将无法查看。');
    if (mounted && confirmed && identical(item, model.detail)) {
      await model.withdraw();
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (_, __) {
        if (!model.active) {
          return Scaffold(
              appBar: AppBar(),
              body: const Center(child: Text('登录已变化，请重新打开经营事项')));
        }
        if (creating) {
          return MatterEditor(model,
              sources: widget.sources,
              saved: () => setState(() => creating = false));
        }
        final item = model.detail;
        final snapshot = widget.version != null;
        final warning =
            model.canSubmit ? item!.card.validate(submit: true) : null;
        return PopScope(
            canPop: !model.busy || item == null,
            child: Scaffold(
              appBar: AppBar(
                  title: Text(snapshot ? '历史版本 v${widget.version}' : '事项详情'),
                  actions: [
                    IconButton(
                        tooltip: '刷新事项',
                        onPressed: model.busy ? null : model.load,
                        icon: const Icon(Icons.refresh)),
                  ]),
              body: MatterBody([
                if (model.busy) const LinearProgressIndicator(),
                if (model.error case final message?)
                  MatterError(message,
                      retry: model.retryable
                          ? model.retry
                          : item == null
                              ? model.load
                              : null,
                      label: model.retryable ? '按原请求重试' : '刷新事项'),
                if (item != null) ...[
                  MatterHeading(item, snapshot: snapshot),
                  const SizedBox(height: 8),
                  SelectableText('事项编号　${item.id}',
                      style: Theme.of(context).textTheme.bodySmall),
                  const SizedBox(height: 10),
                  if (warning != null) Text('提交前还需完善　$warning'),
                  Wrap(spacing: 10, runSpacing: 6, children: [
                    if (model.dispatchOrigin != null)
                      FilledButton.icon(
                          onPressed: () => _actions(dispatch: true),
                          icon: const Icon(Icons.add_task),
                          label: const Text('转为行动')),
                    if (model.dispatchOrigin case final origin?)
                      OutlinedButton.icon(
                          onPressed: () async {
                            if (model.dispatchOrigin != origin) return;
                            await Navigator.push(
                                context,
                                MaterialPageRoute<void>(
                                    builder: (_) => SummaryPage(
                                        widget.repository, origin)));
                            if (mounted) await model.load();
                          },
                          icon: const Icon(Icons.assessment_outlined),
                          label: const Text('综合复盘')),
                    if (model.writable)
                      TextButton(
                          onPressed: _actions, child: const Text('关联行动')),
                    if (model.canEdit)
                      OutlinedButton(
                          onPressed: _edit,
                          child:
                              Text(item.status == 'draft' ? '编辑卡片' : '修订为草稿')),
                    if (model.canSubmit)
                      FilledButton(
                          onPressed:
                              warning == null ? () => _submit(item) : null,
                          child: const Text('提交审批')),
                    if (model.canWithdraw)
                      OutlinedButton(
                          onPressed: () => _withdraw(item),
                          child: const Text('撤回审批')),
                    if (model.canDecide)
                      FilledButton(
                          onPressed: () => _decide(item),
                          child: const Text('审批决策卡')),
                  ]),
                  const SizedBox(height: 14),
                  MatterReading(item,
                      model: model,
                      onVersion: snapshot || !model.writable ? null : _history),
                ],
              ]),
            ));
      });
}
