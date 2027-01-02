// 分片仍由文件页统一发送。自动和手动共用同一清单、占位键、确认键及服务端已收分片，
// 不从本地百分比推算断点。仅明确过期的占位递增 attempt，断网或迟到回执不得换键。
const local = require('./meeting-store')
const { valid, check } = require('./op-guard')
const { errorText } = require('../../api')

async function transfer(page, upload, s, guard, save) {
  const { parts, key } = s.data
  for (const [index, part] of parts.entries()) {
    if (part.done) continue
    guard()
    check(s.fs.statSync(local.partPath(s, index)).size === part.size, '本机原音不完整，请核对。')
    const n = index + 1
    const suffix = part.attempt ? n + '-' + part.attempt : String(n)
    const file = { id: part.id, path: local.partPath(s, index), size: part.size, purpose: 'audio',
      name: '长会议-' + key.slice(0, 8) + '-' + String(n).padStart(2, '0') + '.wav',
      key: key + '-upload-' + suffix, finish: key + '-confirm-' + suffix }
    const progress = percent => page.setData({ longProgress: '正在上传第 ' + n + ' 段 · ' + percent + '%' })
    progress(0)
    await upload(page, file, guard, {
      slot(id) {
        check(!parts.some(other => other.id === id), '上传编号重复，请核对。')
        part.id = id
        save()
      },
      // 旧操作号只会回放已过期的占位。仅在明确过期后换号，断网或未知回执沿用原键。
      expired() {
        part.id = ''
        part.attempt = (part.attempt || 0) + 1
        save()
      },
      progress
    })
    guard()
    check(valid(file.id) && part.id === file.id)
    part.done = true
    save()
  }
}

// 授权只属于本次前台录音对象，绝不写入恢复清单。停传使所有在途请求失去后续
// 写权限；服务器若已收下该片，下一次按原占位重新核对。清理尾段时才释放本模块的忙锁。
function stopAuto(p, message = '') {
  p.autoPrompt = null
  const job = p.longUpload
  if (!job) return
  p.longUpload = null
  p.setData({ longAuto: false, longProgress: '', ...(job.tail ? { busy: false } : {}),
    ...(message ? { hint: message } : {}) })
}

function foreground(p, s) {
  return p.voiceSession === s && s && s.store && s.rev === p.revision && p.data.detail === 'fileManager' &&
    !p.hiddenPage && !p.resumePending && !p.data.covered && p.data.signedIn
}

// 录音器同步封口与上传回执共享一个 store，不重新载入覆盖新段。循环中途可以追加，
// 无论最后一段在回执前还是回执后完成，始终只有一个消费者，结束后也不触发建会。
function pump(p, session, tail = false) {
  const job = p.longUpload
  if (!job || job.session !== session) return
  if (!job.sameSession()) return stopAuto(p)
  const store = session.store
  if (tail) {
    job.tail = true
    p.setData({ busy: true })
  }
  if (job.running) return job.running
  const active = () => p.longUpload === job && job.api === p.api && session.rev === p.revision &&
    p.data.signedIn && p.data.detail === 'fileManager' && !p.hiddenPage && !p.data.covered &&
    !p.resumePending && (job.tail || p.voiceSession === session)
  const guard = () => check(active() && job.sameSession(), '自动上传已停止。')
  const save = () => {
    guard()
    try { local.commit(store) } catch (error) {
      // 不能让失败的占位或完成标记随下一段封口一起写回。
      store.data = local.load(job.api).data
      throw error
    }
    p.setData({ longDraft: local.project(store) })
  }
  job.running = transfer(p, job.upload, store, guard, save).then(() => {
    if (!active()) return
    if (!job.sameSession()) return stopAuto(p)
    job.running = null
    if (store.data.parts.some(part => !part.done)) return pump(p, session)
    if (job.tail) stopAuto(p, '分段已上传，请核对后单独确认创建会议。')
    else p.setData({ longProgress: '' })
  }).catch(error => {
    if (!active()) return
    stopAuto(p)
    if (!job.sameSession()) return
    p.setData({ error: errorText(error) + ' 自动上传已停止，请在前台确认续传。' })
  })
  return job.running
}

function toggleAuto(p, upload) {
  if (p.longUpload) return stopAuto(p, '已停止自动上传，已保存的分段可在前台续传。')
  const s = p.voiceSession
  if (!foreground(p, s) || !['running', 'paused'].includes(s.stage) || p.autoPrompt || s.prompt) return
  const sameSession = local.sessionGuard(p)
  const token = {}
  p.autoPrompt = token
  const finish = result => {
    if (p.autoPrompt !== token) return
    p.autoPrompt = null
    if (!result || result.confirm !== true || !sameSession() || !foreground(p, s) ||
        !['running', 'paused'].includes(s.stage) || s.store.owner !== JSON.stringify(p.api.meetingScope())) return
    p.longUpload = { session: s, api: p.api, upload, sameSession }
    p.setData({ longAuto: true, error: '', hint: '' })
    return pump(p, s)
  }
  wx.showModal({ title: '开启本次自动上传？',
    content: '将按顺序上传本草稿中已保存及接下来录完的分段，含尾段。可能使用移动流量并占用当前账号容量。仅在前台上传，转入后台后需重新确认。不会自动建会或转写。',
    confirmText: '开启上传', success: finish, fail: () => finish() })
}

module.exports = { transfer, pump, stopAuto, toggleAuto }
