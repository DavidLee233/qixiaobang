// 决策短语音恢复定位。仅在微信本机保存幂等请求号和可选任务号，均不是鉴权凭据。
// 分区使用登录签发的完整双身份、规范化 API 和原对话，不枚举其他账号，不存原音、
// 文件编号、问题、转写、授权选择或登录令牌。API 始终单独验权，存储不能授予访问权。
const { valid, check } = require('./op-guard')
const changed = '本机转写记录已变化，请重查本机记录。'
const unavailable = '本机转写记录不可读，请检查微信存储后重查。'
const failed = '本机转写记录未能核实保存，请重查本机记录。'
const keyOK = key => typeof key === 'string' && /^[a-f0-9]{64}$/.test(key)

function supported() {
  return typeof wx !== 'undefined' && typeof wx.getStorageSync === 'function' &&
    typeof wx.setStorageSync === 'function' && typeof wx.removeStorageSync === 'function'
}

function slot(api, conversation) {
  check(supported() && valid(conversation), unavailable)
  const [root, tenant, user] = api.meetingScope()
  check(typeof root === 'string' && /^https:\/\/[a-z0-9.-]+(:[0-9]+)?\/api\/v1$/i.test(root) &&
    valid(tenant) && valid(user), unavailable)
  const endpoint = root.toLowerCase().replace(/:443\/api\/v1$/, '/api/v1')
  return 'qxb.wechat.decision-voice.v1.' + encodeURIComponent(JSON.stringify([endpoint, tenant, user, conversation]))
}

function read(name) {
  try {
    const value = wx.getStorageSync(name)
    return value === undefined || value === '' ? '' : value
  } catch (_) { check(false, unavailable) }
}

function encode(key, id) {
  return JSON.stringify({ schema_version: 1, request_key: key, task_id: id })
}

function load(api, conversation) {
  const name = slot(api, conversation)
  const raw = read(name)
  if (raw === '') return null
  if (typeof raw === 'string' && raw.length <= 1024) {
    try {
      const { request_key: key, task_id: id } = JSON.parse(raw)
      // 严格拒绝重复键、额外字段、错误版本和路径字符。损坏时保留所见值，
      // 只能在用户确认且原值未变时清除，不把它当作空位重新发起任务。
      if (keyOK(key) && (id === null || valid(id)) && encode(key, id) === raw) {
        return { name, raw, key, id }
      }
    } catch (_) {}
  }
  return { name, raw, broken: true }
}

// 同一微信 JS 上下文内，同步完成比较、写入与核验，中间不让出事件循环。
// 不假定网络与本机写入具有事务性；提交结果未知时绝不替换请求键。
function write(name, raw) {
  try { wx.setStorageSync(name, raw) } catch (_) { check(false, failed) }
  check(read(name) === raw, failed)
}

function claim(api, conversation, key) {
  const name = slot(api, conversation)
  check(keyOK(key) && read(name) === '', changed)
  const raw = encode(key, null)
  write(name, raw)
  return { name, raw, key, id: null }
}

function verify(api, conversation, ticket) {
  check(ticket && slot(api, conversation) === ticket.name && read(ticket.name) === ticket.raw, changed)
}

function attach(api, conversation, ticket, id) {
  verify(api, conversation, ticket)
  check(!ticket.broken && valid(id) && (!ticket.id || ticket.id === id), changed)
  if (ticket.id) return
  const raw = encode(ticket.key, id)
  write(ticket.name, raw)
  ticket.id = id
  ticket.raw = raw
}

function forget(api, conversation, ticket) {
  verify(api, conversation, ticket)
  try { wx.removeStorageSync(ticket.name) } catch (_) {
    check(false, '本机转写记录清除失败，请重查后再试。')
  }
  check(read(ticket.name) === '', '本机转写记录未确认清除，请重查后再试。')
}

module.exports = { supported, load, claim, verify, attach, forget }
