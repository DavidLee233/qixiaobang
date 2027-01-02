const { check } = require('./api')
const { resultFields } = require('./chat-results')

const valid = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const statuses = {
  queued: '已排队', running: '正在生成', stopping: '已申请停止，等待确认最终状态',
  cancelled: '已取消', blocked: '问题已保存，生成受限', failed: '生成失败，请核对后再提问',
  unknown: '结果与用量待核对，请勿重复发送', completed: '生成完成'
}

// 普通答复只读消息历史。带来源的答复不会写入历史，只在本人任务已完成且
// 服务端重新验权通过时随问题展示，不把临时正文、引用或内部错误投影到消息。
function projectRun(row, conversation) {
  check(row && valid(row.id) && valid(row.message_id) && row.conversation_id === conversation &&
    Number.isSafeInteger(row.version) && row.version > 0 &&
    Object.prototype.hasOwnProperty.call(statuses, row.status))
  const { id, status, version, message_id: messageId } = row
  return { id, messageId, version, status, ...resultFields(row, statuses[status]),
    active: ['queued', 'running', 'stopping'].includes(status),
    canStop: ['blocked', 'queued', 'running'].includes(status) }
}

// 一个在线页持有一个 API 实例。退后台时身份可能尚未轮换，不能只靠账号范围
// 判断旧请求仍有效。回收时替换标记，让在途读取丢弃回包并停止后续分页。
const readEpochs = new WeakMap()
function cancelChatReads(api) {
  if (api) readEpochs.set(api, {})
}

function chatReadGuard(api) {
  const epoch = readEpochs.get(api)
  const scope = api.meetingScope && JSON.stringify(api.meetingScope())
  return () => check(epoch === readEpochs.get(api) && (!scope || JSON.stringify(api.meetingScope()) === scope),
    '对话页面已变化，请重新读取。')
}

// 消息正序、运行倒序，且带来源的任务不追加助手消息，不能换算页号。
// 只为本页本人问题补查；运行没有 total，以短页、匹配完毕或消息总量为界。
// 翻页过程中若新任务插入造成交叠，拒绝重复行，避免把陈旧正文重新贴给问题。
async function readRuns(api, id, messages, guard = chatReadGuard(api)) {
  check(valid(id))
  const pending = new Set(messages ? messages.rows.filter(m => m.role === 'user').map(m => m.id) : [])
  const runs = []
  const seen = new Set()
  const pages = messages ? Math.max(1, Math.ceil(messages.total / 8)) : 1
  for (let page = 1; page <= pages; page++) {
    guard()
    const data = await api.get('/conversations/' + id + '/chat-runs?page=' + page + '&page_size=8')
    guard()
    check(data.page === page && data.page_size === 8 && Array.isArray(data.items) && data.items.length <= 8)
    for (const row of data.items) {
      const run = projectRun(row, id)
      check(!seen.has(run.id), '对话运行记录已变化，请刷新核对。')
      seen.add(run.id)
      if (!messages || pending.delete(run.messageId)) runs.push(run)
      else if (!runs.length || run.active) runs.push(runSummary(run))
    }
    if (!pending.size || data.items.length < 8) break
  }
  return runs
}

function runSummary(run) {
  const { sourcedAnswer, citations, ...metadata } = run
  return metadata
}

// 不将客户端输入直接拼到路径。版本取自当前已验权的详情；删除成功要求
// 同编号的墓碑回执，停止成功要求同一问题且确实进入停止中或已取消。
async function writeChat(api, op) {
  const { kind, item, text, key, run } = op
  const root = '/conversations'
  if (kind !== 'create') check(item && valid(item.id) && item.version > 0)
  const path = item ? root + '/' + item.id : root
  if (kind === 'send') {
    const row = await api.business(path + '/chat-runs', 'POST',
      { ...op.options, content: text, client_id: key, ...(op.stream ? { stream: true } : {}) }, key)
    return projectRun(row, item.id)
  }
  if (kind === 'stop') {
    check(run && run.canStop && valid(run.id))
    const result = projectRun(await api.business('/chat-runs/' + run.id + '/cancel', 'POST', {}), item.id)
    check(result.id === run.id && result.messageId === run.messageId && result.version > run.version &&
      ['stopping', 'cancelled'].includes(result.status))
    return result
  }
  check(['create', 'rename', 'delete'].includes(kind))
  const row = kind === 'create' ? await api.business(root, 'POST', { title: text })
    : kind === 'rename' ? await api.business(path, 'PUT', { title: text, version: item.version })
      : await api.business(path + '?version=' + item.version, 'DELETE')
  check(row && valid(row.id) && Number.isSafeInteger(row.version) &&
    (item ? row.id === item.id && row.version === item.version + 1 : row.version === 1))
  if (kind === 'delete') check(row.status === 'deleted')
  else check(row.status === 'active' && row.data && row.data.title === text)
  return { id: row.id }
}

module.exports = { readRuns, writeChat, projectRun, runSummary, chatReadGuard, cancelChatReads }
