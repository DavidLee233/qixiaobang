// 文件中心的本机副本仅在用户确认后写入。路径按站点、企业和成员隔离，
// 服务端文件名只供显示，不用于拼路径。列表不读取副本正文，使用前仍需在线授权。
const { ready, check, rowOf, confirm, valid } = require('./op-guard')
const { removeMeetingTemp } = require('../../api')
const encode = s => Array.from(s, c => c.codePointAt(0).toString(36)).join('-')
const directory = api => wx.env.USER_DATA_PATH + '/qxb-copies/' + api.meetingScope().map(encode).join('/')
const name = row => encode(row.id) + '.bin'
function savedCopies(api) {
  try { return new Set(wx.getFileSystemManager().readdirSync(directory(api))) }
  catch (_) { return new Set() }
}

function stopDownload(p) {
  const job = p.fileJob
  if (!job) return
  p.fileJob = null
  p.setData({ fileSaving: '' })
  try { if (job.abort) job.abort() } catch (_) {}
}

async function checkReady(job, row) {
  check(job.current())
  const value = await job.api.get('/files/' + row.id + '/upload')
  check(job.current() && value.id === row.id && value.size_bytes === row.size &&
    value.state === 'ready' && value.received_bytes === row.size, '文件状态已变化，请刷新。')
}
function performFile(p, row, open) {
  const api = p.api
  const rev = p.revision
  const generation = api.meetingGeneration()
  const job = { api, current: () => p.fileJob === job && p.api === api && p.revision === rev &&
    generation === api.meetingGeneration() && p.data.signedIn && !p.hiddenPage && !p.resumePending &&
    p.data.detail === 'fileManager' && p.data.view?.rows.includes(row) }
  p.fileJob = job
  p.setData({ fileSaving: row.id })
  return p.perform(async () => {
    let temp
    try {
      const fs = wx.getFileSystemManager()
      const dir = directory(api)
      const filePath = dir + '/' + name(row)
      await checkReady(job, row)
      check(job.current())
      if (open) {
        check(fs.statSync(filePath).size === row.size, '本机副本不完整，请清理后再下载。')
        const fileName = row.name.replace(/[\\/:*?"<>|\x00-\x1f\x7f]/g, '_')
        check(typeof wx.shareFileMessage === 'function', '当前微信不支持选择文件接收方。')
        await new Promise((success, fail) => wx.shareFileMessage({ filePath, fileName, success, fail }))
        return
      }
      temp = await api.downloadReady(row.id, job)
      check(job.current() && fs.statSync(temp).size === row.size, '文件长度不符，未保存。')
      // 按完整长度验收后再次查询。最后一次权限核对到本机落盘之间没有异步让出。
      await checkReady(job, row)
      check(job.current())
      try { fs.accessSync(dir) } catch (_) { fs.mkdirSync(dir, true) }
      check(!fs.readdirSync(dir).includes(name(row)), '本机已有副本，请刷新核对。')
      try {
        fs.copyFileSync(temp, filePath)
        check(fs.statSync(filePath).size === row.size)
      } catch (_) {
        try { fs.unlinkSync(filePath) } catch (_) {}
        check(false, '未能完整保存，请检查微信可用空间。')
      }
      const view = p.data.view
      return { view: { ...view, rows: view.rows.map(r => r === row ? { ...r, saved: true } : r) },
        hint: '已保存到本机微信小程序，可在本页选择另存或转发。' }
    } catch (err) {
      if (!job.current()) return
      if (open) check(false, '未能交付副本，操作已取消、文件失效或当前微信不支持。')
      throw err
    } finally {
      removeMeetingTemp(temp)
      if (p.fileJob === job) stopDownload(p)
    }
  })
}

// 弹窗属于打开时的文件列表和登录代次。即使 API 已切号而页面尚未刷新，
// 旧确认也不能用新身份查文件、打开分享面板或清理新账号的本机目录。
function confirmCopies(p, title, content, run) {
  const { api, data: { view } } = p
  const generation = api.meetingGeneration()
  if (!generation) return
  return confirm(p, title, content, () => {
    if (p.api === api && api.meetingGeneration() === generation && p.data.detail === 'fileManager' &&
        p.data.view === view && !p.resumePending) return run()
  })
}

const copyHandlers = {
  downloadDocument(e) {
    if (!ready(this) || this.data.detail !== 'fileManager' || this.fileJob || this.data.recording) return
    const row = rowOf(this, e)
    if (!row?.downloadable || !valid(row.id)) return
    const open = !!row.saved
    return confirmCopies(this, open ? '另存或转发副本？' : '下载并保存到本机？',
      '「' + row.name + '」' + (open ? '将打开微信文件分享面板，请自行选择接收方。' :
        '将保存在当前账号的小程序目录中，可在文件页清理。') + '已交付的副本无法收回。',
      () => performFile(this, row, open))
  },
  cancelFileDownload() {
    if (this.fileJob && this.data.fileSaving) stopDownload(this)
  },
  clearSavedCopies() {
    if (!ready(this) || this.data.detail !== 'fileManager') return
    return confirmCopies(this, '清理本机下载？', '清除本账号各页的全部下载副本，包含云端已删除的文件。不影响原件和录音草稿。', () => {
      try {
        const fs = wx.getFileSystemManager()
        const dir = directory(this.api)
        for (const file of fs.readdirSync(dir)) {
          if (/^[a-z0-9-]+\.bin$/.test(file)) fs.unlinkSync(dir + '/' + file)
        }
        return this.reload('已清理本账号的本机下载。')
      } catch (_) { this.setData({ error: '未找到下载目录或清理不完整，请刷新核对。' }) }
    })
  }
}
module.exports = { copyHandlers, stopDownload, savedCopies, name }
