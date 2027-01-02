const { check, valid, confirm } = require('./op-guard')
const { errorText } = require('../../api')
const { record, release, uploadClip } = require('./chat-recorder')
const local = require('./chat-voice-store')
const { preview, stopPreview } = require('./chat-voice-preview')
const { execution, matches, receiptOf, advanced, readUsage } = require('./task-execution')

const emptyVoice = { chatVoice: '', chatVoiceTime: '00:00', chatVoiceProgress: 0, chatVoiceStatus: '',
  voiceReadError: false, voicePreview: false, voiceTask: null, taskUsage: null }
const labels = {
  queued: '转写已排队', running: '正在转写', failed: '转写失败', cancelled: '转写已取消',
  blocked: '转写受限或原音不可用', unknown: '结果与用量待核对，请勿重投', succeeded: '转写完成，请核对后填入'
}

function available(p) {
  const d = p.data
  return p.api && d.signedIn && !d.loading && !d.covered && !p.hiddenPage && d.tab === 0 &&
    d.detail === 'item' && d.view && d.view.item && d.view.item.id === d.itemId && d.view.item.version &&
    !d.view.activeRun && !d.chatEditing && !d.chatRetry && !d.chatConfirming && !d.shareEditing && !d.taskDraft
}

function current(p, s) {
  return s && p.shortVoice === s && s.rev === p.revision && s.api === p.api && s.generation === p.api.meetingGeneration?.() &&
    p.data.itemId === s.conversation && available(p)
}

function session(p) {
  return { rev: p.revision, api: p.api, generation: p.api.meetingGeneration?.(), conversation: p.data.itemId }
}

function close(p, fields = {}) {
  const s = p.shortVoice
  p.shortVoice = null
  stopPreview(p, s)
  if (s && s.host) release(s.host)
  if (s) p.setData({ ...emptyVoice, ...(s.busy ? { busy: false } : {}), ...fields })
}

// 短语音写请求与提问互斥；每个异步边界核对原页面、原会话与原意图。
// 文件上传失败可按原分片继续。转写 POST 一旦发出，只按原键查询，不自动重投。
async function work(p, stage, action) {
  const s = p.shortVoice
  if (!current(p, s) || p.data.busy || p.opsPrompt || p.data.chatVoice !== stage) return
  s.busy = true
  p.setData({ busy: true, hint: '', error: '', taskUsage: null, voiceTask: null })
  const guard = () => check(current(p, s))
  try {
    await action(s, guard)
  } catch (error) {
    if (!current(p, s)) return
    if (s.ticket) {
      const gone = [404, 410].includes(error.status)
      p.setData({ chatVoice: 'lookup', chatVoiceStatus: gone ? '任务或来源已删除、过期或不可访问。'
        : '未确认转写结果，请查询原任务。', error: errorText(error) })
    } else p.setData({ error: errorText(error) })
  } finally {
    if (current(p, s)) {
      s.busy = false
      p.setData({ busy: false })
    }
  }
}

// 任务本身和执行视图都须成功：来源失效时服务端可能保留 execution_status=succeeded，
// 但宿主已变为 blocked 且 result 被抑制。只有本人再次查询时才允许消费刚验权的正文。
async function accept(p, s, row, fill) {
  const ticket = s.ticket
  check(row && row.kind === 'voice' && valid(row.id) && row.request_key === ticket.key &&
    (!ticket.id || ticket.id === row.id) && Number.isSafeInteger(row.version) &&
    row.version >= (ticket.version || 1) && row.data)
  const state = row.status === 'blocked' && row.data.execution_status === 'unknown' ? 'unknown' : row.status
  const info = execution(row)
  check(info.state === state && (!ticket.execution || info.executionVersion >= ticket.execution))
  check(Object.prototype.hasOwnProperty.call(labels, state))
  if (!fill || state !== 'succeeded') {
    local.attach(s.api, s.conversation, ticket, row.id)
    ticket.version = row.version
    ticket.execution = info.executionVersion
    const voiceTask = { id: row.id, version: row.version, ...info }
    p.setData({ chatVoiceStatus: labels[state], chatVoice: 'lookup', voiceTask })
    return
  }
  const result = row.data.result
  check(row.data.execution_status === 'succeeded' && row.available !== false && row.data.available !== false &&
    row.data.usage_state !== 'review' && !row.data.blocked_reason && result && result.schema === 'voice.v1' &&
    Number.isSafeInteger(result.duration_ms) && result.duration_ms > 0 && result.duration_ms <= 60000 &&
    Array.isArray(result.segments) && result.segments.every(part => part && typeof part.content === 'string') &&
    typeof result.text === 'string' && result.text.trim() && !result.text.includes('\0') &&
    result.text === result.segments.map(part => part.content).join('\n'))
  if (s.restored) {
    // ASR 任务不绑定对话。重进后只有原对话仍可访问时，才将本人结果追加到草稿。
    const conversation = await s.api.get('/conversations/' + s.conversation)
    check(current(p, s) && conversation.id === s.conversation && conversation.status === 'active')
  }
  const draft = p.data.chatDraft
  const text = (draft ? draft + '\n' : '') + result.text
  check(text.length <= 20000, '合并后超过 20000 字，请先缩短问题再查询。')
  // 同一定位只消费一次。查询期间有其他页面清理或新建时，不能交付旧文字。
  local.forget(s.api, s.conversation, ticket)
  close(p, { chatDraft: text, hint: '转写文字已追加，请核对或修改后自行发送。' })
}

const voiceHandlers = {
  previewChatVoice() {
    const s = this.shortVoice
    if (current(this, s) && !this.data.busy && !this.opsPrompt && this.data.chatVoice === 'recorded') {
      return preview(this, s, () => current(this, s))
    }
  },
  actChatVoice(event) {
    const before = this.data.voiceTask
    const session = this.shortVoice
    const fields = event.currentTarget.dataset
    const action = fields.action
    if (!current(this, session) || !before?.executionVersion || !matches(fields, before) ||
        this.data.chatVoice !== 'lookup' || this.data.busy || this.opsPrompt) return
    const run = () => {
      if (!current(this, session) || this.data.voiceTask !== before) return
      return work(this, 'lookup', async (s, guard) => {
        const { api, conversation, ticket } = s
        const verify = () => { guard(); local.verify(api, conversation, ticket) }
        verify()
        check(ticket.id === before.id && ticket.version === before.version)
        const path = '/tasks/' + ticket.id
        let usage, receipt
        if (action === 'usage') usage = await readUsage(api, ticket.id, 'voice')
        else {
          // 沿用原任务与请求号，禁止借重试创建第二个 ASR。超时或冲突后只能先查询。
          const row = await api.business(path + '/' + action, 'POST', { version: before.version })
          verify()
          check(row.request_key === ticket.key)
          receipt = receiptOf(row, before, 'voice', action)
          // 回执先确立本会话最低可接受版本。即使紧随的 GET 断网或读到旧副本，
          // 下次手动查询也不能从旧失败态重新开放按钮。
          ticket.version = receipt.version
          ticket.execution = Math.max(ticket.execution, receipt.executionVersion)
          check(receipt.executionVersion > before.executionVersion)
        }
        verify()
        const latest = await api.get(path)
        verify()
        const next = { ...execution(latest), version: latest.version }
        check(receipt ? advanced(before, receipt, next) : next.version === before.version &&
          next.executionVersion === before.executionVersion && next.state === before.state)
        // 查用量、取消和重试永不自动填入；成功也必须由用户另行核对文字。
        await accept(this, s, latest, false)
        if (usage && current(this, s)) this.setData({ taskUsage: usage })
      })
    }
    if (action === 'usage') return run()
    if (action === 'retry' && before.retryable) return confirm(this, '重试原转写任务？',
      '将使用原音再次识别，可能消耗帮豆。不会自动发送问题。', run)
    if (action === 'cancel' && before.cancellable) return confirm(this, '取消原转写任务？',
      '已经发出的识别请求可能仍有用量，结果未知时请等待核对。', run)
  },
  editChatDraft(e) {
    if (available(this) && !this.data.busy && typeof e.detail.value === 'string') {
      this.setData({ chatDraft: e.detail.value })
    }
  },
  clearChatVoice() {
    close(this)
    if (this.data.chatDraft) this.setData({ chatDraft: '' })
  },
  restoreChatVoice() {
    if (!available(this) || this.shortVoice || !local.supported()) return
    try {
      const ticket = local.load(this.api, this.data.itemId)
      if (!ticket) return
      this.shortVoice = { ...session(this), ticket, restored: true }
      this.setData({ chatVoice: ticket.broken ? 'broken' : 'lookup',
        chatVoiceStatus: ticket.broken ? '本机转写记录损坏，无法查询。请重查或确认清除。'
          : '本机有上次转写记录，请查询原任务。' })
    } catch (_) {
      // 存储故障不影响手动输入，但不能把不可读的槽位当成空槽。
      this.setData({ voiceReadError: true })
    }
  },
  recheckChatVoice() {
    if (!available(this) || this.data.busy || this.opsPrompt ||
        (this.shortVoice && !this.shortVoice.ticket)) return
    close(this)
    this.setData({ voiceReadError: false, error: '', hint: '' })
    this.restoreChatVoice()
  },
  startChatVoice() {
    if (!available(this) || this.data.busy || this.opsPrompt || this.shortVoice || this.voiceSession) return
    this.restoreChatVoice()
    if (!local.supported()) return this.setData({ error: '当前微信环境无法保存转写定位，请使用文字输入。' })
    if (this.shortVoice || this.data.voiceReadError) return
    const s = { ...session(this), busy: true }
    this.shortVoice = s
    this.setData({ busy: true, chatVoice: 'permission', hint: '', error: '' })
    s.host = record(this, () => current(this, s), error => close(this, { error }), duration => {
      s.busy = false
      this.setData({ chatVoice: 'recorded', chatVoiceTime: duration, busy: false })
    })
    s.host.startRecording()
  },
  finishChatVoice() {
    const s = this.shortVoice
    if (current(this, s) && this.data.chatVoice === 'running') s.host.finishRecording()
  },
  discardChatVoice() {
    const s = this.shortVoice
    if (!current(this, s) || this.opsPrompt) return
    if (s.ticket) {
      return confirm(this, '清除本机转写记录？', '不会取消转写或删除原音。原任务可能仍在执行，再次转写可能重复消耗额度。', () => {
        if (!current(this, s)) return
        try {
          local.forget(s.api, s.conversation, s.ticket)
          close(this, { hint: '已清除本机转写记录。', error: '' })
        } catch (error) { this.setData({ error: errorText(error) }) }
      })
    }
    if (this.data.busy && ['recorded', 'uploaded'].includes(this.data.chatVoice)) return
    const uploaded = s.source || (s.host.pendingFile && s.host.pendingFile.key)
    close(this, { hint: uploaded ? '已放弃转写，上传记录可在文件管理中核对、清理。' : '已取消短语音。', error: '' })
  },
  uploadChatVoice() {
    return work(this, 'recorded', async (s, guard) => {
      stopPreview(this, s)
      const source = await uploadClip(s.host, guard)
      guard()
      s.source = source
      this.setData({ chatVoice: 'uploaded', hint: '原音已上传，尚未转写。' })
    })
  },
  confirmChatVoice() {
    const original = this.shortVoice
    if (!current(this, original) || this.data.chatVoice !== 'uploaded' || !original.source) return
    return confirm(this, '确认转写短语音？',
      '将这段原音交给语音识别服务处理，可能消耗额度。结果仅供编辑，不会自动发送问题。',
      () => {
        if (!current(this, original)) return
        return work(this, 'uploaded', async (s, guard) => {
          const key = await s.api.operationKey()
          guard()
          check(/^[a-f0-9]{64}$/.test(key))
          // 必须先占用空槽并读回确认。若提交后进程退出，保留原键供本人查询。
          try {
            s.ticket = local.claim(s.api, s.conversation, key)
          } catch (error) {
            close(this, { error: '未发送转写。' + errorText(error) })
            this.restoreChatVoice()
            return
          }
          const row = await s.api.business('/voice-transcriptions', 'POST', {
            title: '短语音转写', request_key: key, source: s.source, confirmed: true
          })
          guard()
          return accept(this, s, row, false)
        })
      })
  },
  queryChatVoice(event) {
    const fill = event?.currentTarget?.dataset?.mode !== 'status'
    return work(this, 'lookup', async (s, guard) => {
      local.verify(s.api, s.conversation, s.ticket)
      const { id, key } = s.ticket
      if (id) {
        const row = await s.api.get('/tasks/' + id)
        guard()
        return accept(this, s, row, fill)
      }
      const data = await s.api.get('/voice-transcriptions?request_key=' + key)
      guard()
      check(Array.isArray(data.items) && data.total === data.items.length && data.total <= 1)
      check(data.total === 1, '尚未查到原任务，请稍后查询，不要重复转写。')
      return accept(this, s, data.items[0], fill)
    })
  }
}

module.exports = { voiceHandlers, emptyVoice }
