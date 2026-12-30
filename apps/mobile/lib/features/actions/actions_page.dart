// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/resource.dart';
import '../matters/matter_widgets.dart';
import 'action_detail_page.dart';
import 'action_repository.dart';

void openActions(BuildContext context, Repository repository) {
  final service = ActionRepository(repository);
  Navigator.push(
      context, MaterialPageRoute<void>(builder: (_) => ActionsPage(service)));
}

class ActionsPage extends StatefulWidget {
  final ActionRepository repository;
  final String? matterId;
  const ActionsPage(this.repository, {super.key, this.matterId});
  @override
  State<ActionsPage> createState() => _ActionsPageState();
}

class _ActionsPageState extends State<ActionsPage> with WidgetsBindingObserver {
  String? status, deadline;
  int page = 1;
  Future<ActionBatch>? result;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void didUpdateWidget(ActionsPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.repository != widget.repository ||
        oldWidget.matterId != widget.matterId) {
      page = 1;
      status = null;
      deadline = null;
      result = null;
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed &&
        ModalRoute.of(context)?.isCurrent == true) {
      _load(page);
    }
  }

  Future<ActionBatch>? _query() {
    // 刷新时先丢弃旧请求，在构建列表、挂接错误处理时才发起新查询。
    // 换号后子路由返回或应用恢复都不能以新身份重查旧事项。
    if (!widget.repository.active) return result = null;
    return result ??= widget.repository.list(page,
        status: status, matterId: widget.matterId, deadline: deadline);
  }

  void _load(int next) => setState(() {
        page = next;
        result = null;
      });

  Future<void> _open(String id) async {
    if (!widget.repository.active) {
      _load(page);
      return;
    }
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => ActionDetailPage.existing(widget.repository, id)));
    if (mounted) _load(page);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
            title: Text(widget.matterId == null ? '行动中心' : '关联行动'),
            actions: [
              IconButton(
                  tooltip: '刷新行动',
                  onPressed: () => _load(page),
                  icon: const Icon(Icons.refresh)),
            ]),
        body: FutureBuilder<ActionBatch>(
            key: ObjectKey(widget.repository),
            future: _query(),
            builder: (_, snapshot) {
              if (!widget.repository.active) {
                return const Center(child: Text('登录已变化，请重新打开行动中心'));
              }
              final batch = snapshot.connectionState == ConnectionState.done
                  ? snapshot.data
                  : null;
              return MatterBody([
                Text(widget.matterId == null ? '我负责或派发的行动' : '此事项各版本中我负责或派发的行动',
                    style: Theme.of(context).textTheme.titleLarge),
                if (widget.repository.myNumber case final number?) ...[
                  const SizedBox(height: 6),
                  SelectableText('我的成员编号　$number'),
                ],
                const SizedBox(height: 12),
                Wrap(spacing: 8, runSpacing: 4, children: [
                  for (final entry in {'': '全部', ...actionStates}.entries)
                    ChoiceChip(
                        label: Text(entry.value),
                        selected: (status ?? '') == entry.key,
                        onSelected: (_) {
                          status = entry.key.isEmpty ? null : entry.key;
                          _load(1);
                        }),
                ]),
                const SizedBox(height: 8),
                Wrap(spacing: 8, runSpacing: 4, children: [
                  for (final entry in const {
                    '': '不限截止日',
                    'attention': '需关注',
                    'overdue': '逾期',
                    'today': '今天到期',
                    'upcoming': '明天到期',
                  }.entries)
                    ChoiceChip(
                      label: Text(entry.value),
                      selected: (deadline ?? '') == entry.key,
                      onSelected: (_) {
                        deadline = entry.key.isEmpty ? null : entry.key;
                        _load(1);
                      },
                    ),
                ]),
                if (deadline == 'attention')
                  const Text('显示已逾期、今天和明天到期的未结束行动，按截止日从早到晚排列。'),
                const SizedBox(height: 16),
                // 更换筛选后不展示前一页的快照，迟到响应由 FutureBuilder 丢弃。
                if (snapshot.connectionState != ConnectionState.done)
                  const LinearProgressIndicator()
                else if (batch == null)
                  MatterError(readError(snapshot.error),
                      retry: () => _load(page))
                else ...[
                  if (batch.items.isEmpty)
                    MatterSection('暂无符合条件的行动', [
                      if (status == null &&
                          deadline == null &&
                          widget.matterId == null)
                        const Text('在经营事项中打开已批准的决策卡，由批准人选择「转为行动」派发。'),
                    ]),
                  for (final item in batch.items)
                    Card(
                        color: Colors.white,
                        margin: const EdgeInsets.only(bottom: 12),
                        child: InkWell(
                            onTap: () => _open(item.id),
                            child: Padding(
                                padding: const EdgeInsets.all(16),
                                child: Row(children: [
                                  Expanded(child: ActionHeading(item)),
                                  const Icon(Icons.chevron_right),
                                ])))),
                  Wrap(
                      alignment: WrapAlignment.center,
                      crossAxisAlignment: WrapCrossAlignment.center,
                      children: [
                        TextButton(
                            onPressed: batch.page > 1
                                ? () => _load(batch.page - 1)
                                : null,
                            child: const Text('上一页')),
                        Text('第 ${batch.page} 页 · 共 ${batch.total} 项'),
                        TextButton(
                            onPressed: batch.page * batch.size < batch.total
                                ? () => _load(batch.page + 1)
                                : null,
                            child: const Text('下一页')),
                      ]),
                ],
              ]);
            }),
      );
}

class ActionHeading extends StatelessWidget {
  final ActionSummary item;
  const ActionHeading(this.item, {super.key});

  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Wrap(spacing: 12, runSpacing: 4, children: [
          Text(actionStates[item.status] ?? '状态待核对',
              style: const TextStyle(
                  fontWeight: FontWeight.w600, color: PhoneColors.action)),
          Text([if (item.assignee) '我负责', if (item.dispatcher) '我派发']
              .join(' · ')),
          if (item.overdue)
            Text(item.overdueDays > 0 ? '已逾期 ${item.overdueDays} 天' : '已逾期',
                style: const TextStyle(color: PhoneColors.danger)),
          if (!item.assigneeActive)
            const Text('负责人已离职', style: TextStyle(color: PhoneColors.danger)),
        ]),
        const SizedBox(height: 6),
        Text(item.title, style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 6),
        Text('负责人　${item.assigneeLabel}'),
        Text('截止日　${item.dueDate}（北京）'),
        Row(children: [
          Expanded(
              child: LinearProgressIndicator(
                  value: item.progress / 100,
                  minHeight: 6,
                  borderRadius: BorderRadius.circular(3))),
          const SizedBox(width: 12),
          Text('${item.progress}%'),
        ]),
        Text('决策 v${item.origin.version} · 更新于 ${localTime(item.updated)}',
            style: Theme.of(context).textTheme.bodySmall),
      ]);
}
