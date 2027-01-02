// 普通选择只存在于本页。明确启用的长会议另由私有草稿管理路径、幂等键和已确认段。
const { ready, rowOf, field, confirm, change, valid, check } = require('./op-guard')
const { recorderHandlers, discardRecording } = require('./meeting-recorder')
const { longHandlers } = require('./long-meeting')
const { importFormat } = require('./knowledge-import')
const { copyHandlers, savedCopies, name: copyName } = require('./file-download')
const maxSize = 10 * 1024 * 1024
const states = { ready: '可使用', uploading: '待完成', deleting: '清理中', deleted: '已删除', expired: '已过期', expiry_cleanup: '到期清理中' }
function describe(file) {
  return { name: file.name, size: file.size, audio: file.purpose === 'audio', progress: file.progress || 0,
    duration: file.duration || '' }
}

async function readFiles(page, number) {
  const files = await page.api.get('/files?offset=' + (number - 1) * 8 + '&limit=9')
  check(Array.isArray(files) && files.length <= 9)
  const copies = savedCopies(page.api)
  const rows = files.slice(0, 8).map(f => {
    check(valid(f.id) && typeof f.name === 'string' && f.name.trim() &&
      Number.isSafeInteger(f.size_bytes) && f.size_bytes > 0)
    return { id: f.id, name: f.name, size: f.size_bytes, status: states[f.state] || '待核对',
      downloadable: f.state === 'ready' && f.size_bytes <= maxSize, saved: copies.has(copyName(f)),
      format: importFormat(f), audio: f.state === 'ready' && f.purpose === 'audio',
      removable: ['uploading', 'ready'].includes(f.state) }
  })
  const pending = page.pendingFile
  return { fileChoice: pending ? describe(pending) : null, view: { rows, pages: number + (files.length > 8 ? 1 : 0) } }
}

async function upload(page, file, guard, segment) {
  const api = page.api
  if (!file.key) file.key = await api.operationKey()
  guard()
  if (!file.finish) file.finish = await api.operationKey()
  guard()
  if (!file.id) {
    const slot = await api.business('/files/uploads', 'POST',
      { name: file.name, purpose: file.purpose, size_bytes: file.size }, file.key)
    check(valid(slot.id) && slot.size_bytes === file.size && slot.state === 'uploading')
    guard()
    file.id = slot.id
    if (segment) segment.slot(file.id)
  }
  guard()
  const path = '/files/' + file.id
  const state = await api.get(path + '/upload')
  check(state.id === file.id && state.size_bytes === file.size)
  if (segment && ['expired', 'expiry_cleanup'].includes(state.state)) {
    guard()
    segment.expired()
    check(false, '该段上传已过期，已保留本机原音。请重新确认上传，旧占用将在清理后释放。')
  }
  const size = state.chunk_bytes
  check(['uploading', 'ready'].includes(state.state) && size === 1048576 && Array.isArray(state.uploaded_chunks),
    '此上传已失效，请重新选择文件。')
  const count = Math.ceil(file.size / size)
  const received = new Set(state.uploaded_chunks)
  check(received.size === state.uploaded_chunks.length &&
    [...received].every(i => Number.isInteger(i) && i >= 0 && i < count))
  // 不能只看 ready 或最大编号：断点可能不连续，末片也可能只有一个字节。
  let total = state.uploaded_chunks.reduce((n, i) => n + Math.min(size, file.size - i * size), 0)
  check(total === state.received_bytes)
  if (state.state === 'ready') {
    check(total === file.size)
    return
  }
  for (let i = 0; i < count; i++) {
    if (received.has(i)) continue
    guard()
    const length = Math.min(size, file.size - i * size)
    const bytes = await new Promise((resolve, reject) => wx.getFileSystemManager().readFile({
      filePath: file.path, position: i * size, length, success: r => resolve(r.data), fail: reject
    }))
    guard()
    check(bytes instanceof ArrayBuffer && bytes.byteLength === length, '无法读取完整分片，请检查文件。')
    const ack = await api.business(path + '/chunks/' + i, 'PUT', bytes)
    guard()
    total += length
    check(ack.index === i && ack.received_bytes === total)
    file.progress = Math.floor(ack.received_bytes * 100 / file.size)
    if (segment) segment.progress(file.progress)
    else page.setData({ fileChoice: describe(file) })
  }
  guard()
  const saved = await api.business(path + '/confirm', 'POST', undefined, file.finish)
  check(saved.id === file.id && saved.size_bytes === file.size && saved.state === 'ready')
}

const fileHandlers = {
  ...copyHandlers,
  ...recorderHandlers,
  ...longHandlers(upload),
  pickDocument(e) {
    if (!ready(this) || this.data.detail !== 'fileManager' || this.pendingFile) return
    const purpose = field(e).purpose
    if (!['audio', 'document'].includes(purpose)) return
    return this.perform(async () => {
      const rev = this.revision
      const file = await new Promise(resolve => wx.chooseMessageFile({
        count: 1, type: 'file', success: r => resolve(r.tempFiles[0]), fail: () => resolve(null)
      }))
      if (rev !== this.revision || !file) return
      check(file.path && file.name && file.name.length <= 255 && Number.isInteger(file.size) &&
        file.size > 0 && file.size <= maxSize, '请选择不超过 10 MiB 的非空文件。')
      this.pendingFile = { path: file.path, name: file.name, size: file.size, purpose }
      return { fileChoice: describe(this.pendingFile) }
    })
  },
  clearDocument() {
    if (!ready(this)) return
    discardRecording(this)
    this.pendingFile = null
    return this.reload('已取消本地选择。已申请的上传可在列表中清理。')
  },
  uploadDocument() {
    const file = this.pendingFile
    if (!file || !ready(this) || this.data.detail !== 'fileManager') return
    return change(this, async guard => {
      await upload(this, file, guard)
      guard()
      discardRecording(this)
      this.pendingFile = null
      this.setData({ number: 1 })
    }, '文件上传已确认。')
  },
  removeDocument(e) {
    const row = rowOf(this, e)
    if (this.data.detail !== 'fileManager' || !row || !row.removable) return
    return confirm(this, '删除文件', '删除「' + row.name + '」后将无法访问，关联来源可能失效。容量在后台清理后释放。', () =>
      change(this, async guard => {
        const key = await this.api.operationKey()
        guard()
        const result = await this.api.business('/files/' + row.id, 'DELETE', undefined, key)
        guard()
        check(result.id === row.id && ['deleted', 'deleting'].includes(result.state))
        if (this.pendingFile && row.id === this.pendingFile.id) {
          discardRecording(this)
          this.pendingFile = null
        }
      }, '已申请清理。'))
  }
}
module.exports = { readFiles, fileHandlers, upload }
