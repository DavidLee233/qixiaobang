// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../matters/matter_widgets.dart';
import '../lessons/share_page.dart';
import 'action_repository.dart';
import 'review_data.dart';
import 'review_form.dart';
import 'review_model.dart';

class ReviewPage extends StatefulWidget {
  final ActionRepository repository;
  final ActionDetail? action;
  final String id;
  final String? memoryId;
  final int? dashboardVersion;

  ReviewPage.action(this.repository, ActionDetail item, {super.key})
      : dashboardVersion = null,
        action = item,
        id = item.id,
        memoryId = null;
  const ReviewPage.memory(this.repository, this.id, String memory, {super.key})
      : dashboardVersion = null,
        memoryId = memory,
        action = null;
  const ReviewPage.dashboard(this.repository, this.id, int version, {super.key})
      : dashboardVersion = version,
        memoryId = null,
        action = null;

  @override
  State<ReviewPage> createState() => _ReviewPageState();
}

class _ReviewPageState extends State<ReviewPage> with WidgetsBindingObserver {
  late ReviewModel model;
  void _open() {
    model = switch (widget) {
      ReviewPage(action: final action?) =>
        ReviewModel.action(widget.repository, action),
      ReviewPage(dashboardVersion: final version?) =>
        ReviewModel.dashboard(widget.repository, widget.id, version),
      _ => ReviewModel.memory(widget.repository, widget.id, widget.memoryId!),
    };
    model.load();
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _open();
  }

  @override
  void didUpdateWidget(ReviewPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.repository != widget.repository ||
        oldWidget.id != widget.id ||
        oldWidget.memoryId != widget.memoryId ||
        oldWidget.dashboardVersion != widget.dashboardVersion ||
        oldWidget.action?.version != widget.action?.version ||
        oldWidget.action?.canReview != widget.action?.canReview) {
      model.dispose();
      _open();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed &&
        ModalRoute.of(context)?.isCurrent == true) {
      model.resume();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (_, __) {
        final data = model.data;
        final review = data?.review;
        final mode = model.mode;
        return PopScope(
            canPop: !model.busy || !model.retryable,
            child: Scaffold(
                appBar: AppBar(title: const Text('经营复盘'), actions: [
                  if (model.active && mode == null)
                    IconButton(
                        tooltip: '刷新复盘',
                        onPressed: model.ready ? model.load : null,
                        icon: const Icon(Icons.refresh))
                ]),
                body: !model.active
                    ? const Center(child: Text('登录已变化，请重新打开行动中心'))
                    : MatterBody(
                        key: ValueKey((model, mode, review?.version)),
                        [
                            if (data == null) ...[
                              if (model.busy)
                                const LinearProgressIndicator()
                              else
                                MatterError(model.error ?? '复盘暂不可用',
                                    retry: model.load),
                            ] else if (mode == ReviewOperation.confirm ||
                                mode == ReviewOperation.dismiss)
                              _Resolve(model, review!, mode!)
                            else ...[
                              if (mode == null && model.error != null)
                                MatterError(model.error!),
                              _Overview(data, widget.action?.title),
                              if (mode == ReviewOperation.save)
                                ReviewForm(model, key: ObjectKey(data))
                              else
                                _Result(model, review!),
                            ]
                          ])));
      });
}

Widget _line(BuildContext context, String name, String value) => Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(name,
            style: Theme.of(context)
                .textTheme
                .bodySmall
                ?.copyWith(color: PhoneColors.secondary)),
        const SizedBox(height: 3),
        Text(value.isEmpty ? '未填写' : value),
      ]),
    );

class _Overview extends StatelessWidget {
  final ReviewContext data;
  final String? title;
  const _Overview(this.data, this.title);
  @override
  Widget build(BuildContext context) => MatterSection(title ?? '原批准决定', [
        Text('批准版本 v${data.matterVersion}　行动版本 v${data.actionVersion}',
            style: const TextStyle(
                color: PhoneColors.action, fontWeight: FontWeight.w600)),
        const Divider(height: 24),
        ReviewGrid([
          _line(context, '原经营目标', data.goal),
          _line(context, '原衡量指标', data.metric),
          _line(context, '获批方案', data.optionName)
        ]),
      ]);
}

class _Result extends StatelessWidget {
  final ReviewModel model;
  final ReviewDetail review;
  const _Result(this.model, this.review);

  @override
  Widget build(BuildContext context) {
    final values = review.values;
    final color = review.met ? PhoneColors.green : PhoneColors.danger;
    final status = reviewStates[review.status]!;
    Widget number(String label, String value) => Container(
        decoration: BoxDecoration(
            color: PhoneColors.paper, borderRadius: BorderRadius.circular(10)),
        padding: const EdgeInsets.all(14),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(label),
          const SizedBox(height: 6),
          Text('$value ${values['unit']}',
              style: Theme.of(context)
                  .textTheme
                  .titleLarge
                  ?.copyWith(fontWeight: FontWeight.w600)),
        ]));
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      MatterSection('$status · 复盘 v${review.version}', [
        Text('${values['period_start']} 至 ${values['period_end']}（北京）'),
        const SizedBox(height: 10),
        Text(values['indicator']!,
            style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 8),
        Row(children: [
          Icon(review.met ? Icons.check_circle_outline : Icons.error_outline,
              color: color, size: 20),
          const SizedBox(width: 6),
          Expanded(
              child: Text(review.met ? '已达标' : '未达标',
                  style: TextStyle(color: color, fontWeight: FontWeight.w700))),
        ]),
        const SizedBox(height: 12),
        ReviewGrid([
          number('目标 · ${directions[values['direction']]}', values['target']!),
          number('实际值', values['actual']!),
          number('差值 · 实际减目标', review.variance),
        ]),
        const SizedBox(height: 14),
        _line(context, '数据出处', values['source']!),
      ]),
      MatterSection('执行回顾', [
        ReviewGrid([
          _line(context, '执行偏差', values['deviation']!),
          _line(context, '原因分析', values['cause']!)
        ]),
        _line(context, '下一步', reviewSteps[values['next_step']]!),
      ]),
      MatterSection('经验与适用条件', [
        _Lesson(review),
        if (model.editable) ...[
          const Text('尚未写入记忆。$memoryScope'),
          const SizedBox(height: 14),
          Wrap(spacing: 10, runSpacing: 8, children: [
            FilledButton(
                onPressed: model.ready && !review.expired
                    ? () => model.select(ReviewOperation.confirm)
                    : null,
                child: const Text('写入经营记忆')),
            OutlinedButton(
                onPressed: model.ready
                    ? () => model.select(ReviewOperation.save)
                    : null,
                child: const Text('修改复盘')),
            TextButton(
                onPressed: model.ready
                    ? () => model.select(ReviewOperation.dismiss)
                    : null,
                child: const Text('放弃沉淀')),
          ]),
        ] else if (review.status == 'confirmed') ...[
          Text('本人已于 ${localTime(review.confirmed!)} 确认写入本企业个人记忆。'),
          const Text(memoryControl),
          if (model.shareOrigin case final origin?) ...[
            const Divider(height: 24),
            const Text('企业共享需另写脱敏版，并由另一位管理员审核。'),
            const SizedBox(height: 10),
            OutlinedButton.icon(
                onPressed: () async {
                  if (model.shareOrigin != origin) return;
                  final service = model.repository.lessons;
                  await Navigator.push(
                      context,
                      MaterialPageRoute<void>(
                          builder: (_) => SharePage(service, origin)));
                  if (context.mounted) await model.load();
                },
                icon: const Icon(Icons.groups_outlined),
                label: const Text('申请共享经验')),
          ],
        ] else
          const Text('已放弃沉淀，复盘保留为只读记录，未写入记忆。'),
      ]),
      Text(
          '创建 ${localTime(review.created)}　更新 ${localTime(review.updated)}（本地时间）',
          style: Theme.of(context).textTheme.bodySmall),
    ]);
  }
}

class _Lesson extends StatelessWidget {
  final ReviewDetail review;
  const _Lesson(this.review);
  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        ReviewGrid([
          _line(context, '经验', review.values['lesson']!),
          _line(context, '适用条件', review.values['conditions']!),
        ]),
        Text('有效至 ${review.values['valid_until']}（北京时间，含当天）'),
        if (review.expired)
          Text(review.status == 'pending' ? '已过期，请修改有效期后再确认。' : '有效期已过。',
              style: const TextStyle(color: PhoneColors.danger)),
        const Divider(height: 24),
      ]);
}

/// 二次核对单独占一页，长经验可完整滚动阅读。按已保存版本解决，
/// 不是把表单全文或个人记忆内容再次发送到确认接口。
class _Resolve extends StatelessWidget {
  final ReviewModel model;
  final ReviewDetail review;
  final ReviewOperation operation;
  const _Resolve(this.model, this.review, this.operation);
  @override
  Widget build(BuildContext context) {
    final confirm = operation == ReviewOperation.confirm;
    return MatterSection(confirm ? '核对写入范围' : '确定放弃沉淀？', [
      Text('复盘 v${review.version}'),
      const SizedBox(height: 14),
      _Lesson(review),
      if (confirm) ...[
        const Text(memoryScope),
        const SizedBox(height: 8),
        const Text('原批准撤回或事项修订后，已确认的个人经验仍独立保留。$memoryControl'),
      ] else
        const Text('本次经验不会写入记忆。复盘将保留为只读记录，不能再修改或确认。'),
      const SizedBox(height: 16),
      ReviewButtons(model,
          primary: confirm ? '确认写入本人记忆' : '确认放弃沉淀',
          submit: () => model.resolve(operation, version: review.version)),
    ]);
  }
}
