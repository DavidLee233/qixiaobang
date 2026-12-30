// 经营复盘与行动分别计版。验收版本锁定事实背景，复盘版本控制改稿和终结。
// 不从行动凭证推断实绩、不读取原始材料，不在本机计算差额或构造记忆记录。
const { check } = require('./api')
const { dateOk, earliestDate } = require('./actions')

const directions = [{ value: 'at_least', label: '至少达到' }, { value: 'at_most', label: '不超过' }]
const nextSteps = [
  { value: 'continue', label: '继续' }, { value: 'adjust', label: '调整' },
  { value: 'stop', label: '停止' }, { value: 'redecide', label: '重新决策' }
]
const statuses = { pending: '待确认经验', confirmed: '已确认沉淀', dismissed: '已放弃沉淀' }
const paragraphs = [
  { key: 'source', label: '数据出处', hint: '注明报表、日期及数据位置' },
  { key: 'deviation', label: '执行偏差', hint: '实际执行与原方案有哪些差异' },
  { key: 'cause', label: '原因分析', hint: '说明影响结果的原因和不确定性' }
]
const memoryFields = [
  { key: 'lesson', label: '经验', hint: '下次遇到类似问题时可参考的经验' },
  { key: 'conditions', label: '适用条件', hint: '这条经验在什么情况下适用' }
]
const textFields = [{ key: 'indicator', label: '指标口径', limit: 100 },
  { key: 'unit', label: '单位', limit: 20 }, ...paragraphs, ...memoryFields]
const choices = { direction: directions, next_step: nextSteps }
const validDate = value => dateOk(value) && !value.startsWith('0000')
const hasText = value => typeof value === 'string' && !!value.trim()
const timestamp = value => hasText(value) && Number.isFinite(Date.parse(value))
const decimal = value => typeof value === 'string' && /^-?\d{1,12}(?:\.\d{1,6})?$/.test(value)

function required(value, label, limit = 1000) {
  check(hasText(value) && !value.includes('\0') && Array.from(value.trim()).length <= limit,
    '请填写' + label + '，最多 ' + limit + ' 个字，不含空字符。')
  return value.trim()
}

// 读历史允许经验已到期。写入时重新取北京时间，不能沿用打开表单时的“今天”。
// 只拣选契约字段，完整十进制原文传输，避免浮点舍入、科学计数或将空实绩当成零。
function measureFields(input, writing) {
  const { period_start, period_end, direction } = input
  const today = earliestDate()
  check(validDate(period_start) && validDate(period_end) && period_start <= period_end && (!writing || period_end <= today),
    '请检查统计期间，结束日不能早于开始日或晚于北京时间今天。')
  check(directions.some(item => item.value === direction), '请选择达标方向。')
  const result = { period_start, period_end, direction, indicator: required(input.indicator, '指标口径', 100),
    unit: required(input.unit, '单位', 20) }
  for (const name of ['target', 'actual']) {
    const value = input[name]
    check(typeof value === 'string' && decimal(value.trim()),
      (name === 'target' ? '目标值' : '实际值') + '须为十进制数，整数最多 12 位，小数最多 6 位。')
    result[name] = value.trim()
  }
  return result
}

// 综合评价和单行动复盘使用同一套期间、精度及后续选择规则。分开构造正文，
// 防止把个人经验、适用条件或有效期随综合评价一并发出。
function evaluationFields(input, writing) {
  const result = measureFields(input, writing)
  check(nextSteps.some(item => item.value === input.next_step), '请选择下一步。')
  return { ...result, next_step: input.next_step, source: required(input.source, '数据出处') }
}

function reviewFields(input, writing) {
  const { valid_until } = input
  check(validDate(valid_until) && (!writing || valid_until >= earliestDate()), '经验有效期不能早于北京时间今天。')
  const result = { ...evaluationFields(input, writing), valid_until }
  for (const field of [...paragraphs.slice(1), ...memoryFields]) result[field.key] = required(input[field.key], field.label)
  return result
}

function project(api, ref, data) {
  const { action_id, action_version, matter_id, matter_version } = data
  check(action_id === ref.action_id && hasText(matter_id) &&
    [action_version, matter_version].every(value => Number.isSafeInteger(value) && value > 0))
  // 记忆只提供反查编号，不授予复盘权限。服务端重新核权后仍需确认该复盘确实生成了当前记忆。
  if (ref.memoryId) {
    check(data.review && data.review.status === 'confirmed' && data.review.memory_id === ref.memoryId,
      '无法核实这条记忆的复盘出处。')
  } else {
    check(action_version === ref.action_version && matter_id === ref.matter_id && matter_version === ref.matter_version,
      '行动或批准版本不一致，请返回行动详情重新核对。')
  }
  const { goal, metric, option_name, review } = data
  check([goal, metric, option_name].every(value => typeof value === 'string'))
  const view = { goal, metric, option_name, action_version, matter_version, review: null }
  if (review === null) return view
  const { id, version, status, created_at, updated_at, variance, met, memory_id, confirmed_by, confirmed_at } = review
  check(id === action_id && Number.isSafeInteger(version) && version > 0 && version <= 2147483646 &&
    typeof status === 'string' && Object.prototype.hasOwnProperty.call(statuses, status) &&
    timestamp(created_at) && timestamp(updated_at) && typeof met === 'boolean' && hasText(variance) &&
    /^-?\d{1,13}(?:\.\d{1,6})?$/.test(variance))
  // 只有确认成功才应有本人记忆的关联信息。仅验证关联和确认人，完整成员与记忆编号不下发给界面。
  check(status === 'confirmed'
    ? hasText(memory_id) && api.isSelf(confirmed_by) && timestamp(confirmed_at)
    : memory_id === null && confirmed_by === null && confirmed_at === null)
  const values = reviewFields(review, false)
  view.review = { ...values, id, version, status, created_at, updated_at, variance, met, confirmed_at,
    statusLabel: statuses[status], expired: values.valid_until < earliestDate(),
    directionLabel: directions.find(item => item.value === values.direction).label,
    nextLabel: nextSteps.find(item => item.value === values.next_step).label }
  return view
}

async function readReview(api, ref) {
  return project(api, ref, await api.actionReview(ref.action_id, 'read'))
}

// 驾驶舱只给出行动编号和行动版本，不能用它猜测批准版本或复盘当前状态。
// 首次直接读取本人已授权的复盘上下文，在同一回执中核对行动并绑定批准版本。
// 后续刷新、保存、确认都复用原有的完整校验，不把摘要 draft 当作可直接确认的版本。
async function dashboardReview(api, ref) {
  check(api.isAdmin(), '仅在职派发管理员可查看复盘。')
  const data = await api.actionReview(ref.action_id, 'read')
  const reviewRef = ref.matter_id ? ref : { ...ref, matter_id: data.matter_id, matter_version: data.matter_version }
  return { view: project(api, reviewRef, data), reviewRef }
}

function saveBody(ref, review, input) {
  check(!review || review.status === 'pending')
  return { action_version: ref.action_version, version: review ? review.version : 0, ...reviewFields(input, true) }
}

async function writeReview(api, ref, view, operation, body, key) {
  const data = await api.actionReview(ref.action_id, operation, { ...body, request_key: key })
  const updated = project(api, ref, data)
  const current = updated.review
  const previous = view.review
  check(updated.goal === view.goal && updated.metric === view.metric && updated.option_name === view.option_name &&
    current && (!previous || previous.id === current.id) && current.version > body.version)
  // 复盘没有历史接口。同键延迟重放收到更高版本时可显示最新内容，但无法证明旧稿内容，
  // 必须重新核对，不能将以前的确认意图套用到新稿上。
  if (current.version > body.version + 1) return { updated, advanced: true }
  const expected = operation === 'save' ? 'pending' : operation === 'confirm' ? 'confirmed' : 'dismissed'
  check(current.status === expected)
  const submitted = operation === 'save' ? body : previous
  // 服务端保留目标和实绩的原始精度。直接核对十进制字符串，避免转为浮点数后丢失末位。
  for (const name of ['period_start', 'period_end', 'direction', 'next_step', 'valid_until', 'target', 'actual',
    ...textFields.map(field => field.key)]) check(current[name] === submitted[name])
  if (operation !== 'save') check(current.met === previous.met && current.variance === previous.variance)
  return { updated, advanced: false }
}

module.exports = { choices, paragraphs, memoryFields, readReview, dashboardReview, saveBody, writeReview,
  required, measureFields, evaluationFields, statuses }
