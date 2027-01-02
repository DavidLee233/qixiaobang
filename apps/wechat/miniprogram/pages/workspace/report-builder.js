// 只暂存本页选择；跨对话不拉取执行记录，不把问答正文、权限或生成结果拼入任务请求。
const { pageOf, summary } = require('../../workspace')
const { ready, field, valid, confirm, change, check } = require('./op-guard')

async function browse(api, conversation, number) {
  const path = conversation ? '/conversations/' + conversation.id + '/messages' : '/conversations'
  const result = await pageOf(api, path, number, row => {
    if (!conversation) return summary(0, row)
    check(valid(row.id) && row.conversation_id === conversation.id && row.status === 'active' && row.data)
    if (row.data.role === 'assistant') return null
    check(row.data.role === 'user' && typeof row.data.content === 'string' &&
      Number.isSafeInteger(row.version) && row.version > 0)
    return { id: row.id, version: row.version, title: row.data.content }
  })
  return { ...result, rows: result.rows.filter(Boolean), conversation }
}

async function readBuilder(api) {
  return { view: { picker: await browse(api, null, 1), selected: [] } }
}
const current = p => ready(p) && p.data.detail === 'reportBuilder' && p.data.view
const clean = s => !/[\x00-\x1f\x7f-\x9f]/.test(s)

const builderHandlers = {
  openReportBuilder() {
    if (ready(this) && this.data.tab === 2 && !this.data.detail) {
      return this.navigate({ detail: 'reportBuilder', title: '多来源报告', listNumber: this.data.number })
    }
  },
  browseReport(e) {
    const view = current(this)
    if (!view) return
    const { picker } = view
    const { id, index, step } = field(e)
    let { conversation, number } = picker
    if (step === 'back' && conversation) {
      number = conversation.page
      conversation = null
    } else if (step === 'open' && !conversation) {
      const row = picker.rows[index]
      if (!row || row.id !== id) return
      conversation = { id, title: row.title, page: number }
      number = 1
    } else {
      if (!['1', '-1'].includes(step)) return
      number += Number(step)
      if (number < 1 || number > picker.pages) return
    }
    return this.perform(async () => {
      try {
        const next = await browse(this.api, conversation, number)
        return { view: { ...view, picker: next } }
      } catch (err) {
        if ([403, 404, 409, 410].includes(err.status)) {
          return { view: null, problem: '来源或权限已变化，请刷新后重新选择。' }
        }
        throw err
      }
    })
  },
  selectReport(e) {
    const view = current(this)
    if (!view) return
    const { id, index, action } = field(e)
    const { picker } = view
    const selected = view.selected.slice()
    if (action === 'add') {
      const row = picker.rows[index]
      if (!picker.conversation || !row || row.id !== id) return
      if (selected.some(s => s.id === id)) return this.setData({ error: '该消息已选，如需更新请先移除。' })
      if (selected.length >= 24) return this.setData({ error: '最多选择 24 条消息。' })
      // 与任务快照 64 KiB 的 UTF-8 总量一致；按码点计数，不能用 JS 字符串长度代替。
      let bytes = selected.reduce((used, item) => used + item.bytes, 0)
      const previous = bytes
      for (const char of row.title) {
        const cp = char.codePointAt(0)
        bytes += cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4
        if (bytes > 65536) return this.setData({ error: '来源正文总计超过 64 KiB，请减少选材。' })
      }
      selected.push({ ...row, bytes: bytes - previous, origin: picker.conversation.title })
    } else {
      if (!selected[index] || selected[index].id !== id) return
      if (action === 'remove') selected.splice(index, 1)
      else if (action === 'up' && index > 0) selected.splice(index - 1, 0, selected.splice(index, 1)[0])
      else return
    }
    this.setData({ view: { ...view, selected }, error: '' })
  },
  submitReport(e) {
    const view = current(this)
    if (!view) return
    const form = e.detail.value
    const title = (form.title || '').trim()
    const outline = (form.outline || '').trim()
    const plan = outline ? outline.split(/\r?\n/).map(s => s.trim()) : []
    if (!title || !clean(title) || Array.from(title).length > 100 || !view.selected.length) {
      return this.setData({ error: '请填写 1 至 100 字标题并选择来源。' })
    }
    if (plan.length === 1 || plan.length > 16 || new Set(plan).size !== plan.length ||
        plan.some(s => !clean(s) || !s || Array.from(s).length > 200)) {
      return this.setData({ error: '大纲请留空或填写 2 至 16 个不同章节，每行一个，最多 200 字。' })
    }
    const sources = view.selected.map(({ id, version }) => ({ kind: 'message', id, version }))
    const body = { title, sources, report_sections: plan, confirmed: true }
    const intent = JSON.stringify(body)
    this.setData({ error: '' })
    const api = this.api
    return confirm(this, '生成「' + title + '」', '按所选顺序使用 ' + sources.length + ' 条原消息' +
      (plan.length ? '，分 ' + plan.length + ' 章' : '') + '。启用外部服务时将处理这些资料，可能消耗帮豆。', () => {
      if (this.data.view !== view || this.api !== api) return
      let itemId
      return change(this, async guard => {
        // 按有序版本和大纲绑定重试键。响应丢失后原样重试不重复建单。
        if (!this.taskIntent || this.taskIntent.intent !== intent) {
          const key = await api.operationKey()
          guard()
          this.taskIntent = { intent, key }
        }
        const row = await api.business('/reports', 'POST', { ...body, request_key: this.taskIntent.key })
        check(valid(row.id) && row.kind === 'report' && row.data.title === title &&
          row.request_key === this.taskIntent.key)
        itemId = row.id
      }, '', () => this.navigate({ tab: 2, detail: 'item', itemId, title: '报告任务' }))
    })
  }
}
module.exports = { readBuilder, builderHandlers }
