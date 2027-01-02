// 仅在线文件页、前台、用户主动开始。微信录音器为应用单例且回执不带会话编号，
// 每个实例只挂一套监听。stop 返回前即使已换号也不复用，防止旧音频挂到新用户。
const { ready, check, confirm } = require('./op-guard')
const { stopListening } = require('./meeting-playback')
const { errorText } = require('../../api')
const local = require('./meeting-store')
const { pump, stopAuto } = require('./long-meeting-upload')
const managers = new WeakMap()
const limit = 300000
// 原生结束可能晚几个音频帧；长会议提前一秒换段，避免整段超过服务端的 300 秒上限。
const segmentLimit = limit - 1000
const emptyRecording = { recording: '', recordTime: '00:00', segmented: false, backgroundMeeting: false }
const unavailable = '无法录音，请检查微信麦克风权限及设备是否支持 WAV 录音。'
const clock = ms => [Math.floor(ms / 60000), Math.floor(ms / 1000) % 60]
  .map(n => String(n).padStart(2, '0')).join(':')

// 只删除录音器交付的本地临时文件。用户从聊天选择的文档不归本模块所有。
function unlink(path) {
  if (typeof path !== 'string' || !path) return
  try { wx.getFileSystemManager().unlink({ filePath: path, fail() {} }) } catch (_) {}
}
function discardRecording(page) {
  const file = page.pendingFile
  if (!file || !file.recorded) return
  page.pendingFile = null
  unlink(file.path)
}

function current(s) {
  const p = s.page
  return p && p.voiceSession === s && s.rev === p.revision &&
    p.data.signedIn && p.data.detail === 'fileManager' &&
    ((!p.hiddenPage && !p.data.covered) || (s.background && s.continuing))
}

function reset(s, fields) {
  clearInterval(s.timer)
  const p = s.page
  s.page = null
  if (p && p.voiceSession === s) {
    p.voiceSession = null
    p.setData({ ...emptyRecording, busy: false, ...fields })
  }
}

function abort(s, error = '') {
  if (!s || !s.page) return
  if (s.store) stopAuto(s.page)
  reset(s, { error, hint: error ? '' : '已取消录音。' })
  if (s.path) unlink(s.path)
  if (s.bus && s.bus.active === s && s.stage !== 'stopping') {
    try { s.manager.stop() } catch (_) {
      // 启动中 stop 可能失败；保留占位，迟到的 onStart 再次停止。
    }
  }
}

function cleanRecorder(page) {
  stopListening(page)
  abort(page.voiceSession)
  if (page.pendingFile && page.pendingFile.recorded) {
    discardRecording(page)
    page.setData({ fileChoice: null })
  }
}

// 系统打断时尽力封口，不自动续录。后台回执只允许写入开始时
// 已绑定的私有目录，不能使用新会话或发起请求。若进程被直接终止，保留上次完整清单。
function interrupt(s, detach = false) {
  if (!s || !s.page) return
  if (!s.store || !['running', 'pausing', 'paused', 'resuming', 'stopping'].includes(s.stage)) {
    return abort(s, '录音被打断，已取消，请重新录制。')
  }
  const stopping = s.stage === 'stopping'
  stopAuto(s.page)
  s.interrupted = true
  s.stage = 'stopping'
  if (detach) {
    s.seal = true
    reset(s, {})
  } else stage(s, 'stopping')
  if (!stopping) {
    try { s.manager.stop() } catch (_) { abort(s, unavailable) }
  }
}

function hideRecorder(page) {
  stopListening(page)
  const s = page.voiceSession
  // 只延续已在前台实际启动的本次录音。等待授权、暂停或正在结束都不等于允许后台开麦。
  if (s && s.background && (s.stage === 'running' || (s.continuing && s.stage === 'starting'))) {
    s.continuing = true
    page.meetingHidden = true
    clearInterval(s.timer)
    return
  }
  if (s && s.store) interrupt(s, true)
  else cleanRecorder(page)
}

// 普通写入等待 busy 解除后才刷新；持续录音没有请求在途，若沿用该分支会一直遮住停止键。
// 保持页面版本和单例占位不变，先轮换凭据。失效由 api.refresh 统一 leave 并关闭麦克风。
async function showRecorder(page) {
  const rev = page.revision
  if (!page.meetingRefresh) page.meetingRefresh = page.api.refresh()
  const request = page.meetingRefresh
  try { await request } catch (_) { return }
  finally { if (page.meetingRefresh === request) page.meetingRefresh = null }
  if (rev !== page.revision || page.hiddenPage || !page.data.covered || !page.data.signedIn) return
  page.meetingHidden = false
  const s = page.voiceSession
  if (!s || !s.continuing) return page.reload(page.data.error || page.data.hint, !!page.data.error)
  s.continuing = false
  page.setData({ covered: false })
  if (s.stage === 'running') {
    updateTime(s)
    s.timer = setInterval(() => updateTime(s), 1000)
  }
}

function stage(s, value) {
  if (!current(s)) return
  s.stage = value
  s.page.setData({ recording: value })
}

function updateTime(s) {
  if (!current(s)) return
  const elapsed = s.elapsed + (s.since == null ? 0 : Date.now() - s.since)
  s.page.setData({ recordTime: clock(Math.min(limit, Math.max(0, elapsed))) })
}

function sealPart(s, path, size, duration) {
  const store = s.store
  let roll
  try {
    check(typeof path === 'string' && path && Number.isSafeInteger(size) && size > 44 &&
      size <= 10485760 && Number.isFinite(duration) && duration > 0,
    '本段录音不完整，先前已保存的分段仍可恢复。')
    const bytes = store.fs.readFileSync(path, undefined, 0, 44)
    check(local.wavHeader(bytes, size), '本段不是可用的 PCM WAV，先前已保存的分段仍可恢复。')
    // 标准 WAV 按真实帧数计时，不能用录音器的近似毫秒数放行超长录音或丢弃有效片段。
    const header = new DataView(bytes)
    let ms = Math.round(duration)
    if (header.getUint32(36) === 0x64617461) {
      const length = header.getUint32(40, true)
      check(length > 0 && length % 2 === 0 && length + 44 <= size, '本段音频帧不完整，请重录本段。')
      ms = Math.ceil(length / 32)
    }
    check(ms > 0 && ms <= limit, '本段时长无效或超过 5 分钟，请重录本段。')
    roll = !s.interrupted && (s.next || (s.stage === 'running' && ms >= segmentLimit - 1500))
    local.append(store, path, size, ms)
  } catch (error) {
    if (current(s)) stopAuto(s.page)
    if (current(s)) reset(s, { error: errorText(error), longDraft: local.restore(s.page.api) })
    return
  } finally { unlink(path) }
  if (!current(s)) return
  const longDraft = local.project(store)
  const page = s.page
  if (roll && longDraft.parts.length < local.maxParts) {
    s.page.setData({ longDraft, recordTime: '00:00' })
    s.elapsed = 0
    s.next = false
    stage(s, 'permission')
    begin(s)
    // 先启动下一段，自动上传不能阻塞麦克风换段；队列只读已落盘的不可变段。
    if (current(s)) pump(page, s)
    return
  }
  reset(s, { longDraft, hint: s.interrupted ? '录音中断，本段已保存。请手动继续。' :
    '已在本机保存 ' + longDraft.parts.length + ' 段，请核对后上传。' })
  if (!s.interrupted) pump(page, s, true)
}

function stopped(s, result) {
  const { tempFilePath: path, fileSize: size, duration } = result || {}
  if (s && s.store && (current(s) || s.seal)) {
    clearInterval(s.timer)
    return sealPart(s, path, size, duration)
  }
  if (!s || !current(s)) return unlink(path)
  clearInterval(s.timer)
  s.path = path
  const bad = () => abort(s, '录音不可用，请重新录制或选择 PCM WAV 文件。')
  if (!['running', 'pausing', 'paused', 'resuming', 'stopping'].includes(s.stage) ||
      typeof path !== 'string' || !path || !Number.isSafeInteger(size) || size <= 44 ||
      size > 10 * 1024 * 1024 || !Number.isFinite(duration) || duration <= 0) return bad()
  stage(s, 'checking')
  try {
    wx.getFileSystemManager().readFile({
      filePath: path, position: 0, length: 44, fail: bad,
      success: result => {
        if (!current(s)) return
        if (!local.wavHeader(result && result.data, size)) return bad()
        const name = '会议录音-' + Date.now() + '.wav'
        s.page.pendingFile = { path, size, name, purpose: 'audio', recorded: true, duration: clock(duration) }
        reset(s, { fileChoice: { name, size, audio: true, progress: 0, duration: clock(duration) },
          hint: '录音已结束，尚未上传。上传后可从文件列表创建会议。' })
      }
    })
  } catch (_) { bad() }
}

function bind(manager) {
  if (managers.has(manager)) return managers.get(manager)
  const bus = { active: null }
  const running = () => {
    const s = bus.active
    if (!s) return
    if (!current(s)) {
      try { manager.stop() } catch (_) {}
      return
    }
    if (!['starting', 'resuming'].includes(s.stage)) return
    stage(s, 'running')
    s.since = Date.now()
    if (!s.continuing) s.timer = setInterval(() => updateTime(s), 1000)
  }
  manager.onStart(running)
  manager.onResume(running)
  manager.onPause(() => {
    const s = bus.active
    if (!s || !current(s) || s.stage === 'stopping') return
    if (s.stage !== 'pausing') return interrupt(s)
    clearInterval(s.timer)
    s.elapsed += Date.now() - s.since
    s.since = null
    updateTime(s)
    stage(s, 'paused')
  })
  manager.onInterruptionBegin(() => interrupt(bus.active))
  manager.onError(() => {
    const s = bus.active
    bus.active = null
    abort(s, unavailable)
  })
  manager.onStop(result => {
    const s = bus.active
    if (!s) return
    bus.active = null
    stopped(s, result)
  })
  managers.set(manager, bus)
  return bus
}

function begin(s) {
  if (!current(s) || s.stage !== 'permission') return
  try {
    const manager = wx.getRecorderManager()
    const bus = bind(manager)
    if (bus.active) return abort(s, '上一段录音正在结束，请稍后再试。')
    s.manager = manager
    s.bus = bus
    bus.active = s
    stage(s, 'starting')
    // 16 kHz × 单声道 × 16 bit，5 分钟约 9.16 MiB，留足 WAV 头空间。
    manager.start({ duration: s.store ? segmentLimit : limit, sampleRate: 16000,
      numberOfChannels: 1, format: 'wav', encodeBitRate: 48000 })
  } catch (_) {
    if (s.bus && s.bus.active === s) s.bus.active = null
    abort(s, unavailable)
  }
}

function control(page, from, next, action) {
  const s = page.voiceSession
  if (!s || !current(s) || !from.includes(s.stage)) return
  stage(s, next)
  try { s.manager[action]() } catch (_) {
    if (action === 'stop') s.stage = 'failed'
    abort(s, unavailable)
  }
}

async function start(page, segmented, background = false) {
  if (!ready(page) || page.data.detail !== 'fileManager' || (!segmented && !page.data.view) ||
      page.pendingFile || page.data.taskDraft || page.voiceSession) return
  stopListening(page)
  const s = { page, rev: page.revision, stage: 'permission', elapsed: 0, background }
  page.voiceSession = s
  page.setData({ ...emptyRecording, segmented, backgroundMeeting: background,
    busy: true, recording: s.stage, hint: '', error: '' })
  try {
    if (segmented) {
      check(!page.data.longOrder && !page.longImportJob && !page.longUpload, '请先结束当前录音操作。')
      const store = local.load(page.api)
      const view = page.data.longDraft
      check(!store.data.task && store.data.parts.length < local.maxParts &&
        (view ? !view.broken && !view.missing && view.version === store.version : !store.version),
      '本机草稿已变化或达到分段上限，请刷新核对。')
      s.store = store
      if (!store.data.key) store.data.key = await page.api.operationKey()
      if (!current(s)) return
    }
    wx.authorize({ scope: 'scope.record', success: () => begin(s),
      fail: () => abort(s, '未获得麦克风权限，请在微信小程序设置中允许录音后重试。') })
  } catch (error) { abort(s, segmented ? errorText(error) : unavailable) }
}

const recorderHandlers = {
  startRecording() { return start(this, false) },
  startLongMeeting() { return start(this, true) },
  startBackgroundMeeting() {
    if (!ready(this) || this.data.detail !== 'fileManager' || this.pendingFile || this.data.taskDraft) return
    const view = this.data.longDraft
    return confirm(this, '允许本次长会议后台录音？',
      '请先取得参会人同意。切换应用或锁屏后将尝试继续录音并分段保存到本机，后台不上传，前台自动上传须另行确认。微信或系统可能暂停、终止录音，未保存部分可能丢失。返回本页可随时结束。',
      () => { if (this.data.longDraft === view) return start(this, true, true) })
  },
  splitRecording() {
    const s = this.voiceSession
    if (!s || !s.store || !current(s) || s.stage !== 'running') return
    s.next = true
    control(this, ['running'], 'stopping', 'stop')
  },
  pauseRecording() { control(this, ['running'], 'pausing', 'pause') },
  resumeRecording() { control(this, ['paused'], 'resuming', 'resume') },
  finishRecording() { control(this, ['running', 'paused'], 'stopping', 'stop') },
  cancelRecording() { abort(this.voiceSession) },
  confirmRecordingExit() {
    const s = this.voiceSession
    if (!s || !current(s) || s.prompt) return
    s.prompt = true
    wx.showModal({ title: '放弃本次录音？', content: '返回将停止录音并清除本次录音文件。',
      confirmText: '放弃录音', cancelText: '留在此页',
      fail: () => { s.prompt = false },
      success: result => {
        s.prompt = false
        if (!result.confirm || !current(s)) return
        abort(s)
        return this.back()
      }
    })
  }
}

module.exports = { recorderHandlers, emptyRecording, cleanRecorder, hideRecorder, showRecorder, discardRecording }
