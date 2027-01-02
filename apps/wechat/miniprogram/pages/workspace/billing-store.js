// 同账号所有账务页共享一个待核对槽位。只持久化幂等键、动作和核对商品所需的数字，
// 不保存令牌、余额、流水、付款凭证或服务端响应。退出后只有原服务、企业、用户可续查。
const { check, valid } = require('./op-guard')
const { count } = require('./billing-model')
const changed = '本机待核对记录已变化，请刷新后再操作。'
// 画面只持有本次读取的序号，真实请求号留在逻辑层。另一页清除并新建了
// 同类请求后，旧页即使还显示相同套餐，也不能清除或续发新请求。
const snapshots = new WeakMap()
let sequence = 0
function pending(api) {
  snapshots.delete(api)
  try {
    const intent = load(api)
    if (!intent) return {}
    const serial = ++sequence
    snapshots.set(api, { serial, intent })
    return { pending: intent.action, pendingId: intent.plan?.id || '', pendingSerial: serial }
  } catch (_) {
    return { blocked: true }
  }
}
function displayed(p) {
  try {
    const snapshot = snapshots.get(p.api)
    check(snapshot && snapshot.serial === p.data.view.pendingSerial)
    verify(p.api, snapshot.intent)
    return snapshot.intent
  } catch (_) {
    p.setData({ error: changed })
    return null
  }
}
function name(api) {
  const [base, tenant, user] = api.meetingScope()
  check(typeof base === 'string' && /^https:\/\/[a-z0-9.-]+(:[0-9]+)?\/api\/v1$/i.test(base) && valid(tenant) && valid(user))
  return 'qxb.wechat.billing.v1.' + encodeURIComponent(JSON.stringify([base.toLowerCase().replace(/:443\/api\/v1$/, '/api/v1'), tenant, user]))
}
function encode(key, plan) {
  check(typeof key === 'string' && /^[a-f0-9]{64}$/.test(key))
  if (plan == null) return JSON.stringify({ key, action: 'expand' })
  const { id, price, version, points, months } = plan
  check(valid(id) && count(price) && count(version) && version && count(points) && points && [1, 12].includes(months))
  return JSON.stringify({ key, action: 'order', plan: { id, price, version, points, months } })
}
function load(api) {
  check(typeof wx.setStorageSync === 'function' && typeof wx.removeStorageSync === 'function')
  const slot = name(api)
  const raw = wx.getStorageSync(slot)
  if (raw === '' || raw === undefined) return null
  check(typeof raw === 'string' && raw.length <= 512, changed)
  const value = JSON.parse(raw)
  check(encode(value.key, value.plan) === raw, changed)
  return { ...value, slot, raw }
}
function verify(api, intent) {
  const latest = load(api)
  check(latest && latest.slot === intent.slot && latest.raw === intent.raw, changed)
}
function claim(api, key, plan) {
  check(!load(api), changed)
  const slot = name(api), raw = encode(key, plan)
  wx.setStorageSync(slot, raw)
  const intent = load(api)
  check(intent && intent.slot === slot && intent.raw === raw, '未能保存请求记录，未提交。')
  return intent
}
function clear(api, intent) {
  verify(api, intent)
  wx.removeStorageSync(intent.slot)
  check(!load(api), '本机待核对记录尚未确认清除，请刷新。')
  snapshots.delete(api)
}
module.exports = { pending, displayed, claim, verify, clear }
