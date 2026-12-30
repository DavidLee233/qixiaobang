import '../../core/api.dart';
import 'action_model.dart' show beijingToday, dateText, validDue;

enum ReviewOperation {
  save(''),
  confirm('/confirm'),
  dismiss('/dismiss');

  final String suffix;
  const ReviewOperation(this.suffix);
}

typedef ReviewWrite = ({ReviewOperation operation, Json body});

const directions = {'at_least': '不低于', 'at_most': '不高于'};
const reviewSteps = {
  'continue': '继续执行',
  'adjust': '调整做法',
  'stop': '停止执行',
  'redecide': '重新决策'
};
const reviewStates = {
  'pending': '待确认',
  'confirmed': '已确认',
  'dismissed': '已放弃沉淀'
};

/// 保存只允许这些观测字段。改稿时从回执按白名单摘取，不把服务端的
/// 达标判断、身份、记忆编号、时间戳或原批准内容混入下一次请求。
const metricFields = {
  'period_start': '开始日期',
  'period_end': '结束日期',
  'indicator': '指标口径',
  'unit': '单位',
  'direction': '达标方向',
  'target': '目标值',
  'actual': '实际值',
  'source': '数据出处',
};

const evaluationFields = {
  ...metricFields,
  'analysis': '综合分析',
  'next_step': '下一步',
};

const reviewFields = {
  ...metricFields,
  'deviation': '执行偏差',
  'cause': '原因分析',
  'next_step': '下一步',
  'lesson': '经验',
  'conditions': '适用条件',
  'valid_until': '有效至',
};

int reviewLimit(String field) => switch (field) {
      'indicator' => 100,
      'unit' => 20,
      _ => 1000,
    };

/// 使用十进制原文传输，保留负号和尾零，绝不通过浮点数转换或本地
/// 推断达标。日期经日历回读排除自动溢出，再按固定宽度比较北京自然日。
final _decimal = RegExp(r'^-?[0-9]{1,12}(\.[0-9]{1,6})?$');
Map<String, String> reviewErrors(Map<String, String> values,
    {DateTime? now, bool evaluation = false}) {
  final labels = evaluation ? evaluationFields : reviewFields;
  final today = dateText(beijingToday(now));
  final errors = <String, String>{};
  for (final field in labels.keys) {
    final v = values[field]?.trim() ?? '';
    final name = labels[field]!;
    final limit = reviewLimit(field);
    if (v.isEmpty || v.contains('\x00')) {
      errors[field] = '请填写有效的$name';
    } else if (field == 'period_start' ||
        field == 'period_end' ||
        field == 'valid_until') {
      if (!validDue(v, DateTime.utc(1))) {
        errors[field] = '请按 YYYY-MM-DD 填写有效日期';
      } else if (field == 'valid_until'
          ? v.compareTo(today) < 0
          : v.compareTo(today) > 0) {
        errors[field] = field == 'valid_until' ? '不能早于北京时间今天' : '不能晚于北京时间今天';
      }
    } else if (field == 'target' || field == 'actual') {
      if (!_decimal.hasMatch(v)) errors[field] = '请填十进制数，整数最多 12 位，小数最多 6 位';
    } else if ((field == 'direction' && !directions.containsKey(v)) ||
        (field == 'next_step' && !reviewSteps.containsKey(v))) {
      errors[field] = '请选择$name';
    } else if (v.runes.length > limit) {
      errors[field] = '$name不能超过 $limit 字';
    }
  }
  if (!errors.containsKey('period_start') &&
      !errors.containsKey('period_end') &&
      values['period_start']!.trim().compareTo(values['period_end']!.trim()) >
          0) {
    errors['period_end'] = '结束日期不能早于开始日期';
  }
  return errors;
}

class ReviewDetail {
  final String status, variance;
  final int version;
  final bool met;
  final DateTime created, updated;
  final DateTime? confirmed;
  final String? memoryId, confirmedBy;
  final Map<String, String> values;
  ReviewDetail(Json data, String id)
      : status = data['status'],
        version = data['version'],
        variance = data['variance'],
        met = data['met'],
        created = DateTime.parse(data['created_at']),
        updated = DateTime.parse(data['updated_at']),
        confirmed = data['confirmed_at'] == null
            ? null
            : DateTime.parse(data['confirmed_at']),
        memoryId = data['memory_id'],
        confirmedBy = data['confirmed_by'],
        values = Map.unmodifiable(
            {for (final key in reviewFields.keys) key: data[key] as String}) {
    if (data['id'] != id ||
        version < 1 ||
        !reviewStates.containsKey(status) ||
        (status == 'confirmed' &&
            (confirmed == null || confirmedBy == null || memoryId == null)) ||
        !directions.containsKey(values['direction']) ||
        !reviewSteps.containsKey(values['next_step'])) {
      throw ApiFailure('复盘回执不匹配，请重新核对');
    }
  }

  bool get expired =>
      values['valid_until']!.compareTo(dateText(beijingToday())) < 0;
}

/// 未建立复盘时仅 review 为空。原目标、指标和方案始终来自服务端核验的
/// 批准版本，不能用行动标题或验收标准补齐，更不能用完成进度代替实绩。
class ReviewContext {
  final int actionVersion, matterVersion;
  final String matterId, goal, metric, optionName;
  final ReviewDetail? review;
  ReviewContext(Json data, String id)
      : actionVersion = data['action_version'],
        matterId = data['matter_id'],
        matterVersion = data['matter_version'],
        goal = data['goal'],
        metric = data['metric'],
        optionName = data['option_name'],
        review =
            data['review'] == null ? null : ReviewDetail(data['review'], id) {
    if (data['action_id'] != id ||
        !data.containsKey('review') ||
        actionVersion < 1 ||
        matterVersion < 1) {
      throw ApiFailure('行动与复盘不匹配，请返回行动核对');
    }
  }
}
