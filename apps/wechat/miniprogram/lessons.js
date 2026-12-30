// 企业库与本人记忆分开读写。库内可见、可审核、可撤销是三个独立权限；
// 管理员查看全量审核记录，不意味着能跨部门复用。最终权限和重复申请由服务端事务判定。
const { check, shortId } = require('./api')
const { earliestDate, dateOk } = require('./actions')
const { required } = require('./review')

const labels = { pending: '待审核', published: '已发布', rejected: '已驳回', revoked: '已撤销', expired: '已过期' }
const operations = { approve: '审核通过', reject: '驳回申请', revoke: '撤销共享', reuse: '登记复用' }
const scopes = { library: '可用经验', mine: '我的申请', audit: '审核与下架' }
const idOk = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const count = n => Number.isSafeInteger(n) && n >= 0

// 只有真正的空串表示全企业或清空部门。拒绝纯空白，避免输错部门名意外扩大可见范围。
function departmentName(value) {
  check(typeof value === 'string' && value === value.trim() &&
    !/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\ufeff]/.test(value),
    '请核对部门名称，不能包含首尾空格或不可见字符。全企业或清空请留空。')
  return value === '' ? '' : required(value, '部门名称', 40)
}

function lesson(api, row, scope) {
  const { id, version, valid_until, status, is_owner, can_audit, can_revoke, note, reuse_count, reused } = row
  check(idOk(id) && id !== 'departments' && count(version) && version > 0 &&
    dateOk(valid_until) && !valid_until.startsWith('0000') && Object.prototype.hasOwnProperty.call(labels, status) &&
    [is_owner, can_audit, can_revoke, reused].every(value => typeof value === 'boolean') &&
    typeof note === 'string' && count(reuse_count))
  if (scope === 'mine') check(is_owner)
  const expired = status === 'expired' || (['published', 'pending'].includes(status) && valid_until < earliestDate())
  if (scope === 'library') check(status === 'published' && !expired, '经验已失效，请刷新经验库。')
  const allowed = []
  if (api.isAdmin() && !is_owner && can_audit && status === 'pending' && !expired) allowed.push('approve', 'reject')
  if (can_revoke && (is_owner || api.isAdmin()) && !expired && ['pending', 'published'].includes(status)) allowed.push('revoke')
  if (scope === 'library' && !reused) allowed.push('reuse')
  return { id, version, valid_until, status, is_owner, reuse_count, reused, label: expired ? labels.expired : labels[status],
    title: required(row.title, '标题', 100), department: departmentName(row.department),
    lesson: required(row.lesson, '共享经验'), conditions: required(row.conditions, '适用条件'),
    note: is_owner || api.isAdmin() ? note : '', actions: allowed.map(value => ({ value, label: operations[value] })) }
}

async function readLessons(api, state) {
  const { lessonScope: scope, lessonQuery, number, itemId } = state
  check(Object.prototype.hasOwnProperty.call(scopes, scope))
  check(scope !== 'audit' || api.isAdmin(), '当前账号已无审核权限。')
  if (itemId) {
    check(idOk(itemId) && itemId !== 'departments')
    const result = lesson(api, await api.get('/lessons/' + itemId), scope)
    check(result.id === itemId)
    return result
  }
  const query = lessonQuery ? '&q=' + encodeURIComponent(lessonQuery) : ''
  const data = await api.get('/lessons?view=' + scope + '&page=' + number + '&page_size=20' + query)
  check(data.page === number && data.page_size === 20 && count(data.total) &&
    Array.isArray(data.items) && data.items.length <= 20)
  const rows = data.items.map(row => {
    const { id, title, department, label, valid_until, reuse_count, reused, is_owner } = lesson(api, row, scope)
    return { id, title, department, label, valid_until, reuse_count, reused, is_owner }
  })
  return { rows, pages: Math.ceil(data.total / 20), total: data.total }
}

function shareBody(review, values) {
  check(review && review.status === 'confirmed' && review.valid_until >= earliestDate(), '复盘未确认或经验已过期。')
  // 仅从空白共享表单取值。禁止展开复盘对象，否则可能外发个人原稿、实绩和数据出处。
  return { action_id: review.id, review_version: review.version, title: required(values.title, '共享标题', 100),
    lesson: required(values.lesson, '脱敏经验'), conditions: required(values.conditions, '脱敏适用条件'),
    department: departmentName(values.department), confirmed: true }
}

function operationBody(view, operation, note) {
  check(view.actions.some(item => item.value === operation) && view.valid_until >= earliestDate(),
    '经验已过期或操作不可用，请刷新核对。')
  return { operation, version: view.version, note: required(note, operation === 'reuse' ? '复用用途' : '理由', 500),
    confirmed: true }
}

async function writeLesson(api, id, scope, body) {
  const creating = !body.operation
  const row = creating ? await api.submitLesson(body) : await api.processLesson(id, body)
  // 撤销后即不再属于可用列表；本次回执仅供核对，不用它赋予范围内复用权。
  const current = lesson(api, row, creating ? 'mine' : scope === 'library' && row.status !== 'published' ? '' : scope)
  check(creating ? current.is_owner : current.id === id && current.version >= body.version)
  const expected = { approve: 'published', reject: 'rejected', revoke: 'revoked', reuse: 'published' }
  const matched = creating
    ? current.status === 'pending' && ['title', 'lesson', 'conditions', 'department'].every(key => current[key] === body[key])
    : current.status === expected[body.operation] && (body.operation === 'reuse' ? current.reused : current.version > body.version)
  return { view: current, hint: matched ? (creating ? '已提交共享申请，等待另一位管理员审核。' :
    operations[body.operation] + '成功。') : '请核对经验库中的最新状态。' }
}

// 名单没有登录名。完整编号只保存在页面实例的临时映射，视图显示与行动中心一致的成员编号。
function departments(api, data) {
  check(api.isAdmin() && Array.isArray(data.items))
  const ids = []
  const rows = data.items.map(({ id, department, version }) => {
    check(idOk(id) && count(version))
    ids.push(id)
    return { label: shortId(id) + (api.isSelf(id) ? '（本人）' : ''), department: departmentName(department), version }
  })
  check(new Set(ids).size === ids.length)
  return { ids, view: { rows } }
}

module.exports = { scopes, operations, readLessons, shareBody, operationBody, writeLesson, departments, departmentName }
