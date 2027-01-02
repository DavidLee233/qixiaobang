// 情报任务历史只存元数据；直接进入结果页也只走本人 /tasks/{id} 读取，
// 不从关注页、通知数据、驾驶舱摘要或创建回执恢复任何成果正文。
const { ready, valid, field, check, confirm } = require('./op-guard')
const { scanResult } = require('./scan-result')
const { policy, browse, verifyScan, selectedScan } = require('./scan-sources')
const { errorText } = require('../../api')
const statuses = { queued: '待执行', running: '执行中', succeeded: '已完成', failed: '失败',
  blocked: '受限', cancelled: '已取消' }
const filters = ['', ...Object.keys(statuses)]
const usage = { not_sent: '尚未外发', held: '已预留', review: '用量待核对',
  observed: '已记录用量', settled: '已结算', released: '已释放预留' }
const emptyScan = { scanFilter: '', scanWatchPage: 1, scanHistoryPage: 1 }
const positive = n => Number.isSafeInteger(n) && n > 0
const isText = x => typeof x === 'string' && x.trim()

function taskItem(row) {
  check(row && row.kind === 'intelligence' && valid(row.id) && positive(row.version) &&
    row.data && isText(row.data.title), '无法核对情报任务，请刷新。')
  const { id, version, status, data } = row
  const state = data.execution_status
  const legacy = state === undefined && data.execution_version === undefined
  const known = Object.keys(statuses).includes(status)
  const same = known && state === status && positive(data.execution_version)
  const uncertain = state === 'unknown' || status === 'unknown'
  const available = (row.available === undefined || row.available === true) &&
    (data.available === undefined || data.available === true)
  // unknown 对列表投影为 blocked；成功后删源也投影为 blocked，执行态仍是 succeeded。
  // 两者均不可按普通受限任务重试或取消。旧标题任务只允许取消。
  const writable = available && !uncertain && (same || legacy) && data.result == null
  const readable = available && same && status === 'succeeded' && data.blocked_reason == null &&
    data.usage_state !== 'review'
  let label = known ? statuses[status] : '状态待核对'
  if (uncertain) label = '执行结果待核对，请勿重复提交'
  else if (!available || (state === 'succeeded' && status === 'blocked')) label = '来源或授权已失效'
  else if ((!same && !legacy) || (status === 'succeeded' && !readable)) label = '状态待核对，成果不可查看'
  else if (status === 'blocked' && data.blocked_reason === 'external_provider_not_connected') label = '受限，生成服务尚未接通'
  return { id, version, title: data.title, status: known ? status : '', label, readable,
    executionVersion: positive(data.execution_version) ? data.execution_version : 0,
    when: isText(row.created_at) ? row.created_at : '',
    usage: Object.keys(usage).includes(data.usage_state) ? usage[data.usage_state] : '',
    retryable: writable && same && data.retry_allowed === true && data.usage_state !== 'review' &&
      ['blocked', 'failed'].includes(status),
    cancellable: writable && ['blocked', 'queued', 'running'].includes(status) }
}

async function readScan(api, data) {
  const { tab, detail, number, itemId, scanFilter = '' } = data
  check(tab === 0)
  if (detail === 'scanResult') {
    check(valid(itemId))
    const row = await api.get('/tasks/' + itemId)
    const item = taskItem(row)
    check(item.id === itemId)
    const result = item.readable ? scanResult(row.data.result) : null
    if (item.readable && !result) item.label = '成果或引用不完整，请刷新核对'
    return { view: { item: { ...item, readable: !!result, retryable: false, cancellable: false }, result } }
  }
  check(detail === 'scan' && positive(number) && filters.includes(scanFilter))
  const path = '/intelligence/tasks?page=' + number + '&page_size=8' + (scanFilter ? '&status=' + scanFilter : '')
  const page = await api.get(path)
  check(page.page === number && page.page_size === 8 && Number.isSafeInteger(page.total) && page.total >= 0 &&
    Array.isArray(page.items) && page.items.length <= Math.min(8, Math.max(0, page.total - (number - 1) * 8)))
  const rows = page.items.map(taskItem)
  check(new Set(rows.map(row => row.id)).size === rows.length)
  // 筛选依据为任务持久状态，重新验源后单行可以变为受限。
  return { view: { rows, total: page.total, pages: Math.ceil(page.total / 8),
    filters: filters.map(key => ({ key, label: statuses[key] || '全部' })) } }
}

function scanView(p) {
  const d = p.data
  return ready(p) && d.tab === 0 && d.detail === 'scan' && d.view
}

function history(p) {
  const view = scanView(p)
  return view && !view.draft && view
}

function scanRoute(d, number, scanFilter) {
  return { tab: 0, title: '情报扫描', detail: 'scan', scanFilter, number,
    scanWatchPage: d.scanWatchPage, listNumber: d.listNumber }
}

// 确认只绑定当前账号、视图和页次。页面的 perform 串行化写操作；回执不确定时清掉
// 草稿或按钮，必须重新读历史。创建键不落盘，重试/取消使用任务行版本而非执行版本。
function guard(p) {
  const { revision, api, data: { view, number } } = p
  return () => check(p.api === api && p.revision === revision && p.data.view === view &&
    p.data.number === number && p.data.signedIn && p.data.tab === 0 && p.data.detail === 'scan' &&
    !p.hiddenPage && !p.data.covered && !p.resumePending, '页面已变化，请重新核对。')
}

async function write(p, view, operation) {
  if (scanView(p) !== view) return
  const current = guard(p)
  let sent = false
  let result
  await p.perform(async () => {
    const post = (path, body) => {
      current()
      sent = true
      return p.api.business(path, 'POST', body)
    }
    try {
      result = await operation(p.api, current, post)
    } catch (error) {
      current()
      const problem = error.status === 409 ? '任务或来源已变化，请刷新历史核对。' :
        sent ? '操作回执未确认，请先刷新扫描历史核对，不要重复提交。' :
          '无法核对当前授权、方向、任务或来源，请刷新后重新选择。'
      return { view: null, problem }
    }
  })
  if (!result || !ready(p) || p.data.view !== view) return
  if (result.id) return p.navigate({ ...scanRoute(p.data, 1, ''), detail: 'scanResult',
    title: '情报原结果', itemId: result.id })
  return p.reload(result.notice)
}

const scanHandlers = {
  openScan() {
    const d = this.data
    if (!ready(this) || d.tab !== 0 || d.detail !== 'watch' || d.watchEditor || d.watchConfirming) return
    return this.navigate({ ...scanRoute(d, 1, ''), scanWatchPage: d.number })
  },
  backScan() {
    const d = this.data
    if (d.busy || d.tab !== 0) return
    if (d.detail === 'scanResult') return this.navigate(scanRoute(d, d.scanHistoryPage || 1, d.scanFilter || ''))
    if (d.detail !== 'scan') return
    if (d.view && d.view.draft) return this.navigate(scanRoute(d, d.view.draft.historyPage, d.scanFilter))
    return this.navigate({ tab: 0, detail: 'watch', title: '关注方向', number: d.scanWatchPage || 1, listNumber: d.listNumber })
  },
  filterScan(e) {
    const { status } = field(e)
    if (!history(this) || !filters.includes(status)) return
    return this.navigate(scanRoute(this.data, 1, status))
  },
  startScan() {
    if (!history(this)) return
    const current = guard(this)
    const historyPage = this.data.number
    return this.perform(async () => {
      const scope = await policy(this.api, current)
      current()
      const picker = await browse(this.api, null, 1)
      current()
      return { number: 1, anchor: 'start', view: { draft: {
        policy: scope, picker, selected: [], bytes: 0, historyPage
      } } }
    })
  },
  browseScan(e) {
    const view = scanView(this)
    if (!view || !view.draft) return
    const { draft } = view
    const { step, id } = field(e)
    let { conversation, number } = draft.picker
    if (step === 'open' && !conversation) {
      const row = draft.picker.rows.find(r => r.id === id)
      if (!row) return
      conversation = { ...row, page: number }
      number = 1
    } else if (step === 'back' && conversation) {
      number = conversation.page
      conversation = null
    } else {
      if (!['1', '-1'].includes(step)) return
      number += Number(step)
      if (number < 1 || number > draft.picker.pages) return
    }
    const current = guard(this)
    return this.perform(async () => {
      try {
        const picker = await browse(this.api, conversation, number)
        current()
        return { view: { draft: { ...draft, picker } } }
      } catch (_) {
        current()
        return { view: null, problem: '无法核对对话来源，请刷新后重新选择。' }
      }
    })
  },
  pickScan(e) {
    const view = scanView(this)
    if (!view || !view.draft) return
    const { action, id, version } = field(e)
    try {
      const draft = selectedScan(view.draft, action, id, version)
      if (draft) this.setData({ view: { draft }, error: '' })
    } catch (error) { this.setData({ error: errorText(error) }) }
  },
  submitScan(e) {
    const view = scanView(this)
    if (!view || !view.draft) return
    const { draft } = view
    const title = isText(e.detail.value.title)
    if (!title || Array.from(title).length > 100 || /[\x00-\x1f\x7f-\x9f]/.test(title) || !draft.selected.length) {
      return this.setData({ error: '请填写 1 至 100 字标题并选择原始消息。' })
    }
    const sources = draft.selected.map(({ id, version }) => ({ kind: 'message', id, version }))
    const scope = draft.policy
    confirm(this, '创建情报扫描', '「' + title + '」将按 ' + scope.topics.length + ' 个关注方向处理所选 ' +
      sources.length + ' 条原始消息。' + scope.rule + '，' + scope.background +
      '。启用外部服务时将交给情报模型处理，可能消耗帮豆。',
    () => write(this, view, async (api, current, post) => {
      const key = await api.operationKey()
      current()
      check(typeof key === 'string' && key.length > 0 && key.length <= 100)
      await verifyScan(api, current, draft)
      const saved = taskItem(await post('/intelligence/scan', { title, request_key: key, confirmed: true, sources }))
      check(saved.title === title && saved.status)
      return { id: saved.id }
    }))
  },
  actScan(e) {
    const view = history(this)
    const { id, version, action } = field(e)
    if (!view || !['retry', 'cancel'].includes(action)) return
    const row = view.rows.find(r => r.id === id && r.version === version)
    const retry = action === 'retry'
    const allowed = item => retry ? item.retryable : item.cancellable
    if (!row || !allowed(row)) return
    confirm(this, retry ? '重试情报扫描' : '取消情报扫描', '「' + row.title + '」' +
      (retry ? '将按原来源重新处理，可能消耗帮豆。' : '已发出的请求可能仍会结算，取消后请核对状态。'),
    () => write(this, view, async (api, current, post) => {
      const path = '/tasks/' + id
      const fresh = taskItem(await api.get(path))
      // 同时比对执行版本，防止旧确认跨越另一次执行；写入仍只带接口要求的宿主行版本。
      check(fresh.id === id && fresh.version === version && fresh.title === row.title &&
        fresh.executionVersion === row.executionVersion && fresh.status === row.status && allowed(fresh))
      const saved = await post(path + '/' + action, { version })
      const item = taskItem(saved)
      const unknown = item.status === 'blocked' && saved.data.execution_status === 'unknown'
      check(item.id === id && item.version > version && item.title === row.title &&
        (retry ? ['queued', 'blocked'].includes(item.status) : item.status === 'cancelled' || unknown))
      return { notice: unknown ? '已外发，执行结果待核对，请勿重复提交。' : '已收到操作回执，请核对最新任务状态。' }
    }))
  },
  openScanResult(e) {
    const view = history(this)
    const { id, version } = field(e)
    if (!view || !view.rows.some(r => r.id === id && r.version === version)) return
    const d = this.data
    return this.navigate({ ...scanRoute(d, 1, d.scanFilter), detail: 'scanResult', itemId: id,
      title: '情报原结果', scanHistoryPage: d.number })
  }
}

module.exports = { scanHandlers, emptyScan, readScan }
