// 行动独立于事项授权。这里只消费行动接口返回的人员、状态与固定版本，
// 不凭执行权拉取决策卡、对话、附件或成员资料。角色标记以服务端本次响应为准。
const { check, shortId } = require('./api')

const statuses = {
  todo: '待开始', in_progress: '进行中', blocked: '受阻',
  pending_review: '待验收', completed: '已完成', cancelled: '已取消'
}
const filters = [{ value: '', label: '全部' },
  ...Object.keys(statuses).map(value => ({ value, label: statuses[value] }))]
const deadlines = [{ value: '', label: '不限日期' }, { value: 'attention', label: '需关注' },
  { value: 'overdue', label: '已逾期' }, { value: 'today', label: '今天到期' },
  { value: 'upcoming', label: '明天到期' }]

// 操作入口和发送前校验共用同一张表。负责人不能代验收，派发人不能代报进度。
// 同时具备两个角色时各按对应权限判断，终态没有任何写操作。
const active = ['todo', 'in_progress', 'blocked', 'pending_review']
const rules = [
  ['start', '开始行动', 'is_assignee', ['todo'], 'in_progress'],
  ['progress', '更新进度', 'is_assignee', ['in_progress'], 'in_progress'],
  ['block', '标记受阻', 'is_assignee', ['todo', 'in_progress'], 'blocked'],
  ['resume', '恢复行动', 'is_assignee', ['blocked'], 'in_progress'],
  ['submit', '提交验收', 'is_assignee', ['in_progress'], 'pending_review', true],
  ['accept', '验收通过', 'is_dispatcher', ['pending_review'], 'completed', true],
  ['return', '退回修改', 'is_dispatcher', ['pending_review'], 'in_progress', true],
  ['extend', '延期', 'is_dispatcher', active, null, true],
  ['reassign', '转派', 'is_dispatcher', active, null, true],
  ['cancel', '取消行动', 'is_dispatcher', active, 'cancelled', true]
].map(([operation, label, role, from, to, confirm = false]) => ({ operation, label, role, from, to, confirm }))

const idOk = id => typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id)
const nonempty = value => typeof value === 'string' && value.trim().length > 0
const versionOk = value => Number.isSafeInteger(value) && value > 0
const progressOk = value => Number.isInteger(value) && value >= 0 && value <= 100
const timeOk = value => nonempty(value) && Number.isFinite(Date.parse(value))
const statusOk = value => typeof value === 'string' && Object.prototype.hasOwnProperty.call(statuses, value)

// 正常标签由服务端统一提供，包括本人标记。兼容旧服务意外带回完整 UUID 的情况。
const displayLabel = label => label.replace(/[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}/gi, shortId)

// 截止日是北京时间的日历日，不能直接截取设备本地日期或 UTC 日期。
// 用 UTC 零点做日期运算和回读，拒绝 2 月 30 日等会被引擎自动进位的输入。
function dateOk(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const date = new Date(value + 'T00:00:00Z')
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value
}

function earliestDate(previous) {
  const today = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
  if (!previous || previous < today) return today
  return new Date(Date.parse(previous + 'T00:00:00Z') + 86400000).toISOString().slice(0, 10)
}

function available(row) {
  return rules.filter(rule => row[rule.role] && rule.from.includes(row.status))
}

function summary(api, row) {
  const { id, title, matter_id, matter_version, assignee_id, assignee_label, dispatcher_id, due_date,
    progress, status, version, overdue, is_dispatcher, is_assignee, updated_at } = row
  check([id, matter_id, assignee_id, dispatcher_id].every(idOk) && nonempty(title) && nonempty(assignee_label) &&
    versionOk(matter_version) && versionOk(version) && dateOk(due_date) && progressOk(progress) &&
    statusOk(status) && timeOk(updated_at) && typeof overdue === 'boolean')
  check(typeof is_dispatcher === 'boolean' && typeof is_assignee === 'boolean' &&
    (is_dispatcher || is_assignee) && (!is_dispatcher || api.isSelf(dispatcher_id)) &&
    (!is_assignee || api.isSelf(assignee_id)), '当前账号无法查看此行动，请刷新列表。')
  // 旧记录可能没有天数和在职标识，不用设备时钟猜逾期天数，也不把缺失误判为离职。
  const { overdue_days = null, assignee_active = null } = row
  check((overdue_days === null || (Number.isSafeInteger(overdue_days) && overdue_days >= 0)) &&
    (assignee_active === null || typeof assignee_active === 'boolean'))
  return { id, title, matter_id, matter_version, due_date, matterNumber: shortId(matter_id), overdue_days,
    assignee_active, overdueLabel: overdue_days ? '逾期 ' + overdue_days + ' 天' : '已逾期',
    assignee_label: displayLabel(assignee_label), dispatcherNumber: shortId(dispatcher_id),
    progress, status, version, overdue, is_dispatcher, is_assignee, updated_at, label: statuses[status],
    role: is_dispatcher ? (is_assignee ? '我派发并负责' : '我派发') : '我负责' }
}

function historyRow(api, action, row) {
  const { version, operation, note, actor_id, at, status, progress, due_date, evidence } = row
  const rule = rules.find(item => item.operation === operation)
  check(versionOk(version) && (operation === 'create' || rule) && nonempty(note) && idOk(actor_id) &&
    timeOk(at) && statusOk(status) && progressOk(progress) && dateOk(due_date))
  check(operation === 'submit' ? nonempty(evidence) : evidence === null)
  const { previous_assignee_id: previous, new_assignee_id: next } = row
  const transfer = operation === 'reassign'
  if (transfer) check(idOk(previous) && idOk(next) && previous !== next)
  // 文字留在行动记录；附件仅派发方或仍参与的原提交人可见。即使响应错误地携带
  // 其他人的附件也不向新负责人投影名称、大小、指纹，更不能凭历史版本猜下载地址。
  let attachment = null
  if (operation === 'submit' && row.attachment && (action.is_dispatcher || api.isSelf(actor_id))) {
    const { name, size_bytes, sha256 } = row.attachment
    check(validFile(name, size_bytes) && typeof sha256 === 'string' && /^[a-f0-9]{64}$/i.test(sha256))
    attachment = { name, size_bytes, sha256 }
  }
  return { version, operation, note, actorNumber: shortId(actor_id), at, status, progress, due_date, evidence,
    attachment, transfer: transfer ? shortId(previous) + ' → ' + shortId(next) : '',
    label: rule ? rule.label : '派发行动', statusLabel: statuses[status] }
}

// 保持 readAction 和 writeAction 返回的仍是行动详情，供原有事件构造器直接消费。
// 完整成员编号只与本次投影弱关联，不能随 setData 序列化；页面复制前按需取出。
const assigneeOf = new WeakMap()
function detail(api, row, id) {
  const item = summary(api, row)
  check(item.id === id && nonempty(row.criteria) && (row.evidence === null || nonempty(row.evidence)) &&
    Array.isArray(row.history) && row.history.length)
  const history = row.history.map(event => historyRow(api, item, event))
  const latest = history[0]
  check(latest.version === item.version && latest.status === item.status &&
    latest.progress === item.progress && latest.due_date === item.due_date &&
    history.every((event, i) => !i || event.version < history[i - 1].version))
  const submission = history.find(event => event.operation === 'submit')
  check(row.evidence === (submission ? submission.evidence : null))
  const view = { ...item, criteria: row.criteria, evidence: row.evidence, history,
    operations: available(item).map(({ operation, label }) => ({ operation, label })),
    minDate: earliestDate(item.due_date) }
  assigneeOf.set(view, row.assignee_id)
  return view
}

async function actionList(api, page, matterId, status, deadline = '') {
  check(versionOk(page) && (!matterId || idOk(matterId)) && (!status || statusOk(status)))
  check(deadlines.some(item => item.value === deadline))
  let path = '/actions?page=' + page + '&page_size=20'
  if (matterId) path += '&matter_id=' + encodeURIComponent(matterId)
  if (status) path += '&status=' + status
  // 到期边界、排序及总数由服务端按北京时间在分页前计算，不能在当前页截取或重新排序。
  if (deadline) path += '&deadline=' + deadline
  const data = await api.get(path)
  check(data.page === page && data.page_size === 20 && Number.isSafeInteger(data.total) &&
    data.total >= 0 && Array.isArray(data.items) && data.items.length <= 20)
  const rows = data.items.map(row => summary(api, row))
  check(rows.every(row => (!matterId || row.matter_id === matterId) && (!status || row.status === status)))
  return { rows, total: data.total, pages: Math.ceil(data.total / 20) }
}

async function readAction(api, id) {
  check(idOk(id))
  const row = await api.get('/actions/' + id)
  return detail(api, row, id)
}

async function assignees(api, id, version) {
  check(idOk(id) && versionOk(version))
  const data = await api.get('/actions/assignees?matter_id=' + encodeURIComponent(id) + '&matter_version=' + version)
  const { ids, items } = memberOptions(api, data)
  return { ids, view: { items, matter_id: id, matterNumber: shortId(id), matter_version: version, minDate: earliestDate() } }
}

async function replacements(api, view, currentId) {
  check(idOk(view.id) && idOk(currentId) && view.is_dispatcher && active.includes(view.status))
  // 转派只依赖当前行动，无需读取原批准卡。目标可为本人，但不能仍是原负责人。
  const data = await api.get('/actions/' + view.id + '/assignees')
  return memberOptions(api, data, currentId)
}

function memberOptions(api, data, excluded) {
  check(Array.isArray(data.items))
  const rows = data.items.filter(item => item.id !== excluded)
  const items = rows.map(({ id, label, is_self }) => {
    check(idOk(id) && nonempty(label) && is_self === api.isSelf(id))
    return { label: displayLabel(label) }
  })
  // 展示编号可能相同，选人只按本次响应的顺序映射原始编号，不能用缩写反查或派发。
  const ids = rows.map(item => item.id)
  check(new Set(ids).size === ids.length)
  return { ids, items }
}

const validFile = (name, size) => nonempty(name) && Number.isSafeInteger(size) && size > 0 && size <= 10 * 1024 * 1024

async function evidenceFiles(api, page) {
  check(versionOk(page))
  const rows = await api.readyFiles((page - 1) * 20)
  check(rows.length <= 20)
  // 下一页按原始行数判断。即使整页只有头像和音频，也允许继续翻页查找更早的文档。
  const files = rows.filter(row => row.state === 'ready' && row.purpose === 'document' &&
    idOk(row.id) && validFile(row.name, row.size_bytes))
  return { ids: files.map(row => row.id), items: files.map(({ name, size_bytes, created_at }) =>
    ({ name, size_bytes, date: timeOk(created_at) ? created_at.slice(0, 10) : '' })), more: rows.length === 20 }
}

function required(input, name, limit = 2000) {
  const value = typeof input === 'string' ? input.trim() : ''
  check(value && Array.from(value).length <= limit, '请填写' + name + '，最多 ' + limit + ' 个字。')
  return value
}

// 只从当前已验权的候选清单取成员。表单不能提供事项版本、角色、状态或操作者。
// 日期选择器可能在深夜打开，确认时再按北京时间复核一次。
function dispatchBody(view, assigneeId, due, form) {
  check(idOk(assigneeId), '请选择负责人。')
  check(dateOk(due) && due >= earliestDate(), '截止日期不能早于北京时间今天。')
  return { matter_id: view.matter_id, matter_version: view.matter_version,
    title: required(form.title, '行动标题', 100), assignee_id: assigneeId, due_date: due,
    criteria: required(form.criteria, '验收标准'), confirmed: true }
}

function eventBody(view, operation, due, form, member, attachmentId) {
  const rule = available(view).find(item => item.operation === operation)
  check(rule, '当前状态或权限不允许此操作，请刷新。')
  const body = { version: view.version, operation, note: required(form.note, '操作说明') }
  if (operation === 'progress') {
    const value = String(form.progress).trim()
    check(/^[1-9]\d?$/.test(value) && Number(value) >= view.progress, '请输入 1 至 99 的整数进度，不能低于当前进度。')
    body.progress = Number(value)
  }
  if (operation === 'submit') {
    body.evidence = required(form.evidence, '完成凭证')
    if (attachmentId != null) {
      check(idOk(attachmentId), '请重新选择凭证附件。')
      body.attachment_id = attachmentId
    }
  }
  if (operation === 'reassign') {
    check(idOk(member), '请选择不同的新负责人。')
    body.assignee_id = member
  }
  if (operation === 'extend') {
    check(dateOk(due) && due >= earliestDate(view.due_date), '新日期要晚于原截止日，且不能早于北京时间今天。')
    body.due_date = due
  }
  if (rule.confirm) body.confirmed = true
  return body
}

// 同键重放返回当前可见的详情。最新记录可能属于其他人，进度、截止日和凭证也可能已变。
// 先由 detail 核对最新状态与历史顺序，再用原请求确定唯一落点，不能拿后续同名操作代替。
async function writeAction(api, view, body, key, previousId = assigneeOf.get(view), attachment) {
  const payload = { ...body, request_key: key }
  const creating = !body.operation
  const row = creating ? await api.createAction(payload) : await api.actionEvent(view.id, payload)
  const updated = detail(api, row, creating ? row.id : view.id)
  const version = creating ? 1 : body.version + 1
  const original = row.history.find(entry => entry.version === version)
  const failed = '无法确认行动结果，请刷新核对。'
  check(original && api.isSelf(original.actor_id) && updated.matter_id === view.matter_id &&
    updated.matter_version === view.matter_version, failed)
  // 最新负责人可能已转派多次。从最新一条开始倒推原操作完成时的负责人，
  // 不能直接拿当前负责人核对旧派发、旧凭证或原转派的接收人。
  let assignee = row.assignee_id
  for (const event of row.history) {
    if (event.version <= version) break
    if (event.operation === 'reassign') {
      check(event.new_assignee_id === assignee, failed)
      assignee = event.previous_assignee_id
    }
  }
  if (creating) {
    // 原始截止日只从首次派发记录核对。
    check(original.operation === 'create' && original.status === 'todo' && original.progress === 0 &&
      original.due_date === body.due_date && row.dispatcher_id === original.actor_id &&
      assignee === body.assignee_id && updated.title === body.title && updated.criteria === body.criteria, failed)
  } else {
    const rule = rules.find(item => item.operation === body.operation)
    const progress = body.operation === 'accept' ? 100 : body.progress || view.progress
    const transfer = body.operation === 'reassign'
    const status = transfer && view.status === 'pending_review' ? 'in_progress' : rule.to || view.status
    check(transfer ? original.previous_assignee_id === previousId && original.new_assignee_id === body.assignee_id &&
      assignee === body.assignee_id : assignee === previousId, failed)
    if (body.operation === 'submit') {
      check(body.attachment_id ? attachment && original.attachment && original.attachment.name === attachment.name &&
        original.attachment.size_bytes === attachment.size_bytes : !original.attachment, failed)
    }
    check(body.version === view.version && original.operation === body.operation &&
      original.actor_id === (rule.role === 'is_assignee' ? assignee : row.dispatcher_id) &&
      original.status === status && original.progress === progress &&
      original.due_date === (body.due_date || view.due_date) && original.note === body.note &&
      original.evidence === (body.evidence || null), failed)
  }
  return updated
}

module.exports = { filters, actionList, readAction, assignees, dispatchBody, eventBody, writeAction,
  dateOk, earliestDate, deadlines, replacements, evidenceFiles, currentMember: view => assigneeOf.get(view) }
