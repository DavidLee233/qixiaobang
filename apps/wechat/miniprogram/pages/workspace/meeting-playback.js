// 回听只在当前文件页或会议详情前台进行。一个播放实例绑定一段、一次登录和一次页面读取，
// 本机原件始终只读；只有本次受控下载的临时副本随播放器释放，路径不进视图。
const { ready, check, field } = require('./op-guard')
const { errorText, removeMeetingTemp } = require('../../api')
const local = require('./meeting-store')
const checkPeriod = 5000

// 先解除实例绑定再关闭宿主资源。abort、stop、destroy 都可能同步触发旧事件。
function release(p) {
  clearInterval(p.timer)
  clearTimeout(p.deadline)
  try { if (p.network) wx.offNetworkStatusChange(p.network) } catch (_) {}
  try { if (p.cancelCheck) p.cancelCheck() } catch (_) {}
  try { if (p.download) p.download.abort() } catch (_) {}
  try { if (p.audio) p.audio.stop() } catch (_) {}
  try { if (p.audio) p.audio.destroy() } catch (_) {}
  if (p.temp) removeMeetingTemp(p.temp)
}

function stopListening(page, message = '') {
  const p = page.meetingPlayer
  if (!p) return
  page.meetingPlayer = null
  release(p)
  page.setData(message ? { listening: null, error: message } : { listening: null })
}

function active(page, p) {
  if (page.meetingPlayer !== p) return false
  if (p.source && typeof p.source.valid === 'function' && p.source.valid()) return true
  stopListening(page)
  return false
}

// 微信的系统暂停与按钮暂停走同一条释放路径。只保留来源和秒数，恢复时新建实例；
// 旧播放器的 Play、Stop、Error 甚至在再次播放同一段后也不再匹配。
function pauseRemote(page, p) {
  if (!active(page, p)) return
  let seconds
  try { seconds = p.audio.currentTime } catch (_) { /* 系统中断后可能已无法读取进度，仍须清理。 */ }
  const position = Number.isFinite(seconds) && seconds > 0 ? seconds : 0
  page.meetingPlayer = { source: p.source, position }
  release(p)
  page.setData({ listening: { number: p.source.index + 1, remote: true, state: '已暂停' } })
}

async function recheck(page, p) {
  if (!active(page, p)) return false
  // 以播放时钟为准，不因慢响应把下一次检查向后推。上一轮悬挂超过一个周期
  // 就停止，避免堆积请求；恢复前尚无播放定时器，也需要独立的超时保护。
  const timeout = () => {
    if (active(page, p)) stopListening(page, '回听授权超时，请检查网络后重试。')
  }
  if (p.checking) {
    timeout()
    return false
  }
  p.checking = true
  p.deadline = setTimeout(timeout, checkPeriod)
  try {
    await page.api.authorizeMeetingAudio(p.source, p)
    return active(page, p)
  } catch (err) {
    if (active(page, p)) stopListening(page, errorText(err))
    return false
  } finally {
    clearTimeout(p.deadline)
    p.checking = false
  }
}

function listen(page, event, remote) {
  const view = page.data.longDraft
  if (!ready(page) || page.data.detail !== 'fileManager' || page.pendingFile ||
      page.data.taskDraft || page.voiceSession || !view || view.broken) return
  const index = Number(field(event).index)
  if (!Number.isInteger(index) || !view.parts[index]) return
  return play(page, index, remote, '')
}

// 详情提供当前任务和从零开始的原音序号，不能以外部文件号或本机草稿替换任务来源。
function playMeetingSegment(page, taskId, index) {
  const d = page.data
  if (!ready(page) || page.voiceSession || d.tab !== 1 || d.detail !== 'item' || !d.view ||
      !taskId || taskId !== d.itemId || !d.view.item || d.view.item.id !== taskId ||
      !Number.isInteger(index) || index < 0 || index >= local.maxParts) return
  return play(page, index, true, taskId)
}

function sourceOf(page, index, remote, taskId) {
  const { api, revision } = page
  const generation = api.meetingGeneration()
  const { longDraft, view } = page.data
  const version = taskId ? view.item.version : longDraft.version
  const valid = () => {
    const d = page.data
    if (!generation || page.api !== api || api.meetingGeneration() !== generation ||
        page.revision !== revision || !d.signedIn || page.hiddenPage || d.covered) return false
    if (!taskId) return d.detail === 'fileManager' && d.longDraft === longDraft && longDraft.version === version
    const item = d.view && d.view.item
    return d.tab === 1 && d.detail === 'item' && d.itemId === taskId && item &&
      item.id === taskId && item.version === version && item.audioIndex === index
  }
  return { index, remote, detailId: taskId, taskId, fileId: '', valid }
}

async function play(page, index, remote, taskId, resume) {
  stopListening(page)
  const source = sourceOf(page, index, remote, taskId)
  const p = { source, current: () => page.meetingPlayer === p && source.valid() }
  page.meetingPlayer = p
  if (!active(page, p)) return
  const update = state => {
    if (active(page, p)) page.setData({ listening: { number: index + 1, remote, state } })
  }
  const fail = () => {
    if (active(page, p)) stopListening(page, '回听失败，请检查录音文件及微信音频支持。')
  }
  try {
    page.setData({ error: '', hint: '' })
    update(resume ? '验证中' : remote ? '下载中' : '准备中')
    let path
    if (!taskId) {
      const store = local.load(page.api)
      const { parts, task } = store.data
      const part = parts[index]
      check(page.data.longDraft.version === store.version && part, '录音已变化，请刷新核对。')
      if (remote) check(part.done && (!task || task.id), '请先核对上传或建会结果。')
      source.taskId = task ? task.id : ''
      source.fileId = part.id
      source.size = part.size
      if (!remote) path = local.partPath(store, index)
    }
    if (remote) {
      // 只有能成对注册和解绑时才监听断网；缺少任一能力时仍由定时复核处理失联。
      if (typeof wx.onNetworkStatusChange === 'function' && typeof wx.offNetworkStatusChange === 'function') {
        p.network = status => {
          if (status.isConnected === false && active(page, p)) stopListening(page, '网络已断开，回听已停止。')
        }
        wx.onNetworkStatusChange(p.network)
      }
      if (resume) {
        const previous = resume.source
        check(previous.taskId === source.taskId && previous.fileId === source.fileId &&
          previous.size === source.size, '录音已变化，请刷新核对。')
        if (!await recheck(page, p) || !active(page, p)) return
        update('下载中')
      }
      path = await page.api.meetingAudio(source.fileId, source.taskId, index, p)
      if (!active(page, p)) return removeMeetingTemp(path)
      p.temp = path
    }
    const fs = wx.getFileSystemManager()
    const size = fs.statSync(path).size
    check(Number.isSafeInteger(size) && size > 44 && size <= 10485760 && (!source.size || size === source.size),
      '原音长度不符，请核对分段。')
    // 历史会议可能来自其他端，采样率不一定是微信的 16 kHz；后端已经核验完整 PCM。
    const bytes = fs.readFileSync(path, undefined, 0, 44)
    check(local.wavHeader(bytes, size, !!taskId), '原音不完整或格式不符，请核对分段。')
    const audio = p.audio = wx.createInnerAudioContext()
    audio.autoplay = false
    audio.loop = false
    // startTime 与 currentTime 均以秒计，设置在 src 之前，避免先从头出声再跳转。
    if (resume) audio.startTime = resume.position
    audio.onError(fail)
    audio.onEnded(() => { if (active(page, p)) stopListening(page) })
    audio.onStop(() => { if (active(page, p)) stopListening(page) })
    audio.onPlay(() => {
      if (!active(page, p)) return
      if (remote && p.timer === undefined) p.timer = setInterval(() => recheck(page, p), checkPeriod)
      update('播放中')
    })
    audio.onPause(() => remote ? pauseRemote(page, p) : update('已暂停'))
    audio.src = path
    if (active(page, p)) audio.play()
  } catch (err) {
    if (active(page, p)) stopListening(page, err instanceof TypeError ? '当前微信环境无法回听。' : errorText(err))
  }
}

const playbackHandlers = {
  playSavedMeeting(event) { return listen(this, event, false) },
  playUploadedMeeting(event) { return listen(this, event, true) },
  stopMeetingAudio() { stopListening(this) },
  toggleMeetingAudio() {
    const p = this.meetingPlayer
    if (!p || !active(this, p) || !ready(this) || !this.data.listening) return
    try {
      const { remote, index, detailId } = p.source
      if (this.data.listening.state === '播放中') {
        if (remote) return pauseRemote(this, p)
        p.audio.pause()
      } else if (this.data.listening.state === '已暂停') {
        if (remote) return play(this, index, true, detailId, p)
        p.audio.play()
      }
    } catch (_) { stopListening(this, '回听已中断。') }
  }
}

module.exports = { playbackHandlers, stopListening, playMeetingSegment }
