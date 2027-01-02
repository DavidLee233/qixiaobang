// 模板和事项选择只在当前在线对话内有效。引用只记原页、位置、编号与版本，
// 跨页勾选不缓存正文；写卡片时最终由服务端在同一事务内核对来源权限。
const { ready, field, rowOf, valid, check } = require('./op-guard')
const { versionOk } = require('../../matter-author')
const templates = ['帮我梳理企业目前的经营挑战', '如何找到适合产品的目标客户？', '帮我制定未来三个月的行动计划']
const emptyQuestions = { questionRefs: [], questionMarks: [] }

function inChat(p) {
  const d = p.data
  return ready(p) && d.tab === 0 && d.detail === 'item' && valid(d.itemId) &&
    d.view && d.view.item.id === d.itemId && !d.sharePicking && !d.shareDraft && !d.taskDraft &&
    !d.chatEditing && !d.chatRetry && !d.chatConfirming && !d.chatVoice && !p.shortVoice
}
function markQuestions(p, refs = p.data.questionRefs) {
  const { view, number } = p.data
  const marks = view.rows.map(row => refs.some(ref => ref.id === row.id && ref.page === number &&
    row.role === 'user' && ref.version === row.version))
  p.setData({ questionRefs: refs, questionMarks: marks })
}

async function recheck(api, conversation, refs, current) {
  const [, tenant, user] = api.meetingScope()
  for (const page of new Set(refs.map(ref => ref.page))) {
    if (!current()) return false
    const data = await api.get('/conversations/' + conversation + '/messages?page=' + page + '&page_size=8')
    check(data && data.page === page && data.page_size === 8 && Array.isArray(data.items) &&
      refs.filter(r => r.page === page).every(ref => {
        const row = data.items[ref.index]
        return row && row.id === ref.id && row.conversation_id === conversation &&
          row.owner_id === user && row.tenant_id === tenant && row.status === 'active' &&
          row.version === ref.version && row.data && row.data.role === 'user'
      }))
  }
  return current()
}

const questionHandlers = {
  insertQuestion(e) {
    if (!inChat(this) || this.data.view.activeRun || !this.data.view.item.version) return
    const index = Number(e.detail.value)
    if (!Number.isInteger(index) || !templates[index]) return
    const draft = this.data.chatDraft || ''
    const text = (draft ? draft + '\n' : '') + templates[index]
    if (Array.from(text).length > 20000) return this.setData({ error: '草稿过长，请精简后再插入模板。' })
    this.setData({ chatDraft: text, error: '', hint: '模板已填入，请修改后自行发送。' })
  },
  selectQuestion(e) {
    if (!inChat(this)) return
    const { index, version } = field(e)
    const row = rowOf(this, e)
    if (!row || !Number.isInteger(index) || index < 0 || index >= 8 || row.role !== 'user' || !versionOk(version) ||
        version !== row.version || !row.source || row.source.kind !== 'message' || row.source.id !== row.id) return
    const refs = this.data.questionRefs.filter(ref => ref.id !== row.id)
    if (refs.length === this.data.questionRefs.length) {
      if (refs.length >= 12) return this.setData({ error: '消息和任务合计最多 12 条。' })
      refs.push({ id: row.id, version, page: this.data.number, index })
    }
    this.setData({ error: '' })
    markQuestions(this, refs)
  },
  resetQuestions() { if (inChat(this)) this.setData(emptyQuestions) },
  async draftFromQuestions() {
    if (!inChat(this)) return
    const { itemId, title, number, listNumber, questionRefs } = this.data
    if (!questionRefs.length || questionRefs.length > 12) return
    const refs = questionRefs.slice().sort((a, b) => a.page - b.page || a.index - b.index)
    const { revision, api } = this
    const current = () => this.revision === revision && this.api === api && !this.hiddenPage &&
      !this.data.covered && this.data.itemId === itemId && this.data.signedIn
    let verified = false
    await this.perform(async () => {
      try {
        verified = await recheck(api, itemId, refs, current)
      } catch (_) {
        if (current()) return { ...emptyQuestions, view: null, problem: '无法核对消息，请刷新后重新选择。' }
      }
    })
    if (!verified || !current() || !inChat(this)) return
    this.pauseChatStream()
    const pending = this.navigate({ detail: 'matters', title: '经营事项',
      matterReturn: { detail: 'item', title, itemId, number, listNumber } })
    const next = this.revision
    await pending
    if (next !== this.revision || this.api !== api || !ready(this) || !this.data.view ||
        this.data.detail !== 'matters') return
    this.editCard()
    if (this.data.authorDraft) this.setData({ authorDirty: true, 'authorDraft.sources':
      refs.map(({ id, version }, index) => ({ kind: 'message', id, version, label: '消息', index })) })
  }
}
module.exports = { questionHandlers, templates, emptyQuestions, markQuestions }
