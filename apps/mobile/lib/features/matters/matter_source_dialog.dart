// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'matter_card.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';

/// 切换类型或分页时先隐藏旧候选。FutureBuilder 只接收当前请求的回执，
/// 不让上一类任务的迟到响应误选到新类型。标题只供本人辨认。
class MatterSourceDialog extends StatefulWidget {
  final MatterRepository repository;
  final List<MatterSource> existing;
  final bool intelligenceOnly;
  const MatterSourceDialog(this.repository, this.existing,
      {super.key, this.intelligenceOnly = false});

  @override
  State<MatterSourceDialog> createState() => _MatterSourceDialogState();
}

class _MatterSourceDialogState extends State<MatterSourceDialog> {
  late String kind = widget.intelligenceOnly ? 'intelligence' : 'meeting';
  int page = 1;
  late Future<SourceBatch> result =
      widget.repository.choices(kind, page, widget.existing);

  void _load(String type, int next) => setState(() {
        kind = type;
        page = next;
        result = widget.repository.choices(kind, page, widget.existing);
      });

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.intelligenceOnly ? '选择本人已完成的情报' : '选择已完成的来源'),
        scrollable: true,
        content: SizedBox(
            width: 480,
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              if (!widget.intelligenceOnly)
                Wrap(spacing: 6, children: [
                  for (final type in ['meeting', 'report', 'intelligence'])
                    ChoiceChip(
                        label: Text(sourceKinds[type]!),
                        selected: kind == type,
                        onSelected: (_) => _load(type, 1)),
                ]),
              const SizedBox(height: 10),
              FutureBuilder<SourceBatch>(
                  future: result,
                  builder: (_, snapshot) {
                    if (snapshot.connectionState != ConnectionState.done) {
                      return const LinearProgressIndicator();
                    }
                    if (snapshot.hasError || !widget.repository.active) {
                      return MatterError(readError(snapshot.error),
                          retry: () => _load(kind, page));
                    }
                    final batch = snapshot.data!;
                    return Column(mainAxisSize: MainAxisSize.min, children: [
                      if (batch.items.isEmpty)
                        Text('本页暂无可选${sourceKinds[kind]}'),
                      for (final item in batch.items)
                        ListTile(
                            contentPadding: EdgeInsets.zero,
                            title: Text(item.title),
                            subtitle: Text([
                              if (item.updated case final time?)
                                localTime(time),
                              'v${item.source.version}',
                            ].join(' · ')),
                            onTap: () {
                              if (widget.repository.active) {
                                Navigator.pop(context, item);
                              }
                            }),
                      Wrap(
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            TextButton(
                                onPressed: page > 1
                                    ? () => _load(kind, page - 1)
                                    : null,
                                child: const Text('上一页')),
                            Text('第 $page 页'),
                            TextButton(
                                onPressed: batch.more
                                    ? () => _load(kind, page + 1)
                                    : null,
                                child: const Text('下一页')),
                          ]),
                    ]);
                  }),
            ])),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context), child: const Text('取消'))
        ],
      );
}
