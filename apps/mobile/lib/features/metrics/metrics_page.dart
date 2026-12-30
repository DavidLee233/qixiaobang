// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/resource.dart';
import '../actions/review_data.dart' show directions;
import '../lessons/record_widgets.dart';
import '../matters/matter_card.dart';
import '../matters/matter_detail_page.dart';
import '../matters/matter_widgets.dart';
import 'metric_forms.dart';
import 'metric_model.dart';
import 'metric_repository.dart';

void openMetrics(BuildContext context, Repository repository,
    {required bool admin}) {
  if (!admin) return;
  final service = MetricRepository(repository, admin: admin);
  Navigator.push(
      context, MaterialPageRoute<void>(builder: (_) => MetricsPage(service)));
}

Color _tone(String risk) => switch (risk) {
      'critical' => PhoneColors.danger,
      'warning' => PhoneColors.action,
      'healthy' => PhoneColors.green,
      _ => PhoneColors.secondary,
    };

class MetricsPage extends StatelessWidget {
  final MetricRepository repository;
  const MetricsPage(this.repository, {super.key});

  Future<void> _open(BuildContext context, MetricsModel model,
      [String? id]) async {
    if (!model.check()) return;
    await Navigator.push(context,
        MaterialPageRoute<void>(builder: (_) => MetricPage(repository, id)));
    if (context.mounted) await model.load();
  }

  @override
  Widget build(BuildContext context) => RecordScreen<MetricBatch, MetricsModel>(
      '经营指标',
      () => MetricsModel(repository),
      (c, m, batch) => [
            _Health(batch),
            Wrap(
                spacing: 8,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                alignment: WrapAlignment.spaceBetween,
                children: [
                  Text('各期最新版本 · ${batch.total} 条',
                      style: Theme.of(c).textTheme.titleMedium),
                  FilledButton.icon(
                      onPressed: m.ready ? () => _open(c, m) : null,
                      icon: const Icon(Icons.add),
                      label: const Text('新建指标')),
                ]),
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 4, children: [
              for (final entry in {'': '全部', ...risks}.entries)
                ChoiceChip(
                    label: Text(entry.value),
                    selected: (m.risk ?? '') == entry.key,
                    onSelected: m.ready
                        ? (_) => m.filter(entry.key.isEmpty ? null : entry.key)
                        : null)
            ]),
            const SizedBox(height: 12),
            if (batch.items.isEmpty)
              const MatterSection('暂无符合条件的指标', [Text('可先录入目标和阈值，待数据就绪后补填实绩。')]),
            LayoutBuilder(builder: (_, box) {
              final columns =
                  box.maxWidth >= MediaQuery.textScalerOf(c).scale(760) ? 2 : 1;
              return Wrap(spacing: 14, runSpacing: 12, children: [
                for (final row in batch.items)
                  SizedBox(
                      width: (box.maxWidth - (columns - 1) * 14) / columns,
                      child: Card(
                          margin: EdgeInsets.zero,
                          color: Colors.white,
                          clipBehavior: Clip.antiAlias,
                          child: InkWell(
                              onTap: m.ready ? () => _open(c, m, row.id) : null,
                              child: Padding(
                                  padding: const EdgeInsets.all(16),
                                  child: _Reading(row, summary: true))))),
              ]);
            }),
            const SizedBox(height: 12),
            Wrap(
                alignment: WrapAlignment.center,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  TextButton(
                      onPressed: m.ready && batch.page > 1
                          ? () => m.filter(m.risk, next: batch.page - 1)
                          : null,
                      child: const Text('上一页')),
                  Text('第 ${batch.page} 页'),
                  TextButton(
                      onPressed:
                          m.ready && batch.page * batch.size < batch.total
                              ? () => m.filter(m.risk, next: batch.page + 1)
                              : null,
                      child: const Text('下一页')),
                ])
          ],
      key: ObjectKey(repository));
}

/// 总览与列表的统计口径不同。始终使用服务端返回的最新一期汇总，
/// 不按当前风险筛选或本页条数重新计算企业整体健康状态。
class _Health extends StatelessWidget {
  final MetricBatch batch;
  const _Health(this.batch);

  @override
  Widget build(BuildContext context) {
    final health = batch.health;
    final overall = health['overall'];
    return MatterSection('企业健康度 · ${risks[overall] ?? '暂无评级'}', [
      const Text('同名指标只计截止日最新一期；截止日相同取开始日较晚的一期。下方筛选不影响总览。'),
      const SizedBox(height: 12),
      LayoutBuilder(builder: (_, box) {
        final columns =
            box.maxWidth >= MediaQuery.textScalerOf(context).scale(460) ? 4 : 2;
        return Wrap(runSpacing: 8, spacing: 8, children: [
          for (final key in risks.keys)
            Container(
                width: (box.maxWidth - 8 * (columns - 1)) / columns,
                padding:
                    const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                decoration: BoxDecoration(
                    color: _tone(key).withValues(alpha: .08),
                    borderRadius: BorderRadius.circular(10)),
                child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text('${health[key]}',
                          style: Theme.of(context)
                              .textTheme
                              .headlineSmall
                              ?.copyWith(
                                  color: _tone(key),
                                  fontWeight: FontWeight.w600)),
                      Text(risks[key]!, style: TextStyle(color: _tone(key))),
                    ])),
        ]);
      }),
    ]);
  }
}

class _Reading extends StatelessWidget {
  final MetricRow row;
  final bool summary;
  const _Reading(this.row, {this.summary = false});
  @override
  Widget build(BuildContext context) {
    final v = row.values;
    final unit = metricUnit(v['unit']!);
    final deltaUnit = metricUnit(unit, difference: true);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Row(children: [
        Expanded(
            child: Text(v['name']!,
                style: Theme.of(context)
                    .textTheme
                    .titleMedium
                    ?.copyWith(fontWeight: FontWeight.w600))),
        const SizedBox(width: 8),
        Text(risks[row.risk] ?? '待核对',
            style:
                TextStyle(color: _tone(row.risk), fontWeight: FontWeight.w600)),
        if (summary) const Icon(Icons.chevron_right, size: 18),
      ]),
      const SizedBox(height: 5),
      Text('${row.period} · v${row.version}',
          style: Theme.of(context).textTheme.bodySmall),
      const SizedBox(height: 12),
      Wrap(spacing: 20, runSpacing: 6, children: [
        Text('实际　${v['actual']!.isEmpty ? '待填' : '${v['actual']} $unit'}',
            style:
                TextStyle(color: _tone(row.risk), fontWeight: FontWeight.w600)),
        Text('目标　${directions[v['direction']]} ${v['target']} $unit'),
      ]),
      const SizedBox(height: 6),
      Text('差额（实际 − 目标）　${row.gap == null ? '—' : '${row.gap} $deltaUnit'}'),
      if (!summary) ...[
        Text('严重偏离阈值　${v['threshold']} $deltaUnit'),
        const Divider(height: 24),
        recordLine('数据来源', v['source']!),
        recordLine('经营建议', row.recommendation),
      ],
    ]);
  }
}

class MetricPage extends StatelessWidget {
  final MetricRepository repository;
  final String? id;
  const MetricPage(this.repository, this.id, {super.key});

  Future<void> _matter(
      BuildContext context, MetricModel model, MetricLink link) async {
    if (!model.check()) return;
    // 链接标注生成时所据的指标版本，事项本身进入现有最新详情，继续编辑、审批和派发。
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => MatterDetailPage(repository.matters, id: link.id)));
    if (context.mounted) await model.load();
  }

  @override
  Widget build(BuildContext context) => RecordScreen<MetricRecord, MetricModel>(
          '指标详情', () => MetricModel(repository, id), (c, m, record) {
        final row = record.current;
        if (row == null || m.editing) return [MetricEditor(m, row)];
        return [
          MatterSection('本期指标', [_Reading(row)]),
          if (m.drafting)
            MetricDraft(m)
          else ...[
            Wrap(spacing: 10, runSpacing: 8, children: [
              if (m.canDraft)
                FilledButton.icon(
                    onPressed: m.ready ? () => m.begin(draft: true) : null,
                    icon: const Icon(Icons.edit_note),
                    label: const Text('准备决策草稿')),
              OutlinedButton.icon(
                  onPressed: m.ready ? () => m.begin(adjust: true) : null,
                  icon: const Icon(Icons.tune),
                  label: const Text('调整本期')),
            ]),
            const SizedBox(height: 12),
            if (record.links.isNotEmpty)
              MatterSection('我发起的经营事项', [
                if (record.linked) const Text('本版已生成过草稿，请进入事项查看进展。'),
                for (final link in record.links)
                  ListTile(
                      contentPadding: EdgeInsets.zero,
                      title: Text(
                          '指标 v${link.version} · ${matterStates[link.status] ?? '查看事项'}'),
                      subtitle: Text('经营事项 v${link.matterVersion}'),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: m.ready ? () => _matter(c, m, link) : null),
              ]),
            MatterSection('本期版本记录', [
              for (final item in record.history)
                ExpansionTile(
                    tilePadding: EdgeInsets.zero,
                    title: Text(
                        'v${item.version}${row.version == item.version ? '（当前）' : ''} · ${risks[item.risk] ?? '待核对'}'),
                    children: [_Reading(item)]),
            ]),
          ]
        ];
      }, key: ValueKey((repository, id)));
}
