const { writeChat } = require('../../chat')
const { errorText, check } = require('../../api')
const { snapshot, verifyChoices } = require('../../chat-options')
const { emptyOptions, optionHandlers } = require('./chat-options')
const { resultHandlers } = require('./chat-results')
const { streamHandlers, emptyStream } = require('./chat-stream')
const { voiceHandlers, emptyVoice } = require('./chat-voice')
const emptyChat = { ...emptyStream, ...emptyVoice, ...emptyOptions,
  chatUsage: null, chatDraft: '', chatRetry: false, chatEditing: false, chatConfirming: false }

function ready(page) {
  const d = page.data
  return !!(page.api && d.signedIn && !d.busy && !d.loading && !d.covered && !page.hiddenPage &&
    !page.chatPrompt && !page.shortVoice && d.tab === 0 && d.view && (!d.detail ||
      (d.detail === 'item' && d.view.item && d.itemId === d.view.item.id && d.view.item.version)))
}

// 弹窗和异步取随机数都可能跨过切号或页面销毁。输入只保留在这一页的
// 内存中，不能拿新账号或新会话为旧问题签发请求。禁止按钮连点重复提交。
async function commit(page, op) {
  if (!ready(page)) return
  const { revision: rev, api } = page
  const current = () => rev === page.revision && api === page.api && page.data.signedIn
  const visible = () => current() && !page.hiddenPage && !page.data.covered && !page.resumePending &&
    page.data.tab === 0 && page.data.detail === 'item' && page.data.itemId === op.item.id &&
    page.data.view && page.data.view.item === op.item
  let sent = false
  if (op.kind === 'stop' || op.kind === 'delete') page.pauseChatStream()
  page.setData({ busy: true, error: '', hint: '' })
  try {
    if (op.kind === 'send' && !op.key) {
      Object.assign(op, snapshot(page.data))
      if (op.grant || op.skill.page) {
        await verifyChoices(api, op, visible)
        if (!visible()) return
      }
      // 流式偏好属于服务端去重指纹。同键重试沿用第一次的能力判断。
      if (op.stream || op.options.semantic_memories) {
        const capabilities = await api.get('/chat-capabilities')
        if (!visible()) return
        check(!op.options.semantic_memories || capabilities.semantic_memories === true,
          '语义检索暂不可用，请核对本次选择。')
        op.stream = op.stream && capabilities.stream === true
      }
      op.key = await api.operationKey()
      if (!visible()) return
    }
    sent = true
    const saved = await writeChat(api, op)
    if (!current()) return
    page.clearChat()
    const fields = { ...emptyChat, view: null, busy: false }
    if (op.kind === 'create') Object.assign(fields, {
      detail: 'item', title: '历史对话', itemId: saved.id, listNumber: 1, number: 1
    })
    if (op.kind === 'delete') Object.assign(fields, {
      detail: '', title: '', itemId: '', number: 1, listNumber: 1
    })
    if (op.kind === 'send') fields.number = Math.floor(page.data.view.total / 8) + 1
    page.setData(fields)
    if (page.resumePending && !page.hiddenPage) return page.resume()
    const notice = { create: '对话已新建。', rename: '标题已更新。', delete: '对话已删除。' }
    return page.reload(notice[op.kind] || saved.label)
  } catch (error) {
    if (!current()) return
    const status = error.status
    if (!sent && op.kind === 'send' && ![401, 403].includes(status)) {
      // 预检没有创建任务，保留输入并允许用户纠正原选择，不能误报已发出或自动重试。
      page.setData({ error: errorText(error) })
      return
    }
    if ([403, 404, 409, 410].includes(status)) {
      page.clearChat()
      page.setData({ ...emptyChat, busy: false, view: null })
      if (page.resumePending && !page.hiddenPage) return page.resume()
      return page.reload(status === 409 ? '内容或状态已变更，请核对后再操作。' : errorText(error), true)
    }
    // 未收到可核实的回执时只允许用户以原 client_id 重试同一问题。
    // 新建接口没有业务去重键，不能自动再次创建，先回读历史列表。
    const uncertain = !status || status >= 500
    if (uncertain && op.kind === 'stop') {
      // 取消可能已提交，不能重新发送或恢复旧正文；只回读服务端状态。
      page.setData({ busy: false })
      if (page.resumePending && !page.hiddenPage) return page.resume()
      return page.reload('停止回执未确认，请核对最新状态。', true)
    }
    if (op.kind === 'send' && op.key && uncertain) page.chatAttempt = op
    else page.chatAttempt = null
    page.setData({ chatRetry: !!page.chatAttempt, error: uncertain && op.kind === 'create'
      ? '未确认新建结果，请先刷新历史核对。' : errorText(error) })
  } finally {
    if (current() && page.data.busy) {
      page.setData({ busy: false })
      if (page.resumePending && !page.hiddenPage) await page.resume()
    }
  }
}

function submit(page, kind, value, stream = false) {
  if (!ready(page) || page.chatAttempt) return
  const { detail, view, chatEditing } = page.data
  if (kind === 'create' ? detail : !detail) return
  if (kind === 'rename' && !chatEditing) return
  if (kind === 'send' && (view.activeRun || chatEditing || page.data.sharePicking || page.data.chatConfirming)) return
  const text = typeof value === 'string' ? value.trim() : ''
  const limit = kind === 'send' ? 20000 : 100
  if (!text || text.includes('\0') || Array.from(text).length > limit) {
    return page.setData({ error: kind === 'send' ? '请输入 1 至 20000 字的问题。' : '请输入 1 至 100 字的标题。' })
  }
  if (kind === 'rename' && text === view.item.title) return page.setData({ error: '请先修改标题。' })
  return commit(page, { kind, text, item: view.item, stream })
}

const chatHandlers = {
  ...optionHandlers,
  ...resultHandlers,
  ...streamHandlers,
  ...voiceHandlers,
  clearChat() {
    this.pauseChatStream(true)
    this.clearChatVoice()
    this.chatAttempt = null
    this.chatPrompt = null
  },
  createChat(e) { return submit(this, 'create', e.detail.value.title) },
  editChatTitle() {
    if (ready(this) && this.data.detail && !this.chatAttempt) {
      this.setData({ chatEditing: !this.data.chatEditing, error: '', hint: '' })
    }
  },
  renameChat(e) { return submit(this, 'rename', e.detail.value.title) },
  sendChat(e) { return submit(this, 'send', e.detail.value.content, e.detail.value.stream === true) },
  retryChat() {
    const op = this.chatAttempt
    if (op && ready(this) && op.item === this.data.view.item && !this.data.view.activeRun) return commit(this, op)
  },
  stopChat(e) {
    if (!ready(this) || !this.data.detail || this.chatAttempt) return
    const { activeRun, latestRun, item } = this.data.view
    const run = activeRun || latestRun
    if (!run || !run.canStop || run.id !== e.currentTarget.dataset.id) return
    return commit(this, { kind: 'stop', item, run })
  },
  deleteChat() {
    if (!ready(this) || !this.data.detail || this.chatAttempt) return
    const prompt = { rev: this.revision, item: this.data.view.item }
    this.chatPrompt = prompt
    this.setData({ chatConfirming: true })
    const finish = answer => {
      if (this.chatPrompt !== prompt || prompt.rev !== this.revision) return
      this.chatPrompt = null
      this.setData({ chatConfirming: false })
      if (answer.confirm && ready(this) && this.data.view.item === prompt.item) {
        return commit(this, { kind: 'delete', item: prompt.item })
      }
    }
    wx.showModal({ title: '删除这段对话？', content: '全部消息将被删除，关联分享也会失效。',
      confirmText: '确认删除', success: finish, fail: () => finish({}) })
  },
  lastChatPage() {
    if (!ready(this) || !this.data.detail || this.chatAttempt) return
    this.setData({ number: Math.max(1, this.data.view.pages) })
    return this.reload()
  }
}
module.exports = { chatHandlers, emptyChat }
