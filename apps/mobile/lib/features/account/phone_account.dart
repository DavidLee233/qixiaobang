// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'account_model.dart';

/// 只读现有统计模型。数据缺失时保留“暂不可用”，剩余、消耗、批次合计各用自己的值。
class PhoneAccountSummary extends StatelessWidget {
  final AccountModel model;
  final VoidCallback edit;
  const PhoneAccountSummary(
      {super.key, required this.model, required this.edit});

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final name = model.data['nickname']?.toString().trim() ?? '';
    final company = model.company;
    final completion = company is Map ? company['completeness'] : null;
    final points = model.points;
    String point(String key) =>
        points is Map && points[key] is int ? '${points[key]}' : '暂不可用';
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      ListTile(
        contentPadding: const EdgeInsets.only(right: 4),
        leading: CircleAvatar(
          radius: 24,
          backgroundColor: const Color(0xffeee0c3),
          foregroundColor: const Color(0xff795621),
          child: name.isEmpty
              ? const Icon(Icons.person_outline)
              : ExcludeSemantics(
                  child: Text(name.characters.first,
                      style: const TextStyle(
                        fontFamily: 'QxbSans',
                        fontSize: 20,
                        fontWeight: FontWeight.w600,
                      )),
                ),
        ),
        title: Text(name.isEmpty ? '个人资料' : name,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: text.titleMedium),
        subtitle: const Text('点击编辑头像、昵称与性别'),
        trailing: const Icon(Icons.chevron_right),
        onTap: edit,
      ),
      const SizedBox(height: 12),
      Card(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            if (model.statsLoading) ...[
              const LinearProgressIndicator(semanticsLabel: '正在读取统计'),
              const SizedBox(height: 12),
            ],
            LayoutBuilder(builder: (context, constraints) {
              final twoColumns = constraints.maxWidth >=
                  MediaQuery.textScalerOf(context).scale(12) * 14 + 16;
              final width = twoColumns
                  ? (constraints.maxWidth - 16) / 2
                  : constraints.maxWidth;
              return Wrap(
                spacing: 16,
                runSpacing: 14,
                children: [
                  for (final metric in [
                    ('已消耗帮豆', point('consumed_points')),
                    ('剩余帮豆', point('available_points')),
                    ('总发放帮豆', '${model.totalPoints ?? '暂不可用'}'),
                    ('企业资料完成度', completion is int ? '$completion%' : '暂不可用'),
                  ])
                    SizedBox(
                      width: width,
                      child: Text.rich(TextSpan(children: [
                        // 视觉上分行，读屏时让标签和数值组成一个完整短句。
                        TextSpan(
                          text: '${metric.$1}\n',
                          semanticsLabel: '${metric.$1}：',
                          style: text.bodySmall,
                        ),
                        TextSpan(
                          text: metric.$2,
                          style: text.titleLarge?.copyWith(
                            fontSize: metric.$2 == '暂不可用' ? 16 : 20,
                            fontWeight: FontWeight.w600,
                            fontFeatures: const [FontFeature.tabularFigures()],
                          ),
                        ),
                      ])),
                    ),
                ],
              );
            }),
            const SizedBox(height: 14),
            const Divider(),
            const SizedBox(height: 10),
            Text('总发放含过期批次；剩余以服务端有效额度为准。企业完成度按已发布资料计算。', style: text.bodySmall),
            if (model.pointsError != null ||
                model.companyError != null ||
                model.totalError != null)
              TextButton(
                  onPressed: () => model.load(), child: const Text('重试首页统计')),
          ]),
        ),
      ),
    ]);
  }
}

/// 按原顺序分组，保留各入口自己的导航和权限判断。
class PhoneAccountGroup extends StatelessWidget {
  final String label;
  final List<Widget> tiles;
  const PhoneAccountGroup(this.label, this.tiles, {super.key});

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const SizedBox(height: 20),
          Semantics(
              header: true,
              child:
                  Text(label, style: Theme.of(context).textTheme.titleMedium)),
          const SizedBox(height: 9),
          Card(
              child: Column(
            children: [
              for (var i = 0; i < tiles.length; i++) ...[
                if (i > 0) const Divider(indent: 50, endIndent: 16),
                tiles[i],
              ],
            ],
          )),
        ],
      );
}
