// 从已验权的消息或文件出发。后端按来源和版本重新鉴权，不提交客户端拼装的正文或费用。
const { ready, rowOf, field, confirm, change, valid, check } = require('./op-guard')
const { playMeetingSegment, stopListening } = require('./meeting-playback')
const { exportHandlers } = require('./meeting-export')
const { meetingMemoryHandlers } = require('./meeting-memory')
const { readView, taskFilters } = require('../../workspace')
const { matches, readUsage, receiptOf, advanced } = require('./task-execution')

function current(p) {
  const { detail, tab, itemId, view } = p.data
  return ready(p) && detail === 'item' && [1, 2].includes(tab) && view && view.item &&
    view.item.id === itemId && valid(itemId) && view.item.version > 0 && !view.item.unverified && view.item
}

// 详情定位和用量也重新读取原任务，授权、版本变化不能继续显示旧正文。
// 写入只发送一次；仅 409 后主动读取新状态供用户核对，不替换版本重投。
function inspect(page, item, action, index) {
  const { api, revision } = page
  const generation = api.meetingGeneration?.()
  const { tab, number } = page.data
  const kind = tab === 1 ? 'meeting' : 'report'
  const path = '/tasks/' + item.id
  const active = () => page.api === api && generation === api.meetingGeneration?.() &&
    page.revision === revision && !page.hiddenPage && !page.resumePending &&
    page.data.signedIn && !page.data.covered && page.data.tab === tab && page.data.itemId === item.id &&
    page.data.detail === 'item'
  return page.perform(async () => {
    const target = index == null ? number : Math.floor(index / 8) + 1
    page.setData({ taskUsage: null, view: null, anchor: '', publicLink: '', shareDraft: null })
    let receipt, conflict = false, usage = null
    try {
      if (action === 'usage') usage = await readUsage(api, item.id, kind)
      if (action === 'retry' || action === 'cancel') {
        try {
          const row = await api.business(path + '/' + action, 'POST', { version: item.version })
          receipt = receiptOf(row, item, kind, action)
        } catch (error) {
          if (error.status !== 409) throw error
          conflict = true
        }
      }
      if (!active()) return
      const view = await readView(api, tab, item.id, target)
      if (!active()) return
      const latest = view.item
      if (conflict) return { view, error: '任务已变化，请核对当前状态，未自动重试。' }
      if (receipt) {
        if (!advanced(item, receipt, latest)) {
          // 仅保留元数据提示，不沿用疑似旧执行的操作、正文和来源。
          return { view: { item: { id: item.id, title: item.title, meta: '执行版本待核对',
            version: latest.version, state: latest.state, unverified: true, retryable: false, cancellable: false },
          rows: [], total: 0, pages: 0 }, error: '任务执行版本不一致，请刷新核对。' }
        }
        return { view, hint: latest.state === 'unknown' ? '执行结果待核对，勿重复提交。' : '已核对原任务，请以当前状态为准。' }
      }
      check(latest.version === item.version && latest.executionVersion === item.executionVersion &&
        latest.state === item.state)
      if (index != null) {
        check(latest.locations && latest.locations[index] === item.locations[index] && view.rows[index % 8])
        return { view, number: target, anchor: 'task-block-' + (index % 8) }
      }
      return { view, taskUsage: usage }
    } catch (_) {
      if (active()) return { error: '无法核对原任务或用量。请刷新查看最新状态，勿重复提交。' }
    }
  })
}

const taskHandlers = {
  ...exportHandlers,
  ...meetingMemoryHandlers,
  filterTasks(e) {
    const { status } = field(e)
    if (!ready(this) || this.data.detail || ![1, 2].includes(this.data.tab) ||
        !taskFilters.some(option => option.code === status)) return
    this.setData({ taskStatus: status, number: 1, anchor: '' })
    return this.reload()
  },
  locateTaskBlock(e) {
    const item = current(this)
    const index = Number(e.detail.value)
    if (!item || !matches(field(e), item) || !Number.isSafeInteger(index) || !item.locations?.[index]) return
    return inspect(this, item, 'locate', index)
  },
  showTaskUsage(e) {
    const item = current(this)
    if (item && item.executionVersion && matches(field(e), item)) return inspect(this, item, 'usage')
  },
  selectMeetingPart(e) {
    const item = current(this)
    const index = Number(e.detail.value)
    if (!item || this.data.tab !== 1 || !item.audioSegments || !Number.isInteger(index) ||
        !item.audioSegments[index] || field(e).id !== item.id || Number(field(e).version) !== item.version) return
    stopListening(this)
    this.setData({ view: { ...this.data.view, item: { ...item, audioIndex: index } } })
  },
  listenMeetingPart(e) {
    const item = current(this)
    if (!item || this.data.tab !== 1 || this.meetingPlayer || !item.audioSegments ||
        !item.audioSegments[item.audioIndex] || field(e).id !== item.id ||
        Number(field(e).version) !== item.version || Number(field(e).index) !== item.audioIndex) return
    return playMeetingSegment(this, item.id, item.audioIndex)
  },
  chooseTaskSource() {
    if (!ready(this) || this.data.detail) return
    if (this.data.tab === 1) return this.openFiles()
    if (this.data.tab === 2) return this.navigate({ tab: 0, title: '' })
  },
  composeTask(e) {
    if (!ready(this)) return
    const { tab, detail } = this.data
    const row = rowOf(this, e)
    if (!row) return
    const meeting = detail === 'fileManager' && row.audio
    if (!meeting && !(tab === 0 && detail === 'item' && row.role === 'user' && row.version > 0)) return
    this.setData({ taskDraft: {
      item: meeting ? '会议' : '报告', label: meeting ? row.name : row.body,
      source: { kind: meeting ? 'audio' : 'message', id: row.id, version: meeting ? 1 : row.version }
    }, anchor: 'start', publicLink: '', shareDraft: null })
  },
  closeTask() { if (ready(this)) this.setData({ taskDraft: null }) },
  createTask(e) {
    const draft = this.data.taskDraft
    if (!draft || !ready(this)) return
    const title = (e.detail.value.title || '').trim()
    if (!title || Array.from(title).length > 100) return this.setData({ error: '请填写 1 至 100 字标题。' })
    const meeting = draft.source.kind === 'audio'
    const path = meeting ? '/meetings' : '/reports'
    const api = this.api
    confirm(this, '创建' + draft.item + '任务', '确认将所选' + (meeting ? '录音用于转写及纪要' : '消息用于报告') +
      '生成？启用外部服务时将处理上述资料，可能消耗帮豆。', () => {
      if (this.data.taskDraft !== draft) return
      let id
      return change(this, async guard => {
        // 网络结果未知时，同一来源、标题和当前编辑会话重用请求键，防止双建及重复预留。
        let retry = this.taskIntent
        if (!retry || retry.draft !== draft || retry.title !== title) {
          const key = await api.operationKey()
          guard()
          this.taskIntent = retry = { draft, title, key }
        }
        const row = await api.business(path, 'POST', {
          title, request_key: retry.key, sources: [draft.source], confirmed: true
        })
        check(valid(row.id) && row.kind === (meeting ? 'meeting' : 'report') && row.data.title === title)
        id = row.id
      }, '', () => this.navigate({ tab: meeting ? 1 : 2, detail: 'item', itemId: id, title: draft.item + '任务' }))
    })
  },
  taskAction(e) {
    const item = current(this)
    const action = field(e).action
    if (!item || item.id !== field(e).id) return
    const meeting = this.data.tab === 1
    const version = item.version
    const api = this.api
    if (meeting && action === 'delete') {
      return confirm(this, '删除会议及原音', '「' + item.title + '」的原音将一并清理，其他使用该录音的任务和相关分享将无法访问。确认删除？', () =>
        change(this, async () => {
          const row = await api.business('/meetings/' + item.id + '?version=' + version, 'DELETE')
          check(row.id === item.id && row.status === 'deleted')
        }, '', () => this.navigate({ tab: 1 })))
    }
    if (!(action === 'retry' && item.retryable || action === 'cancel' && item.cancellable)) return
    const generation = api.meetingGeneration?.()
    if ((field(e).version != null || field(e).execution != null) && !matches(field(e), item)) return
    return confirm(this, action === 'retry' ? '重试任务' : '取消任务', action === 'retry'
      ? '按原来源重试，可能再次处理资料并消耗帮豆。' : '确认取消此任务？已发生的用量仍需核算。', () =>
      this.api === api && api.meetingGeneration?.() === generation && current(this) === item && inspect(this, item, action))
  },
  renameMeeting(e) {
    const item = current(this)
    if (!item || this.data.tab !== 1) return
    const title = (e.detail.value.title || '').trim()
    if (!title || title === item.title || Array.from(title).length > 100) return this.setData({ error: '请填写新的会议标题。' })
    return change(this, async () => {
      const row = await this.api.business('/meetings/' + item.id, 'PUT', { version: item.version, title })
      check(row.id === item.id && row.version > item.version && row.data.title === title)
    }, '会议已改名。')
  }
}
module.exports = { taskHandlers }
