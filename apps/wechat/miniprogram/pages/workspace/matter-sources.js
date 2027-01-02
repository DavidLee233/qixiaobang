// MAT-01/03：只从当前会话的本人任务接口选材。情报历史与管理员驾驶舱是不同权限，
// 不传成员或企业编号。候选标题只供作者辨认，成果、文件、请求键不进入页面和卡片。
const { check, errorText } = require('../../api')
const { kinds } = require('../../matters')
const { versionOk } = require('../../matter-author')
const { reportState, verifyReport } = require('../../workspace')
const { valid, ready } = require('./op-guard')

const paths = { meeting: '/meetings', report: '/reports', intelligence: '/intelligence/tasks' }
const size = 20
const limit = 12
const available = value => value === undefined || value === true
const object = value => value && typeof value === 'object' && !Array.isArray(value)
const exists = (sources, row) => sources.some(ref => ref.kind === row.kind && ref.id === row.id)
const expired = '来源已变化或不可用，请刷新候选后重新选择。'

function candidate(row, kind) {
  // API 适配层会核对 owner_id / tenant_id 的值；任务应同时具备两者，不能沿用无权属响应的兼容分支。
  if (!row || !valid(row.owner_id) || !valid(row.tenant_id) ||
      row.kind !== kind || !valid(row.id) || !versionOk(row.version) ||
      row.status !== 'succeeded' || !available(row.available)) return null
  const data = row.data
  // 与任务详情一致：执行成功不代表来源仍有效。阻断或用量待核对时，
  // 即使响应还带旧成果，也不能显示题名、追加来源或通过保存前复查。
  if (!object(data) || !available(data.available) || data.execution_status !== 'succeeded' ||
      data.blocked_reason != null || data.usage_state === 'review' ||
      !versionOk(data.execution_version) || !object(data.result) || !Object.keys(data.result).length ||
      typeof data.title !== 'string' || !data.title.trim() || data.title.includes('\0')) return null
  // 列表、追加和保存前的复查共用详情页判定，不沿用候选页的完成状态。
  if (kind === 'report' && !reportState(row).readable) return null
  return { kind, id: row.id, version: row.version, execution: data.execution_version, title: data.title.trim() }
}

function project(data, kind, page) {
  check(data && data.page === page && data.page_size === size && Number.isSafeInteger(data.total) &&
    data.total >= 0 && Array.isArray(data.items) && data.items.length <= size &&
    data.items.length <= Math.max(0, data.total - (page - 1) * size))
  const seen = new Set()
  const rows = []
  for (const raw of data.items) {
    const row = candidate(raw, kind)
    if (!row || seen.has(row.id)) continue
    seen.add(row.id)
    rows.push(row)
  }
  // 后端分页在逐条验源之前进行，本页全部失效时仍允许翻到下一页。
  return { rows, pages: Math.max(1, Math.ceil(data.total / size)) }
}

async function verifyTask(api, ref) {
  const row = candidate(await api.get('/tasks/' + ref.id), ref.kind)
  check(row && row.id === ref.id && row.version === ref.version && row.execution === ref.execution &&
    row.title === ref.title, expired)
}

function serial(p) {
  p.matterSourceSerial = (p.matterSourceSerial || 0) + 1
  return p.matterSourceSerial
}

function mark(rows, sources) {
  return rows.map(row => ({ ...row, linked: exists(sources, row) }))
}

function sourceChange(p, sources) {
  const update = { 'authorDraft.sources': sources.map((ref, index) => ({ ...ref, index })),
    authorDirty: true, authorError: '' }
  const picker = p.data.sourcePicker
  if (picker && !picker.loading) {
    update.sourcePicker = { ...picker, serial: serial(p), checking: '', rows: mark(picker.rows, sources) }
  }
  return update
}

function sourceHandlers(editing) {
  // 不用整页 reload 或覆盖草稿。翻页、切类、关闭、换号及修订版本变化后都丢弃旧回执；
  // 行事件必须同时命中当次候选、编号和版本，绝不以 index 单独认领来源。
  function guard(p, token) {
    const { revision, api, data: { view, itemId } } = p
    const version = view.version
    return () => editing(p) && p.revision === revision && p.api === api && p.data.view === view &&
      view.version === version && p.data.itemId === itemId &&
      p.data.sourcePicker && p.data.sourcePicker.serial === token
  }

  async function load(p, kind, page) {
    const token = serial(p)
    const current = guard(p, token)
    const picker = { kind, page, pages: page, rows: [], serial: token, loading: true, checking: '', error: '' }
    p.setData({ sourcePicker: picker })
    try {
      const data = await p.api.get(paths[kind] + '?status=succeeded&page=' + page + '&page_size=' + size)
      if (!current()) return
      const { rows, pages } = project(data, kind, page)
      p.setData({ sourcePicker: { ...picker, pages, loading: false, rows: mark(rows, p.data.authorDraft.sources) } })
    } catch (error) {
      if (current()) p.setData({ sourcePicker: { ...picker, loading: false, error: errorText(error) } })
    }
  }

  return {
    async openReportMatters(event) {
      const { tab, detail, view } = this.data
      if (!ready(this) || tab !== 2 || detail !== 'item' || !view || !view.source ||
          view.source.kind !== 'report' || view.source.id !== this.data.itemId) return
      let verified = false
      await this.perform(async () => {
        await verifyReport(this, view.sourceVersion)
        verified = true
      })
      if (verified && ready(this) && this.data.view === view) return this.openMatters(event)
    },
    browseCardSources(event) {
      if (!editing(this)) return
      const { kind } = event.currentTarget.dataset
      if (typeof kind !== 'string' || !Object.prototype.hasOwnProperty.call(paths, kind)) return
      return load(this, kind, 1)
    },
    pageCardSources(event) {
      const picker = this.data.sourcePicker
      const { serial, delta } = event.currentTarget.dataset
      if (!editing(this) || !picker || picker.loading || picker.serial !== serial ||
          ![-1, 0, 1].includes(delta)) return
      const page = picker.page + delta
      if (page >= 1 && page <= picker.pages) return load(this, picker.kind, page)
    },
    closeCardSources() {
      if (editing(this)) this.setData({ sourcePicker: null })
    },
    async appendCardSource(event) {
      const { sourcePicker: picker, authorDraft } = this.data
      if (!editing(this) || !picker || picker.loading || picker.checking || authorDraft.sources.length >= limit) return
      const data = event.currentTarget.dataset
      if (data.serial !== picker.serial || data.kind !== picker.kind || !Number.isInteger(data.index)) return
      const row = picker.rows[data.index]
      if (!row || row.id !== data.id || row.version !== data.version || exists(authorDraft.sources, row)) return
      const token = serial(this)
      const current = guard(this, token)
      this.setData({ sourcePicker: { ...picker, serial: token, checking: row.id, error: '' } })
      try {
        await verifyTask(this.api, row)
        if (!current()) return
        const sources = this.data.authorDraft.sources
        if (sources.length >= limit || exists(sources, row)) return
        const { kind, id, version, title, execution } = row
        this.setData(sourceChange(this, [...sources, { kind, id, version, title, execution, label: kinds[kind] }]))
      } catch (error) {
        if (!current()) return
        // 权限可能已经变化，整页候选撤下；保留此前手填的字段及引用，不替用户换版。
        this.setData({ sourcePicker: { ...picker, serial: token, rows: [], checking: '',
          error: [403, 404, 409, 410].includes(error.status) ? expired : errorText(error) } })
      }
    }
  }
}

// 对已存卡片只在作者逐条点击后取本人任务。卡片只存任务版本，不能用当前版本
// 的题名解释旧引用，更不能把私有题名写入共享卡片或送入下一次修订。
async function inspectSource(event) {
  const { view, itemId, detail, authorDraft } = this.data
  if (!ready(this) || !['matter', 'snapshot'].includes(detail) || authorDraft ||
      !view || view.is_owner !== true || view.id !== itemId) return
  const { index, id, kind, version, card, revision } = event.currentTarget.dataset
  const ref = view.card.sources[index]
  if (!ref || !valid(id) || !Object.prototype.hasOwnProperty.call(paths, kind) ||
      card !== itemId || revision !== view.version || ref.id !== id || ref.kind !== kind ||
      ref.version !== version || !versionOk(version)) return
  this.setData({ privateSource: null })
  const api = this.api
  return this.perform(async () => {
    let title = ''
    try {
      const row = await api.get('/tasks/' + id)
      const item = candidate(row, kind)
      if (item && api.isSelf(row.owner_id) && item.id === id && item.version === version) title = item.title
    } catch (_) { /* 失效、撤权或网络错误统一不展示旧标题及响应正文。 */ }
    if (this.hiddenPage || this.data.covered || this.resumePending || this.api !== api || this.data.view !== view) return
    return { privateSource: { index, title: title || '来源已变化或无法核验，请刷新后重试。' } }
  })
}

module.exports = { sourceHandlers, sourceChange, verifyTask, inspectSource }
