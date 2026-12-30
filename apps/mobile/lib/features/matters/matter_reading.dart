// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/app_theme.dart';
import 'matter_card.dart';
import 'matter_model.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';

/// 决定与建议分区展示。宽屏并排列出各方案，手机顺序阅读相同字段。
/// 历史选择须用其自己的版本解析名称，不能套用当前修订后的同编号方案。
class MatterReading extends StatelessWidget {
  final MatterDetail detail;
  final ValueChanged<int>? onVersion;
  final MatterModel model;
  const MatterReading(this.detail,
      {super.key, this.onVersion, required this.model});

  Iterable<Widget> _fields(Json row, Map<String, String> fields) sync* {
    for (final entry in fields.entries) {
      if ((row[entry.key] as String).trim().isEmpty) continue;
      yield Text(entry.value,
          style: const TextStyle(
              color: PhoneColors.action, fontWeight: FontWeight.w600));
      yield Padding(
          padding: const EdgeInsets.only(top: 4, bottom: 12),
          child: Text(row[entry.key]));
    }
  }

  @override
  Widget build(BuildContext context) {
    final card = detail.card;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (detail.approverId != null || detail.reason != null)
        MatterSection('审批记录', [
          if (detail.approverId case final id?)
            Text('审批人　企业管理员 · ${shortActor(id)}'),
          if (detail.selected case final id?)
            Text('批准方案　${card.optionName(id) ?? id}'),
          if (detail.reason case final reason?) Text('审批理由　$reason'),
        ]),
      MatterSection('经营问题与目标', [
        ..._fields(card.text, const {'question': '经营问题', 'goal': '目标'}),
      ]),
      MatterSection('事实与推断', [
        if (card.facts.isEmpty) const Text('尚未记录事实'),
        for (final fact in card.facts) ...[
          Text(fact['verified'] ? '已核验' : '待核验',
              style: TextStyle(
                  color: fact['verified']
                      ? PhoneColors.green
                      : PhoneColors.action)),
          Text(fact['statement']),
          Text('出处　${fact['source']}'),
          const Divider(height: 24),
        ],
        ..._fields(card.text, MatterCard.analysis),
      ]),
      if (card.options.isNotEmpty)
        LayoutBuilder(builder: (_, constraints) {
          final count = (constraints.maxWidth / 300)
              .floor()
              .clamp(1, card.options.length);
          return Wrap(spacing: 12, children: [
            for (final option in card.options)
              SizedBox(
                  width: (constraints.maxWidth - 12 * (count - 1)) / count,
                  child: MatterSection(option['name'], [
                    if (option['id'] == detail.selected)
                      const Text('已批准此方案',
                          style: TextStyle(color: PhoneColors.green)),
                    ..._fields(option,
                        const {'benefit': '收益', 'risk': '风险', 'cost': '成本'}),
                  ])),
          ]);
        }),
      if (MatterCard.conclusion.keys.any((key) => card.text[key].isNotEmpty))
        MatterSection('建议与跟进', [..._fields(card.text, MatterCard.conclusion)]),
      if (card.sources.isNotEmpty)
        MatterSection('关联来源 · 仅本人可见', [
          for (final source in card.sources) MatterSourceLabel(source, model),
        ]),
      if (onVersion != null)
        MatterSection(detail.owner ? '历史版本' : '本轮审批记录', [
          for (final row in detail.history)
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(
                  'v${row['version']} · ${matterStates[row['status']] ?? '未知状态'}'),
              subtitle: Text([
                '经办人 · ${shortActor(row['actor_id'])}　${localTime(DateTime.parse(row['at']))}',
                if (row['reason'] != null) row['reason'],
                if (row['selected_option_id'] != null) '查看当时批准的方案',
              ].join('\n')),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => onVersion!(row['version']),
            ),
        ]),
    ]);
  }
}
