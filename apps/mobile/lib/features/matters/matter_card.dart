import 'dart:math';

import '../../core/api.dart';

const matterStates = {
  'draft': '草稿',
  'pending': '待审批',
  'approved': '已批准',
  'rejected': '已驳回',
  'deferred': '已暂缓',
  'needs_info': '待补证',
};

const outcomes = {
  'approved': '批准',
  'rejected': '驳回',
  'deferred': '暂缓',
  'needs_info': '退回补证',
};

const sourceKinds = {
  'message': '消息',
  'meeting': '会议',
  'report': '报告',
  'intelligence': '情报',
};

/// 不使用标题、人员编号或正文作请求键。方案编号在新增时产生，改名或删除
/// 其他方案都不重排编号，避免历史决定指向另一方案。
String matterKey() {
  final random = Random.secure();
  return List.generate(
      16, (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0')).join();
}

typedef MatterSource = ({String kind, String id, int version});

/// 对话的消息列表已按本人鉴权。只接收有真实版本的用户消息，不以任务号、
/// 助手回答、临时流输出或默认版本代替。服务端保存时再次核对归属和版本。
MatterSource? messageReference(Json row) {
  final id = row['id'], version = row['version'];
  if (row['role'] != 'user' ||
      (row['status'] ?? 'active') != 'active' ||
      id is! String ||
      id.trim().isEmpty ||
      version is! int ||
      version < 1) {
    return null;
  }
  return (kind: 'message', id: id, version: version);
}

Json sourceFields(MatterSource source) =>
    {'kind': source.kind, 'id': source.id, 'version': source.version};

/// 草稿与服务端回执分开持有。只在点击保存时取白名单字段，不能把页面状态、
/// 历史审批、原始消息或操作者身份带入 card。可选字段缺省时统一填空。
class MatterCard {
  static const core = {'title': '事项标题', 'question': '经营问题', 'goal': '目标'};
  static const analysis = {
    'assumptions': '待验证的假设',
    'gaps': '信息缺口',
    'inference': '推断与依据'
  };
  static const conclusion = {
    'recommendation': '建议方案与理由',
    'dissent': '反方意见',
    'next_step': '下一步',
    'metric': '验收指标'
  };
  static const optionFields = {
    'name': '方案名称',
    'benefit': '收益',
    'risk': '风险',
    'cost': '成本'
  };
  static const limits = {
    'title': 100,
    'goal': 1000,
    'name': 100,
    'statement': 1000,
    'source': 500
  };

  final Json text;
  final List<Json> facts, options;
  final List<MatterSource> sources;

  MatterCard([Json card = const {}, bool owner = true])
      : text = {
          for (final field in {...core, ...analysis, ...conclusion}.keys)
            field: (card[field] ?? '') as String
        },
        facts = [
          for (final row in card['facts'] ?? const [])
            {
              'statement': row['statement'] as String,
              'source': row['source'] as String,
              'verified': row['verified'] as bool
            }
        ],
        options = [
          for (final row in card['options'] ?? const [])
            {
              'id': row['id'] as String,
              for (final field in optionFields.keys)
                field: (row[field] ?? '') as String
            }
        ],
        sources = [
          if (owner)
            for (final row in card['sources'] ?? const [])
              (
                kind: row['kind'] as String,
                id: row['id'] as String,
                version: row['version'] as int
              )
        ];

  String? optionName(String? id) {
    for (final option in options) {
      if (option['id'] == id) return option['name'] as String;
    }
    return null;
  }

  Json toJson() => {
        for (final field in text.entries)
          field.key: (field.value as String).trim(),
        'facts': [
          for (final fact in facts)
            {
              'statement': fact['statement'].trim(),
              'source': fact['source'].trim(),
              'verified': fact['verified']
            }
        ],
        'options': [
          for (final option in options)
            {
              'id': option['id'],
              for (final key in optionFields.keys) key: option[key].trim()
            }
        ],
        'sources': sources.map(sourceFields).toList(),
      };

  /// 草稿允许未完成推演，但新增的一条事实或方案本身必须可定位。
  /// 按 Unicode 码点计数，避免把一个扩展汉字当成两个字符。
  String? validate({bool submit = false}) {
    String? check(Json row, String key, String label, bool required) {
      final value = (row[key] as String? ?? '').trim();
      final max = limits[key] ?? 2000;
      if (required && value.isEmpty) return '请填写$label';
      if (value.runes.length > max) return '$label最多 $max 字';
      return null;
    }

    for (final field in {...core, ...analysis, ...conclusion}.entries) {
      final error =
          check(text, field.key, field.value, core.containsKey(field.key));
      if (error != null) return error;
    }
    if (facts.length > 12 || sources.length > 12) return '事实和来源各最多 12 条';
    if (options.length > 5) return '最多添加 5 个方案';
    final references = <(String, String)>{};
    for (final source in sources) {
      if (!references.add((source.kind, source.id))) {
        return '同一资料仅可选择一个版本';
      }
      if (!sourceKinds.containsKey(source.kind) ||
          source.id.trim().isEmpty ||
          source.version < 1) {
        return '请检查来源类型、编号和版本';
      }
    }
    for (final (index, fact) in facts.indexed) {
      final error = check(fact, 'statement', '事实 ${index + 1}', true) ??
          check(fact, 'source', '事实 ${index + 1} 的出处', true);
      if (error != null) return error;
    }
    final ids = <String>{}, names = <String>{};
    for (final (index, option) in options.indexed) {
      final id = option['id'] as String;
      if (!RegExp(r'^[A-Za-z0-9_-]{1,36}$').hasMatch(id) || !ids.add(id)) {
        return '方案编号无效或重复，请移除后重新添加';
      }
      for (final field in optionFields.entries) {
        final error = check(option, field.key,
            '方案 ${index + 1} 的${field.value}', field.key == 'name' || submit);
        if (error != null) return error;
      }
      if (submit && !names.add(option['name'].trim().toLowerCase())) {
        return '请为各方案填写不同的名称';
      }
    }
    if (!submit) return null;
    if (names.length < 2) return '提交前请至少添加两个不同名的方案';
    if (facts.isEmpty && text['gaps'].trim().isEmpty) return '请添加事实或填写信息缺口';
    for (final key in ['inference', 'recommendation', 'next_step', 'metric']) {
      if (text[key].trim().isEmpty) {
        return '请填写${analysis[key] ?? conclusion[key]}';
      }
    }
    return null;
  }
}
