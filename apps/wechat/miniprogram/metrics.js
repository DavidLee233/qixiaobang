// 企业指标的契约适配。按本人会话读取全企业指标与本人事项关联，不从本页数据
// 推断企业健康度，也不在小程序端用浮点数重算差额、阈值或经营结论。
const { check } = require('./api')
const { dateOk } = require('./actions')
const { required, choices } = require('./review')
const { labels } = require('./matters')

const risks = { critical: '严重偏离', warning: '预警', pending: '待填实绩', healthy: '达标' }
const impacts = { threat: '威胁', opportunity: '机会', uncertain: '不确定' }
const options = map => Object.keys(map).map(value => ({ value, label: map[value] }))
const metricData = {
  metricFilters: [{ value: '', label: '全部' }, ...options(risks)], metricImpacts: options(impacts),
  metricNumbers: [{ key: 'target', label: '目标值' }, { key: 'actual', label: '实际值（可留空）' },
    { key: 'threshold', label: '严重偏离阈值（非负）' }]
}
const count = n => Number.isSafeInteger(n) && n >= 0
const positive = n => count(n) && n > 0
const idOk = value => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(value)
const known = (map, key) => typeof key === 'string' && Object.prototype.hasOwnProperty.call(map, key)
const text = value => typeof value === 'string' && value.trim()

function decimal(raw, label, nonnegative = false) {
  const value = typeof raw === 'string' ? raw.trim() : ''
  check(/^-?\d{1,12}(?:\.\d{1,4})?$/.test(value) && !(nonnegative && /^-.*[1-9]/.test(value)),
    label + '须为' + (nonnegative ? '非负' : '') + '十进制数，整数最多 12 位，小数最多 4 位。')
  return value
}

// 新建时确定口径与期间；同一期调整只能改变目标、实绩、阈值和数据来源。
// 实绩没有填写时明确传 null，零和负值保留原字符串精度，禁止默认成零。
function metricBody(input, previous) {
  const { actual } = input
  const values = { target: decimal(input.target, '目标值'),
    actual: actual === null || (typeof actual === 'string' && !actual.trim()) ? null : decimal(actual, '实际值'),
    threshold: decimal(input.threshold, '阈值', true), source: required(input.source, '数据来源', 200) }
  if (previous) return { ...values, version: previous.version }
  const { period_start, period_end, direction } = input
  check([period_start, period_end].every(day => dateOk(day) && !day.startsWith('0000')) &&
    period_start <= period_end, '请选择有效期间，结束日期不能早于开始日期。')
  check(choices.direction.some(option => option.value === direction), '请选择达标方向。')
  return { ...values, name: required(input.name, '指标名称', 60), unit: required(input.unit, '单位', 16),
    period_start, period_end, direction }
}

// 百分比是目标和实绩的单位，二者相减得到百分点。仅合成显示文案，不换算、
// 不改写原始单位和十进制字符串，保证同名跨期校验和同键重试使用原始口径。
function metricUnits(unit) {
  const percent = unit === '%' || unit === '％'
  return { value: percent ? '%' : unit, difference: percent ? '个百分点' : unit }
}

function metricText(unit, values) {
  const { value, difference } = metricUnits(unit)
  return { displayUnit: value, targetText: values.target + value,
    actualText: values.actual === null ? '待填' : values.actual + value,
    gapText: values.gap == null ? '暂不可算' : values.gap + difference,
    thresholdText: values.threshold + difference }
}

function row(data) {
  const { id, version, risk, gap, recommendation } = data
  check(idOk(id) && positive(version) && known(risks, risk) && text(recommendation))
  const fields = metricBody(data)
  check(fields.actual === null ? gap === null && risk === 'pending' :
    risk !== 'pending' && typeof gap === 'string' && /^-?\d{1,13}(?:\.\d{1,4})?$/.test(gap))
  return { ...fields, ...metricText(fields.unit, data), id, version, risk, gap, recommendation, riskLabel: risks[risk],
    directionLabel: choices.direction.find(option => option.value === fields.direction).label }
}

function link(data) {
  const { version, matter_id, matter_version, status } = data
  check(positive(version) && idOk(matter_id) && positive(matter_version) && known(labels, status))
  return { version, matter_id, matter_version, status, label: labels[status] }
}

function detail(data, id) {
  const current = row(data)
  check(current.id === id && Array.isArray(data.history) && data.history.length && Array.isArray(data.links))
  const history = data.history.map(row)
  check(history.every((item, index) => item.id === id && (index ? item.version < history[index - 1].version :
    Object.keys(current).every(key => current[key] === item[key]))))
  const links = data.links.map(link)
  check(new Set(links.map(item => item.version)).size === links.length &&
    links.every(item => item.version <= current.version))
  return { ...current, history, links, linked: links.some(item => item.version === current.version) }
}

function pageOf(data, page) {
  check(positive(page) && data.page === page && data.page_size === 20 && count(data.total) &&
    Array.isArray(data.items) && data.items.length <= 20)
  return { pages: Math.ceil(data.total / 20), total: data.total }
}

async function readMetrics(api, state) {
  check(api.isAdmin(), '仅企业管理员可使用经营指标中心。')
  const { itemId, number, metricRisk } = state
  if (state.detail === 'metric') {
    check(idOk(itemId))
    return detail(await api.get('/metrics/' + itemId), itemId)
  }
  check(positive(number) && (!metricRisk || known(risks, metricRisk)))
  const data = await api.get('/metrics?page=' + number + '&page_size=20' + (metricRisk ? '&risk=' + metricRisk : ''))
  const page = pageOf(data, number)
  const rows = data.items.map(row)
  check(rows.every(item => !metricRisk || item.risk === metricRisk))
  return { ...page, rows, ...metricHealth(data.health) }
}

// 指标中心和驾驶舱的总览均由服务端按同名最新一期统计，不能按风险条目数重算。
function metricHealth(health) {
  check(health && known(risks, health.overall))
  const totals = options(risks).map(item => {
    check(count(health[item.value]))
    return { ...item, count: health[item.value] }
  })
  return { totals, overall: risks[health.overall] }
}

// 情报在列表生成后也可能被撤权。过滤失效成果，只取必要的标题和版本；翻页依据
// 服务器总数，即使当前页没有可选项也可以继续，绝不把任务原始响应传到决策草稿。
async function intelligencePage(api, page) {
  check(api.isAdmin() && positive(page))
  const data = await api.get('/intelligence/tasks?status=succeeded&page=' + page + '&page_size=20')
  const { pages } = pageOf(data, page)
  const rows = data.items.filter(item => item.kind === 'intelligence' && item.status === 'succeeded' &&
    item.data && item.data.result && (!item.data.execution_status || item.data.execution_status === 'succeeded') &&
    idOk(item.id) && positive(item.version) && text(item.data.title))
    .map(item => ({ id: item.id, version: item.version, title: item.data.title,
      date: typeof item.updated_at === 'string' ? item.updated_at.slice(0, 10) : '' }))
  return { rows, page, pages }
}

function analysisBody(view, selected, impact, reason) {
  check(selected && idOk(selected.id) && positive(selected.version), '请选择本人已成功完成的情报。')
  check(known(impacts, impact), '请选择情报影响。')
  return { version: view.version, intelligence_id: selected.id, intelligence_version: selected.version,
    impact, reason: required(reason, '影响理由', 300) }
}

async function analyze(api, view, body) {
  const { analysis, recommendation } = await api.metricRequest(view.id, 'analysis', body)
  check(text(analysis) && text(recommendation))
  return { analysis, recommendation }
}

// 服务端会去掉多余的零。只做十进制字符串等值核对，不能转为浮点数后比较大额末位。
function canonical(value) {
  if (value === null) return null
  const [whole, fraction = ''] = value.replace(/^-/, '').split('.')
  const compact = whole.replace(/^0+(?=\d)/, '') + ('.' + fraction).replace(/0+$/, '').replace(/\.$/, '')
  return value.startsWith('-') && compact !== '0' ? '-' + compact : compact
}

async function writeMetric(api, state, operation, body) {
  const { view, itemId } = state
  const data = await api.metricRequest(itemId, operation, body)
  if (operation === 'matter') {
    const created = link(data)
    check(created.version === view.version && !view.linked)
    return { view: { ...view, links: [created, ...view.links], linked: true },
      hint: '已关联本人决策卡。生成草稿不会自动提交审批或派发行动。' }
  }
  const creating = operation === 'create'
  const updated = detail(data, creating ? data.id : itemId)
  const version = creating ? 1 : body.version + 1
  // 重放可收到后来版本。核对原提交对应的历史行，始终展示最新可见结果。
  const saved = updated.history.find(entry => entry.version === version)
  const source = creating ? body : view
  check(saved && saved.source === body.source &&
    ['name', 'unit', 'period_start', 'period_end', 'direction'].every(key => saved[key] === source[key]) &&
    ['target', 'actual', 'threshold'].every(key => canonical(saved[key]) === canonical(body[key])))
  return { view: updated, itemId: updated.id, detail: 'metric', title: '指标详情', number: 1,
    listNumber: creating ? 1 : state.listNumber,
    hint: updated.version === version ? '已保存指标，请核对实绩和风险。' : '指标已有后续调整，请核对最新版本。' }
}

module.exports = { metricData, readMetrics, intelligencePage, analysisBody, analyze, metricBody, writeMetric,
  metricUnits, metricText, metricHealth }
