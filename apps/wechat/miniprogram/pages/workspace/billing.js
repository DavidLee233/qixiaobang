const { ready, check, field } = require('./op-guard')
const model = require('./billing-model')
const store = require('./billing-store')
const { sections, labels, filters, kinds, sources, count, criteria, amounts, display, cost } = model

async function balance(api) {
  const s = await api.get('/commerce/summary')
  check(typeof s.sandbox === 'boolean' && [s.available_points, s.reserved_points, s.consumed_points,
    s.capacity_bytes, s.used_bytes, s.reserved_bytes].every(count) && s.used_bytes + s.reserved_bytes <= s.capacity_bytes)
  return s
}
async function readBilling(api, { billSection, billFilter, number, billQuery }, guard = () => {}) {
  const section = sections[billSection]
  check(count(billSection) && section && count(number) && number > 0 && Number.isSafeInteger(number * 8))
  const query = billQuery || model.blank
  const criteriaNow = criteria(section, billFilter, query)
  const params = criteriaNow.query
  // 服务端读余额时推进周期，故先读余额再读流水。订单汇总和订单页共用筛选，
  // 流水的类型/来源不属于订单条件，不能串入全量订单金额。
  const s = await balance(api)
  guard()
  const b = await api.get('/commerce/billing-summary' + (section === 'orders' && params ? '?' + params : ''))
  guard()
  check(b.currency === 'CNY' && count(b.order_count))
  const totals = amounts(b.paid_total_minor, b.refunded_total_minor, b.net_total_minor)
  const offset = (number - 1) * 8
  const products = section === 'products'
  const path = '/commerce/' + section + (products ? '' : '?offset=' + offset + '&limit=9' + (params ? '&' + params : ''))
  const rows = await api.get(path)
  guard()
  check(Array.isArray(rows) && (products || rows.length <= 9) && new Set(rows.map(r => r.id)).size === rows.length)
  const items = rows.map(r => display(section, r, criteriaNow))
  return { view: { labels, filters, pages: products ? Math.ceil(rows.length / 8) : rows.length > 8 ? number + 1 : number,
    kindLabels: Object.values(kinds), sourceLabels: Object.values(sources),
    kindIndex: Object.keys(kinds).indexOf(query.kind), sourceIndex: Object.keys(sources).indexOf(query.source),
    query: { ...query }, filtered: section === 'orders' && !!params,
    balance: s.available_points, reserved: s.reserved_points, used: s.consumed_points, sandbox: s.sandbox,
    space: '已用 ' + s.used_bytes + ' · 预留 ' + s.reserved_bytes + ' · 总计 ' + s.capacity_bytes + ' 字节',
    cost, capacity: s.capacity_bytes, shortfall: Math.max(0, cost - s.available_points), ...store.pending(api),
    totalOrders: b.order_count, totals, rows: products ? items.slice(offset, offset + 8) : items.slice(0, 8) } }
}

function active(p) {
  return ready(p) && p.data.detail === 'billing'
}
const billHandlers = {
  ...require('./billing-actions').handlers(readBilling, balance),
  openBilling() {
    if (ready(this)) return this.navigate({ detail: 'billing', title: '帮豆与账单', listNumber: this.data.number })
  },
  switchBilling(e) {
    if (!active(this)) return
    const filter = field(e).filter
    const index = Number(filter ? e.detail.value : field(e).index)
    if (!count(index) || !(filter ? filters : labels)[index]) return
    this.setData({ billSection: filter ? 1 : index, billFilter: filter ? index : 0,
      billQuery: filter && this.data.billSection === 1 ? this.data.billQuery : null, number: 1 })
    return this.reload()
  },
  filterBilling(e) {
    if (!active(this) || ![0, 1].includes(this.data.billSection)) return
    const { name } = field(e)
    const q = { ...model.blank, ...this.data.billQuery }
    if (name === 'reset') {
      this.setData({ number: 1, billFilter: 0, billQuery: null })
    } else {
      const value = e.detail.value
      if (name === 'kind' || name === 'source') {
        if (this.data.billSection !== 0 || !count(Number(value))) return
        q[name] = Object.keys(name === 'kind' ? kinds : sources)[Number(value)]
        if (q[name] === undefined) return
      } else if (name === 'since' || name === 'until') q[name] = value
      else return
      try { criteria(sections[this.data.billSection], this.data.billFilter, q) } catch (_) {
        return this.setData({ error: '请选择有效日期，开始日不能晚于结束日。' })
      }
      this.setData({ billQuery: q, number: 1 })
    }
    return this.reload()
  }
}
module.exports = { billHandlers, readBilling }
