// 只把展示所需的字段传给 setData。服务端根据 Bearer 检查本人、企业和来源权限，
// 客户端不发送权限声明，不使用列表缓存代替重新验权的详情，也不展开原始响应。
const { check } = require('./api')
const resources = ['conversations', 'meetings', 'reports', 'memories', 'notifications']
const genderCodes = ['unknown', 'male', 'female']
const categories = {
  user_profile: '用户画像', user_preference: '用户偏好', business: '业务信息',
  strategy: '战略规划', knowledge: '经验知识'
}
const statuses = {
  queued: '待执行', running: '执行中', succeeded: '已完成', failed: '失败',
  cancelled: '已取消', blocked: '受限', unknown: '执行结果待核对'
}
const text = value => typeof value === 'string' ? value : ''
const date = value => text(value).slice(0, 10)
const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)

function profile(row) {
  check(row && Number.isInteger(row.version) && row.version >= 0 && row.data &&
    typeof row.data.nickname === 'string' && genderCodes.includes(row.data.gender))
  return { version: row.version, nickname: row.data.nickname, position: text(row.data.position),
    gender: genderCodes.indexOf(row.data.gender) }
}

async function saveProfile(api, previous, form) {
  const nickname = text(form.nickname).trim()
  const position = text(form.position).trim()
  const gender = genderCodes[Number(form.gender)]
  check(previous && nickname && gender && Array.from(position).length <= 100, '请填写昵称并检查职位和性别。')
  // 用原版本做并发检查，冲突必须由用户重新读取；不提交头像字段，保留已有头像。
  const saved = profile(await api.saveProfile({ version: previous.version, nickname, position, gender }))
  check(saved.version > previous.version && saved.nickname === nickname &&
    saved.position === position && genderCodes[saved.gender] === gender, '未确认资料保存结果，请重新读取。')
  return saved
}

function contacts(data) {
  // 空槽必须由服务端明确返回 null。缺字段或返回了未脱敏地址时不提供绑定入口。
  const masked = value => value === null || (typeof value === 'string' && value.includes('*'))
  check(data && masked(data.phone) && masked(data.email), '联系方式不可用，请刷新后核对。')
  return { phone: data.phone, email: data.email }
}

function summary(tab, row) {
  check(row && validId(row.id) && row.data)
  const { data, id, status } = row
  let title = text(data.title)
  let meta = date(row.updated_at || row.created_at)
  if (tab === 1 || tab === 2) {
    check(row.kind === (tab === 1 ? 'meeting' : 'report'))
    const progress = data.report_progress
    const steps = progress && Number.isInteger(progress.completed) && Number.isInteger(progress.total)
      ? ' · ' + progress.completed + ' / ' + progress.total + ' 章' : ''
    meta = (statuses[data.execution_status || status] || '状态待核对') + steps
  } else if (tab === 3) {
    title = text(data.key)
    const expired = data.valid_until && Date.parse(data.valid_until) <= Date.now()
    meta = (categories[data.category] || '记忆') + ' · ' +
      (status !== 'active' ? '未激活' : expired ? '已过期' : '已激活')
  } else if (tab === 4) {
    if (data.available === false) title = '通知已失效'
    meta = data.available === false ? '不可用' : data.read_at ? '已读' : '未读'
  }
  check(title)
  return { id, title, meta }
}

// 分页替换当前页，避免长对话不断累积，或刷新后把撤权内容留在上一页。
async function pageOf(api, path, number, project) {
  const size = 8
  check(Number.isInteger(number) && number >= 1)
  const data = await api.get(path + '?page=' + number + '&page_size=' + size)
  check(Array.isArray(data.items) && Number.isInteger(data.total) && data.total >= 0 &&
    data.page === number && data.page_size === size && data.items.length <= size)
  return { rows: data.items.map(project), number, pages: Math.ceil(data.total / size), total: data.total }
}

function taskBlocks(row) {
  const { result, execution_status: state } = row.data
  // 受限、来源失效和执行结果未知时，不展示可能残留的旧成果。
  if (row.status !== 'succeeded' || (state && state !== 'succeeded') || !result) return []
  const blocks = []
  function add(title, body) {
    if (text(body)) blocks.push({ title, body })
  }
  add('摘要', result.summary)
  for (const item of result.sections || []) add(text(item.heading), item.body)
  for (const item of result.action_items || []) {
    add(['跟进事项', text(item.owner), text(item.due_at)].filter(Boolean).join(' · '), item.action || item.text)
  }
  for (const item of (result.transcript && result.transcript.segments) || []) {
    add(text(item.speaker_label) || '会议转写', item.content)
  }
  return blocks
}

async function readView(api, tab, id, number) {
  const collection = '/' + resources[tab]
  if (!id) return pageOf(api, collection, number, row => summary(tab, row))
  check(validId(id))
  const path = (tab === 1 || tab === 2 ? '/tasks' : collection) + '/' + id
  const row = await api.get(path)
  check(row.id === id)
  const item = summary(tab, row)
  const data = row.data
  let rows = []
  // 关联查询只携带已验权的来源类型和编号。消息按行取编号，会议和报告按任务取编号，
  // 情报需等提醒指向的任务也通过校验，不能把通知编号当作情报来源。
  let source = null
  if (tab === 0) {
    const messages = await pageOf(api, path + '/messages', number, message => {
      check(validId(message.id) && message.conversation_id === id && message.data && text(message.data.content))
      return { id: message.id, body: message.data.content,
        ...(message.data.role === 'user' ? { source: { kind: 'message', id: message.id } } : {}),
        title: message.data.role === 'user' ? '我' : message.data.role === 'assistant' ? '企小帮' : '消息' }
    })
    return { item, ...messages }
  }
  if (tab === 1 || tab === 2) {
    rows = taskBlocks(row)
    source = { kind: row.kind, id }
  }
  if (tab === 3) {
    if (text(data.value)) rows.push({ title: '记忆内容', body: data.value })
    // 本人记忆与复盘授权独立。只暴露可点击的出处，不随记忆读取自动请求旧复盘。
    if (validId(data.review_id)) item.review_id = data.review_id
  }
  if (tab === 4 && data.available !== false) {
    const body = text(data.body) || text(data.content) || text(data.message)
    if (body) rows.push({ title: '通知内容', body })
    if (data.kind === 'intelligence' && validId(data.task_id)) {
      // 提醒只包含任务索引。关联任务须重新验权，不能按客户端提供的任意编号查询。
      const task = await api.get('/tasks/' + data.task_id)
      check(task.id === data.task_id && task.kind === 'intelligence' && task.status === 'succeeded' &&
        task.data && task.data.result && Array.isArray(task.data.result.items), '关联情报已不可用。')
      source = { kind: 'intelligence', id: task.id }
      for (const entry of task.data.result.items) {
        if (text(entry.summary)) rows.push({ title: '情报摘要', body: entry.summary })
      }
    }
  }
  // 任务接口返回全部段落。只把当前页送入视图，翻页时复查权限，避免截断长会议或缓存旧内容。
  const size = 8
  const start = (number - 1) * size
  const visible = rows.slice(start, start + size).map((block, index) => ({ ...block, id: start + index }))
  return { item, rows: visible, source, number, pages: Math.ceil(rows.length / size), total: rows.length }
}

module.exports = { readView, contacts, profile, saveProfile }
