const { ready, confirm, check } = require('./op-guard')
const { discardRecording } = require('./meeting-recorder')
const { upload } = require('./file-ops')
const { previewSingle } = require('./chat-voice-preview')
const store = require('./single-recording-store')

// 页面只接收用于展示的时长和状态。恢复不把持久副本放进 pendingFile，
// 避免取消选择、隐藏页面、重启录音等临时文件清理路径误删草稿。
const snapshots = new WeakMap()
const read = api => store.load(api, wx.env.USER_DATA_PATH)
function publish(page, local, restored = false) {
  const { meta, dir, broken } = local
  snapshots.set(page, { api: page.api, generation: page.api.meetingGeneration(), owner: dir.owner,
    version: meta?.version || dir.version, key: meta?.key, at: meta?.at, broken })
  if (broken) return { broken: true }
  return meta ? { seconds: Math.ceil((meta.size - 44) / 32000), restored, started: !!meta.id } : null
}

function readSingleDraft(page) {
  snapshots.delete(page)
  if (!wx.env?.USER_DATA_PATH || !page.api?.meetingScope) return null
  try { return publish(page, read(page.api)) } catch (_) { return null }
}

function available(p) {
  const d = p.data
  return d.detail === 'fileManager' && [1, 4].includes(d.tab) && d.signedIn && !p.hiddenPage && !d.covered &&
    !p.resumePending && !p.voiceSession && !d.recording && !d.longOrder && !p.longUpload &&
    !p.longImportJob && !d.taskDraft
}

function capture(p) {
  const snapshot = snapshots.get(p)
  const { revision, api } = p
  return () => {
    check(snapshot && snapshot.api === api && api === p.api && snapshot.generation === api.meetingGeneration() &&
      available(p) && revision === p.revision, store.changed)
    const local = read(api)
    check(local.dir.owner === snapshot.owner && local.dir.version === snapshot.version &&
      local.meta?.key === snapshot.key && local.meta?.at === snapshot.at && local.broken === snapshot.broken, store.changed)
    return local
  }
}

function canUse(p) {
  return ready(p) && available(p) && !p.pendingFile && p.data.singleDraft && !p.data.singleDraft.broken
}

async function send(p, guard) {
  const rev = p.revision
  let saved = false
  await p.perform(async () => {
    const { dir, meta } = guard()
    check(meta && !p.pendingFile && p.data.singleDraft?.restored, store.changed)
    const file = { path: dir.audio, size: meta.size, name: '单段会议-' + meta.at + '.wav', purpose: 'audio',
      id: meta.id, key: meta.key + '-upload-' + meta.attempt, finish: meta.key + '-confirm-' + meta.attempt }
    // 占位和确认分别复用固定键。只有服务明确报告过期才允许下次确认换键。
    function persist(id, attempt) {
      const current = guard()
      const next = store.commit(current.dir, { ...current.meta, id, attempt })
      p.setData({ singleDraft: publish(p, { dir: current.dir, meta: next }, true) })
      guard = capture(p)
    }
    await upload(p, file, () => guard(), {
      slot: id => persist(id, meta.attempt),
      expired: () => persist('', meta.attempt + 1),
      progress: progress => p.setData({ singleDraft: { ...p.data.singleDraft, progress } })
    })
    store.erase(guard().dir)
    saved = true
    return { singleDraft: null, number: 1 }
  })
  if (saved && rev === p.revision && available(p)) await p.reload('单段已上传，已清除本机草稿。可从文件列表创建会议。')
}

const singleHandlers = {
  saveSingleDraft() {
    const file = this.pendingFile
    if (!ready(this) || !available(this) || this.data.singleDraft || !file?.recorded || file.purpose !== 'audio') return
    if (!snapshots.has(this)) return this.setData({ error: '无法使用本机草稿，请检查微信存储空间。' })
    if (file.key || file.id) return this.setData({ error: '已尝试上传，请留在本页续传并核对原上传。' })
    const guard = capture(this)
    return confirm(this, '保留本机单段录音？', '草稿仅限当前账号恢复，有效期 24 小时。不会自动上传。', () =>
      this.perform(async () => {
        const key = await this.api.operationKey()
        const { dir } = guard()
        check(file === this.pendingFile && !file.key && !file.id, store.changed)
        const meta = store.save(dir, file, key)
        discardRecording(this)
        return { singleDraft: publish(this, { dir, meta }),
          fileChoice: null, hint: '已保存在本机，恢复后可试听或确认上传。' }
      }))
  },
  restoreSingleDraft() {
    if (!canUse(this)) return
    try {
      this.setData({ singleDraft: publish(this, capture(this)(), true), error: '', hint: '已恢复本机单段，尚未上传。' })
    } catch (_) { this.setData({ singleDraft: readSingleDraft(this), error: store.changed }) }
  },
  previewSingleDraft() {
    if (!canUse(this) || !this.data.singleDraft.restored) return
    const guard = capture(this)
    try { previewSingle(this, guard().dir.audio, guard) } catch (_) { this.setData({ error: store.changed }) }
  },
  clearSingleDraft() {
    if (!ready(this) || !available(this) || !this.data.singleDraft) return
    const guard = capture(this)
    return confirm(this, '清除本机单段草稿？', '此操作不可恢复。已上传的文件不受影响。', () =>
      this.perform(async () => {
        store.erase(guard().dir)
        return { singleDraft: readSingleDraft(this), hint: '已清除本机单段草稿。' }
      }))
  },
  uploadSingleDraft() {
    if (!canUse(this) || !this.data.singleDraft.restored) return
    const guard = capture(this)
    return confirm(this, '确认上传单段录音？', '只上传原音，就绪后清除本机草稿。不会自动创建会议。', () => send(this, guard))
  }
}
module.exports = { singleHandlers, readSingleDraft }
