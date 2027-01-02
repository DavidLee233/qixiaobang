// 商务只读投影：金额只取本次服务端快照的人民币分，预留、退款、可用额度互不推算。
// 只返回用于当前视图的字段，流水幂等键、通道标识及响应中的额外字段不得进入 setData。
const { valid, check } = require('./op-guard')
const sections = ['ledger', 'orders', 'subscriptions', 'batches', 'products', 'entitlement-plans']
const labels = ['帮豆流水', '订单账单', '订阅', '额度批次', '套餐目录', '周期权益']
const states = ['', 'pending_payment', 'paid', 'partially_refunded', 'refunded', 'revoked', 'cancelled']
const filters = ['全部状态', '待支付', '已支付', '部分退款', '已全额退款', '权益已撤销', '已取消']
const kinds = { '': '全部类型', grant: '发放', reserve: '预留', consume: '消耗', release: '释放', revoke: '权益收回',
  refund: '退回', expire: '到期' }
const sources = { '': '全部来源', sandbox_grant: '沙盒发放', sandbox_cycle: '订阅周期', sandbox_payment: '沙盒订单',
  sandbox_referral: '推荐奖励', usage: '用量', storage_expansion: '容量兑换', subscription: '订阅' }
const count = n => Number.isSafeInteger(n) && n >= 0
const positive = n => count(n) && n > 0
const productMonths = n => n === 1 || n === 12
const own = (obj, key) => typeof key === 'string' && Object.prototype.hasOwnProperty.call(obj, key)
const blank = { kind: '', source: '', since: '', until: '' }
const cost = 100
const gib = 1073741824

function money(n) {
  check(count(n))
  return '¥' + Math.floor(n / 100) + '.' + ('0' + n % 100).slice(-2)
}
function amounts(paid, returned, net) {
  check(paid - returned === net)
  return '已付 ' + money(paid) + ' · 已退 ' + money(returned) + ' · 净消费 ' + money(net)
}

// 日期选择器按 UTC 自然日，结束日包含在内；服务端使用 [since, until)。
// SQLite 回放的无时区时间与服务端约定一致，按 UTC 解释，不受宿主时区影响。
function day(value) {
  check(typeof value === 'string' && /^\d{4}-\d\d-\d\d$/.test(value), '请选择有效日期。')
  const ms = Date.parse(value + 'T00:00:00Z')
  check(Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === value, '请选择有效日期。')
  return ms
}
function instant(value) {
  check(typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?$/.test(value))
  day(value.slice(0, 10))
  const ms = Date.parse(value.replace(/(\.\d{3})\d+/, '$1') + (/(Z|[+-]\d\d:\d\d)$/.test(value) ? '' : 'Z'))
  check(Number.isFinite(ms))
  return ms
}
const stamp = ms => new Date(ms).toISOString().slice(0, 19).replace('T', ' ') + ' UTC'
function criteria(section, filter, q) {
  check(own(kinds, q.kind) && own(sources, q.source) && count(filter) && filter < states.length)
  check(section === 'ledger' || (!q.kind && !q.source))
  check(['ledger', 'orders'].includes(section) || (!q.since && !q.until))
  const kind = section === 'orders' ? states[filter] : q.kind
  const from = q.since === '' ? null : day(q.since)
  const to = q.until === '' ? null : day(q.until) + 86400000
  check(from == null || to == null || from < to, '开始日不能晚于结束日。')
  const params = []
  if (kind) params.push('kind=' + kind)
  if (q.source) params.push('source=' + q.source)
  if (from != null) params.push('since=' + encodeURIComponent(new Date(from).toISOString()))
  if (to != null) params.push('until=' + encodeURIComponent(new Date(to).toISOString()))
  return { query: params.join('&'), kind, source: q.source, from, to }
}

function orderAmounts(row, price) {
  const { state, paid_minor: paid, refunded_minor: returned, net_minor: net } = row
  const value = amounts(paid, returned, net)
  check(states.indexOf(state) > 0)
  if (state === 'pending_payment' || state === 'cancelled') check(paid === 0)
  else {
    check(paid > 0 && paid === price)
    if (state === 'paid') check(returned === 0)
    if (state === 'refunded') check(net === 0)
    if (state === 'revoked') check(net > 0)
    if (state === 'partially_refunded') check(returned > 0 && net > 0)
  }
  return value
}

function review(r, { id, price, months }) {
  const { state, verified, needs_reconciliation: pending, refund_count: refunds, matched_refund_count: matched } = r
  check(valid(id) && r.order_id === id && r.sandbox === true && typeof verified === 'boolean' &&
    pending === (state === 'pending_payment' && verified) && count(refunds) && count(matched) &&
    matched <= refunds && refunds <= r.refunded_minor &&
    (!(r.refunded_minor > 0 && r.net_minor > 0) || refunds > 0))
  // inspect 由本人凭证的 paid_at 推导 verified。后端按带时区的原始付款时间
  // 确定周期起点，解析仅用于校验；确认重查须保留微秒，不能截成毫秒再比较。
  const paidAt = r.paid_at
  if (verified) {
    check(typeof paidAt === 'string' && /(?:Z|[+-]\d\d:\d\d)$/.test(paidAt) && Number(paidAt.slice(11, 13)) < 24)
    instant(paidAt)
  } else check(paidAt === null)
  const value = orderAmounts(r, price)
  const messages = {
    pending_payment: '付款已核验，权益待同步。', paid: '付款已核验，有效期以周期权益为准。',
    partially_refunded: '已部分退款，保留原周期权益。', refunded: '已全额退款，权益已终止。',
    revoked: '权益已撤销，退款进度以金额为准。', cancelled: '订单已取消。'
  }
  const cycle = productMonths(months) ? months : null
  const message = verified ? messages[state] : '暂无已核验的付款凭证，不能恢复权益。'
  return { id, price, months: cycle, paidAt, value, state, verified, refunds, matched,
    message: cycle ? message : '原订单缺少有效周期，仅可核对账单。',
    canRestore: cycle !== null && verified && (pending || state === 'paid' || state === 'partially_refunded') }
}

function product(r) {
  check(valid(r.id) && typeof r.name === 'string' && r.name.trim() && r.name.length <= 200 &&
    r.sandbox === true && r.currency === 'CNY' && positive(r.points) && positive(r.version) && productMonths(r.months))
  return { id: r.id, title: r.name, version: r.version, price: r.price_minor, points: r.points, months: r.months,
    note: (r.months === 12 ? '年包' : '月包') + ' · 每月 ' + r.points + ' 帮豆，到期不结转',
    value: money(r.price_minor) + ' · 版本 ' + r.version }
}

function plan(r) {
  const status = { active: '执行中', completed: '已结束', cancelled: '已终止' }
  check(valid(r.subscription_id) && r.sandbox === true && positive(r.points_per_cycle) && positive(r.months) &&
    r.months <= 12 && count(r.next_cycle) && r.next_cycle <= r.months && own(status, r.status) &&
    (r.status !== 'completed' || r.next_cycle === r.months))
  const from = instant(r.starts_at), to = instant(r.expires_at)
  check(r.status === 'cancelled' || from < to)
  return { id: r.id, title: '每月 ' + r.points_per_cycle + ' 帮豆 · ' + status[r.status],
    note: stamp(from) + ' 至 ' + stamp(to), value: '已处理 ' + r.next_cycle + ' / ' + r.months + ' 个周期',
    subscription: r.subscription_id }
}

function display(section, r, query) {
  check(valid(r.id))
  if (section === 'products') return product(r)
  if (section === 'entitlement-plans') return plan(r)
  const at = instant(r.created_at)
  check((query.from == null || at >= query.from) && (query.to == null || at < query.to) &&
    (!query.kind || (section === 'orders' ? r.state : r.kind) === query.kind) && (!query.source || r.source === query.source))
  const row = { id: r.id, date: stamp(at).slice(0, 10), title: r.source && own(sources, r.source) ? sources[r.source] : '其他来源' }
  if (section === 'orders') {
    const s = r.snapshot
    check(s.currency === 'CNY' && typeof s.name === 'string' && s.name.trim())
    row.value = orderAmounts(r, s.price_minor)
    row.title = s.name + ' · ' + filters[states.indexOf(r.state)]
    row.note = '订单金额 ' + money(s.price_minor)
    row.price = s.price_minor
    // 历史订单仍可查账；不能用当前套餐或默认月包补齐冻结快照。
    row.months = productMonths(s.months) ? s.months : null
    row.sandbox = s.sandbox === true
  } else if (section === 'ledger') {
    check(count(r.amount))
    row.value = (r.kind && own(kinds, r.kind) ? kinds[r.kind] : '变动') + ' ' + r.amount + ' 帮豆'
  } else {
    row.note = section === 'batches' && r.expires_at == null ? '无固定到期日' : '到期时间 ' + stamp(instant(r.expires_at))
    if (section === 'batches') {
      check([r.total, r.available, r.reserved].every(count) && r.available + r.reserved <= r.total)
      row.value = '共 ' + r.total + ' 帮豆 · 可用 ' + r.available + ' · 预留 ' + r.reserved
    }
  }
  return row
}
module.exports = { sections, labels, filters, kinds, sources, count, blank, cost, gib, criteria, amounts, review, product, display }
