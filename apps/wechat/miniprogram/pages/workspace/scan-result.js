// 本人任务的 intelligence.v1 展示投影。变化、去重和基线均由服务端判断，
// 不根据摘要猜前后值，不把背景当事实，不展开供应商诊断、内部定位或上次任务编号。
const { check } = require('./op-guard')
const text = x => typeof x === 'string' ? x.trim() : ''
const count = n => Number.isSafeInteger(n) && n >= 0 ? String(n) : '待核对'
const rules = { legacy: '旧版规则', 'evidence-v1': '可核验变化规则', 'baseline-v1': '跨周期事实基线' }
const reasons = {
  baseline_created: '首次采样已建基线', fact_unchanged: '事实值未变化', older_observation: '发布时间未更新',
  conflicting_observation: '观测冲突', quote_not_located: '引文未定位', outside_watch_scope: '不在关注范围',
  web_evidence_required: '缺少有效网页证据', usage_unverified: '用量未经核验',
  baseline_capacity_reached: '基线数量已达上限', baseline_unavailable: '基线暂不可用',
  duplicate_evidence: '重复证据', invalid_comparison: '比较条件不符',
  comparison_not_located: '前后值未定位', no_verifiable_change: '没有可核验变化'
}
const comparison = { subject: '比较主体', metric: '比较指标', period: '比较期间', unit: '比较单位',
  publisher: '发布站点', previous_observed_at: '前次发布时间', current_observed_at: '本次发布时间' }

function judgmentLines(j) {
  if (!j) return []
  const rule = text(j.rule_version)
  const suppressed = j.suppressed
  const counts = suppressed && typeof suppressed === 'object' && !Array.isArray(suppressed)
    ? Object.values(suppressed) : null
  const total = counts && counts.every(n => Number.isSafeInteger(n) && n >= 0)
    ? counts.reduce((a, b) => a + b, 0) : null
  const lines = [Object.keys(rules).includes(rule) ? rules[rule] : '规则待核对',
    '候选：' + count(j.considered) + ' · 采纳：' + count(j.accepted) + ' · 抑制：' + count(total)]
  if (rule === 'baseline-v1') {
    const labels = { observed: '采样事实数', created: '新建基线数', advanced: '推进基线数', unchanged: '事实未变数' }
    for (const k of Object.keys(labels)) lines.push(labels[k] + '：' + count(j.baseline && j.baseline[k]))
  }
  for (const key of Object.keys(reasons)) {
    const n = suppressed && suppressed[key]
    if (Number.isSafeInteger(n) && n > 0) lines.push(reasons[key] + '：' + n)
  }
  return lines
}

function citations(rows, context) {
  const kinds = context ? { company_profile: '已发布企业档案', memory: '已确认记忆' }
    : { message: '对话原始输入', web: '公开网页' }
  const map = new Map()
  check(Array.isArray(rows) && rows.length <= (context ? 4 : 64) && (context || rows.length))
  for (const source of rows) {
    const id = context ? source.context_id : source.source_id
    check(typeof id === 'string' && (context ? /^c[1-4]$/ : /^s(?:[1-9]|[1-5]\d|6[0-4])$/).test(id) &&
      !map.has(id) && Object.keys(kinds).includes(source.kind))
    const url = text(source.url).split(/[?#]/)[0]
    const web = source.kind === 'web'
    map.set(id, [id, kinds[source.kind], text(source.title),
      Number.isSafeInteger(source.version) && source.version > 0 && '版本 ' + source.version,
      context && text(source.locator), text(source.observed_at), web && text(source.fetched_at),
      web && /^https:\/\/[a-z0-9.-]+(?::443)?(?:\/[^\s\\]*)?$/i.test(url) && url].filter(Boolean).join(' · '))
  }
  return map
}

function explain(item, facts, contexts) {
  const ids = item.source_ids
  const refs = item.context_ids === undefined ? [] : item.context_ids
  const quotes = item.quotes === undefined ? [] : item.quotes
  check(text(item.summary) && Array.isArray(ids) && ids.length && ids.length <= facts.size &&
    ids.every(id => facts.has(id)) && new Set(ids).size === ids.length &&
    Array.isArray(refs) && refs.every(id => contexts.has(id)) && new Set(refs).size === refs.length &&
    Array.isArray(quotes) && quotes.length <= 8)
  const lines = []
  if (item.change_type === 'fact_change') {
    lines.push('事实变化', '前值：' + (text(item.before) || '待核对'), '后值：' + (text(item.after) || '待核对'))
  } else if (item.change_type === 'new_event') lines.push('新事件')
  for (const key of Object.keys(comparison)) {
    const value = item.comparison && text(item.comparison[key])
    if (value) lines.push(comparison[key] + '：' + value)
  }
  lines.push('事实依据：' + ids.join('、'))
  for (const q of quotes) {
    check(ids.includes(q.source_id) && text(q.text))
    lines.push(q.source_id + ' 引文：' + q.text.trim())
  }
  if (refs.length) lines.push('关联背景：' + refs.join('、'))
  return { summary: item.summary.trim(), lines }
}

function scanResult(value) {
  if (!value || value.schema !== 'intelligence.v1' || !Array.isArray(value.items) ||
      value.items.length > 64 || value.no_update !== (value.items.length === 0)) return null
  // 事实引用断链不能回退到未经核对的摘要；旧版无 judgment 仍可凭本次来源阅读。
  try {
    const facts = citations(value.sources, false)
    const j = value.judgment
    const contexts = citations(j && j.context_sources !== undefined ? j.context_sources : [], true)
    // 原结果中的计数是模型用量，不是帮豆结算。旧结果可无计数，缺值不可填零。
    const usage = value.usage && typeof value.usage === 'object' && !Array.isArray(value.usage)
      ? '模型用量（tokens）：输入 ' + count(value.usage.input_tokens) + ' · 输出 ' + count(value.usage.output_tokens) : ''
    return { generated: text(value.generated_at), noUpdate: value.no_update, usage,
      judgment: judgmentLines(j), items: value.items.map((item, position) => ({
        position, ...explain(item, facts, contexts)
      })),
      sources: Array.from(facts.values()), backgrounds: Array.from(contexts.values()) }
  } catch (_) { return null }
}

module.exports = { scanResult, rules }
