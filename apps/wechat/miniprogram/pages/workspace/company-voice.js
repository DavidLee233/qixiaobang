// ORG-03。字段、草稿和任务的绑定仅存在于本次编辑页，绝不把企业内容传作任务标题。
// 录音、原音上传、提交识别、查询和追加均由用户分别触发，不调用保存步骤或发布接口。
const { record, release, uploadClip } = require('./chat-recorder')
const { ready, check, valid, confirm } = require('./op-guard')
const { errorText } = require('../../api')

const emptyCompanyVoice = { companyVoice: '', companyVoiceKey: '', companyVoiceTime: '00:00',
  companyVoiceProgress: 0, companyVoiceStatus: '', companyVoiceText: '' }
const labels = { queued: '转写已排队', running: '正在转写', failed: '转写失败', cancelled: '转写已取消',
  blocked: '转写受限或原音不可用', unknown: '结果和用量待核对，请勿重投', succeeded: '转写完成，请查询核对' }

function editing(p) {
  const d = p.data
  return p.api && d.signedIn && !p.hiddenPage && !d.covered && !d.loading && !d.companyConfirming &&
    d.tab === 4 && d.detail === 'company' && d.companyMode === 'edit' && d.view && d.view.draft && p.api.isAdmin()
}

function current(p, s) {
  return s && p.companyVoiceSession === s && p.revision === s.rev && p.api === s.api && editing(p) &&
    p.data.view === s.view && s.view.draft.version === s.version && p.data.companyStep === s.step &&
    p.data.companyVoiceKey === s.key && p.data.companyFields.some(f => f.key === s.key && f.value === s.before)
}

function close(p, fields = {}) {
  const s = p.companyVoiceSession
  if (!s) return
  p.companyVoiceSession = null
  if (s.host) release(s.host)
  p.setData({ ...emptyCompanyVoice, ...(s.recording ? { busy: false } : {}), ...fields })
}

// 个人转写接口不能证明本人仍是企业管理员。上传、提交、读取和最终追加均另验管理员草稿。
// 版本改变不把旧语音套到新草稿；失权则一并撤下旧草稿与输入框。
async function authorize(p, s, guard) {
  let draft
  try {
    draft = await s.api.get('/company/draft')
  } catch (error) {
    guard()
    if (![403, 404].includes(error.status)) throw error
    close(p, { view: null, companyFields: [], companyDirty: false, companyMode: 'profile',
      problem: '当前无法管理企业档案，请刷新核对权限。' })
    return false
  }
  guard()
  check(draft && draft.data && draft.data.steps && typeof draft.position === 'string')
  if (draft.version !== s.version || (s.key === 'position' && draft.position !== s.view.position)) {
    close(p, { error: '资料已变化，已停止语音填入，请刷新核对。' })
    return false
  }
  return true
}

function work(p, stage, run) {
  const s = p.companyVoiceSession
  if (!ready(p) || !current(p, s) || p.data.companyVoice !== stage) return
  return p.perform(async () => {
    const guard = () => check(current(p, s))
    try {
      if (await authorize(p, s, guard)) {
        guard()
        await run(s, guard)
      }
    } catch (error) {
      if (!current(p, s)) return
      // 提交结果未知时只能查原键；不自动重放可能消耗额度的 POST。
      if (s.request) p.setData({ companyVoice: 'lookup', companyVoiceText: '',
        companyVoiceStatus: '未确认转写结果，请查询原任务。' })
      p.setData({ error: errorText(error) })
    }
  })
}

// 原音失效后任务可能已 blocked 而 execution_status 仍是 succeeded。两层均成功、
// 任务版本没有倒退且分段与全文一致才可展示。追加前再次读回，不能消费已被撤销的结果。
function receive(p, s, row, stage) {
  check(row && row.kind === 'voice' && valid(row.id) && (!s.id || row.id === s.id) &&
    row.request_key === s.request && Number.isSafeInteger(row.version) && row.version >= (s.taskVersion || 1) &&
    row.data && typeof row.status === 'string' && Object.prototype.hasOwnProperty.call(labels, row.status))
  s.id = row.id
  s.taskVersion = row.version
  if (stage === 'submit' || row.status !== 'succeeded') {
    const state = row.data.execution_status === 'unknown' ? 'unknown' : row.status
    p.setData({ companyVoice: 'lookup', companyVoiceText: '', companyVoiceStatus: labels[state] })
    return
  }
  const result = row.data.result
  check(row.data.execution_status === 'succeeded' && result && result.schema === 'voice.v1' &&
    Number.isSafeInteger(result.duration_ms) && result.duration_ms > 0 && result.duration_ms <= 60000 &&
    typeof result.text === 'string' && result.text.trim() && !result.text.includes('\0') &&
    Array.isArray(result.segments) && result.segments.every(part => part && typeof part.content === 'string') &&
    result.text === result.segments.map(part => part.content).join('\n'))
  const value = (s.before ? s.before + '\n' : '') + result.text
  const limit = s.key === 'position' ? 100 : 4000
  check(Array.from(value).length <= limit, '追加后超过 ' + limit + ' 字，请放弃本次填入并缩短内容。')
  if (stage !== 'append' || result.text !== p.data.companyVoiceText || s.previewVersion !== row.version) {
    s.previewVersion = row.version
    p.setData({ companyVoice: 'preview', companyVoiceText: result.text, companyVoiceStatus: '请核对转写内容' })
    return
  }
  close(p, { companyFields: p.data.companyFields.map(f => f.key === s.key ? { ...f, value } : f),
    companyDirty: true, hint: '已追加至“' + s.label + '”，请核对后手动保存。尚未发布。' })
}

function query(p, append) {
  return work(p, append ? 'preview' : 'lookup', async (s, guard) => {
    let row
    if (s.id) {
      row = await s.api.get('/tasks/' + s.id)
    } else {
      const data = await s.api.get('/voice-transcriptions?request_key=' + s.request)
      guard()
      check(data && Array.isArray(data.items) && data.total === 1 && data.items.length === 1,
        '尚未确认原任务，请稍后查询，勿重复转写。')
      row = data.items[0]
    }
    guard()
    receive(p, s, row, append ? 'append' : 'query')
  })
}

const companyVoiceHandlers = {
  clearCompanyVoice() { close(this) },
  startCompanyVoice(event) {
    if (!ready(this) || !editing(this) || this.companyVoiceSession || this.voiceSession || this.shortVoice) return
    const { key, step } = event.currentTarget.dataset
    const field = this.data.companyFields.find(f => f.key === key)
    if (!field || Number(step) !== this.data.companyStep) return
    const { view } = this.data
    const s = { rev: this.revision, api: this.api, view, version: view.draft.version, step: Number(step),
      key, label: field.label, before: field.value, recording: true }
    this.companyVoiceSession = s
    this.setData({ ...emptyCompanyVoice, companyVoiceKey: key, companyVoice: 'permission',
      busy: true, hint: '', error: '' })
    // 仅适配字段名；沿用短语音录音器的单例监听、互斥锁、时长检查与临时文件清理。
    const page = this
    const hostPage = { api: s.api, get revision() { return page.revision },
      setData(fields) {
        if (!current(page, s)) return
        const update = {}
        for (const name of Object.keys(fields)) update[name.replace(/^chatVoice/, 'companyVoice')] = fields[name]
        page.setData(update)
      } }
    s.host = record(hostPage, () => current(this, s), error => close(this, { error }), duration => {
      s.recording = false
      this.setData({ companyVoice: 'recorded', companyVoiceTime: duration, busy: false })
    })
    s.host.startRecording()
  },
  finishCompanyVoice() {
    const s = this.companyVoiceSession
    if (current(this, s) && this.data.companyVoice === 'running') s.host.finishRecording()
  },
  discardCompanyVoice() {
    const s = this.companyVoiceSession
    if (!s || this.opsPrompt || (this.data.busy && !s.recording)) return
    if (s.request) return confirm(this, '放弃语音填入？', '离开后无法在本页找回。不会取消转写或删除已上传的原音，重新转写可能重复消耗额度。',
      () => { if (current(this, s)) close(this, { hint: '已放弃语音填入。', error: '' }) })
    close(this, { hint: s.source || s.host.pendingFile?.key ? '已放弃填入，请在文件管理核对已上传的原音。' : '已取消语音录入。', error: '' })
  },
  uploadCompanyVoice() {
    return work(this, 'recorded', async (s, guard) => {
      const source = await uploadClip(s.host, guard)
      guard()
      s.source = source
      this.setData({ companyVoice: 'uploaded', hint: '原音已上传，尚未转写。' })
    })
  },
  confirmCompanyVoice() {
    const original = this.companyVoiceSession
    if (!current(this, original) || this.data.companyVoice !== 'uploaded' || !original.source) return
    return confirm(this, '确认转写短语音？', '将原音交给语音识别服务，可能消耗额度。仅用于编辑“' +
      original.label + '”，不会自动保存或发布。离页或切后台会丢失本页任务定位。', () => {
      if (!current(this, original)) return
      return work(this, 'uploaded', async (s, guard) => {
        const key = await s.api.operationKey()
        guard()
        check(typeof key === 'string' && /^[a-f0-9]{64}$/.test(key) && !s.request)
        s.request = key
        const row = await s.api.business('/voice-transcriptions', 'POST',
          { title: '短语音转写', request_key: key, source: s.source, confirmed: true })
        guard()
        receive(this, s, row, 'submit')
      })
    })
  },
  queryCompanyVoice() { return query(this, false) },
  appendCompanyVoice() { return query(this, true) }
}

module.exports = { companyVoiceHandlers, emptyCompanyVoice }
