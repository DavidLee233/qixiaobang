// 头像只使用登录后的私有文件接口。图片路径只来自选择器和受权下载，未选新图不改旧关联。
// 临时文件的所有权随页面读代次释放，令牌、分片、幂等键和未确认的上传编号不放入视图。
const { check, isPrivateTemp, removeMeetingTemp: release } = require('../../api')
const { ready, valid, confirm } = require('./op-guard')
const { saveProfile } = require('../../workspace')
const { upload } = require('./file-ops')
const emptyPersonal = { avatarSrc: '', avatarPending: false, avatarWarning: '', avatarProgress: '', personalStats: null }
const invalid = '请选择不超过 5 MiB 的 JPEG、PNG 或 WebP 图片。'
const missing = '头像暂不可用，请刷新或重新选择。'
const sizeOK = n => Number.isSafeInteger(n) && n > 12 && n <= 5 * 1024 * 1024

function clearPersonal(p) {
  const job = p.avatarJob
  p.avatarJob = null
  if (job) {
    if (job.abort) {
      try { job.abort() } catch (_) {}
    }
    release(job.saved)
    if (job.file) release(job.file.path)
  }
  if (job || p.data.personalStats) p.setData({ ...emptyPersonal })
}

function begin(p) {
  const { api, revision } = p
  const generation = api.meetingGeneration()
  const job = p.avatarJob = { saved: '', file: null }
  job.current = () => p.avatarJob === job && p.api === api && p.revision === revision &&
    generation === api.meetingGeneration() && p.data.signedIn && p.data.tab === 4 && !p.data.detail &&
    !p.data.itemId && !p.hiddenPage && !p.resumePending && !p.data.covered
  job.guard = () => check(job.current(), '资料页已变化，请重新读取。')
  return job
}

// 先约束实际长度和文件头，再由宿主解码确认类型与尺寸。不让网络地址、文档或伪扩展名进入图片控件。
async function inspect(job, path, size) {
  check(isPrivateTemp(path) && sizeOK(size) && typeof wx.getImageInfo === 'function', invalid)
  const fs = wx.getFileSystemManager()
  check(fs.statSync(path).size === size, invalid)
  const head = new DataView(fs.readFileSync(path, undefined, 0, 12))
  const kind = head.getUint32(0) === 0x89504e47 && head.getUint32(4) === 0x0d0a1a0a ? 'png' :
    head.getUint32(0) >>> 8 === 0xffd8ff ? 'jpeg' :
      head.getUint32(0) === 0x52494646 && head.getUint32(8) === 0x57454250 &&
      head.getUint32(4, true) + 8 === size ? 'webp' : ''
  check(kind, invalid)
  const info = await hostResult(job, done => wx.getImageInfo({ src: path, success: done, fail: () => done(null) }))
  check(info && (info.type === kind || (kind === 'jpeg' && info.type === 'jpg')) &&
    Number.isSafeInteger(info.width) && info.width > 0 && Number.isSafeInteger(info.height) && info.height > 0, invalid)
  return kind
}

async function readAvatar(p, person) {
  const job = begin(p)
  const id = person.avatarId
  if (!id) return { avatarWarning: person.invalidAvatar ? missing : '' }
  let path
  try {
    // 文件状态只有元数据；下载仍由 API 加 Bearer，并在迟到的 401 与切号间隔离。
    const state = await p.api.get('/files/' + id + '/upload')
    job.guard()
    check(state.id === id && state.state === 'ready' && sizeOK(state.size_bytes) &&
      state.received_bytes === state.size_bytes && (state.purpose === undefined || state.purpose === 'avatar'))
    path = await p.api.downloadReady(id, job)
    job.guard()
    await inspect(job, path, state.size_bytes)
    job.guard()
    job.saved = path
    return { avatarSrc: path }
  } catch (_) {
    release(path)
    return job.current() ? { avatarWarning: missing } : {}
  }
}

// 宿主选择器和图片探测没有可靠的取消回调。退后台直接结束等待，迟到的结果不能
// 占用页面忙锁，也不能再触发预览、上传或复用上一账号的临时文件。
function hostResult(job, start, late) {
  return new Promise(resolve => {
    let closed = false
    const done = result => {
      if (closed) return
      closed = true
      job.abort = null
      resolve(result)
    }
    job.abort = () => done(null)
    start(result => {
      if (closed && late && !job.current()) return late(result)
      done(result)
    })
  })
}

function select(job) {
  check(typeof wx.chooseMedia === 'function' && typeof wx.getImageInfo === 'function',
    '当前微信无法选择头像，请更新微信后重试。')
  return hostResult(job, done => wx.chooseMedia({ count: 1, mediaType: ['image'], sourceType: ['album', 'camera'],
    success: r => done(r && Array.isArray(r.tempFiles) && r.tempFiles.length === 1 ? r.tempFiles[0] : {}),
    fail: e => done(/cancel/i.test(e && e.errMsg) ? null : {}) }), file => release(file && file.tempFilePath))
}

async function choose(p, job) {
  const picked = await select(job)
  if (!picked) return
  const path = picked.tempFilePath
  try {
    job.guard()
    check(path !== job.saved && (!picked.fileType || picked.fileType === 'image'), invalid)
    const ext = await inspect(job, path, picked.size)
    job.guard()
    job.file = { path, purpose: 'avatar', name: 'avatar.' + ext, size: picked.size }
    return { avatarSrc: path, avatarPending: true, avatarWarning: '' }
  } catch (_) {
    if (path !== job.saved) release(path)
    if (job.current()) check(false, invalid)
  }
}

// 通用上传器还服务音频和文档，仅在头像流程约束回执用途。现行接口可省略 purpose，
// 若明确指向其他用途则不能继续传片、绑定或取消删除。保留原幂等键，避免重试重复占位。
function avatarUploadApi(api, file) {
  const verify = row => {
    if (row.purpose !== undefined && row.purpose !== 'avatar') {
      file.id = ''
      check(false, '上传用途与头像不一致，请刷新核对。')
    }
    return row
  }
  return {
    operationKey: () => api.operationKey(),
    get: async path => verify(await api.get(path)),
    business: async (...args) => verify(await api.business(...args))
  }
}

// 上传与关联是两个独立操作。网络中断时保留本页原占位和操作键，重试核对已收分片。
// 一旦提交资料但结果未知，禁止直接删除新文件，避免误删实际上已经生效的头像。
async function prepare(p, job) {
  job.guard()
  const file = job.file
  if (!file.done) {
    await upload({ api: avatarUploadApi(p.api, file) }, file, job.guard, {
      slot(id) {
        if (id === p.data.person.avatarId) {
          file.id = ''
          check(false, '头像占位异常，请刷新核对。')
        }
      },
      expired() { file.id = file.key = file.finish = '' },
      progress(value) { p.setData({ avatarProgress: '头像上传 ' + value + '%' }) }
    })
    job.guard()
    check(valid(file.id) && file.id !== p.data.person.avatarId, missing)
    file.done = true
  }
  file.submitted = true
  return file.id
}

async function save(p, job, form) {
  const previous = p.data.person
  const file = job.file
  try {
    const person = await saveProfile(p.api, previous, form, file ? () => prepare(p, job) : null)
    job.guard()
    if (file) {
      release(job.saved)
      job.saved = file.path
      job.file = null
    } else if (person.avatarId !== previous.avatarId) {
      release(job.saved)
      job.saved = ''
      p.setData({ avatarSrc: '', avatarWarning: missing })
    }
    return { person, gender: person.gender, hint: '个人资料已保存。', avatarPending: false }
  } catch (error) {
    if (file && job.current() && file.submitted) {
      if ([400, 403, 404, 409, 422].includes(error.status) && !file.uncertain) file.submitted = false
      else {
        file.uncertain = true
        p.setData({ avatarWarning: '资料保存结果待核对，请刷新确认后再清理文件。' })
      }
    }
    throw error
  } finally {
    if (job.current()) p.setData({ avatarProgress: '' })
  }
}

function active(p) {
  const job = p.avatarJob
  return ready(p) && p.data.person && job && job.current() ? job : null
}

const avatarHandlers = {
  chooseProfileAvatar() {
    const job = active(this)
    if (job && !job.file) return this.perform(() => choose(this, job))
  },
  cancelProfileAvatar() {
    const job = active(this)
    if (!job || !job.file) return
    const file = job.file
    const discard = () => {
      release(file.path)
      job.file = null
      this.setData({ avatarPending: false, avatarSrc: job.saved, avatarWarning: '', error: '', hint: '' })
    }
    if (file.submitted) return this.setData({ error: '请先刷新资料核对头像，未删除线上文件。' })
    if (!file.id || file.id === this.data.person.avatarId) return discard()
    return confirm(this, '取消更换头像？', '将清理本次新上传的头像文件，原头像不变。', () => {
      if (active(this) !== job || job.file !== file || file.submitted) return
      return this.perform(async () => {
        const row = await this.api.business('/files/' + file.id, 'DELETE', undefined, 'cancel-avatar-' + file.id)
        job.guard()
        check(row.id === file.id && ['deleted', 'deleting'].includes(row.state), '未确认清理结果，请到文件管理核对。')
        discard()
      })
    })
  },
  submitProfile(event) {
    const job = active(this)
    if (job) return this.perform(() => save(this, job, event.detail.value))
  }
}

module.exports = { emptyPersonal, clearPersonal, readAvatar, avatarHandlers }
