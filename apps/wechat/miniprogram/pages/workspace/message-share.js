// 选择只存于当前页面内存。展示层仅收本页勾选状态、数量及最终预览，
// 不把跨页正文、身份或整个消息对象随每次勾选传给 setData。
const { check, ready, valid, rowOf, field } = require('./op-guard')
const emptyPick = { sharePicking: false, shareCount: 0, shareMarks: [] }
const changed = '消息内容或顺序已变化，请刷新后重新选择。'
const tooLarge = '完整预览最多 192 KiB，请减少消息数量。'

function visible(p) {
  const d = p.data
  return p.api && d.signedIn && !p.hiddenPage && !d.covered && d.tab === 0 &&
    d.detail === 'item' && valid(d.itemId) && d.view && d.view.item && d.view.item.id === d.itemId
}
function available(p) {
  const d = p.data
  return ready(p) && visible(p) && !p.shortVoice && !d.chatVoice && !d.chatConfirming &&
    !d.chatEditing && !d.chatRetry && !d.taskDraft
}
function start(p, multi) {
  return { multi, id: p.data.itemId, api: p.api, scope: JSON.stringify(p.api.meetingScope()), rows: [] }
}
function current(p, pick) {
  return pick && p.messagePick === pick && visible(p) && pick.id === p.data.itemId &&
    pick.api === p.api && pick.scope === JSON.stringify(p.api.meetingScope())
}
function marks(p, pick) {
  return { sharePicking: true, shareCount: pick.rows.length,
    shareMarks: p.data.view.rows.map(row => pick.rows.some(r => r.id === row.id)) }
}
function line(row) {
  return (row.role === 'user' ? '我：' : '企小帮：') + row.body
}
function sizeError(rows) {
  const content = rows.map(line).join('\n\n')
  let bytes = 0
  for (const char of content) {
    const code = char.codePointAt(0)
    bytes += code < 128 ? 1 : code < 2048 ? 2 : code < 65536 ? 3 : 4
    if (bytes > 192 * 1024) return tooLarge
  }
  // 控制字符序列化可能膨胀为六倍，额外留出页面更新的封装空间。
  const escapedBytes = bytes + JSON.stringify(content).length - content.length
  return escapedBytes > 900 * 1024 ? '预览中的特殊字符过多，请减少选择。' : ''
}
function snapshot(p, e) {
  const row = rowOf(p, e)
  const index = Number(field(e).index)
  if (!row || !Number.isSafeInteger(index) || index < 0 || !['user', 'assistant'].includes(row.role) ||
      typeof row.body !== 'string' || !row.body) return
  return { id: row.id, role: row.role, body: row.body, page: p.data.number, index }
}

// 消息列表与分享预览同按 created_at、id 升序。按原页码和页内位置恢复顺序，
// 不按点击顺序、角色或编号排序。预览与创建回执均须逐项匹配，不接受替换、遗漏或追加。
function verifyMessages(data, id, rows) {
  check(data && data.conversation_id === id && Array.isArray(data.messages) &&
    data.messages.length === rows.length && rows.every((row, i) => {
      const item = data.messages[i]
      return item && item.id === row.id && item.role === row.role && item.content === row.body
    }), changed)
}
function draftFor(pick) {
  return { path: '/shares', body: { conversation_id: pick.id, message_ids: pick.rows.map(r => r.id) },
    content: pick.rows.map(line).join('\n\n') }
}
function approvedMessages(p, draft) {
  const pick = p.messagePick
  if (!available(p) || !current(p, pick) || pick.preview !== p.revision || !pick.rows.length ||
      draft !== p.data.shareDraft) return
  const expected = draftFor(pick)
  if (draft.path !== expected.path || draft.content !== expected.content ||
      JSON.stringify(draft.body) !== JSON.stringify(expected.body)) return
  return { ...expected, rows: pick.rows }
}

function preview(p, pick) {
  if (!pick.rows.length) return
  const error = sizeError(pick.rows)
  if (error) return p.setData({ shareDraft: null, error })
  const rev = p.revision
  p.messagePick = pick
  pick.preview = null
  p.setData({ shareDraft: null, publicLink: '', anchor: '' })
  return p.perform(async () => {
    const draft = draftFor(pick)
    try {
      const result = await p.api.business('/shares/preview', 'POST', draft.body)
      if (rev !== p.revision || !current(p, pick)) return
      verifyMessages(result, pick.id, pick.rows)
      pick.preview = rev
      return { shareDraft: draft, anchor: 'start' }
    } catch (error) {
      if (rev !== p.revision || !current(p, pick)) return
      if ([403, 404, 409, 410].includes(error.status)) {
        p.messagePick = null
        p.pauseChatStream()
        return { ...emptyPick, view: null, problem: '来源或权限已变化，请刷新后重新选择。' }
      }
      throw error
    }
  })
}
function previewSingle(p, e) {
  if (!available(p) || p.data.sharePicking) return
  const row = snapshot(p, e)
  if (row) return preview(p, { ...start(p, false), rows: [row] })
}

// 翻页后只延续同一身份、同一对话的多选。重读失败或已选位置变化时丢弃旧快照。
function syncPick(p) {
  const pick = p.messagePick
  if (!pick) return
  pick.preview = null
  if (!pick.multi || !current(p, pick)) {
    p.messagePick = null
    return p.setData({ ...emptyPick })
  }
  const d = p.data
  if (pick.rows.some(row => {
    if (row.page !== d.number) return d.view.rows.some(item => item.id === row.id)
    const item = d.view.rows[row.index]
    return !item || row.id !== item.id || row.role !== item.role || row.body !== item.body
  })) {
    p.messagePick = null
    return p.setData({ ...emptyPick, error: changed })
  }
  p.setData(marks(p, pick))
}

const pickHandlers = {
  startMessageShare() {
    if (!available(this) || this.data.sharePicking || this.data.shareDraft) return
    this.messagePick = start(this, true)
    this.setData({ ...marks(this, this.messagePick), publicLink: '', error: '', hint: '' })
  },
  cancelMessageShare() {
    if (!ready(this) || !this.data.sharePicking) return
    this.messagePick = null
    this.setData({ ...emptyPick, shareDraft: null, error: '', hint: '' })
  },
  toggleShareMessage(e) {
    const pick = this.messagePick
    if (!available(this) || !current(this, pick) || !pick.multi) return
    const row = snapshot(this, e)
    if (!row) return
    // 即使新增超限也要关闭先前预览，避免误用旧选择发布。
    pick.preview = null
    const selected = pick.rows.filter(r => r.id !== row.id)
    if (selected.length === pick.rows.length) {
      selected.push(row)
      const error = selected.length > 100 ? '最多选择 100 条不同消息。' : sizeError(selected)
      if (error) return this.setData({ shareDraft: null, error, anchor: 'start' })
      selected.sort((a, b) => a.page - b.page || a.index - b.index)
    }
    pick.rows = selected
    this.setData({ ...marks(this, pick), shareDraft: null, error: '', hint: '' })
  },
  previewMessageShare() {
    const pick = this.messagePick
    if (available(this) && current(this, pick) && pick.multi) return preview(this, pick)
  }
}
module.exports = { emptyPick, syncPick, pickHandlers, previewSingle, approvedMessages, verifyMessages }
