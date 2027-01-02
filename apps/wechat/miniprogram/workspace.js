// 只把展示所需的字段传给 setData。服务端根据 Bearer 检查本人、企业和来源权限，
// 客户端不发送权限声明，不使用列表缓存代替重新验权的详情，也不展开原始响应。
const { check } = require('./api')
const { readRuns, runSummary, chatReadGuard } = require('./chat')
const { scanResult } = require('./pages/workspace/scan-result')
const { execution, sourceUnavailable } = require('./pages/workspace/task-execution')
const resources = ['conversations', 'meetings', 'reports', 'memories', 'notifications']
const genderCodes = ['unknown', 'male', 'female']
const { readMemories } = require('./memories')
const statuses = {
  queued: '待执行', running: '执行中', succeeded: '已完成', failed: '失败',
  cancelled: '已取消', blocked: '受限', unknown: '执行结果待核对'
}
const taskFilters = [{ code: '', label: '全部' }, ...Object.keys(statuses).filter(code => code !== 'unknown')
  .map(code => ({ code, label: statuses[code] }))]
const text = value => typeof value === 'string' ? value : ''
const date = value => text(value).slice(0, 10)
const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)

function profile(row) {
  check(row && Number.isSafeInteger(row.version) && row.version >= 0 && row.data &&
    typeof row.data.nickname === 'string' && genderCodes.includes(row.data.gender))
  const avatar = row.data.avatar_file_id
  return { version: row.version, nickname: row.data.nickname, position: text(row.data.position),
    gender: genderCodes.indexOf(row.data.gender), avatarId: validId(avatar) ? avatar : '',
    invalidAvatar: avatar != null && !validId(avatar) }
}

async function saveProfile(api, previous, form, prepareAvatar) {
  const nickname = text(form.nickname).trim()
  const position = text(form.position).trim()
  const gender = genderCodes[Number(form.gender)]
  check(previous && nickname && gender && Array.from(position).length <= 100, '请填写昵称并检查职位和性别。')
  // 基本字段先校验，再上传。只信本页上传确认的编号；未选头像时省略该字段，后端合并旧值。
  const body = { version: previous.version, nickname, position, gender }
  if (prepareAvatar) {
    body.avatar_file_id = await prepareAvatar()
    check(validId(body.avatar_file_id), '未确认头像上传结果。')
  }
  const saved = profile(await api.saveProfile(body))
  check(saved.version > previous.version && saved.nickname === nickname &&
    (!prepareAvatar || saved.avatarId === body.avatar_file_id) &&
    saved.position === position && genderCodes[saved.gender] === gender, '未确认资料保存结果，请重新读取。')
  return saved
}

function contacts(data) {
  // 空槽必须由服务端明确返回 null。缺字段或返回了未脱敏地址时不提供绑定入口。
  const masked = value => value === null || (typeof value === 'string' && value.includes('*'))
  check(data && masked(data.phone) && masked(data.email), '联系方式不可用，请刷新后核对。')
  return { phone: data.phone, email: data.email }
}

// 任务和执行状态都不能由章节数推断。仅缺字段或 null 表示旧单次报告，
// 其余值必须是合法计数。执行中的部分进度可展示，但不能作为成果或事项来源。
function reportState(row) {
  const { report_progress: progress, execution_status: state, result } = row.data
  const legacy = progress == null
  const valid = !legacy && typeof progress === 'object' && !Array.isArray(progress) &&
    Number.isInteger(progress.total) && progress.total >= 2 && progress.total <= 16 &&
    Number.isInteger(progress.completed) && progress.completed >= 0 && progress.completed <= progress.total
  const complete = legacy || (valid && progress.completed === progress.total)
  const success = row.status === 'succeeded' && (state === 'succeeded' || (legacy && state == null))
  const conflict = (!legacy && !valid) || ((row.status === 'succeeded' || state === 'succeeded') &&
    (!success || !complete))
  const label = conflict ? '报告状态待核对' : statuses[state || row.status] || '状态待核对'
  const meta = label + (valid ? ' · ' + progress.completed + ' / ' + progress.total + ' 章' : '')
  const readable = success && complete && row.available !== false && row.data.available !== false &&
    !!result && typeof result === 'object' && !Array.isArray(result) && Object.keys(result).length > 0
  return { meta, readable, conflict }
}

function summary(tab, row, report) {
  check(row && validId(row.id) && row.data)
  const { data, id, status } = row
  let title = text(data.title)
  let meta = date(row.updated_at || row.created_at)
  if (tab === 1 || tab === 2) {
    check(row.kind === (tab === 1 ? 'meeting' : 'report'))
    meta = tab === 2 ? (report || reportState(row)).meta : statuses[execution(row).state] || '状态待核对'
  } else if (tab === 4) {
    if (!noticeAvailable(row)) title = '通知已失效'
    else if (data.kind === 'intelligence') title = '情报有更新'
    meta = !noticeAvailable(row) ? '不可用' : data.read_at ? '已读' : '未读'
  }
  check(title)
  if (tab === 0) {
    check(!status || status === 'active')
    // 缺少版本时仅供查阅，不猜测当前版本提交改名、删除或提问。
    return { id, title, meta, version: Number.isSafeInteger(row.version) && row.version > 0 ? row.version : 0 }
  }
  return { id, title, meta }
}

function noticeAvailable(row) {
  return row && row.status === 'active' && row.data && row.data.available === true
}

// 分页替换当前页，避免长对话不断累积，或刷新后把撤权内容留在上一页。
async function pageOf(api, path, number, project, query = '') {
  const size = 8
  check(Number.isInteger(number) && number >= 1)
  const data = await api.get(path + '?page=' + number + '&page_size=' + size + query)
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
  // 引用编号只在此版本内有效。会议纪要引用 t 段，段落再引用 s 原音；
  // 报告直接引用 s 消息。编号不作为下载路径，也不缓存其他页的正文。
  const segments = result.transcript?.segments || []
  const sources = result.sources || []
  const prefix = row.kind === 'meeting' ? 't' : 's'
  const refs = prefix === 't' ? segments : sources
  function citations(item) {
    if (!Array.isArray(item.source_ids) || !item.source_ids.length) return ''
    const ids = item.source_ids
    const ok = ids.length <= refs.length && ids.every(id => {
      if (typeof id !== 'string' || !/^[st][1-9]\d{0,2}$/.test(id) || !id.startsWith(prefix)) return false
      const ref = refs[Number(id.slice(1)) - 1]
      return ref && (prefix === 't' ? ref.segment_id : ref.source_id) === id
    })
    return ok ? ' · 依据 ' + ids.join('、') : ' · 依据待核对'
  }
  for (const [index, item] of (result.sections || []).entries()) {
    add('第 ' + (index + 1) + ' 章 · ' + text(item.heading) + citations(item), item.body)
  }
  for (const item of result.action_items || []) {
    add(['跟进事项', text(item.owner), text(item.due_at)].filter(Boolean).join(' · ') + citations(item), item.action || item.text)
  }
  for (const [index, item] of segments.entries()) {
    const { start_ms: start, end_ms: end, source_id: ref } = item
    const time = Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end > start ?
      ' · ' + start / 1000 + '～' + end / 1000 + ' 秒' : ''
    const audio = typeof ref === 'string' && /^s[1-9]\d?$/.test(ref) && sources[Number(ref.slice(1)) - 1]?.source_id === ref
    const label = item.segment_id === 't' + (index + 1) ? item.segment_id : '转写片段 ' + (index + 1)
    add(label + (audio ? ' · 原音 ' + ref : '') + time + ' · ' + (text(item.speaker_label) || '会议转写'), item.content)
  }
  for (const [index, src] of sources.entries()) {
    if (!src || src.source_id !== 's' + (index + 1) || !Number.isSafeInteger(src.version) || src.version < 1) continue
    const location = text(src.location)
    const matched = row.kind === 'meeting' ? src.kind === 'audio' && location === 'audio:' + src.id :
      src.kind === 'message' && /^conversation:[\w-]{1,36}\/message:[\w-]{1,36}$/.test(location) &&
        location.endsWith('/message:' + src.id)
    const label = row.kind === 'meeting' ? '录音第 ' + (index + 1) + ' 段' : '来源消息'
    add('来源 ' + src.source_id + ' · ' + label, [text(src.title) || text(src.label), '版本 ' + src.version,
      matched && validId(src.id) ? location : '原件定位不可用'].filter(Boolean).join('\n'))
  }
  return blocks
}

async function readView(api, tab, id, number, memoryFilter, candidateList, onlyUnread = false, taskStatus = '') {
  if (tab === 3) return readMemories(api, id, number, memoryFilter, candidateList)
  const collection = '/' + resources[tab]
  if (!id) {
    const unread = tab === 4 && onlyUnread
    const status = tab === 1 || tab === 2 ? taskStatus : ''
    check(taskFilters.some(option => option.code === status))
    return pageOf(api, collection, number, row => {
      check(!status || row.status === status, '任务状态已变化，请刷新核对。')
      check(!unread || (row.data && !row.data.read_at), '未读列表已变化，请刷新。')
      return summary(tab, row)
    }, unread ? '&unread=true' : status ? '&status=' + status : '')
  }
  check(validId(id))
  const path = (tab === 1 || tab === 2 ? '/tasks' : collection) + '/' + id
  const guard = tab === 0 || tab === 4 ? chatReadGuard(api) : null
  const row = await api.get(path)
  check(row.id === id)
  const report = tab === 2 && row.data ? reportState(row) : null
  const item = summary(tab, row, report)
  const data = row.data
  let rows = []
  // 关联查询只携带已验权的来源类型和编号。消息按行取编号，会议和报告按任务取编号，
  // 情报需等提醒指向的任务也通过校验，不能把通知编号当作情报来源。
  let source = null
  if (tab === 0) {
    guard()
    const messages = await pageOf(api, path + '/messages', number, message => {
      check(validId(message.id) && message.conversation_id === id && message.data && text(message.data.content))
      check(!message.status || message.status === 'active')
      const role = message.data.role
      check(role === 'user' || role === 'assistant')
      return { id: message.id, body: message.data.content, role, version: message.version || 0,
        ...(message.data.role === 'user' ? { source: { kind: 'message', id: message.id },
          sourceVersion: message.version || 0 } : {}),
        title: message.data.role === 'user' ? '我' : message.data.role === 'assistant' ? '企小帮' : '消息' }
    })
    const runs = item.version ? await readRuns(api, id, messages, guard) : []
    guard()
    return { item, ...messages, runs, activeRun: runs.find(run => run.active) || null,
      latestRun: runs.length ? runSummary(runs[0]) : null }
  }
  let sourceVersion = 0
  if (tab === 1 || tab === 2) {
    const readable = (!report || report.readable) && !sourceUnavailable(row) &&
      data.usage_state !== 'review' && data.blocked_reason == null
    if (readable) rows = taskBlocks(row)
    item.version = Number.isSafeInteger(row.version) && row.version > 0 ? row.version : 0
    Object.assign(item, execution(row))
    if (rows.length) item.locations = rows.map(block => block.title.slice(0, 64))
    // 只允许选择服务端为当前会议返回的真实段数；来源失效时会返回 0，不猜测首段。
    const count = data.audio_segment_count
    if (tab === 1 && !sourceUnavailable(row) && Number.isSafeInteger(count) && count >= 1 && count <= 24) {
      item.audioSegments = Array.from({ length: count }, (_, i) => '第 ' + (i + 1) + ' 段')
      item.audioIndex = 0
    }
    const consistent = !report || !report.conflict
    item.cancellable = consistent && item.cancellable
    item.retryable = consistent && item.retryable
    if (readable) source = { kind: row.kind, id }
    if (report) {
      if (readable && Number.isSafeInteger(data.execution_version) && data.execution_version > 0) {
        sourceVersion = item.version
      }
    } else if (readable && row.status === 'succeeded' && data.result && data.execution_version > 0 &&
        (!data.execution_status || data.execution_status === 'succeeded')) sourceVersion = row.version || 0
  }
  if (tab === 4 && noticeAvailable(row)) {
    const body = text(data.body) || text(data.content) || text(data.message)
    // 情报通知仅作为索引。即便旧响应中带有正文，也只能展示重新授权的原任务内容。
    if (body && data.kind !== 'intelligence') rows.push({ title: '通知内容', body })
    item.unread = !data.read_at
    item.canInspectDelivery = true
    if (data.kind === 'intelligence' && validId(data.task_id)) {
      // 提醒只包含任务索引。关联任务须重新验权，不能按客户端提供的任意编号查询。
      guard()
      const task = await api.get('/tasks/' + data.task_id)
      guard()
      check(task.id === data.task_id && task.kind === 'intelligence' && task.status === 'succeeded' &&
        [undefined, true].includes(task.available) && task.data && [undefined, true].includes(task.data.available) &&
        task.data.execution_status === 'succeeded' && Number.isSafeInteger(task.data.execution_version) &&
        task.data.execution_version > 0 && task.data.blocked_reason == null && task.data.usage_state !== 'review',
      '关联情报已不可用。')
      const result = scanResult(task.data.result)
      check(result && !result.noUpdate, '关联情报已不可用。')
      // 任务可能慢于撤权；展示摘要前复查通知当前指向，不能拼接两个时期的授权。
      const latest = await api.get(path)
      guard()
      check(noticeAvailable(latest) && latest.id === id && latest.data.kind === 'intelligence' &&
        latest.data.task_id === task.id, '通知已失效，请返回刷新。')
      item.unread = !latest.data.read_at
      item.meta = item.unread ? '未读' : '已读'
      source = { kind: 'intelligence', id: task.id }
      sourceVersion = task.version || 0
      for (const entry of result.items) rows.push({ title: '情报摘要', body: entry.summary })
    }
  }
  // 任务接口返回全部段落。只把当前页送入视图，翻页时复查权限，避免截断长会议或缓存旧内容。
  const size = 8
  const start = (number - 1) * size
  const visible = rows.slice(start, start + size).map((block, index) => ({ ...block, id: start + index }))
  return { item, rows: visible, source, sourceVersion, number, pages: Math.ceil(rows.length / size), total: rows.length }
}

// 当前报告的版本号只是用户选中的目标。即使版本未变，预览、关联及确认交付前
// 也要重新读取本人任务。等待期间换号、退后台或切页，不再继续后面的请求。
async function verifyReport(page, version, archived = false) {
  const { api, revision, data: { itemId, detail, view } } = page
  const current = () => page.api === api && page.revision === revision && page.data.signedIn &&
    !page.hiddenPage && !page.resumePending && !page.data.covered && page.data.tab === 2 &&
    page.data.itemId === itemId && page.data.detail === detail && page.data.view === view
  check(current() && Number.isSafeInteger(version) && version > 0)
  let fresh
  try {
    fresh = await readView(api, 2, itemId, 1)
    const sameTarget = detail === 'archive' ? archived || page.data.archiveVersion === version :
      detail === 'item' && view.sourceVersion === version && view.item.id === itemId &&
      view.item.version === version && view.item.title === fresh.item.title
    // 已归档的快照可能在等待期间成为旧版，此时仍由归档接口按版本和摘要验源。
    const historical = archived && fresh.item.version > version
    check(current() && sameTarget && (historical || fresh.sourceVersion === version),
      '报告版本或章节进度已变化，请刷新核对。')
  } catch (error) {
    if (current()) {
      // 核对失败不能留用旧正文、预览或链接。进度矛盾时仍可查独立归档。
      let safeView = null
      if (fresh && detail === 'item' && !fresh.source) safeView = fresh
      if (fresh && detail === 'archive') {
        const rows = view.rows.map(row => row.version === fresh.item.version && !fresh.sourceVersion
          ? { ...row, available: false, digest: '', title: '版本不可用' } : row)
        safeView = { ...view, rows, preview: null, hostVersion: fresh.item.version }
      }
      page.setData({ view: safeView, archiveVersion: 0, shareDraft: null, publicLink: '' })
    }
    throw error
  }
}

module.exports = { readView, contacts, profile, saveProfile, pageOf, summary, reportState, verifyReport, noticeAvailable, taskFilters }
