// 短语音与会议必须经过同一套 RecorderManager 监听和占用锁。不要另挂 onStop：
// 微信回调不含录音编号，旧会话 stop 到达前，共用的录音器会拒绝新录制。
// 仅在独立暂存区适配文件页的录音/分片接口，不改真实页面路由、会议选择或会话。
const { recorderHandlers, cleanRecorder } = require('./meeting-recorder')
const { upload } = require('./file-ops')

function release(host) {
  clearTimeout(host.deadline)
  cleanRecorder(host)
}

function record(page, current, failed, captured) {
  const host = {
    ...recorderHandlers,
    api: page.api,
    get revision() { return page.revision },
    get hiddenPage() { return !current() },
    data: { detail: 'fileManager', view: {}, signedIn: true },
    setData(fields) {
      Object.assign(this.data, fields)
      if (!current()) return
      if (fields.error) return failed(fields.error)
      if (fields.recording === 'running') {
        // 共用录音器按会议上限启动。提前收尾留出微信 stop 延时，回执还要独立
        // 核对 16 kHz 单声道 PCM 字节上限；最终以服务端实际帧数为准。
        this.deadline = setTimeout(() => {
          if (current()) this.finishRecording()
        }, 58000)
      }
      if (fields.recording === 'checking' || fields.recording === 'stopping') clearTimeout(this.deadline)
      if (fields.fileChoice && this.pendingFile && fields.recording === '') {
        const file = this.pendingFile
        if (file.size > 44 + 60000 * 32 || file.size % 2 || file.duration > '01:00') {
          return failed('短语音不能超过 60 秒，请重新录制。')
        }
        file.name = '短语音-' + Date.now() + '.wav'
        return captured(file.duration)
      }
      if (fields.recording) page.setData({ chatVoice: fields.recording })
      if (fields.recordTime) page.setData({ chatVoiceTime: fields.recordTime })
      if (fields.fileChoice) page.setData({ chatVoiceProgress: fields.fileChoice.progress })
    }
  }
  return host
}

async function uploadClip(host, guard) {
  const file = host.pendingFile
  await upload(host, file, guard)
  guard()
  release(host)
  return { kind: 'audio', id: file.id, version: 1 }
}

module.exports = { record, release, uploadClip }
