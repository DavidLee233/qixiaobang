// 只能试听录音器刚交付的本机文件。播放器不进入视图，销毁前先解绑本次身份，
// 避免 stop/destroy 触发的迟到事件覆盖下一次试听或上传。
function stopPreview(page, session) {
  const player = session?.player
  if (!player) return
  session.player = null
  try { player.stop() } catch (_) {}
  try { player.destroy() } catch (_) {}
  page.setData({ voicePreview: false })
}

function preview(page, session, current) {
  if (session.player) return stopPreview(page, session)
  const file = session.host?.pendingFile
  const unavailable = '本机试听不可用，请检查录音或微信音频权限。'
  if (!file?.recorded || typeof file.path !== 'string' || !/^(wxfile:\/\/|https?:\/\/tmp\/|\/(?!\/))/.test(file.path)) {
    return page.setData({ error: unavailable })
  }
  try {
    const player = wx.createInnerAudioContext()
    session.player = player
    const finish = failed => {
      if (session.player !== player || !current()) return
      stopPreview(page, session)
      if (failed) page.setData({ error: unavailable })
    }
    player.onEnded(() => finish(false))
    player.onError(() => finish(true))
    player.onStop?.(() => finish(false))
    player.onPause?.(() => finish(false))
    player.src = file.path
    if (session.player !== player || !current()) return
    page.setData({ voicePreview: true, error: '' })
    player.play()
  } catch (_) {
    stopPreview(page, session)
    if (current()) page.setData({ error: unavailable })
  }
}

// 复用文件页既有的停止、切页和后台回收机制。持久副本不作为临时下载交给播放器删除。
const { stopListening } = require('./meeting-playback')
function previewSingle(page, path, guard) {
  stopListening(page)
  const player = {}
  page.meetingPlayer = player
  const finish = message => {
    if (page.meetingPlayer === player) stopListening(page, message)
  }
  const failed = () => finish('本机录音试听失败，请核对文件。')
  try {
    const audio = player.audio = wx.createInnerAudioContext()
    audio.onEnded(() => finish())
    audio.onError(failed)
    audio.onStop(() => finish())
    audio.onPause(() => finish())
    audio.src = path
    if (page.meetingPlayer !== player) return
    guard()
    page.setData({ listening: { single: true, state: '播放中' }, error: '' })
    audio.play()
  } catch (_) { failed() }
}

module.exports = { preview, stopPreview, previewSingle }
