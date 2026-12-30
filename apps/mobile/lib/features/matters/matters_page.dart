// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import 'matter_card.dart';
import 'matter_detail_page.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';

void openMatters(BuildContext context, Repository repository,
    {MatterSource? source}) {
  final service = MatterRepository(repository);
  Navigator.push(
      context,
      MaterialPageRoute<void>(
          builder: (_) => MattersPage(service, source: source)));
}

/// 用户从对话明确转入，草稿只带来源定位，不复制消息内容。不自动创建、
/// 不自动提审，保存后留在最新详情，可直接核对整张卡。
void createMatter(
    BuildContext context, Repository repository, List<MatterSource> sources) {
  final service = MatterRepository(repository);
  Navigator.push(
      context,
      MaterialPageRoute<void>(
          builder: (_) => MatterDetailPage(service, sources: sources)));
}

class MattersPage extends StatefulWidget {
  final MatterRepository repository;
  final MatterSource? source;
  const MattersPage(this.repository, {super.key, this.source});

  @override
  State<MattersPage> createState() => _MattersPageState();
}

class _MattersPageState extends State<MattersPage> {
  late MatterSource? source = widget.source;
  int page = 1;
  late Future<MatterBatch> result =
      widget.repository.list(page, source: source);

  void _load(int next) => setState(() {
        page = next;
        result = widget.repository.list(page, source: source);
      });

  Future<void> _open([String? id]) async {
    if (!widget.repository.active) return;
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => MatterDetailPage(widget.repository,
                id: id, sources: [if (id == null && source != null) source!])));
    // 返回后重读本人授权列表。新建回到首页，撤回、修订或失权不沿用旧摘要。
    if (mounted) _load(id == null ? 1 : page);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('经营事项'), actions: [
          IconButton(
              tooltip: '刷新事项',
              onPressed: () => _load(page),
              icon: const Icon(Icons.refresh)),
        ]),
        body: FutureBuilder<MatterBatch>(
          future: result,
          builder: (_, snapshot) {
            if (!widget.repository.active) {
              return const Center(child: Text('登录已变化，请重新打开经营事项'));
            }
            final batch = snapshot.connectionState == ConnectionState.done
                ? snapshot.data
                : null;
            return MatterBody([
              Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  runSpacing: 10,
                  children: [
                    Text(source == null ? '我发起和参与的事项' : '这条消息的关联事项',
                        style: Theme.of(context).textTheme.titleLarge),
                    FilledButton.icon(
                        onPressed: () => _open(),
                        icon: const Icon(Icons.add),
                        label: const Text('新建事项')),
                  ]),
              if (source != null)
                Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton(
                        onPressed: () {
                          source = null;
                          _load(1);
                        },
                        child: const Text('查看全部事项'))),
              const SizedBox(height: 16),
              if (snapshot.connectionState != ConnectionState.done)
                const LinearProgressIndicator()
              else if (batch == null)
                MatterError(readError(snapshot.error), retry: () => _load(page))
              else ...[
                if (batch.items.isEmpty)
                  const MatterSection(
                      '暂无事项', [Text('可新建决策卡，也可以在对话中勾选本人消息后转为经营事项。')]),
                for (final item in batch.items)
                  Card(
                      color: Colors.white,
                      margin: const EdgeInsets.only(bottom: 10),
                      child: InkWell(
                          onTap: () => _open(item.id),
                          child: Padding(
                              padding: const EdgeInsets.all(16),
                              child: Row(children: [
                                Expanded(child: MatterHeading(item)),
                                const Icon(Icons.chevron_right),
                              ])))),
                Wrap(
                    alignment: WrapAlignment.center,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    spacing: 8,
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
          },
        ),
      );
}
