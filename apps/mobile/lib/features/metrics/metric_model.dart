import '../../core/api.dart';
import '../lessons/record_model.dart';
import '../matters/matter_repository.dart';
import 'metric_repository.dart';

class MetricsModel extends RecordModel<MetricBatch> {
  final MetricRepository repository;
  int page = 1;
  String? risk;
  MetricsModel(this.repository);

  @override
  bool get sessionActive => repository.active;
  @override
  Future<MetricBatch> read() => repository.list(page, risk);

  Future<void> filter(String? value, {int next = 1}) async {
    if (!check() || next < 1 || (value != null && !risks.containsKey(value))) {
      return;
    }
    risk = value;
    page = next;
    await load();
  }
}

/// 一次只编辑同一期指标或准备一份决策草稿。沿用 RecordModel 的互斥写入、
/// 同键同正文重试与 409 回读。分析没有请求键，不走写入确认通道。
class MetricModel extends RecordModel<MetricRecord> {
  final MetricRepository repository;
  String? _id;
  MetricModel(this.repository, this._id);

  bool editing = false, drafting = false;
  Map<String, String> errors = const {};
  SourceChoice? choice;
  String impact = 'uncertain', reason = '';
  ImpactResult? analysis;
  bool get canDraft => data?.current != null && !data!.linked && !editing;
  bool get canConfirm =>
      drafting && canDraft && (choice == null || analysis != null);

  @override
  bool get sessionActive => repository.active;
  @override
  Future<MetricRecord> read() => repository.detail(_id);
  @override
  bool sameRevision(MetricRecord old, MetricRecord next) =>
      old.current?.version == next.current?.version &&
      old.links.length == next.links.length &&
      old.links.every(next.links.contains);

  @override
  void resetEditor() {
    editing = drafting = false;
    errors = const {};
    choice = null;
    impact = 'uncertain';
    reason = '';
    analysis = null;
  }

  void begin({bool adjust = false, bool draft = false}) {
    if (!check() || data?.current == null || (draft && (!canDraft || adjust))) {
      return;
    }
    resetEditor();
    error = notice = null;
    editing = adjust;
    drafting = draft;
    signal();
  }

  Future<void> save(Map<String, String> values,
      {required bool confirmed}) async {
    final current = data?.current;
    if (!check() ||
        !confirmed ||
        data == null ||
        (current != null && !editing)) {
      return;
    }
    errors = metricErrors(values, creating: current == null);
    if (errors.isNotEmpty) {
      warn('请核对${metricLabels[errors.keys.first]}：${errors.values.first}');
      return;
    }
    // 调整只提交允许变更的四项；期间、单位、方向与指标身份绑定。
    await send({
      if (current != null) 'version': current.version,
      for (final field in current == null ? metricLabels.keys : adjustable)
        field: field == 'actual' && (values[field] ?? '').trim().isEmpty
            ? null
            : values[field]!.trim()
    }, confirmed: confirmed);
  }

  void select(SourceChoice? value) {
    if (!check() ||
        !drafting ||
        (value != null && value.source.kind != 'intelligence')) {
      return;
    }
    choice = value;
    impact = 'uncertain';
    reason = '';
    analysis = null;
    error = null;
    signal();
  }

  void describe({String? kind, String? text}) {
    if (!check() || !drafting || choice == null) return;
    impact = kind ?? impact;
    reason = text ?? reason;
    // 任一条件改变都撤销前一次分析；不能把旧结论配到新的情报或判断上。
    analysis = null;
    error = null;
    signal();
  }

  Json get _basis => {
        'version': data!.current!.version,
        if (choice case final selected?) ...{
          'intelligence_id': selected.source.id,
          'intelligence_version': selected.source.version,
          'impact': impact,
          'reason': reason.trim(),
        },
      };

  Future<void> analyze() async {
    if (!check() || !drafting || !canDraft || choice == null) return;
    if (!impacts.containsKey(impact) ||
        reason.trim().isEmpty ||
        reason.trim().runes.length > 300) {
      warn('请选择影响方向，并填写 1 至 300 字的判断依据');
      return;
    }
    busy = true;
    analysis = null;
    error = notice = null;
    signal();
    try {
      final result = await repository.analyze(_id!, _basis);
      if (active) analysis = result;
    } catch (e) {
      if (!active) return;
      final message = e is ApiFailure ? e.message : '分析失败，请稍后重试';
      if (e is ApiFailure &&
          const {401, 403, 404, 409, 410}.contains(e.status)) {
        // 指标或来源可能已改版、撤权。先卸下引用及分析，再重新核验指标；
        // 不在新版本上重做分析或生成草稿。
        busy = false;
        await load();
        if (active && data != null) error = '$message。已刷新，请重新核对。';
      } else {
        error = message;
      }
    } finally {
      busy = false;
      signal();
    }
  }

  Future<void> draft({required bool confirmed}) async {
    if (!check() || !canConfirm || !confirmed) return;
    await send(_basis, confirmed: confirmed);
  }

  @override
  Future<MetricRecord> post(Json body) async {
    if (drafting) {
      final before = data!;
      final link = await repository.createMatter(_id!, body);
      // 只合并本人的关联回执，保留旧版入口；不自动读取或提交草稿。
      return MetricRecord(
          before.current, before.history, [link, ...before.links]);
    }
    final updated = await repository.detail(_id, body: body);
    if (active) _id = updated.current!.id;
    return updated;
  }
}
