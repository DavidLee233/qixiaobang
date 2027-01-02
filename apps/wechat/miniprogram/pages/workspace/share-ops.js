const { ready, valid, check, rowOf, confirm, change } = require('./op-guard')
const { verifyReport } = require('../../workspace')
const { previewText } = require('./meeting-export')
const daysOptions = [1, 7, 30]
const { emptyPick, pickHandlers, previewSingle, approvedMessages, verifyMessages } = require('./message-share')
const state = { active: '有效', revoked: '已撤销', expired: '已到期', source_deleted: '来源已失效' }
async function readShares(api, number) {
  const page = await api.get('/shares?page=' + number + '&page_size=8')
  check(page.page === number && page.page_size === 8 && Number.isInteger(page.total) && Array.isArray(page.items))
  const rows = page.items.map(r => {
    check(valid(r.id) && r.data && typeof r.data.expires_at === 'string')
    const kind = r.data.source_kind
    const report = r.data.archived === true && Number.isSafeInteger(r.data.task_version)
      ? '报告 · 历史版本 ' + r.data.task_version : '报告'
    // 管理页只下发条数给视图，避免重复传输整份消息快照。失效记录可能已经脱敏为空数组。
    const count = Array.isArray(r.data.messages) ? r.data.messages.length : 0
    const chat = count > 1 ? '对话 · ' + count + ' 条消息' : '对话'
    return { id: r.id, label: kind === 'meeting' ? '会议' : kind === 'report' ? report : chat,
      status: state[r.effective_status] || '待确认', active: r.effective_status === 'active',
      unavailable: ['revoked', 'source_deleted', 'expired'].includes(r.effective_status),
      expiry: r.data.expires_at, created: r.created_at || '' }
  })
  return { view: { rows, total: page.total, pages: Math.ceil(page.total / 8) } }
}

// 只在确认后创建一次。历史报告须同时核对归档标记、版本、摘要和可见内容，
// 不能把当前版本的链接交给只授权公开旧版本的用户。
async function createLink(api, draft, verifyArchive) {
  const days = draft.path === '/shares' ? draft.days ?? 1 : 1
  check(daysOptions.includes(days))
  const expiry = Date.now() + days * 86400000
  const result = await api.business(draft.path, 'POST', {
    ...draft.body, expires_at: new Date(expiry).toISOString()
  })
  const saved = result.data
  const kind = draft.path.startsWith('/meetings/') ? 'meeting' : draft.path.startsWith('/reports/') ? 'report' : ''
  const prefix = '/api/v1/public/' + (kind ? kind + '-' : '') + 'shares/'
  check(valid(result.id) && result.status === 'active' && saved &&
    typeof result.token === 'string' && result.public_path === prefix + result.token)
  if (kind) {
    check(saved.source_kind === kind && saved.task_id === draft.path.split('/')[2] &&
      saved.task_version === draft.body.version && saved.digest === draft.body.digest)
    check(kind === 'meeting' ? saved.include_transcript === draft.body.include_transcript &&
      Date.parse(saved.expires_at) === expiry &&
      previewText({ version: saved.task_version, digest: saved.digest, document: saved.document },
        { version: draft.body.version, title: draft.title }, saved.include_transcript) === draft.content :
      saved.document.report_version === saved.task_version && (verifyArchive ? saved.archived === true : !saved.archived))
    if (verifyArchive) {
      check(Date.parse(saved.expires_at) === expiry)
      verifyArchive(saved.document)
    }
  } else {
    check(!saved.source_kind && Date.parse(saved.expires_at) === expiry)
    verifyMessages(saved, draft.body.conversation_id, draft.rows)
  }
  return api.shareAddress(result.public_path)
}

const shareHandlers = {
  ...pickHandlers,
  chooseShareDays(e) {
    const days = Number(e.currentTarget.dataset.days)
    const draft = this.data.shareDraft
    if (!ready(this) || !draft || !daysOptions.includes(days) || !approvedMessages(this, draft)) return
    this.setData({ shareDraft: { ...draft, days } })
  },
  changePublicTranscript(e) {
    const { shareDraft, tab, detail } = this.data
    if (!ready(this) || tab !== 1 || detail !== 'item' || !shareDraft || typeof e.detail.value !== 'boolean') return
    return this.openShareComposer(null, e.detail.value)
  },
  openShareComposer(e, include = false) {
    if (!ready(this) || this.data.detail !== 'item' || this.data.meetingPdf || this.data.meetingText) return
    const { tab, itemId, view } = this.data
    if (!view || !view.item || !valid(itemId) || view.item.id !== itemId) return
    if (tab === 0) return previewSingle(this, e)
    this.setData({ shareDraft: null, taskDraft: null, publicLink: '', anchor: 'start' })
    if (![1, 2].includes(tab) || !view.sourceVersion) return
    const meeting = tab === 1
    const path = (meeting ? '/meetings/' : '/reports/') + itemId
    const options = meeting ? { include_transcript: include } : { version: view.sourceVersion, archived: false }
    return this.perform(async () => {
      if (!meeting) await verifyReport(this, options.version)
      const { version, digest, document } = await this.api.business(path + '/delivery-preview', 'POST', options)
      if (this.hiddenPage || this.resumePending || this.data.view !== view) return
      if (meeting) {
        check(view.item.version === view.sourceVersion && typeof include === 'boolean')
        const content = previewText({ version, digest, document }, view.item, include)
        return { shareDraft: { path: path + '/shares', title: view.item.title,
          body: { ...options, version, digest, confirmed: true }, content } }
      }
      check(version === view.sourceVersion && /^[a-f0-9]{64}$/.test(digest) && document.title === view.item.title &&
        document.report_version === version, '内容已变更，请刷新后重新预览。')
      const lines = [document.title, document.generated_at]
      for (const section of document.sections) lines.push(section.heading, section.body)
      for (const action of document.action_items || []) lines.push([action.action, action.owner, action.due_at].filter(Boolean).join(' · '))
      for (const source of document.sources || []) lines.push([source.label, source.version, source.observed_at].join(' · '))
      return { shareDraft: { path: path + '/shares', body: { ...options, version, digest, confirmed: true },
        content: lines.join('\n') } }
    })
  },
  closeShare() {
    if (!ready(this)) return
    if (this.messagePick && !this.messagePick.multi) this.messagePick = null
    this.setData({ shareDraft: null, publicLink: '' })
  },
  publishShare() {
    const { tab, detail, view, itemId, shareDraft: draft } = this.data
    if (!draft) return
    // 当前报告仅接受本详情生成的预览。归档分享走独立入口，不能混用两种授权。
    const report = tab === 2 || (typeof draft.path === 'string' && draft.path.startsWith('/reports/'))
    if (report && (tab !== 2 || detail !== 'item' || !valid(itemId) || !view || !view.item ||
        view.item.id !== itemId || draft.path !== '/reports/' + itemId + '/shares' || !draft.body ||
        draft.body.archived !== false || !view.sourceVersion || draft.body.version !== view.sourceVersion)) return
    const chat = this.data.tab === 0 || draft.path === '/shares'
    const messages = chat && approvedMessages(this, draft)
    if (chat && !messages) return
    const days = chat ? draft.days ?? 1 : 1
    if (!daysOptions.includes(days)) return
    const meeting = tab === 1
    if (meeting && (detail !== 'item' || !view || view.item.id !== itemId || view.item.title !== draft.title ||
      draft.path !== '/meetings/' + itemId + '/shares' || draft.body.version !== view.sourceVersion ||
      typeof draft.body.include_transcript !== 'boolean')) return
    const title = chat ? '公开分享 ' + messages.rows.length + ' 条消息 ' + days + ' 天' : '公开分享一天'
    const scope = meeting ? (draft.body.include_transcript ? '将公开逐字稿和纪要。' : '不公开逐字稿。') : ''
    return confirm(this, title, scope + '持有链接的人无需登录即可阅读预览内容。请先确认没有敏感信息。', () => {
      if (draft !== this.data.shareDraft || (chat && !approvedMessages(this, draft))) return
      if ((report || meeting) && (this.data.view !== view || this.data.itemId !== itemId || this.data.detail !== detail)) return
      const rev = this.revision
      return this.perform(async () => {
        // 分享接口不支持重放。消费预览后即使超时也先去管理页检查，绝不自动创建第二条。
        if (chat) this.messagePick = null
        this.setData({ ...(chat ? emptyPick : {}), shareDraft: null, anchor: '' })
        if (report) await verifyReport(this, draft.body.version)
        try {
          const publicLink = await createLink(this.api, chat ? { ...messages, days } : draft)
          if (!this.hiddenPage && !this.resumePending) return { publicLink, publicDays: days, anchor: 'start' }
        } catch (error) {
          if (!chat) throw error
          if (rev !== this.revision) return
          if ([403, 404, 409, 410].includes(error.status)) {
            this.pauseChatStream()
            return { view: null, problem: '来源或权限已变化，请刷新后重新选择。' }
          }
          return { error: '未确认分享结果，请先到「我的分享」核对并撤销不需要的链接，避免重复发布。', anchor: 'start' }
        }
      })
    })
  },
  revokePublic(e) {
    const row = rowOf(this, e)
    if (this.data.detail !== 'shareManager' || !row || !row.active) return
    return confirm(this, '撤销公开分享', row.label + '，到期时间：' + row.expiry +
      '。旧链接将失效，已保存的副本无法收回。', () => change(this, async () => {
      const result = await this.api.business('/shares/' + row.id + '/revoke', 'POST')
      check(result.id === row.id && ['revoked', 'source_deleted', 'expired'].includes(result.status))
    }, '分享链接已失效。', null, view => view.rows.some(item =>
      item.id === row.id && item.unavailable)))
  }
}
module.exports = { shareHandlers, readShares, createLink }
