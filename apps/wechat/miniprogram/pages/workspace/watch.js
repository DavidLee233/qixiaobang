// INT-01/02。仅操作当前账号的关注方向。总开关与提取授权在独立设置页确认，正式列表和候选
// 共用同一次 topics 回执；候选窗口最多 20 项，不把来源编号或私聊正文放进页面。
const { check, errorText } = require('../../api')
const emptyWatch = { watchEditor: null, watchConfirming: false }
const idOk = value => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(value)
const count = value => Number.isSafeInteger(value) && value >= 0
const textOk = value => typeof value === 'string' && value.trim() && !value.includes('\0') &&
  Array.from(value).length <= 500
const reviewing = action => action === 'accept' || action === 'dismiss'

async function readWatch(api, number) {
  check(count(number) && number > 0)
  const [{ data }, page] = await Promise.all([
    api.get('/intelligence/settings'),
    api.get('/intelligence/topics?page=' + number + '&page_size=20')
  ])
  check(data && typeof data.enabled === 'boolean' && typeof data.auto_extract === 'boolean')
  const { items, total, enabled_count: enabled, candidates, candidate_count: pending } = page
  check(page.page === number && page.page_size === 20 && count(total) && count(enabled) &&
    enabled <= total && Array.isArray(items) && items.length <= Math.min(total, 20))
  const ids = new Set()
  function identity(row) {
    check(row && idOk(row.id) && !ids.has(row.id) && count(row.version) && row.version > 0)
    ids.add(row.id)
    return { id: row.id, version: row.version }
  }
  const rows = items.map(row => {
    const key = identity(row)
    check(['active', 'disabled'].includes(row.status) && row.data && textOk(row.data.text))
    return { ...key, text: row.data.text, active: row.status === 'active' }
  })
  // 两次读取间可能已经撤权。任何开关关闭时都不显示旧候选，写入仍由服务端再次验权。
  const extracting = data.enabled && data.auto_extract
  const choices = []
  if (extracting) {
    check(count(pending) && Array.isArray(candidates) && candidates.length <= Math.min(20, pending))
    for (const row of candidates) {
      const key = identity(row)
      check(textOk(row.text) && idOk(row.source_id) && idOk(row.message_id) && typeof row.source_title === 'string')
      choices.push({ ...key, text: row.text, source: row.source_title.trim() || '未命名会话' })
    }
  }
  return { rows, total, enabled, pages: Math.ceil(total / 20), watching: data.enabled,
    extracting, choices, pending: extracting ? pending : 0 }
}

function ready(page) {
  const d = page.data
  return page.api && d.signedIn && !page.hiddenPage && !d.covered && !d.busy && !d.loading &&
    !d.watchConfirming && d.tab === 0 && d.detail === 'watch' && d.view
}

// 关注接口没有请求键。每次确认只发一次，失败或换号时不重放。清掉已消费的
// 页面快照，以独立 GET 回读数量、候选和版本；回读失败只能由用户刷新。
async function write(page, operation, revision) {
  const { action, row, text, enabled } = operation
  const { number, view } = page.data
  page.setData({ ...emptyWatch, view: null, anchor: 'start', problem: '' })
  let error = ''
  try {
    const saved = await page.api.watchRequest(action, row.id, row.version, text, enabled)
    const status = action === 'delete' ? 'deleted' : action === 'dismiss' ? 'dismissed' :
      enabled ? 'active' : 'disabled'
    check(idOk(saved.id) && (!row.id || saved.id === row.id) && saved.version === row.version + 1 &&
      saved.status === status && (reviewing(action) || (saved.data && saved.data.text === text)))
  } catch (failure) {
    if (failure.status !== 409) {
      return { problem: [403, 404, 422, 429].includes(failure.status) ? errorText(failure) + ' 请刷新。' :
        '操作结果未确认，请先刷新关注方向核对。' }
    }
    error = reviewing(action) ? '候选或来源已变更，请核对最新列表和 App 提取设置。' :
      '关注方向已变更或重名，请核对最新列表。'
  }
  if (page.revision !== revision || page.hiddenPage || page.data.covered) return
  // 正式关注按创建时间排列，新建后定位末页；删除末页唯一一项时退一页。
  const target = !error && action === 'add' ? Math.floor(view.total / 20) + 1 :
    !error && action === 'delete' && view.rows.length === 1 ? Math.max(1, number - 1) : number
  try {
    const latest = await readWatch(page.api, target)
    return { view: latest, number: target, error, hint: error ? '' : '已' + operation.label + '。' }
  } catch (_) {
    return { problem: (error || '已' + operation.label + '。') + '列表读取失败，请刷新。' }
  }
}

function confirm(page, operation, content) {
  const { revision, data: { view } } = page
  page.setData({ watchConfirming: true, error: '', hint: '' })
  wx.hideKeyboard()
  const finish = result => {
    if (revision !== page.revision || view !== page.data.view || !page.data.watchConfirming) return
    page.setData({ watchConfirming: false })
    if (result && result.confirm === true && ready(page)) {
      return page.perform(() => write(page, operation, revision))
    }
  }
  wx.showModal({ title: operation.label + '？', content, confirmText: '确认', success: finish, fail: () => finish() })
}

const watchHandlers = {
  openWatch() {
    if (this.data.tab !== 0 || this.data.detail || this.hiddenPage || this.data.loading) return
    return this.navigate({ detail: 'watch', title: '关注方向', listNumber: this.data.number })
  },
  editWatch(event) {
    if (!ready(this) || this.data.watchEditor) return
    const { id } = event.currentTarget.dataset
    const row = id === undefined ? { id: '', version: 0, text: '', active: true } :
      this.data.view.rows.find(item => item.id === id)
    if (row) this.setData({ watchEditor: row, anchor: 'start', error: '', hint: '' })
  },
  cancelWatch() {
    if (ready(this)) this.setData({ ...emptyWatch, error: '' })
  },
  saveWatch(event) {
    const row = this.data.watchEditor
    if (!ready(this) || !row) return
    const raw = event.detail.value.text
    const text = typeof raw === 'string' ? raw.trim().replace(/\s+/g, ' ') : ''
    if (!textOk(text)) return this.setData({ error: '请填写 1 至 500 个字的关注方向。', anchor: 'start' })
    const label = row.id ? '保存修改' : '添加关注'
    confirm(this, { label, action: row.id ? 'update' : 'add', row, text, enabled: row.active },
      text + '\n保存后该方向为' + (row.active ? '启用' : '停用') + '状态。同名候选将移除，本次不会扫描。')
  },
  actWatch(event) {
    if (!ready(this) || this.data.watchEditor) return
    const { action, id } = event.currentTarget.dataset
    const { view } = this.data
    const row = (reviewing(action) ? view.choices : view.rows).find(item => item.id === id)
    if (!row) return
    if (reviewing(action)) {
      const accept = action === 'accept'
      return confirm(this, { action, row, enabled: accept, label: accept ? '同意关注' : '忽略候选' },
        row.text + '\n来源会话：' + row.source + (accept ? '\n将添加并启用该方向，本次不会扫描。' :
          '\n不会添加关注，以后不再提示相同候选。'))
    }
    if (action === 'delete') return confirm(this, { action, row, text: row.text, label: '删除关注' },
      row.text + '\n删除后将从我的关注方向中移除。')
    if (action === 'toggle') return confirm(this, { action: 'update', row, text: row.text,
      enabled: !row.active, label: row.active ? '停用关注' : '启用关注' }, row.text + '\n本次不会扫描。')
  }
}

module.exports = { emptyWatch, watchHandlers, readWatch }
