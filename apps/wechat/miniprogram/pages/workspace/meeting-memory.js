// 成功会议仅授权从转写建立候选。模型外发与事实入库都由个人候选页单独确认。
const { check, valid, ready, field, confirm } = require('./op-guard')
const { attempts, guard, summary, versioned } = require('./memory-candidates')
const { errorText } = require('../../api')
const pathOf = id => '/meetings/' + id + '/memory-candidates'
const query = (api, id, version) => api.get(pathOf(id) + '?version=' + version)

function meeting(page, event) {
  const { tab, detail, view, itemId, shareDraft, publicLink, meetingPdf } = page.data
  const item = view && view.item
  return ready(page) && !shareDraft && !publicLink && !meetingPdf && tab === 1 && detail === 'item' &&
    item && valid(itemId) && item.id === itemId && item.state === 'succeeded' &&
    versioned(item.version) && item.version === view.sourceVersion && field(event).id === itemId &&
    Number(field(event).version) === item.version && item
}

// 详情分页只带部分段落，授权前重新读取本人的完整任务，摘要或行动项不能当作转写。
function verifyMeeting(task, item) {
  const data = task && task.data
  const result = data && data.result
  const segments = result && result.transcript && result.transcript.segments
  check(task && task.id === item.id && task.kind === 'meeting' && task.status === 'succeeded' &&
    task.version === item.version && task.available !== false && data && data.available !== false &&
    data.title === item.title && data.execution_status === 'succeeded' && versioned(data.execution_version) &&
    result && result.schema === 'meeting.v1' && Array.isArray(segments) && segments.length &&
    segments.every(s => s && typeof s.content === 'string' && s.content.trim()),
    '会议版本已变化或缺少有效转写，请刷新核对。')
}

function panel(page, meetingMemory, error = '') {
  return { view: { ...page.data.view, meetingMemory }, error }
}

const meetingMemoryHandlers = {
  checkMeetingMemory(event) {
    const item = meeting(this, event)
    if (!item) return
    const { api } = this
    const current = guard(this)
    const meetings = attempts(api).meetings
    // 即使新版本已经改名，也要先按未知写入的原版本查回，不能拿新版本代替旧回执。
    const original = meetings.get(item.id)
    const version = original || item.version
    return this.perform(async () => {
      try {
        verifyMeeting(await api.get('/tasks/' + item.id), item)
        if (!current()) return
        let candidate
        try {
          candidate = summary(await query(api, item.id, version))
        } catch (err) {
          if (!current()) return
          if (err.status !== 404 || err.code !== 'candidate_not_found') throw err
          if (original) return panel(this, { version, uncertain: true }, '原版本提交结果仍未确认，请稍后查询。')
          return panel(this, { version, canCreate: true })
        }
        if (!current()) return
        meetings.delete(item.id)
        return panel(this, { ...candidate, sourceVersion: version })
      } catch (err) {
        if (current()) return { view: null, error: errorText(err) }
      }
    })
  },
  authorizeMeetingMemory(event) {
    const item = meeting(this, event)
    if (!item) return
    const selection = this.data.view.meetingMemory
    const { api } = this
    const current = guard(this)
    const meetings = attempts(api).meetings
    if (!selection || !selection.canCreate || selection.version !== item.version || meetings.has(item.id)) return
    return confirm(this, '建立会议记忆候选？',
      '仅从本次会议的转写原文建立候选，所有事实仍需逐条确认。模型提取需另行授权，可能消耗帮豆。',
      () => {
        if (!current() || meeting(this, event) !== item || meetings.has(item.id)) return
        return this.perform(async () => {
          // 发出前即锁住本次意图，切后台丢回执也只能查询。POST 不带转写、纪要或事实。
          meetings.set(item.id, item.version)
          let submitted = false
          try {
            const result = await api.business(pathOf(item.id), 'POST', { version: item.version, confirmed: true })
            submitted = true
            if (!current()) return
            const receipt = summary(result)
            const row = summary(await query(api, item.id, item.version))
            if (!current()) return
            check(row.id === receipt.id && row.version >= receipt.version &&
              (row.version > receipt.version || row.status === receipt.status || row.status === 'stale'))
            meetings.delete(item.id)
            return panel(this, { ...row, sourceVersion: item.version })
          } catch (err) {
            // 仅明确拒绝 POST 才释放旧意图。后续 GET 的 404 不能证明 POST 没有提交。
            if (!submitted && [403, 404, 409, 422].includes(err.status)) {
              meetings.delete(item.id)
              if (current()) return { view: null, error: '会议版本或授权已变化，请刷新后重新核对。' }
              return
            }
            if (!current()) return
            if ([403, 404].includes(err.status)) return { view: null, error: '会议候选暂时无法回读，请刷新后查询原版本。' }
            return panel(this, { version: item.version, uncertain: true }, '候选提交结果未确认，请查询原版本，勿重复授权。')
          }
        })
      })
  },
  openMeetingCandidates(event) {
    const item = meeting(this, event)
    if (!item || !valid(this.data.view.meetingMemory?.id)) return
    return this.navigate({ tab: 3, detail: 'memoryCandidates', title: '记忆候选' })
  }
}

module.exports = { meetingMemoryHandlers }
