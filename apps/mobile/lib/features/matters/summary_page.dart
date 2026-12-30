// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/app_theme.dart';
import '../actions/action_detail_page.dart';
import '../actions/action_repository.dart';
import '../actions/review_data.dart';
import '../actions/review_form.dart';
import '../lessons/record_widgets.dart';
import 'matter_repository.dart';
import 'matter_widgets.dart';
import 'summary_model.dart';

class SummaryPage extends StatelessWidget {
  final MatterRepository repository;
  final ActionOrigin origin;
  const SummaryPage(this.repository, this.origin, {super.key});

  @override
  Widget build(BuildContext context) =>
      RecordScreen<BusinessSummary, SummaryModel>(
          '综合复盘',
          () => SummaryModel(repository, origin),
          (c, m, data) => [
                MatterSection('批准决定 · v${origin.version}', [
                  ReviewGrid([
                    recordLine('原经营目标', data.goal),
                    recordLine('衡量指标', data.metric),
                    recordLine('获批方案', data.option)
                  ]),
                  const Divider(),
                  Wrap(spacing: 18, runSpacing: 8, children: [
                    Text('行动 ${data.total}'),
                    Text('已完成 ${data.completed}'),
                    Text('已取消 ${data.cancelled}'),
                    Text('复盘已处理 ${data.reviewed}'),
                    Text('单项达标 ${data.metCount}'),
                  ]),
                  const SizedBox(height: 8),
                  const Text('只统计已确认或已放弃沉淀的复盘。各行动指标单独列示，整体实绩需按统一口径另行填写。')
                ]),
                if (data.evaluation case final result?)
                  MatterSection(
                      '${result.stale ? '历史评价 · 已失效' : '综合评价'} v${result.version}',
                      [
                        if (result.stale)
                          const Text('行动或复盘已变化，以下为旧结论，请重新评价。',
                              style: TextStyle(color: PhoneColors.danger)),
                        _Metric(result),
                        recordLine('数据出处', result.values['source']!),
                        recordLine('综合分析', result.values['analysis']!),
                        recordLine(
                            '下一步', reviewSteps[result.values['next_step']]!),
                      ]),
                if (data.blocked case final message?)
                  MatterSection('暂不能提交', [Text(message)]),
                if (data.items.isNotEmpty)
                  MatterSection('本次批准的全部行动', [
                    for (final a in data.items) ...[
                      Padding(
                          padding: const EdgeInsets.symmetric(vertical: 8),
                          child: Text(a.title,
                              style: Theme.of(c).textTheme.titleMedium)),
                      Wrap(runSpacing: 6, spacing: 10, children: [
                        Text(
                            '${actionStates[a.status] ?? a.status} · ${a.progress}%'),
                        if (a.reviewStatus != null)
                          Text(
                              '复盘 v${a.review!.version} · ${reviewStates[a.reviewStatus]}')
                        else if (a.status == 'completed')
                          const Text('尚未复盘'),
                      ]),
                      if (a.review case final result?) _Metric(result),
                      if (!m.editing)
                        Align(
                            alignment: Alignment.centerRight,
                            child: TextButton(
                                onPressed: m.ready
                                    ? () async {
                                        if (!m.check()) return;
                                        final actions = repository.actions;
                                        await Navigator.push(
                                            c,
                                            MaterialPageRoute<void>(
                                                builder: (_) =>
                                                    ActionDetailPage.existing(
                                                        actions, a.id)));
                                        if (c.mounted) await m.load();
                                      }
                                    : null,
                                child: const Text('查看行动'))),
                      const Divider(),
                    ]
                  ]),
                if (m.editing)
                  _Editor(m)
                else if (data.blocked == null)
                  FilledButton(
                      onPressed: m.ready ? () => m.edit(true) : null,
                      child: Text(data.evaluation == null ? '填写综合评价' : '重新评价')),
              ],
          key: ValueKey((repository, origin)));
}

class _Metric extends StatelessWidget {
  final MetricResult result;
  const _Metric(this.result);
  @override
  Widget build(BuildContext context) => Container(
      margin: const EdgeInsets.symmetric(vertical: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
          color: PhoneColors.paper, borderRadius: BorderRadius.circular(12)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(result.indicator, style: Theme.of(context).textTheme.titleMedium),
        Text('${result.start} 至 ${result.end}（北京）'),
        const SizedBox(height: 8),
        ReviewGrid([
          recordLine('目标 · ${directions[result.direction]}',
              '${result.target} ${result.unit}'),
          recordLine('实际值', '${result.actual} ${result.unit}'),
          recordLine('差值 · 实际减目标', '${result.variance} ${result.unit}'),
        ]),
        Text(result.met ? '已达标' : '未达标',
            style: TextStyle(
                fontWeight: FontWeight.w600,
                color: result.met ? PhoneColors.green : PhoneColors.danger))
      ]));
}

class _Editor extends StatefulWidget {
  final SummaryModel model;
  const _Editor(this.model);
  @override
  State<_Editor> createState() => _EditorState();
}

class _EditorState extends State<_Editor> {
  bool checked = false;
  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    return MetricForm(
        evaluation: true,
        initial: m.data!.evaluation?.values ?? const {},
        ready: m.ready,
        errors: m.errors,
        save: (values) => m.save(values, confirmed: checked),
        onChanged: () {
          if (checked) setState(() => checked = false);
        },
        buttons: (save) => ConfirmWrite(m,
            scope: '我已核对批准版本、全部行动及复盘，确认提交独立测得的整体实绩和评价。',
            label: '提交综合评价',
            checked: checked,
            change: (v) => setState(() => checked = v),
            submit: save,
            cancel: () => m.edit(false)));
  }
}
