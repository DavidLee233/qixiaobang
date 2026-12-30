/// 情报成果的纯展示投影。只接收已由现有任务会话读取的 intelligence.v1
/// 数据，不联网、不判定变化、不建立或推进基线，也不改变后端权限和用量语义。
/// 新字段逐项检查类型，缺失或异常计数显示待核对，不能伪装成零或成功。
/// 投影只保留中文说明，不保留原始诊断对象，不用于构造任何公开分享正文。
class IntelligenceJudgmentModel {
  final String ruleLabel;
  final String acceptedLabel;
  final String suppressedLabel;
  final bool isBaseline;
  final List<String> baselineLines;
  final List<String> suppressionLines;

  IntelligenceJudgmentModel._(
      this.ruleLabel,
      this.acceptedLabel,
      this.suppressedLabel,
      this.isBaseline,
      this.baselineLines,
      this.suppressionLines);

  factory IntelligenceJudgmentModel.fromJson(Map judgment) {
    final rule = judgment['rule_version'];
    final baseline = rule == 'baseline-v1';
    final suppressed = judgment['suppressed'];
    // 合计延续旧版兼容行为；原因详情只翻译固定白名单，不回显未知键。
    final total = suppressed is Map &&
            suppressed.values.every((value) => value is int && value >= 0)
        ? suppressed.values.fold<int>(0, (sum, value) => sum + (value as int))
        : null;
    final counts = judgment['baseline'];
    return IntelligenceJudgmentModel._(
      switch (rule) {
        'legacy' => '旧版规则',
        'evidence-v1' => '可核验变化规则',
        'baseline-v1' => '跨周期事实基线',
        _ => '待核对',
      },
      _count(judgment['accepted']),
      _count(total),
      baseline,
      List<String>.unmodifiable([
        if (baseline)
          for (final entry in const {
            'observed': '采样事实数',
            'created': '新建基线数',
            'advanced': '推进基线数',
            'unchanged': '事实未变数',
          }.entries)
            '${entry.value}：${_count(counts is Map ? counts[entry.key] : null)}',
      ]),
      List<String>.unmodifiable([
        if (baseline && suppressed is Map)
          for (final entry in const {
            'baseline_created': '首次有效采样已建基线，不提醒',
            'fact_unchanged': '事实值未变化，不提醒',
            'older_observation': '发布时间未更新，不推进基线',
            'conflicting_observation': '事实观测冲突，不推进基线',
            'quote_not_located': '引文未能定位，不推进基线',
            'outside_watch_scope': '不在关注范围内，不推进基线',
            'web_evidence_required': '缺少有效网页证据，不推进基线',
            'usage_unverified': '用量未经可靠核验，不推进基线',
            'baseline_capacity_reached': '事实基线数量已达上限，请联系运营核对',
            'baseline_unavailable': '基线暂不可用，待核对',
          }.entries)
            if (suppressed[entry.key] is int && suppressed[entry.key] > 0)
              '${entry.value}：${suppressed[entry.key]}',
      ]),
    );
  }

  static String _count(dynamic value) =>
      value is int && value >= 0 ? '$value' : '待核对';
}

/// 前后值仍取旧 item 字段，不从 summary、comparison 或背景推导数值。
/// 只显示事实变化的字符串值，缺字段或错误嵌套类型时不展开原始对象。
List<String> intelligenceFactValueLines(Map item) => [
      if (item['change_type'] == 'fact_change')
        for (final entry in const {'before': '前值', 'after': '后值'}.entries)
          if (item[entry.key] is String &&
              (item[entry.key] as String).trim().isNotEmpty)
            '${entry.value}：${(item[entry.key] as String).trim()}',
    ];

/// 仅为本人任务页生成比较说明，保持 items 的旧形态及可选 comparison。
/// previous_task_id 是后端内部定位：即使它是字符串也不进入投影，亦不提供
/// 跳转、下载或分享能力。未知字段和嵌套对象不转字符串，防止诊断对象泄漏。
List<String> intelligenceComparisonLines(dynamic comparison) {
  if (comparison is! Map) return const [];
  return [
    for (final entry in const {
      'subject': '比较主体',
      'metric': '比较指标',
      'period': '比较期间',
      'unit': '比较单位',
      'publisher': '发布站点',
      'previous_observed_at': '前次发布时间',
      'current_observed_at': '本次发布时间',
    }.entries)
      if (comparison[entry.key] is String &&
          (comparison[entry.key] as String).trim().isNotEmpty)
        '${entry.value}：${(comparison[entry.key] as String).trim()}',
  ];
}

/// 通用 Details 会递归展开所有字段，故本人情报详情必须在交付给它之前
/// 收窄到基础元数据白名单。result 只能交给专用成果 View；comparison、
/// judgment、内部任务引用及未来新增诊断字段均不能由通用详情兜底回显。
Map<String, dynamic> intelligenceTaskMetadata(dynamic task) => {
      if (task is Map)
        for (final key in [
          'title',
          'status',
          'created_at',
          'updated_at',
          'version'
        ])
          if (task[key] is String || task[key] is int)
            key:
                key == 'status' ? intelligenceTaskStatus(task[key]) : task[key],
    };

/// 情报任务列表也不直接回显后端 reason 或未知状态码。
String intelligenceTaskStatus(dynamic status) => switch (status) {
      'queued' => '待执行',
      'running' => '执行中',
      'succeeded' => '已完成',
      'failed' => '失败',
      'blocked' => '受限',
      'cancelled' => '已取消',
      _ => '状态待核对',
    };
