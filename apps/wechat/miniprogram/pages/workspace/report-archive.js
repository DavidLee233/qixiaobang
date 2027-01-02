const { ready, check, valid, field, confirm, change } = require('./op-guard')
const { createLink } = require('./share-ops')
const { readView, verifyReport } = require('../../workspace')
const { exportReport } = require('./report-export')
const versionOf = n => Number.isSafeInteger(n) && n > 0
const digestOf = d => typeof d === 'string' && /^[0-9a-f]{64}$/.test(d)
const text = s => typeof s === 'string' && s.trim().length > 0

// 章节、引用标号和来源版本须成套；回执也按同一顺序核对用户实际审阅的内容。
function render(doc, version) {
  check(doc && doc.report_version === version && text(doc.title) && text(doc.generated_at) &&
    Array.isArray(doc.sections) && doc.sections.length > 0 && doc.sections.length <= 16 &&
    Array.isArray(doc.sources) && doc.sources.length > 0 && doc.sources.length <= 24)
  const lines = [doc.title, doc.generated_at]
  const ids = new Set()
  const sources = doc.sources.map(s => {
    check(text(s.source_id) && /^s[1-9][0-9]{0,4}$/.test(s.source_id) && !ids.has(s.source_id) &&
      text(s.label) && text(s.observed_at) && versionOf(s.version))
    ids.add(s.source_id)
    return [s.source_id, s.label, '版本 ' + s.version, s.observed_at].join(' · ')
  })
  for (const s of doc.sections) {
    check(text(s.heading) && text(s.body) && Array.isArray(s.source_ids) && s.source_ids.length &&
      s.source_ids.every(id => ids.has(id)) && new Set(s.source_ids).size === s.source_ids.length)
    lines.push(s.heading, s.body, '依据：' + s.source_ids.join('、'))
  }
  return lines.concat(sources).join('\n')
}
async function readArchive(api, { itemId, number, archiveVersion }) {
  check(valid(itemId) && versionOf(number))
  // 路由只携带进入时选中的版本。刷新以及直达都须核对当前任务，版本前进时不自动换版。
  const task = await readView(api, 2, itemId, 1)
  const current = task.sourceVersion === archiveVersion ? task.sourceVersion : 0
  const page = await api.get('/reports/' + itemId + '/versions?page=' + number + '&page_size=8')
  check(page.page === number && page.page_size === 8 && Number.isSafeInteger(page.total) &&
    page.total >= 0 && Array.isArray(page.items) && page.items.length <= 8)
  const rows = page.items.map(r => {
    check(versionOf(r.version) && typeof r.available === 'boolean' && typeof r.archived_at === 'string')
    // 当前版本异常时，不能靠把 archived 改为 true 读取同一版本。旧快照按自己的摘要验源。
    const available = r.available && (r.version !== task.item.version || !!task.sourceVersion)
    if (available) check(typeof r.title === 'string' && digestOf(r.digest))
    return { version: r.version, title: available ? r.title : '版本不可用', date: r.archived_at.slice(0, 10),
      available, digest: available ? r.digest : '' }
  })
  return { archiveVersion: current, view: { itemId, hostVersion: task.item.version, rows,
    total: page.total, pages: Math.ceil(page.total / 8), preview: null } }
}

function listed(view, preview) {
  return preview.archived === true && Array.isArray(view.rows) && view.rows.some(row =>
    row.available && row.version === preview.version && row.digest === preview.digest)
}

// 导出模块在用户确认后经 perform 开始下载。在本次调用的页面上下文中插入复查，
// 取消确认时不发请求。确认框和临时文件仍归原页面管理，退后台和退出时可正常清理。
function exportCurrent(page, event, draft) {
  const scope = Object.create(page, {
    opsPrompt: { get: () => page.opsPrompt, set: value => { page.opsPrompt = value } },
    evidencePath: { get: () => page.evidencePath, set: value => { page.evidencePath = value } }
  })
  scope.setData = fields => page.setData(fields)
  scope.reload = (...args) => page.reload(...args)
  scope.perform = work => page.perform(async () => {
    await verifyReport(page, draft.version, draft.archived)
    check(page.data.view.preview === draft)
    return work()
  })
  return exportReport.call(scope, event)
}
const archiveHandlers = {
  exportReport(e) {
    const { tab, detail, itemId, view, archiveVersion } = this.data
    const draft = view && view.preview
    if (!ready(this) || tab !== 2 || detail !== 'archive' || !draft || view.itemId !== itemId ||
        Number(field(e).version) !== draft.version) return
    if (draft.archived === false ? draft.version !== archiveVersion : !listed(view, draft)) return
    if (!draft.archived || draft.version === view.hostVersion) return exportCurrent(this, e, draft)
    return exportReport.call(this, e)
  },
  openArchive() {
    const { itemId, tab, view, detail, listNumber } = this.data
    if (!ready(this) || tab !== 2 || detail !== 'item' || !valid(itemId) || !view || view.item.id !== itemId) return
    return this.navigate({ detail: 'archive', title: '归档与历史版本', itemId, listNumber,
      archiveVersion: view.sourceVersion || 0 })
  },
  previewArchive(e) {
    const { itemId, view, detail, archiveVersion } = this.data
    if (!ready(this) || this.data.tab !== 2 || detail !== 'archive' || !view ||
        view.itemId !== itemId || !valid(itemId)) return
    const { index, current } = field(e)
    const row = view.rows[index]
    const archived = current !== 'yes'
    if (archived && (!row || !row.available || row.version !== Number(field(e).version))) return
    const version = archived ? row.version : archiveVersion
    if (!versionOf(version)) return
    this.setData({ view: { ...view, preview: null }, publicLink: '' })
    return this.perform(async () => {
      if (!archived || version === view.hostVersion) await verifyReport(this, version, archived)
      const path = '/reports/' + itemId + '/delivery-preview'
      let r
      try {
        r = await this.api.business(path, 'POST', { version, archived })
      } catch (e) {
        if ([403, 404, 409, 410].includes(e.status)) {
          return { view: null, problem: '来源或访问权限已变化，请刷新核对。' }
        }
        throw e
      }
      check(r.version === version && digestOf(r.digest) && (!archived || row.digest === r.digest),
        '版本内容已变化，请重新读取。')
      const preview = { version, archived, digest: r.digest, text: render(r.document, version),
        title: r.document.title, generated: r.document.generated_at }
      return { view: { ...view, preview }, anchor: 'start' }
    })
  },
  closeArchive() {
    if (ready(this) && this.data.detail === 'archive') this.setData({ view: { ...this.data.view, preview: null }, publicLink: '' })
  },
  shareArchive(e) {
    const { itemId, detail, view, tab } = this.data
    const preview = view && view.preview
    if (!ready(this) || detail !== 'archive' || tab !== 2 || !valid(itemId) || !preview ||
        view.itemId !== itemId || !listed(view, preview) || Number(field(e).version) !== preview.version) return
    const { version, digest } = preview
    const api = this.api
    return confirm(this, '分享历史版本 ' + version,
      '持链接者 24 小时内无需登录即可查看本次预览的正文及来源说明。请确认内容可公开，已复制的内容无法收回。', () => {
        if (this.api !== api || this.data.view !== view || this.data.itemId !== itemId || this.data.detail !== 'archive') return
        return this.perform(async () => {
          if (version === view.hostVersion) await verifyReport(this, version, true)
          // 消费这一次预览授权。创建回执不确定时须先核查分享列表，不自动重发。
          this.setData({ view: { ...view, preview: null }, publicLink: '' })
          try {
            const publicLink = await createLink(api, {
              path: '/reports/' + itemId + '/shares', body: { version, digest, archived: true, confirmed: true }
            }, doc => check(render(doc, version) === preview.text))
            if (!this.hiddenPage && !this.resumePending && this.api === api && this.data.signedIn) {
              return { publicLink, hint: '已生成历史版本 ' + version + ' 的分享链接。', anchor: 'start' }
            }
          } catch (err) {
            if ([403, 404, 409, 410].includes(err.status)) {
              return { view: null, problem: '来源、版本或权限已变化，请刷新核对。' }
            }
            return { error: '未能确认分享结果，请先在「我的分享」核对，避免重复创建。' }
          }
        })
      })
  },
  saveArchive() {
    const { itemId, detail, view, archiveVersion } = this.data
    const draft = view && view.preview
    if (!draft || this.data.tab !== 2 || detail !== 'archive' || draft.archived !== false ||
        view.itemId !== itemId || draft.version !== archiveVersion || !valid(itemId)) return
    const { version, digest } = draft
    return confirm(this, '归档版本 ' + version, '保存本次预览的报告快照，不会公开分享或重新生成。', () => {
      if (this.data.view !== view || this.data.itemId !== itemId || view.preview !== draft) return
      return change(this, async guard => {
        await verifyReport(this, version)
        guard()
        const saved = await this.api.business('/reports/' + itemId + '/versions', 'POST', { version, digest, confirmed: true })
        guard()
        check(saved.version === version && saved.digest === digest && render(saved.document, version) === draft.text)
        this.setData({ number: 1 })
      }, '已归档版本 ' + version + '。', null,
      result => result.rows.some(row => row.version === version && row.available && row.digest === digest))
    })
  }
}
module.exports = { readArchive, archiveHandlers }
