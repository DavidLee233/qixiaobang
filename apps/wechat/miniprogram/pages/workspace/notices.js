// 通知、投递和原任务是三份独立授权。这里只存放返回位置，不缓存原件、正文和通道凭据。
const { check, valid, ready } = require('./op-guard')
const { noticeAvailable } = require('../../workspace')
const emptyNotices = { onlyUnread: false, noticeReturn: null }
const labels = new Map([
  ['queued', '排队中'], ['sending', '发送中'], ['retry_wait', '等待重试'],
  ['accepted', '通道已受理'], ['unknown', '投递结果待核对'],
  ['failed', '投递失败'], ['cancelled', '已取消']
])
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i

function time(value) {
  if (value == null) return ''
  check(typeof value === 'string' && /^\d{4}-\d\d-\d\dT.*(Z|[+-]\d\d:\d\d)$/.test(value) &&
    Number.isFinite(Date.parse(value)), '投递时间无法核对。')
  const local = new Date(value)
  const two = n => String(n).padStart(2, '0')
  return local.getFullYear() + '-' + two(local.getMonth() + 1) + '-' + two(local.getDate()) + ' ' +
    two(local.getHours()) + ':' + two(local.getMinutes())
}

function delivery(row) {
  check(row && uuid.test(row.id) && uuid.test(row.device_id) && labels.has(row.state) &&
    Number.isSafeInteger(row.attempts) && row.attempts >= 0 && Number.isSafeInteger(row.version) &&
    row.version >= 0 && row.receipt_evidence === 'client_reported', '投递记录无法核对。')
  return { id: row.id, device: row.device_id.slice(-8), state: labels.get(row.state),
    attempts: row.attempts, accepted: time(row.accepted_at), received: time(row.received_at),
    opened: time(row.opened_at), next: ['queued', 'retry_wait'].includes(row.state) ? time(row.next_attempt_at) : '' }
}

// 从旧提醒进入时，两次核对之间只允许只读请求。即使原任务仍可读，已撤销的通知也不能继续充当入口。
async function readNoticeTarget(page, readResult) {
  const { api, revision, data } = page
  const { noticeReturn: back, itemId, detail } = data
  const result = detail === 'scanResult'
  check(back && valid(back.itemId) && valid(itemId) && (result || itemId === back.itemId))
  const current = () => page.api === api && page.revision === revision && !page.hiddenPage &&
    page.data.signedIn && !page.data.covered && page.data.itemId === itemId
  const path = '/notifications/' + back.itemId
  async function authorize() {
    check(current())
    const row = await api.get(path)
    check(current() && row.id === back.itemId && noticeAvailable(row) &&
      (!result || (row.data.kind === 'intelligence' && row.data.task_id === itemId)), '通知已失效，请返回刷新。')
  }
  await authorize()
  let fields
  if (result) {
    fields = await readResult(api, data)
  } else {
    const list = await api.get(path + '/deliveries')
    check(Array.isArray(list.items) && list.items.length === list.total && list.total <= 65)
    const rows = list.items.map(delivery)
    check(new Set(rows.map(r => r.id)).size === rows.length)
    fields = { view: { rows } }
  }
  await authorize()
  return fields
}

function openTarget(page, result) {
  const { tab, detail, view, itemId, number, listNumber, onlyUnread } = page.data
  if (!ready(page) || tab !== 4 || detail !== 'item' || !view || !view.item.canInspectDelivery ||
      view.item.id !== itemId || !valid(itemId)) return
  if (result && (!view.source || view.source.kind !== 'intelligence' || !valid(view.source.id))) return
  return page.navigate({ tab: result ? 0 : 4, detail: result ? 'scanResult' : 'noticeDelivery',
    title: result ? '情报原结果' : '投递状态', itemId: result ? view.source.id : itemId,
    noticeReturn: { tab: 4, detail, itemId, number, listNumber, onlyUnread, title: '站内通知' } })
}

const noticeHandlers = {
  filterNotices(e) {
    if (!ready(this) || this.data.tab !== 4 || this.data.detail || typeof e.detail.value !== 'boolean') return
    return this.navigate({ tab: 4, onlyUnread: e.detail.value })
  },
  openNoticeResult() { return openTarget(this, true) },
  openNoticeDelivery() { return openTarget(this, false) }
}
module.exports = { emptyNotices, noticeHandlers, readNoticeTarget }
