// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../actions/action_model.dart' show validDue, dateText, beijingToday;
import '../actions/review_data.dart' show directions;
import '../actions/review_form.dart' show ReviewGrid;
import '../lessons/record_widgets.dart';
import '../matters/matter_repository.dart';
import '../matters/matter_source_dialog.dart';
import '../matters/matter_widgets.dart';
import 'metric_model.dart';
import 'metric_repository.dart';

class MetricEditor extends StatefulWidget {
  final MetricModel model;
  final MetricRow? row;
  const MetricEditor(this.model, this.row, {super.key});
  @override
  State<MetricEditor> createState() => _MetricEditorState();
}

class _MetricEditorState extends State<MetricEditor> {
  MetricModel get model => widget.model;
  final fields = <String, TextEditingController>{};
  String direction = 'at_least';
  bool checked = false;
  String get unit =>
      metricUnit(widget.row?.values['unit'] ?? fields['unit']!.text);
  @override
  void initState() {
    super.initState();
    for (final key in widget.row == null ? metricLabels.keys : adjustable) {
      fields[key] = TextEditingController(text: widget.row?.values[key]);
    }
  }

  @override
  void dispose() {
    for (final field in fields.values) {
      field.dispose();
    }
    super.dispose();
  }

  void _changed() {
    if (checked || model.errors.isNotEmpty) {
      setState(() {
        checked = false;
        model.errors = const {};
        model.error = null;
      });
    }
  }

  Future<void> _date(String key) async {
    final text = fields[key]!.text;
    final today = beijingToday();
    final day = DateTime(today.year, today.month, today.day);
    final selected = await showDatePicker(
        context: context,
        firstDate: DateTime(1),
        lastDate: DateTime(9999, 12, 31),
        currentDate: day,
        initialDate:
            validDue(text, DateTime.utc(1)) ? DateTime.parse(text) : day,
        helpText: '选择${metricLabels[key]}',
        confirmText: '确定',
        cancelText: '取消');
    if (!mounted || !model.check() || selected == null) return;
    _changed();
    fields[key]!.text = dateText(selected);
  }

  Widget _input(String key, {String? hint}) {
    final date = key.startsWith('period_');
    final number = const {'target', 'actual', 'threshold'}.contains(key);
    return TextField(
        controller: fields[key],
        enabled: model.ready,
        keyboardType: date
            ? TextInputType.datetime
            : number
                ? const TextInputType.numberWithOptions(
                    decimal: true, signed: true)
                : null,
        maxLength: textLimits[key],
        maxLines: key == 'source' ? 3 : 1,
        minLines: key == 'source' ? 2 : 1,
        decoration: InputDecoration(
            labelText: metricLabels[key],
            suffixText: number && unit == '%'
                ? metricUnit(unit, difference: key == 'threshold')
                : null,
            hintText: date ? 'YYYY-MM-DD' : hint,
            errorText: model.errors[key],
            errorMaxLines: 3,
            suffixIcon: date
                ? IconButton(
                    tooltip: '选择${metricLabels[key]}',
                    onPressed: model.ready ? () => _date(key) : null,
                    icon: const Icon(Icons.calendar_today_outlined, size: 18))
                : null),
        onChanged: (_) {
          _changed();
          if (key == 'unit') setState(() {});
        });
  }

  Future<void> _save() async {
    FocusScope.of(context).unfocus();
    await model.save({
      for (final e in fields.entries) e.key: e.value.text,
      if (widget.row == null) 'direction': direction,
    }, confirmed: checked);
    if (mounted && model.ready) setState(() => checked = false);
  }

  @override
  Widget build(BuildContext context) {
    final row = widget.row;
    return MatterSection(row == null ? '新建指标' : '调整本期 · v${row.version}', [
      if (row == null) ...[
        const Text('同名指标在同一期间只能建一次。跨期请沿用原单位和达标方向。'),
        const SizedBox(height: 16),
        ReviewGrid(
            [_input('name', hint: '如：门店毛利率'), _input('unit', hint: '如：%')]),
        const SizedBox(height: 12),
        ReviewGrid([_input('period_start'), _input('period_end')]),
        const SizedBox(height: 16),
        DropdownButtonFormField<String>(
            isExpanded: true,
            initialValue: direction,
            decoration: const InputDecoration(labelText: '达标方向'),
            items: [
              for (final e in directions.entries)
                DropdownMenuItem(value: e.key, child: Text(e.value))
            ],
            onChanged: model.ready
                ? (value) {
                    _changed();
                    direction = value!;
                  }
                : null),
      ] else ...[
        Text(
            '${row.values['name']}（$unit） · ${directions[row.values['direction']]}'),
        Text(row.period),
        const Text('调整会保存为新版本，旧版及其关联事项仍可查看。'),
      ],
      const SizedBox(height: 18),
      ReviewGrid([
        _input('target'),
        _input('actual', hint: '可留空，稍后补填'),
        _input('threshold')
      ]),
      const SizedBox(height: 8),
      Text(unit == '%'
          ? '目标和实际值按 % 填写，差额和阈值用个百分点。例如从 3% 到 5%，差额为 2 个百分点。'
          : '阈值与指标单位一致。'),
      const Text('实际值可留空。未达标时，不利差额达到阈值为严重偏离，否则为预警。'),
      const SizedBox(height: 16),
      _input('source', hint: '如：月度经营报表'),
      ConfirmWrite(model,
          scope: row == null ? '确认新增本企业经营指标' : '确认保存本期调整，供本企业管理员查看',
          label: row == null ? '确认新建指标' : '确认调整',
          checked: checked,
          change: (value) => setState(() => checked = value),
          submit: _save,
          cancel:
              row == null ? () => Navigator.pop(context) : () => model.begin()),
    ]);
  }
}

class MetricDraft extends StatefulWidget {
  final MetricModel model;
  const MetricDraft(this.model, {super.key});
  @override
  State<MetricDraft> createState() => _MetricDraftState();
}

class _MetricDraftState extends State<MetricDraft> {
  MetricModel get model => widget.model;
  bool checked = false;
  Future<void> _pick() async {
    if (!model.check()) return;
    final repository = model.repository.matters;
    final item = await showDialog<SourceChoice>(
        context: context,
        builder: (_) =>
            MatterSourceDialog(repository, const [], intelligenceOnly: true));
    if (!mounted || !model.check() || item == null) return;
    _select(item);
  }

  void _select(SourceChoice? item) {
    if (item == model.choice) return;
    checked = false;
    model.select(item);
  }

  @override
  Widget build(BuildContext context) {
    final selected = model.choice;
    return MatterSection('准备决策草稿', [
      const Text('可直接使用本期指标，也可选择一份本人已完成的情报，核对影响后再生成。每人每个指标版本限一份。'),
      Wrap(spacing: 10, children: [
        TextButton.icon(
            onPressed: model.ready ? _pick : null,
            icon: const Icon(Icons.article_outlined),
            label: Text(selected == null ? '选择情报' : '更换情报')),
        if (selected != null)
          TextButton(
              onPressed: model.ready ? () => _select(null) : null,
              child: const Text('移除情报')),
      ]),
      if (selected != null) ...[
        recordLine('已选情报', '${selected.title} · v${selected.source.version}'),
        DropdownButtonFormField<String>(
            key: ObjectKey(selected),
            isExpanded: true,
            initialValue: model.impact,
            decoration: const InputDecoration(labelText: '影响方向'),
            items: [
              for (final e in impacts.entries)
                DropdownMenuItem(value: e.key, child: Text(e.value))
            ],
            onChanged: model.ready
                ? (value) {
                    checked = false;
                    model.describe(kind: value);
                  }
                : null),
        const SizedBox(height: 14),
        TextField(
            key: ValueKey(selected),
            enabled: model.ready,
            minLines: 2,
            maxLines: 5,
            maxLength: 300,
            decoration: const InputDecoration(
                labelText: '判断依据', hintText: '说明情报如何影响本期指标'),
            onChanged: (text) {
              checked = false;
              model.describe(text: text);
            }),
        if (model.analysis case final insight?) ...[
          recordLine('影响分析', insight.analysis),
          recordLine('行动建议', insight.recommendation),
        ] else ...[
          if (model.busy) const LinearProgressIndicator(),
          if (model.error case final message?) MatterError(message),
          Wrap(alignment: WrapAlignment.end, spacing: 10, children: [
            TextButton(
                onPressed: model.ready ? () => model.begin() : null,
                child: const Text('取消填写')),
            FilledButton(
                onPressed: model.ready ? model.analyze : null,
                child: const Text('分析影响')),
          ]),
        ],
      ],
      if (model.canConfirm)
        ConfirmWrite(model,
            scope:
                '确认用指标 v${model.data!.current!.version}${selected == null ? '' : '及所选情报与判断依据'}生成本人决策草稿。不会自动提交审批或派发行动。',
            label: '生成决策草稿',
            checked: checked,
            change: (value) => setState(() => checked = value),
            submit: () => model.draft(confirmed: checked),
            cancel: () => model.begin()),
    ]);
  }
}
