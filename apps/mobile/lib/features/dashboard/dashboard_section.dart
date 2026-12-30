// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../actions/action_repository.dart';
import '../matters/matter_widgets.dart';
import 'dashboard_model.dart';

class DashboardPanel extends StatelessWidget {
  final DashboardModel model;
  final DashboardSection section;
  final DashboardBatch batch;
  final ValueChanged<DashboardItem> open;
  const DashboardPanel(this.model, this.section, this.batch,
      {required this.open, super.key});

  IconData get icon => switch (section) {
        DashboardSection.approvals => Icons.fact_check_outlined,
        DashboardSection.overdue => Icons.schedule_outlined,
        DashboardSection.risks => Icons.trending_down,
        DashboardSection.intelligence => Icons.radar,
        DashboardSection.reviews => Icons.rate_review_outlined,
      };

  String _summary(DashboardItem item) {
    // 只转换展示时间。逾期天数、最新一期和可见情报均以聚合接口为准，
    // 不能基于设备时区或局部结果自行重算。draft 是待确认复盘，不是行动草稿。
    final updated = dashboardBeijingTime(item.updated);
    return switch (section) {
      DashboardSection.approvals => '待我决定 · $updated',
      DashboardSection.overdue => [
          actionStates[item.status] ?? '未结束',
          if (item.dueDate != null) '截止 ${item.dueDate}',
          if (item.overdueDays != null) '逾期 ${item.overdueDays} 天',
        ].join(' · '),
      DashboardSection.risks => '严重偏离 · 期末 ${item.periodEnd ?? '待核对'}',
      DashboardSection.intelligence => '有新变化 · $updated',
      DashboardSection.reviews => [
          item.status == 'draft' ? '复盘待确认' : '复盘未开始',
          if (item.dueDate != null) '行动截止 ${item.dueDate}',
        ].join(' · '),
    };
  }

  @override
  Widget build(BuildContext context) {
    final busy = model.paging.contains(section);
    final urgent = section == DashboardSection.overdue ||
        section == DashboardSection.risks;
    final color =
        urgent && batch.total > 0 ? PhoneColors.danger : PhoneColors.action;
    return Material(
        color: Colors.white,
        shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(16),
            side: const BorderSide(color: PhoneColors.line)),
        clipBehavior: Clip.antiAlias,
        child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Row(children: [
                    Icon(icon, color: color, size: 21),
                    const SizedBox(width: 8),
                    Expanded(
                        child: Text(section.label,
                            style: Theme.of(context)
                                .textTheme
                                .titleMedium
                                ?.copyWith(fontWeight: FontWeight.w600))),
                    Text('${batch.total} 项',
                        style: TextStyle(
                            color: color, fontWeight: FontWeight.w600)),
                  ]),
                  if (section == DashboardSection.intelligence)
                    const Padding(
                        padding: EdgeInsets.only(top: 6),
                        child: Text('仅看本人最近 20 条成功情报中仍获授权的新变化。',
                            style: TextStyle(
                                color: PhoneColors.secondary, fontSize: 12))),
                  if (busy) const LinearProgressIndicator(),
                  if (batch.items.isEmpty)
                    Padding(
                        padding: const EdgeInsets.symmetric(vertical: 16),
                        child: Text(
                            batch.page == 1
                                ? '暂无${section.label}'
                                : '本页已无记录，请返回上一页',
                            style:
                                const TextStyle(color: PhoneColors.secondary))),
                  for (final item in batch.items) ...[
                    const Divider(height: 16),
                    InkWell(
                        onTap: busy ? null : () => open(item),
                        child: Padding(
                            padding: const EdgeInsets.symmetric(vertical: 4),
                            child: Row(children: [
                              Expanded(
                                  child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      children: [
                                    Text(item.title,
                                        maxLines: 3,
                                        overflow: TextOverflow.ellipsis,
                                        style: const TextStyle(
                                            fontWeight: FontWeight.w600)),
                                    const SizedBox(height: 4),
                                    Text(_summary(item),
                                        style: TextStyle(
                                            color: urgent
                                                ? PhoneColors.danger
                                                : PhoneColors.secondary,
                                            fontSize: 13)),
                                  ])),
                              const Icon(Icons.chevron_right,
                                  color: PhoneColors.secondary, size: 20),
                            ]))),
                  ],
                  if (model.failures[section] case final failure?)
                    MatterError(failure.message,
                        retry: () => model.turn(section, failure.page)),
                  if (batch.page > 1 || batch.more)
                    Wrap(
                        alignment: WrapAlignment.end,
                        crossAxisAlignment: WrapCrossAlignment.center,
                        children: [
                          if (batch.page > 1)
                            TextButton(
                                onPressed: busy
                                    ? null
                                    : () => model.turn(section, batch.page - 1),
                                child: const Text('上一页')),
                          Text('第 ${batch.page} 页'),
                          if (batch.more)
                            TextButton(
                                onPressed: busy
                                    ? null
                                    : () => model.turn(section, batch.page + 1),
                                child: Text(batch.page == 1 ? '查看更多' : '下一页')),
                        ]),
                ])));
  }
}
