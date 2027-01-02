// 私人文字导出与公开链接的授权分开。服务端 TXT 没有版本号，故交付前同时
// 核对任务版本和再取的完整正文；不将正文存入本机缓存或公开分享草稿。
const { ready, valid, check, confirm } = require('./op-guard')
const { formatMeeting } = require('./meeting-export')
const drafts = new WeakMap()
function clearMeetingText(p) {
  drafts.delete(p)
  if (p.data.meetingText) p.setData({ meetingText: null })
}
function active(p, s) {
  const d = p.data
  return s && drafts.get(p) === s && p.api === s.api && p.revision === s.rev && !p.hiddenPage &&
    d.signedIn && !d.covered && !d.shareDraft && !d.publicLink && !d.meetingPdf && d.tab === 1 &&
    d.detail === 'item' && d.view?.item === s.item && d.itemId === s.item.id &&
    d.view.sourceVersion === s.item.version && s.item.state === 'succeeded'
}
async function read(p, s) {
  const row = await s.api.get('/meetings/' + s.item.id + '/export')
  check(active(p, s) && row.filename === 'meeting.txt' && row.media_type === 'text/plain' &&
    typeof row.content === 'string' && row.content.length <= 1048576)
  const doc = JSON.parse(row.content)
  check(doc.title === s.item.title)
  const task = await s.api.get('/tasks/' + s.item.id)
  // 导出后原料可能被撤回，任务行版本未必变化。预览与写入临时文件前都要核对
  // 当前来源、执行版本和用量状态；不能凭缓存的成功状态交付含逐字稿的私人副本。
  const data = task.data
  check(active(p, s) && task.id === s.item.id && task.kind === 'meeting' && task.status === 'succeeded' &&
    task.version === s.item.version && data?.title === s.item.title && data.result &&
    [undefined, true].includes(task.available) && [undefined, true].includes(data.available) &&
    data.blocked_reason == null && data.usage_state !== 'review' && data.execution_status === 'succeeded' &&
    s.item.executionVersion > 0 && data.execution_version === s.item.executionVersion,
  '会议内容已变化，请刷新后重新预览。')
  return formatMeeting(doc, true, 1048576)
}
function part(s, index) {
  return { content: s.parts[index], page: index + 1, pages: s.parts.length }
}
const textHandlers = {
  previewMeetingText() {
    const item = this.data.view?.item
    if (!ready(this) || !item || !valid(item.id) || !item.version || this.data.meetingText) return
    const s = { api: this.api, rev: this.revision, item }
    drafts.set(this, s)
    if (!active(this, s)) return clearMeetingText(this)
    return this.perform(async () => {
      const text = await read(this, s)
      if (!active(this, s)) return
      s.parts = text.match(/[\s\S]{1,8000}/gu)
      return { meetingText: part(s, 0) }
    })
  },
  turnMeetingText(e) {
    const s = drafts.get(this)
    if (!ready(this) || !active(this, s) || !this.data.meetingText) return
    const index = this.data.meetingText.page - 1 + Number(e.currentTarget.dataset.step)
    if (s.parts[index]) this.setData({ meetingText: part(s, index) })
  },
  closeMeetingText() { if (ready(this)) clearMeetingText(this) },
  sendMeetingText() {
    const s = drafts.get(this)
    if (!active(this, s) || !this.data.meetingText) return
    return confirm(this, '交付含逐字稿的文字副本？', '将打开微信文件分享面板。请核对全部页和接收方，已交付的副本无法收回。', () =>
      this.perform(async () => {
        try {
          check(active(this, s) && typeof wx.shareFileMessage === 'function', '当前微信不支持发送文件，可长按选取文字。')
          const key = await s.api.operationKey()
          check(active(this, s))
          const text = await read(this, s)
          check(active(this, s) && text === s.parts.join(''), '会议内容已变化，请重新预览。')
          const fs = wx.getFileSystemManager()
          const dir = wx.env.USER_DATA_PATH
          const name = 'qxb-meeting-' + key + '.txt'
          check(!fs.readdirSync(dir).includes(name))
          const filePath = dir + '/' + name
          try {
            fs.writeFileSync(filePath, text, 'utf8')
            await new Promise((success, fail) => wx.shareFileMessage({ filePath, fileName: 'meeting.txt', success, fail }))
              .catch(() => check(false, '文件交付已取消或未完成。'))
          } finally {
            try { fs.unlinkSync(filePath) } catch (_) { /* 宿主可能已回收文件 */ }
          }
        } finally {
          if (drafts.get(this) === s) clearMeetingText(this)
        }
      }))
  }
}
module.exports = { textHandlers, clearMeetingText }
