import '../../core/api.dart';
import '../actions/action_repository.dart';
import '../actions/review_data.dart';
import '../lessons/record_model.dart';
import 'matter_repository.dart';

/// 单项和整体均按接口保留十进制原文。只统计已处理完的复盘，不把不同
/// 分母、口径或期间的行动 KPI 相加，不用履约进度推算经营达标。
class MetricResult {
  final int version;
  final String indicator, unit, target, actual, variance, direction, start, end;
  final bool met;
  MetricResult(Json row)
      : version = row['version'],
        indicator = row['indicator'],
        unit = row['unit'],
        target = row['target'],
        actual = row['actual'],
        variance = row['variance'],
        met = row['met'],
        direction = row['direction'],
        start = row['period_start'],
        end = row['period_end'];
}

class Evaluation extends MetricResult {
  final bool stale;
  final Map<String, String> values;
  Evaluation(super.row)
      : stale = row['stale'],
        values = Map.unmodifiable(
            {for (final k in evaluationFields.keys) k: row[k] as String});
}

class SummaryAction {
  final String id, title, status;
  final int progress;
  final String? reviewStatus;
  final MetricResult? review;
  SummaryAction(Json row)
      : id = row['action_id'],
        title = row['title'],
        status = row['status'],
        progress = row['progress'],
        reviewStatus = row['review']?['status'],
        review = row['review'] == null ? null : MetricResult(row['review']);
  bool get resolved =>
      status == 'completed' &&
      const {'confirmed', 'dismissed'}.contains(reviewStatus);
}

class BusinessSummary {
  final String goal, metric, option, snapshot;
  final int total, completed, cancelled, reviewed, metCount;
  final List<SummaryAction> items;
  final Evaluation? evaluation;
  BusinessSummary(Json row)
      : goal = row['goal'],
        metric = row['metric'],
        option = row['option_name'],
        snapshot = row['snapshot'],
        total = row['total'],
        completed = row['completed'],
        cancelled = row['cancelled'],
        reviewed = row['reviewed'],
        metCount = row['met_count'],
        items = List<Json>.from(row['items']).map(SummaryAction.new).toList(),
        evaluation =
            row['evaluation'] == null ? null : Evaluation(row['evaluation']) {
    if (snapshot.isEmpty ||
        items.length != total ||
        items.map((e) => e.id).toSet().length != total ||
        items.where((a) => a.status == 'cancelled').length != cancelled) {
      throw ApiFailure('行动清单不完整，请重新加载');
    }
  }

  String? get blocked {
    if (total - cancelled < 2) return '至少需要两项未取消的行动，才能提交综合评价。';
    if (reviewed != total - cancelled ||
        items.any((a) => a.status != 'cancelled' && !a.resolved)) {
      return '请先验收全部未取消的行动，并逐项完成复盘确认或放弃沉淀。';
    }
    return null;
  }
}

class SummaryModel extends RecordModel<BusinessSummary> {
  final MatterRepository repository;
  final ActionOrigin origin;
  SummaryModel(this.repository, this.origin);
  bool editing = false;
  Map<String, String> errors = const {};
  @override
  bool get sessionActive => repository.active;
  @override
  Future<BusinessSummary> read() async =>
      BusinessSummary(await repository.summary(origin));
  @override
  Future<BusinessSummary> post(Json body) async {
    final response =
        BusinessSummary(await repository.summary(origin, body: body));
    if ((response.evaluation?.version ?? 0) <= (body['version'] as int)) {
      throw ApiFailure('暂未收到最新综合评价');
    }
    return response;
  }

  @override
  bool sameRevision(BusinessSummary old, BusinessSummary next) =>
      old.snapshot == next.snapshot &&
      old.evaluation?.version == next.evaluation?.version;
  @override
  void resetEditor() {
    editing = false;
    errors = const {};
  }

  void edit(bool value) {
    if (!check() || data == null || data!.blocked != null) return;
    editing = value;
    notice = error = null;
    errors = const {};
    signal();
  }

  Future<void> save(Map<String, String> input,
      {required bool confirmed}) async {
    final current = data;
    if (!check() ||
        !confirmed ||
        !editing ||
        current == null ||
        current.blocked != null) {
      return;
    }
    errors = reviewErrors(input, evaluation: true);
    if (errors.isNotEmpty) {
      warn('请核对${evaluationFields[errors.keys.first]}：${errors.values.first}');
      return;
    }
    // 首评版本为 0；重评使用旧评价版本和当前行动指纹，二者不可互相替代。
    await send({
      'matter_version': origin.version,
      'snapshot': current.snapshot,
      'version': current.evaluation?.version ?? 0,
      for (final key in evaluationFields.keys) key: input[key]!.trim(),
    }, confirmed: confirmed);
  }
}
