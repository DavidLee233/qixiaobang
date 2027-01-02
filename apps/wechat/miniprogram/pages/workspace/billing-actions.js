const { ready, valid, confirm, field, check } = require('./op-guard')
const { review, product, cost, gib, count } = require('./billing-model')
const store = require('./billing-store')
const base = '/commerce/'
const unknown = '回执未核实，请刷新核对。请勿重复下单或兑换。'

function usable(p) {
  return ready(p) && p.data.detail === 'billing' && p.data.view?.sandbox === true
}
function selected(p, e, section) {
  if (!usable(p) || p.data.billSection !== section) return
  const { id, index } = field(e)
  const row = p.data.view.rows[Number(index)]
  return valid(id) && row?.id === id ? row : null
}
function sameProduct(a, b) {
  return a.id === b.id && a.version === b.version && a.points === b.points && a.price === b.price && a.months === b.months
}

async function inspect(api, order) {
  check(valid(order.id))
  return review(await api.get(base + 'orders/' + order.id + '/payment'), order)
}

// 弹窗与每次异步返回绑定打开时的页面、API 和会话代次。进入后台、换号、
// 刷新或旧确认均不得继续写入、清除新意图或把旧回执投影回新页面。
function run(p, work, title, message) {
  const { api, revision, data: { view } } = p
  const generation = api.meetingGeneration()
  const current = () => p.api === api && p.revision === revision && generation === api.meetingGeneration() &&
    p.data.signedIn && !p.data.covered && !p.hiddenPage && !p.resumePending && p.data.detail === 'billing'
  const guard = () => check(current(), '会话已变化，请刷新。')
  const begin = () => {
    if (!current() || !usable(p) || p.data.view !== view) return
    return p.perform(async () => {
      try {
        const result = await work(guard)
        if (current()) return result
      } catch (error) {
        if (!current()) return
        // 不保留可重复点击的旧按钮；原键仍在本人分区，刷新不会自动重发。
        return { view: null, error: error.code === 'INSUFFICIENT_POINTS' ? '帮豆余额不足，请刷新余额后再兑换。' :
          error.status === 403 || error.status === 404 ? '当前无权操作或记录已失效，请刷新核对。' : unknown }
      }
    })
  }
  return title ? confirm(p, title, message, begin) : begin()
}

function handlers(readBilling, balance) {
  // 所有写入都回读服务端余额和明细。跨端可能同时消耗、退款或扩容，
  // 不能把本次回执的差额直接加到旧余额，也不能用本页小计充当全部金额。
  async function refresh(p, guard, section, result, hint) {
    const changed = section !== p.data.billSection
    const params = { billSection: section, billFilter: changed ? 0 : p.data.billFilter,
      billQuery: changed ? null : p.data.billQuery, number: changed ? 1 : p.data.number }
    const { view } = await readBilling(p.api, params, guard)
    if (result && view.sandbox) view.review = result
    return { ...params, view, hint, anchor: 'start' }
  }

  function submit(p, plan, existing) {
    const api = p.api
    const order = !!plan
    const title = existing ? '按原请求继续核对？' : order ? '创建沙盒订单？' : '兑换永久容量？'
    const content = (order ? plan.title + ' · ' + plan.value + '。' + plan.note + '。仅下单，不会扣款。' :
      cost + ' 帮豆兑换 1 GiB 永久容量。') +
      (existing ? '沿用原请求号。若之前未提交成功，本次将执行原操作。' : '')
    return run(p, async guard => {
      // 提交前重读套餐或余额；新请求禁止以旧页的价格和额度直接写入。
      // 重试时余额可能已由原请求扣减，仍只允许原键交由服务端先查幂等表。
      const s = await balance(api)
      guard()
      check(s.sandbox)
      if (order) {
        const catalog = await api.get(base + 'products')
        guard()
        const found = catalog.filter(r => r.id === plan.id)
        check(found.length === 1 && sameProduct(product(found[0]), plan) && found[0].name === plan.title)
      } else if (!existing && s.available_points < cost) {
        return { view: null, error: '帮豆余额不足，未提交兑换。请刷新核对。' }
      }
      let intent = existing
      if (!intent) {
        const key = await api.operationKey()
        guard()
        intent = store.claim(api, key, plan)
      }
      store.verify(api, intent)
      const path = order ? 'orders' : 'expansions'
      const body = order ? { product_id: plan.id } : { units: 1 }
      let ack
      try {
        ack = await api.business(base + path, 'POST', body, intent.key)
      } catch (error) {
        guard()
        if (error.code === 'INSUFFICIENT_POINTS' || (!existing && [403, 404, 422].includes(error.status))) {
          store.clear(api, intent)
        }
        throw error
      }
      guard()
      store.verify(api, intent)
      let result
      if (order) {
        check(valid(ack.id) && ack.state === 'pending_payment' && ack.payment_available === false &&
          sameProduct(product(ack.snapshot), plan) && ack.snapshot.name === plan.title)
        result = await inspect(api, { id: ack.id, price: plan.price, months: ack.snapshot.months })
        guard()
      } else {
        check(ack.spent_points === cost && ack.added_bytes === gib && count(ack.capacity_bytes) &&
          ack.capacity_bytes >= (existing ? gib : s.capacity_bytes + gib))
      }
      const fields = await refresh(p, guard, order ? 1 : 0, result, order ?
        '已核对沙盒订单，未发起支付。' : '已核对 1 GiB 永久扩容，余额以最新读取为准。')
      guard()
      check(fields.view.sandbox)
      if (!order) check(fields.view.capacity >= ack.capacity_bytes)
      store.clear(api, intent)
      delete fields.view.pending
      delete fields.view.pendingId
      delete fields.view.pendingSerial
      return fields
    }, title, content)
  }

  return {
    createBillOrder(e) {
      const plan = selected(this, e, 4)
      if (plan && !this.data.view.pending && !this.data.view.blocked) return submit(this, plan)
    },
    expandBilling() {
      if (!usable(this)) return
      const v = this.data.view
      if (v.blocked || v.pending || v.balance < cost) return
      return submit(this, null)
    },
    retryBilling(e) {
      if (!usable(this) || !this.data.view.pending) return
      const intent = store.displayed(this)
      if (!intent) return
      const plan = intent.plan && selected(this, e, 4)
      if (intent.plan && (!plan || !sameProduct(plan, intent.plan))) return this.setData({ error: '套餐已变化，请核对原订单。' })
      return submit(this, plan, intent)
    },
    clearBillIntent() {
      if (!usable(this) || !this.data.view.pending) return
      const intent = store.displayed(this)
      if (!intent) return
      return run(this, async guard => {
        guard()
        store.clear(this.api, intent)
        return refresh(this, guard, this.data.billSection, null, '已清除本机待核对记录。')
      }, '已核对订单及流水？', '仅清除本机请求号，不会撤销已提交操作。未核对就再次提交可能重复下单或消耗帮豆。')
    },
    checkBillOrder(e) {
      const row = selected(this, e, 1)
      if (!row?.sandbox) return
      return run(this, async guard => {
        const result = await inspect(this.api, row)
        guard()
        return { view: { ...this.data.view, review: result }, anchor: 'start' }
      })
    },
    restoreBillOrder(e) {
      if (!usable(this) || this.data.billSection !== 1) return
      const before = this.data.view.review
      if (!before?.canRestore || field(e).id !== before.id) return
      return run(this, async guard => {
        // 恢复只接受本人已验单事实。确认期间退款、撤权或核对笔数变化，都需重新审阅。
        const { id } = before
        const fresh = await inspect(this.api, before)
        guard()
        if (!fresh.canRestore || ['paidAt', 'state', 'value', 'refunds', 'matched'].some(k => fresh[k] !== before[k])) {
          return refresh(this, guard, 1, fresh, '核对结果已变化，未提交恢复。')
        }
        const ack = await this.api.business(base + 'orders/' + id + '/restore', 'POST', { confirmed: true })
        guard()
        review(ack, before)
        const latest = await inspect(this.api, before)
        guard()
        return refresh(this, guard, 1, { ...latest, canRestore: false }, '已回读订单状态，请在周期权益中核对有效期。')
      }, '确认恢复沙盒权益？', '仅核对订单 ' + before.id + '。不会扣款、延长原有效期或补发已过期月份。')
    }
  }
}
module.exports = { handlers }
