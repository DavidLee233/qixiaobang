// 以当前批准版本的完整行动集合为评价依据。摘要计数和差额来自服务端；
// 各行动的单位、周期、方向可以不同，不能在端上加总或用完成率代替实绩。
const { check } = require('./api')
const { filters } = require('./actions')
const { measureFields, evaluationFields, required, choices, statuses } = require('./review')

const positive = n => Number.isSafeInteger(n) && n > 0
const identifier = id => typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id)

function measurement(row, evaluation) {
  const { version, variance, met } = row
  check(positive(version) && typeof met === 'boolean' && typeof variance === 'string' &&
    /^-?\d{1,13}(?:\.\d{1,6})?$/.test(variance))
  const values = evaluation ? evaluationFields(row, false) : measureFields(row, false)
  const result = { ...values, version, variance, met,
    directionLabel: choices.direction.find(item => item.value === values.direction).label }
  if (!evaluation) {
    check(Object.prototype.hasOwnProperty.call(statuses, row.status))
    return { ...result, status: row.status, statusLabel: statuses[row.status] }
  }
  check(typeof row.stale === 'boolean')
  return { ...result, stale: row.stale, analysis: required(row.analysis, '综合分析'),
    nextLabel: choices.next_step.find(item => item.value === values.next_step).label }
}

function project(row, id, version) {
  const { matter_id, matter_version, snapshot, goal, metric, option_name, items, evaluation,
    total, completed, cancelled, reviewed, met_count } = row
  check(matter_id === id && matter_version === version && typeof snapshot === 'string' && snapshot.trim() &&
    [goal, metric, option_name].every(value => typeof value === 'string') && Array.isArray(items) &&
    total === items.length && [completed, cancelled, reviewed, met_count].every(n =>
      Number.isSafeInteger(n) && n >= 0 && n <= total))
  const seen = new Set()
  const rows = items.map(({ action_id, title, status, progress, review }) => {
    const action = filters.find(item => item.value === status && status)
    check(action && identifier(action_id) && !seen.has(action_id) && Number.isInteger(progress) &&
      progress >= 0 && progress <= 100)
    seen.add(action_id)
    return { action_id, title: required(title, '行动标题', 100), status, label: action.label, progress,
      review: review === null ? null : measurement(review, false) }
  })
  const active = rows.filter(item => item.status !== 'cancelled')
  // 放弃沉淀同样是复盘终态。待确认稿即便已有实绩也不能放行，取消项仍保留在页面供核对。
  const remaining = active.filter(item => item.status !== 'completed' || !item.review ||
    !['confirmed', 'dismissed'].includes(item.review.status)).length
  return { matter_id, matter_version, snapshot, goal, metric, option_name, total, completed, cancelled, reviewed,
    met_count, items: rows, evaluation: evaluation === null ? null : measurement(evaluation, true),
    blocked: active.length < 2 ? '至少需要两项未取消的行动。' :
      remaining ? '还有 ' + remaining + ' 项行动需完成验收，并确认或放弃经验沉淀。' : '' }
}

async function readSummary(api, id, version) {
  check(identifier(id) && positive(version))
  const data = await api.get('/matters/' + id + '/summary?matter_version=' + version)
  return project(data, id, version)
}

function summaryBody(view, input) {
  check(!view.blocked, view.blocked)
  return { matter_version: view.matter_version, snapshot: view.snapshot,
    version: view.evaluation ? view.evaluation.version : 0, ...evaluationFields(input, true),
    analysis: required(input.analysis, '综合分析'), confirmed: true }
}

async function writeSummary(api, id, body) {
  const view = project(await api.evaluateMatter(id, body), id, body.matter_version)
  const current = view.evaluation
  check(current && current.version > body.version)
  // 迟到的同键回执可能已经包含后续重评或新增行动。展示有权读取的最新结果，
  // 不把新版本误报为本次写入，也不自动用新指纹覆盖其他端的评价。
  const advanced = current.version !== body.version + 1 || current.stale ||
    ['indicator', 'unit', 'direction', 'target', 'actual', 'period_start', 'period_end', 'source',
      'analysis', 'next_step'].some(name => current[name] !== body[name])
  return { view, hint: advanced ? '综合复盘已有变化，请核对当前结果。' : '已提交综合评价。' }
}

module.exports = { readSummary, summaryBody, writeSummary }
