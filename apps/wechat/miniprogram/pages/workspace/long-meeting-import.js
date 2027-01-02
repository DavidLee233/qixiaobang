// 仅从本次微信选择器取得临时文件，不接收页面路径或外部地址。原件不上传、改写或删除。
// 导入沿用录音器的身份目录和清单；只有完整转换后才能试听、续传、建会。
const { ready, check, confirm } = require('./op-guard')
const local = require('./meeting-store')
const { preflight } = require('./long-meeting-format')
const { invalid, limit, pcmSource, decodedSource, render } = require('./long-meeting-audio')
const unsupported = '当前微信无法解码此录音，请改用单声道或双声道 PCM16 WAV。'
const timeout = '处理超过 10 分钟，已停止导入，请改用较短录音。'
const full = '本机保存失败，请检查可用空间后重新导入。'
const unreadable = '无法读取完整录音，请重新选择本机文件。'
const exists = '已有本机长会议，请先核对草稿。'
const extensions = ['wav', 'mp3', 'aac', 'm4a']

function pick() {
  check(typeof wx.chooseMessageFile === 'function', '当前微信不支持选择录音。')
  return new Promise((resolve, reject) => wx.chooseMessageFile({
    type: 'file', count: 1, extension: extensions,
    success: r => resolve(r && Array.isArray(r.tempFiles) && r.tempFiles.length === 1 ? r.tempFiles[0] : {}),
    fail: e => /cancel/i.test(e && e.errMsg) ? resolve(null) : reject(new Error())
  })).catch(() => check(false, unreadable))
}

async function source(file, store, job) {
  const { size, path, name } = file
  const ext = typeof name === 'string' && name.includes('.') && name.split('.').pop().toLowerCase()
  check(extensions.includes(ext) && typeof path === 'string' &&
    /^(?:wxfile|https?):\/\/tmp(?:\/|_)[^?#\\%]+$/.test(path) && !path.includes('..'), invalid)
  check(Number.isSafeInteger(size) && size > 0, invalid)
  check(size <= 100 * 1024 * 1024, limit)
  try { check(store.fs.statSync(path).size === size) } catch (_) { check(false, unreadable) }
  const read = (pos, length) => {
    check(pos >= 0 && length > 0 && pos + length <= size, invalid)
    let data
    try { data = store.fs.readFileSync(path, undefined, pos, length) } catch (_) { check(false, unreadable) }
    check(data instanceof ArrayBuffer && data.byteLength === length, unreadable)
    return data
  }
  if (ext === 'wav') return pcmSource(read, size)
  check(typeof wx.createWebAudioContext === 'function', unsupported)
  const bytes = read(0, size)
  const meta = preflight(bytes, ext)
  job.guard()
  let audio
  try {
    const ctx = job.ctx = wx.createWebAudioContext()
    audio = await job.wait(new Promise((resolve, reject) => {
      const result = ctx.decodeAudioData(bytes, resolve, reject)
      if (result && typeof result.then === 'function') result.then(resolve, reject)
    }))
  } catch (_) {
    job.guard()
    check(false, unsupported)
  }
  job.guard()
  check(audio && typeof audio.getChannelData === 'function', unsupported)
  return decodedSource(audio, meta.seconds)
}

// 临时文件与正式段同目录，逐段校验落盘长度；最终同步区间再次确认无旧草稿。
// 取消、写满或清单提交失败只回滚本任务取得的路径，不能覆盖并发出现的录音。
async function convert(p, store, input, job) {
  const { fs, path, data } = store
  data.key = await job.wait(p.api.operationKey())
  job.guard()
  check(typeof data.key === 'string' && /^[a-f0-9]{64}$/.test(data.key), full)
  const owned = []
  let publishing = false
  try {
    await render(input, job.guard, (bytes, ms) => {
      job.guard()
      const index = data.parts.length
      check(index < local.maxParts && local.wavHeader(bytes.slice(0, 44), bytes.byteLength), invalid)
      const temp = path + '/import-' + data.key + '-' + index + '.tmp'
      owned.push(temp)
      try {
        fs.writeFileSync(temp, bytes)
        check(fs.statSync(temp).size === bytes.byteLength)
      } catch (_) { check(false, full) }
      data.parts.push({ id: '', ms, size: bytes.byteLength, done: false })
      p.setData({ longImport: '已转换 ' + data.parts.length + ' 段，请保持前台…' })
    })
    job.guard()
    check(!local.restore(p.api), exists)
    publishing = true
    for (let i = 0; i < owned.length; i++) {
      const final = local.partPath(store, i)
      fs.renameSync(owned[i], final)
      owned[i] = final
    }
    job.guard()
    local.commit(store)
  } catch (error) {
    if (publishing) owned.push(path + '/next.tmp')
    for (const file of owned) {
      try { fs.unlinkSync(file) } catch (_) {}
    }
    if (publishing) check(false, full)
    throw error
  }
  return { longDraft: local.project(store), hint: '已保存本机草稿，请先试听，确认后再上传。' }
}

async function run(p) {
  const { api, revision } = p
  const generation = api.meetingGeneration()
  let stop, timer, deadline, cancelled = false
  const stopped = new Promise(resolve => { stop = resolve })
  const job = p.longImportJob = {
    cancel() { cancelled = true; stop() },
    guard() {
      check(!cancelled && p.longImportJob === job && p.api === api && api.meetingGeneration() === generation &&
        p.revision === revision && p.data.signedIn && p.data.detail === 'fileManager' && !p.hiddenPage &&
        !p.data.covered && !p.resumePending, '导入已中断。')
      check(!deadline || Date.now() < deadline, timeout)
    },
    async wait(work) {
      const result = await Promise.race([work, stopped])
      job.guard()
      return result
    }
  }
  try {
    check(!local.restore(api), exists)
    const store = local.load(api)
    p.setData({ longImport: '请选择一份录音…' })
    const file = await job.wait(pick())
    if (!file) return
    deadline = Date.now() + 600000
    timer = setTimeout(() => { deadline = 1; stop() }, 600000)
    p.setData({ longImport: '正在本机检查和转换，请保持前台…' })
    const input = await source(file, store, job)
    job.guard()
    return await convert(p, store, input, job)
  } catch (error) {
    if (cancelled || p.longImportJob !== job || p.api !== api || api.meetingGeneration() !== generation) return
    job.guard()
    if (error instanceof TypeError || error instanceof RangeError) check(false, invalid)
    throw error
  } finally {
    clearTimeout(timer)
    try {
      const ctx = job.ctx
      const closing = ctx && (typeof ctx.close === 'function' ? ctx.close() : ctx.destroy())
      if (closing && closing.catch) closing.catch(() => {})
    } catch (_) {}
    if (p.longImportJob === job) {
      p.longImportJob = null
      if (p.revision === revision) p.setData({ longImport: '' })
    }
  }
}

const available = p => ready(p) && p.data.detail === 'fileManager' && !p.voiceSession &&
  !p.pendingFile && !p.data.taskDraft && !p.data.longDraft && !p.data.longOrder && !p.longUpload && !p.longImportJob
const importHandlers = {
  importLongMeeting() {
    if (!available(this)) return
    const sameSession = local.sessionGuard(this)
    return confirm(this, '导入录音并自动分段？',
      '请确认有权处理。仅在本机转换并保存，每段最长 5 分钟。请保持前台，预留足够空间。不会上传原件、自动上传分段或创建会议。',
      () => { if (sameSession() && available(this)) return this.perform(() => run(this)) })
  },
  cancelLongImport() {
    if (this.longImportJob) this.longImportJob.cancel()
  }
}
module.exports = { importHandlers }
