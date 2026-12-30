// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../matters/matter_widgets.dart';
import 'action_model.dart';
import 'review_data.dart';
import 'review_model.dart';

/// 只改变槽宽，不替换孩子的父节点。桌面拖窄窗口时保留输入、光标和下拉选择。
class ReviewGrid extends StatelessWidget {
  final List<Widget> children;
  const ReviewGrid(this.children, {super.key});
  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (context, box) {
        const gap = 14.0;
        final min = MediaQuery.textScalerOf(context).scale(230);
        final count = box.maxWidth >= children.length * (min + gap) - gap
            ? children.length
            : 1;
        return Wrap(spacing: gap, runSpacing: gap, children: [
          for (final child in children)
            SizedBox(
                width: (box.maxWidth - gap * (count - 1)) / count, child: child)
        ]);
      });
}

const memoryScope = '仅将你填写的经验和适用条件写入本企业内你本人的经营记忆。指标、实绩、出处和分析不会写入。';
const memoryControl = '可在「记忆管理」中停用或删除。过期、停用或删除后停止召回。';

class ReviewForm extends StatelessWidget {
  final ReviewModel model;
  const ReviewForm(this.model, {super.key});
  @override
  Widget build(BuildContext context) => MetricForm(
        initial: model.data!.review?.values ?? const {},
        ready: model.ready,
        errors: model.errors,
        save: model.save,
        buttons: (save) => ReviewButtons(model, primary: '保存复盘', submit: save),
      );
}

/// 两类复盘共用口径、日期选择和十进制输入。综合评价只创建自己允许的
/// 输入项，个人经验、条件及有效期既不初始化也不随整体指标提交。
class MetricForm extends StatefulWidget {
  final Map<String, String> initial, errors;
  final bool ready, evaluation;
  final Future<void> Function(Map<String, String>) save;
  final Widget Function(VoidCallback) buttons;
  final VoidCallback? onChanged;
  const MetricForm(
      {required this.initial,
      required this.ready,
      required this.errors,
      required this.save,
      required this.buttons,
      this.evaluation = false,
      this.onChanged,
      super.key});
  @override
  State<MetricForm> createState() => _MetricFormState();
}

class _MetricFormState extends State<MetricForm> {
  Map<String, String> get labels =>
      widget.evaluation ? evaluationFields : reviewFields;
  final fields = <String, TextEditingController>{};
  final choices = <String, String>{};
  late final anchors = {for (final name in labels.keys) name: GlobalKey()};
  @override
  void initState() {
    super.initState();
    final initial = widget.initial;
    for (final key in labels.keys) {
      if (key == 'direction' || key == 'next_step') {
        if (initial[key] != null) choices[key] = initial[key]!;
      } else {
        fields[key] = TextEditingController(text: initial[key]);
      }
    }
  }

  @override
  void dispose() {
    for (final field in fields.values) {
      field.dispose();
    }
    super.dispose();
  }

  Future<void> _save() async {
    FocusScope.of(context).unfocus();
    await widget.save(
        {...choices, for (final e in fields.entries) e.key: e.value.text});
    if (!mounted) return;
    // 长表单把第一个错误带回可见区，避免手机用户在底部反复试填。
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || widget.errors.isEmpty) return;
      final first = anchors[widget.errors.keys.first]?.currentContext;
      if (first != null) Scrollable.ensureVisible(first, alignment: .25);
    });
  }

  Future<void> _pick(String key) async {
    final today = beijingToday();
    final expiry = key == 'valid_until';
    final text = fields[key]!.text;
    final current =
        validDue(text, DateTime.utc(1)) ? DateTime.parse(text) : null;
    final day = DateTime(today.year, today.month, today.day);
    final start = expiry ? day : DateTime(1);
    final end = expiry ? DateTime(9999, 12, 31) : day;
    final choice = await showDatePicker(
        context: context,
        firstDate: start,
        lastDate: end,
        currentDate: day,
        initialDate:
            current != null && !current.isBefore(start) && !current.isAfter(end)
                ? current
                : day,
        helpText: '${reviewFields[key]}（北京时间）',
        cancelText: '取消',
        confirmText: '确定');
    if (mounted && widget.ready && choice != null) {
      widget.onChanged?.call();
      fields[key]!.text = dateText(choice);
    }
  }

  InputDecoration _label(String key) => InputDecoration(
        labelText: labels[key],
        errorText: widget.errors[key],
        errorMaxLines: 3,
        floatingLabelBehavior: FloatingLabelBehavior.always,
      );

  Widget _field(String key, {String? hint}) {
    final date = key.startsWith('period_') || key == 'valid_until';
    final number = key == 'target' || key == 'actual';
    final long = !number && !date && reviewLimit(key) == 1000;
    return TextField(
        key: anchors[key],
        controller: fields[key],
        enabled: widget.ready,
        onChanged: (_) => widget.onChanged?.call(),
        maxLines: long ? 5 : 1,
        minLines: long ? 2 : 1,
        keyboardType: number
            ? const TextInputType.numberWithOptions(signed: true, decimal: true)
            : date
                ? TextInputType.datetime
                : null,
        maxLength: date || number ? null : reviewLimit(key),
        decoration: _label(key).copyWith(
            hintText: date ? 'YYYY-MM-DD' : hint,
            suffixIcon: date
                ? IconButton(
                    tooltip: '选择${reviewFields[key]}',
                    onPressed: widget.ready ? () => _pick(key) : null,
                    icon: const Icon(Icons.calendar_today_outlined, size: 19))
                : null));
  }

  Widget _choice(String key, Map<String, String> items) =>
      DropdownButtonFormField<String>(
          key: anchors[key],
          isExpanded: true,
          initialValue: choices[key],
          decoration: _label(key),
          hint: const Text('请选择'),
          items: [
            for (final e in items.entries)
              DropdownMenuItem(value: e.key, child: Text(e.value))
          ],
          onChanged: widget.ready
              ? (v) {
                  widget.onChanged?.call();
                  if (v != null) choices[key] = v;
                }
              : null);

  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        MatterSection('01　观测期间与指标', [
          const Text('起止日期按北京时间填写，最晚到今天。目标和实绩应使用相同口径与单位。'),
          const SizedBox(height: 18),
          ReviewGrid([_field('period_start'), _field('period_end')]),
          const SizedBox(height: 18),
          ReviewGrid([
            _field('indicator', hint: '如：试点门店毛利率'),
            _field('unit', hint: '如：%')
          ]),
          const SizedBox(height: 12),
          ReviewGrid([
            _choice('direction', directions),
            _field('target'),
            _field('actual')
          ]),
          const SizedBox(height: 18),
          _field('source', hint: '说明报表、记录或核对方式'),
        ]),
        if (widget.evaluation)
          MatterSection('02　综合分析与下一步', [
            const SizedBox(height: 6),
            _field('analysis', hint: '结合整体实绩，说明各行动的影响'),
            _choice('next_step', reviewSteps),
          ])
        else ...[
          MatterSection('02　偏差与下一步', [
            const SizedBox(height: 6),
            ReviewGrid([
              _field('deviation', hint: '实际执行与计划有哪些不同'),
              _field('cause', hint: '哪些因素影响了结果')
            ]),
            const SizedBox(height: 10),
            _choice('next_step', reviewSteps)
          ]),
          MatterSection('03　经验草稿', [
            const Text('保存复盘不会写入记忆。核对结果后，可另行确认沉淀。'),
            const SizedBox(height: 18),
            ReviewGrid([
              _field('lesson', hint: '下次可复用的做法'),
              _field('conditions', hint: '适合哪些场景或前提')
            ]),
            const SizedBox(height: 10),
            _field('valid_until'),
            const SizedBox(height: 6),
            const Text('经验有效期含当天，不能早于北京时间今天。'),
          ]),
        ],
        widget.buttons(_save),
      ]);
}

class ReviewButtons extends StatelessWidget {
  final ReviewModel model;
  final String primary;
  final VoidCallback submit;
  const ReviewButtons(this.model,
      {required this.primary, required this.submit, super.key});
  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        if (model.error case final message?) MatterError(message),
        if (model.busy) const LinearProgressIndicator(),
        const SizedBox(height: 10),
        if (model.retryable) ...[
          const Text('结果尚未确定，请按原请求重试或稍后重新打开核对。'),
          FilledButton(
              onPressed: model.busy ? null : model.retry,
              child: const Text('按原请求重试')),
        ] else
          Wrap(
              alignment: WrapAlignment.end,
              spacing: 10,
              runSpacing: 8,
              children: [
                if (model.data?.review != null)
                  TextButton(
                      onPressed: model.ready ? () => model.select(null) : null,
                      child: Text(model.mode == ReviewOperation.save
                          ? '取消修改'
                          : '返回核对')),
                FilledButton(
                    onPressed: model.ready ? submit : null,
                    child: Text(primary))
              ]),
      ]);
}
