// 长会议只通过现有文件分片和会议接口写入。恢复只读本机，上传和创建分别由用户确认。
// 任务请求一经发出即锁定标题与来源顺序，同一账号重启后可沿原键核对未知结果。
const { ready, check, confirm, valid } = require('./op-guard')
const local = require('./meeting-store')
const { transfer, stopAuto, toggleAuto } = require('./long-meeting-upload')
const { orderHandlers, submitMeeting } = require('./long-meeting-order')
const { importHandlers } = require('./long-meeting-import')
const emptyLong = { longOrder: null, longAuto: false, longImport: '' }

function clearLongWork(p) {
  stopAuto(p)
  if (p.longImportJob) p.longImportJob.cancel()
  if (p.data.longOrder || p.data.longImport) p.setData({ ...emptyLong })
}
const changed = '本机草稿已变化，请刷新核对。'

function draftOf(p) {
  return ready(p) && p.data.detail === 'fileManager' && !p.pendingFile && !p.data.taskDraft &&
    !p.data.longOrder && !p.longUpload && p.data.longDraft
}

function act(p, title, content, run) {
  const view = draftOf(p)
  if (!view) return
  const rev = p.revision
  const sameSession = local.sessionGuard(p)
  return confirm(p, title, content, async () => {
    if (!sameSession() || draftOf(p) !== view) return
    let next
    const active = () => sameSession() && p.revision === rev && !p.hiddenPage && !p.resumePending &&
      p.data.signedIn && !p.data.covered && p.data.detail === 'fileManager'
    const guard = () => check(active(), '操作中断，请重新核对。')
    await p.perform(async () => {
      guard()
      if (!run) {
        local.erase(p.api, view)
        return { longDraft: null, hint: '本机草稿已删除，线上文件和任务未删除。' }
      }
      const s = local.load(p.api)
      check(view.version === s.version, changed)
      const save = () => {
        guard()
        local.commit(s)
        p.setData({ longDraft: local.project(s) })
      }
      try {
        next = await run(s, guard, save)
        guard()
      } finally {
        if (active()) p.setData({ longProgress: '' })
      }
    })
    if (active() && next) return next()
  })
}

function showMeeting(p, id) {
  return p.navigate({ tab: 1, detail: 'item', itemId: id, title: '会议任务' })
}

function longHandlers(upload) {
  return {
    ...orderHandlers,
    ...importHandlers,
    toggleLongAuto() { return toggleAuto(this, upload) },
    eraseLongMeeting() {
      return act(this, '删除本机长会议？', '删除这份草稿的全部本机原音及恢复记录，不可撤销。已上传或占用容量的文件可另在文件列表清理。')
    },
    uploadLongMeeting() {
      const view = draftOf(this)
      if (!view || view.broken || view.missing || view.ready === view.parts.length || view.title) return
      const count = view.parts.length - view.ready
      return act(this, '按顺序上传录音？', '将向当前账号上传剩余 ' + count +
        ' 段录音并占用文件容量。仅上传，不会自动创建会议或转写。', async (s, guard, save) => {
        await transfer(this, upload, s, guard, save)
        return () => {
          this.setData({ number: 1 })
          return this.reload('分段已上传，请核对后创建会议。')
        }
      })
    },
    createLongMeeting(e) {
      const view = draftOf(this)
      if (!view || view.broken || !view.parts.length || view.ready !== view.parts.length || view.created) return
      const title = view.title || (e.detail.value.title || '').trim()
      if (!title || Array.from(title).length > 100) return this.setData({ error: '请填写 1 至 100 字的会议标题。' })
      return act(this, '确认创建会议？', '将按录制顺序使用全部 ' + view.parts.length + ' 段原音生成「' + title +
        '」的转写与纪要。启用外部服务时会处理这些录音，可能消耗帮豆。', async (s, guard, save) => {
        const data = s.data
        check(data.parts.every(p => p.done && valid(p.id)) && (!data.task || data.task.title === title), changed)
        if (!data.task) {
          data.task = { title, id: '' }
          save()
        }
        const id = await submitMeeting(this.api, data.key, title, data.parts)
        guard()
        data.task.id = id
        save()
        return () => showMeeting(this, id)
      })
    },
    openLongMeeting() {
      const view = draftOf(this)
      if (!view || !view.created) return
      try {
        const store = local.load(this.api)
        check(store.version === view.version && valid(store.data.task.id))
        return showMeeting(this, store.data.task.id)
      } catch (_) { this.setData({ error: changed }) }
    }
  }
}

module.exports = { longHandlers, emptyLong, clearLongWork }
