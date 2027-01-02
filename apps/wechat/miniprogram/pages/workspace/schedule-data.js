// 定时扫描是本人独立的公开检索意愿，关联设置与情报总开关共享另一个版本。
// 只读取配置和历史摘要，不拉取档案、记忆、关注正文或历史任务原件。
const { check, valid } = require('./op-guard')
const automation = '/intelligence/automation'
const association = '/intelligence/association'
const rules = ['legacy', 'evidence-v1', 'baseline-v1']
const labels = ['常规判断', '本次证据对照', '跨周期事实基线']
const count = n => Number.isSafeInteger(n) && n >= 0
const flag = value => typeof value === 'boolean'
const nullable = value => value === null || typeof value === 'string'

function queriesOf(values, enabled) {
  check(Array.isArray(values) && values.length <= 3 && (!enabled || values.length > 0),
    '启用时请填写 1～3 条公开关键词，每行一条。')
  const queries = values.map(raw => {
    check(typeof raw === 'string' && raw.trim() && Array.from(raw.trim()).length <= 160,
      '每条关键词限 1～160 字，请删除空行。')
    // 与服务端结构筛查配合。全角符号同样拦截，筛查不代替本人逐次确认公开性。
    check(!/[:：][/／]{2}|[@＠]|[\x00-\x1f\x7f]|[0-9０-９]{11,}|\bsk[-_]|\beyJ[A-Za-z0-9_-]{10,}/i.test(raw),
      '请勿填写网址、联系方式、凭据或控制字符。')
    return raw.trim()
  })
  check(new Set(queries).size === queries.length, '公开关键词不能重复。')
  return queries
}

function localTime(value) {
  // 仅接受带时区的服务端时间，不能把无时区文本当成本机时间或把空值转成 1970 年。
  check(typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value))
  const date = new Date(value)
  check(Number.isFinite(date.getTime()))
  const pad = n => String(n).padStart(2, '0')
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes())
}

function planOf(data) {
  check(data && count(data.version) && flag(data.enabled) && flag(data.deployment_ready) &&
    count(data.interval_hours) && data.interval_hours >= 1 && data.interval_hours <= 168 && nullable(data.attention))
  const attention = data.attention === null ? '' : data.attention === 'collection_outcome_unknown' ?
    '上次采集结果未知，后续周期已暂停。请先核对，不会自动重发。' : '计划需重新核对，请检查授权和关注方向。'
  return { version: data.version, enabled: data.enabled, hours: data.interval_hours,
    keywords: queriesOf(data.queries, data.enabled).join('\n'), ready: data.deployment_ready, attention,
    next: data.next_run_at === null ? '' : localTime(data.next_run_at) }
}

function associationOf(data) {
  check(data && count(data.version) && flag(data.use_company_profile) && flag(data.use_memories) &&
    rules.includes(data.change_rule))
  return { version: data.version, company: data.use_company_profile, memories: data.use_memories,
    rule: rules.indexOf(data.change_rule) }
}

const states = new Map([
  ['queued', '等待采集'], ['running', '正在采集'], ['enqueued', '已交情报任务，请到扫描记录查看'],
  ['empty', '来源为空，证据不足，无法判断是否变化'], ['failed', '采集失败，请人工核对'],
  ['cancelled', '已取消'], ['blocked', '采集受限，请核对授权和配置']
])
function runOf(row) {
  check(row && valid(row.id) && typeof row.status === 'string' && nullable(row.reason) &&
    count(row.source_count) && row.source_count <= 3)
  let state = states.get(row.status) || '采集结果未知，不自动重发，请人工核对'
  if (row.status === 'blocked') {
    if (row.reason === 'external_sources_busy') state = '外部资料服务正忙，本次扫描已停止'
    if (row.reason === 'external_sources_budget_exhausted') state = '今日外部资料处理已达上限，本次扫描已停止'
  }
  // 服务端在撤权、计划换代时隐藏引用。即使旧响应残留来源数，也不提供任务跳转或展示原始原因。
  const sources = row.status === 'enqueued' && valid(row.task_id) && row.source_count > 0 ? row.source_count : null
  return { id: row.id, time: localTime(row.created_at), state, sources }
}

async function readSchedule(api, data) {
  const { number } = data
  check(count(number) && number > 0)
  const [config, options, history] = await Promise.all([
    api.get(automation), api.get(association), api.get(automation + '/runs?page=' + number + '&page_size=20')
  ])
  check(history && history.page === number && history.page_size === 20 && count(history.total) &&
    Array.isArray(history.items) && history.items.length <= Math.min(20, Math.max(0, history.total - (number - 1) * 20)))
  const plan = planOf(config)
  const rows = history.items.map(runOf)
  check(new Set(rows.map(r => r.id)).size === rows.length)
  if (!plan.enabled) rows.forEach(row => { row.sources = null })
  return { view: { plan, association: associationOf(options), labels, rows, number, total: history.total,
    pages: Math.ceil(history.total / 20) } }
}

module.exports = { automation, association, rules, labels, queriesOf, planOf, associationOf, readSchedule }
