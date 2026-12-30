import '../../core/api.dart';
import '../../core/resource.dart';
import '../actions/action_model.dart' show validDue;
import '../actions/review_data.dart' show directions;
import '../matters/matter_repository.dart';
import '../tasks/report_plan.dart';

const risks = {
  'critical': '严重偏离',
  'warning': '预警',
  'healthy': '达标',
  'pending': '待填实绩'
};
const impacts = {'threat': '威胁', 'opportunity': '机会', 'uncertain': '尚不确定'};
const metricLabels = {
  'name': '指标名称',
  'unit': '单位',
  'direction': '达标方向',
  'period_start': '开始日期',
  'period_end': '结束日期',
  'target': '目标值',
  'actual': '实际值',
  'threshold': '严重偏离阈值',
  'source': '数据来源',
};
const adjustable = {'target', 'actual', 'threshold', 'source'};
const textLimits = {'name': 60, 'unit': 16, 'source': 200};

/// 金额、比例均用十进制原文。保留精度和负号；未填实绩传 null，零是有效实绩。
/// 期间是业务自然日，允许提前设置目标，不套用已完成行动的复盘日期上限。
final _number = RegExp(r'^-?[0-9]{1,12}(\.[0-9]{1,4})?$');
Map<String, String> metricErrors(Map<String, String> fields,
    {required bool creating}) {
  final errors = <String, String>{};
  for (final key in creating ? metricLabels.keys : adjustable) {
    final v = fields[key]?.trim() ?? '';
    if (key == 'actual' && v.isEmpty) continue;
    if (v.isEmpty || v.contains('\x00')) {
      errors[key] = '请填写${metricLabels[key]}';
    } else if (textLimits.containsKey(key)) {
      if (v.runes.length > textLimits[key]!) {
        errors[key] = '最多 ${textLimits[key]} 字';
      }
    } else if (key == 'direction') {
      if (!directions.containsKey(v)) errors[key] = '请选择达标方向';
    } else if (key.startsWith('period_')) {
      if (!validDue(v, DateTime.utc(1))) errors[key] = '请按 YYYY-MM-DD 填写有效日期';
    } else if (!_number.hasMatch(v)) {
      errors[key] = '请输入十进制数，最多 12 位整数和 4 位小数';
    } else if (key == 'threshold' &&
        v.startsWith('-') &&
        RegExp('[1-9]').hasMatch(v)) {
      errors[key] = '阈值不能为负数';
    }
  }
  if (creating &&
      !errors.containsKey('period_start') &&
      !errors.containsKey('period_end') &&
      fields['period_start']!.trim().compareTo(fields['period_end']!.trim()) >
          0) {
    errors['period_end'] = '结束日期不能早于开始日期';
  }
  return errors;
}

/// 百分比的差值按百分点表达，不再乘除 100。只统一显示，保存仍传本人
/// 填写的原单位，避免同名指标跨期核对时被客户端悄悄改写。
String metricUnit(String unit, {bool difference = false}) =>
    const {'%', '％'}.contains(unit.trim()) ? (difference ? '个百分点' : '%') : unit;

class MetricRow {
  final String id, risk, recommendation;
  final int version;
  final String? gap;
  final Map<String, String> values;
  MetricRow(Json row)
      : id = row['id'],
        risk = row['risk'],
        recommendation = row['recommendation'],
        version = row['version'],
        gap = row['gap'],
        values = Map.unmodifiable({
          for (final key in metricLabels.keys)
            key:
                key == 'actual' ? row[key] as String? ?? '' : row[key] as String
        });
  String get period => '${values['period_start']} 至 ${values['period_end']}';
}

typedef MetricLink = ({
  int version,
  String id,
  int matterVersion,
  String status
});
MetricLink _link(Json row) => (
      version: row['version'] as int,
      id: row['matter_id'] as String,
      matterVersion: row['matter_version'] as int,
      status: row['status'] as String
    );

class MetricRecord {
  final MetricRow? current;
  final List<MetricRow> history;
  final List<MetricLink> links;
  const MetricRecord(
      [this.current, this.history = const [], this.links = const []]);
  MetricRecord.parse(Json row)
      : current = MetricRow(row),
        history = List<Json>.from(row['history']).map(MetricRow.new).toList(),
        links = List<Json>.from(row['links']).map(_link).toList();
  bool get linked => links.any((l) => l.version == current?.version);
}

typedef MetricBatch = ({
  int page,
  int size,
  int total,
  List<MetricRow> items,
  Json health
});
typedef ImpactResult = ({String analysis, String recommendation});

/// 仅传业务字段。企业和本人由服务端从会话核验；查看关联事项与选择情报沿用
/// 同一身份。接口返回前后都检查会话，防止换号或切换地址后消费旧回执。
class MetricRepository {
  final TaskSessionRepository _session;
  final bool admin;
  late final matters = MatterRepository(_session);
  MetricRepository(Repository repository, {required this.admin})
      : _session = TaskSessionRepository(repository);
  bool get active =>
      _session.active && (_session.api.token?.isNotEmpty ?? false);
  void check() {
    if (!active) throw ApiFailure('登录已变化，请重新打开经营指标', status: 401);
    if (!admin) throw ApiFailure('仅限企业管理员查看经营指标', status: 403);
  }

  Future<Json> _request(String path, {Json? query, Json? body}) async {
    check();
    final data = body == null
        ? await _session.get(path, query)
        : await _session.write('POST', path, body);
    check();
    return data as Json;
  }

  Future<MetricBatch> list(int page, String? risk) async {
    final data = await _request('/metrics',
        query: {'page': page, 'page_size': 20, if (risk != null) 'risk': risk});
    return (
      page: data['page'] as int,
      size: data['page_size'] as int,
      total: data['total'] as int,
      items: rows(data).map(MetricRow.new).toList(),
      health: data['health'] as Json
    );
  }

  String _path(String id) {
    if (id.isEmpty || id == '.' || id == '..') throw ApiFailure('无效指标');
    return '/metrics/${Uri.encodeComponent(id)}';
  }

  Future<MetricRecord> detail(String? id, {Json? body}) async {
    if (id == null && body == null) {
      check();
      return const MetricRecord();
    }
    final record = MetricRecord.parse(
        await _request(id == null ? '/metrics' : _path(id), body: body));
    final row = record.current!;
    if (row.id.isEmpty ||
        (id != null && id != row.id) ||
        (body?['version'] != null && row.version <= body!['version'])) {
      throw ApiFailure('指标版本与请求不符，请重新核对');
    }
    return record;
  }

  Future<ImpactResult> analyze(String id, Json body) async {
    final data = await _request('${_path(id)}/analysis', body: body);
    return (
      analysis: data['analysis'] as String,
      recommendation: data['recommendation'] as String
    );
  }

  Future<MetricLink> createMatter(String id, Json body) async {
    final link = _link(await _request('${_path(id)}/matter', body: body));
    if (link.version != body['version'] || link.id.isEmpty) {
      throw ApiFailure('事项关联回执不匹配，请核对指标');
    }
    return link;
  }
}
