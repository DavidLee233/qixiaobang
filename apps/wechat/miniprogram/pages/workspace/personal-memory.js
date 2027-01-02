const { check, errorText } = require('../../api')
const { readMemories, categories, labels, fields, edited, matches, validId } = require('../../memories')
const { readMemoryCandidates, guard } = require('./memory-candidates')
const { extractionHandlers } = require('./memory-extraction')

const memoryFilter = { category: 0, query: '' }
const memoryData = { memoryLabels: labels, memoryFilters: ['全部分类', ...labels] }
const dataset = event => event.currentTarget.dataset
const candidates = 'memoryCandidates'

function ready(page, detail) {
  const d = page.data
  return page.api && d.signedIn && d.tab === 3 && d.detail === detail && d.view &&
    !d.covered && !page.hiddenPage && !d.loading && !d.busy && !page.memoryPrompt && !page.opsPrompt
}

function current(page, rev) {
  return page.api && page.revision === rev && page.data.signedIn && !page.data.covered && !page.hiddenPage
}

// 非幂等新增没有服务端去重契约。所有变更都只发送一次；超时或回执错配先刷新核对，
// 409 仅重读同一对象，绝不把旧内容套用到新版本。切号/撤权后丢弃旧弹窗和后续读取。
function confirm(page, title, content, operation) {
  const rev = page.revision
  const sameView = guard(page)
  const ticket = {}
  page.memoryPrompt = ticket
  const finish = answer => {
    if (page.memoryPrompt !== ticket) return
    page.memoryPrompt = null
    if (answer.confirm !== true || !sameView() || page.opsPrompt) return
    return page.perform(async () => {
      let receipt
      try {
        receipt = await page.api.business(operation.path, operation.method, operation.body)
      } catch (error) {
        if (!current(page, rev)) return
        if (error.status === 422) return { error: '请核对分类、名称、内容和有效期后再提交。' }
        if (error.status === 409) {
          const d = page.data
          const candidate = d.detail === candidates
          page.setData({ view: null, memoryDraft: null })
          const view = candidate ? await readMemoryCandidates(page.api, d.number) :
            await readMemories(page.api, d.itemId, d.number, d.memoryFilter)
          if (!current(page, rev)) return
          return { view, error: candidate ? '候选来源、版本或已有记忆冲突，已重新读取，请核对。' :
            '记忆已在其他端变更，已重新读取。旧内容未覆盖新版本。' }
        }
        return { view: null, memoryDraft: null, error: [403, 404].includes(error.status) ?
          '记录不可用或授权已变化，请重新核对。' : '提交结果未确认，请先刷新核对，勿重复提交。' }
      }
      if (!current(page, rev)) return
      page.setData({ view: null, memoryDraft: null, anchor: 'start', keyboard: 0 })
      check(operation.valid(receipt), '提交回执不匹配，请刷新核对，勿重复提交。')
      const target = operation.target(receipt)
      page.setData(target)
      let view
      try {
        view = target.detail === candidates ? await readMemoryCandidates(page.api, target.number) :
          await readMemories(page.api, target.itemId, target.number, page.data.memoryFilter)
      } catch (_) {
        return { error: '已收到回执，回读失败，请刷新核对，勿重复提交。' }
      }
      if (!current(page, rev)) return
      // 回读若仍显示旧 pending，不得直接开放重复确认；需用户主动再取当前状态。
      if (!operation.verified(view, receipt)) return { error: '回读与回执不一致，请刷新核对最新状态。' }
      return { view, hint: operation.success }
    })
  }
  wx.showModal({ title, content, confirmText: '确认', success: finish, fail: () => finish({}) })
}

function write(page, body) {
  const d = page.data
  const editing = d.detail === 'item'
  const id = d.itemId
  const version = editing ? body.version + 1 : 1
  confirm(page, editing ? '保存记忆变更？' : '新增个人记忆？',
    '「' + body.key + '」将保存到本人记忆，状态为' + (body.status === 'active' ? '启用' : '停用') + '。', {
      path: editing ? '/memories/' + id : '/memories', method: editing ? 'PUT' : 'POST', body,
      valid: row => validId(row.id) && (!editing || row.id === id) && row.version === version && matches(row, body),
      target: row => ({ detail: 'item', itemId: row.id, title: '我的记忆', number: 1,
        listNumber: editing ? d.listNumber : 1 }),
      verified: view => view.item.version === version && matches({ status: view.item.active ? 'active' : 'disabled',
        data: fields(view) }, body),
      success: '个人记忆已保存。'
    })
}

const memoryHandlers = {
  ...extractionHandlers,
  pickMemoryCategory(event) {
    const index = Number(event.detail.value)
    if (!Number.isInteger(index) || this.data.busy || this.data.tab !== 3) return
    if (this.data.memoryDraft && categories[index]) {
      this.setData({ memoryDraft: { ...this.data.memoryDraft, index } })
    } else if (!this.data.detail && memoryData.memoryFilters[index]) {
      this.setData({ memorySelection: index })
    }
  },
  filterMemories(event) {
    const d = this.data
    if (!this.api || !d.signedIn || d.tab !== 3 || d.detail || d.memoryDraft || d.busy ||
        d.loading || d.covered || this.hiddenPage || this.memoryPrompt) return
    const values = event.detail.value || {}
    const reset = dataset(event).reset
    const category = reset ? 0 : Number(values.category)
    const query = reset ? '' : (values.query || '').trim()
    if (!Number.isInteger(category) || category < 0 || category > categories.length || Array.from(query).length > 200) {
      return this.setData({ error: '请检查分类和搜索词，最多 200 字。' })
    }
    this.setData({ memoryFilter: { category, query }, memorySelection: null, number: 1, anchor: '',
      formKeys: [this.data.formKeys[0] + 1] })
    return this.reload()
  },
  openMemoryCandidates() {
    if (!ready(this, '') || this.data.memoryDraft) return
    return this.navigate({ detail: candidates, title: '记忆候选', listNumber: this.data.number })
  },
  editMemory() {
    const d = this.data
    if (d.memoryDraft || !(ready(this, '') || (ready(this, 'item') && d.view.item.writable))) return
    const body = fields(d.view)
    this.setData({ memoryDraft: { ...body, index: categories.indexOf(body.category) },
      hint: '', error: '', anchor: 'start' })
  },
  cancelMemory() {
    if (this.data.busy || !this.data.memoryDraft) return
    this.memoryPrompt = null
    this.setData({ memoryDraft: null, error: '', keyboard: 0, anchor: 'start' })
  },
  saveMemory(event) {
    const d = this.data
    if (!d.memoryDraft || !(ready(this, '') || (ready(this, 'item') && d.view.item.writable))) return
    try {
      write(this, edited(d.view, event.detail.value))
    } catch (error) {
      this.setData({ error: errorText(error) })
    }
  },
  actMemory(event) {
    if (!ready(this, 'item') || this.data.memoryDraft) return
    const { view, itemId, listNumber } = this.data
    const item = view.item
    if (!item.writable || item.id !== itemId) return
    const action = dataset(event).action
    if (action === 'toggle') return write(this, { ...fields(view), status: item.active ? 'disabled' : 'active' })
    if (action !== 'delete') return
    confirm(this, '删除个人记忆？', '删除「' + item.title + '」后将停止召回，不会删除来源聊天、会议或复盘。', {
      path: '/memories/' + itemId + '?version=' + item.version, method: 'DELETE',
      valid: row => row.id === itemId && row.version === item.version + 1 && row.status === 'deleted',
      target: () => ({ detail: '', itemId: '', title: '', number: listNumber }),
      verified: updated => !updated.rows.some(row => row.id === itemId), success: '已删除个人记忆。'
    })
  },
  decideMemory(event) {
    if (!ready(this, candidates)) return
    const { id, action } = dataset(event)
    const { view, number } = this.data
    const row = view.rows.find(item => item.id === id)
    const accept = action === 'confirm'
    if (!row || !row.pending || (accept ? !row.title || row.conflict : action !== 'reject')) return
    if (row.run && Number(dataset(event).version) !== row.version) return
    const status = accept ? 'accepted' : 'rejected'
    confirm(this, accept ? '确认加入个人记忆？' : '拒绝这条候选？',
      accept ? '将「' + row.title + '」保存为本人记忆，不覆盖已有记录。' :
        '拒绝后不写入本人记忆，来源记录保留。', {
        path: '/memory-candidates/' + id + '/' + action, method: 'POST', body: { version: row.version },
        valid: result => result.id === id && result.status === status && result.version === row.version + 1 &&
          (accept ? validId(result.memory_id) : result.memory_id === null),
        target: () => ({ detail: candidates, number, itemId: '' }),
        verified: (updated, result) => updated.rows.some(item => item.id === id && item.status === status &&
          item.version === result.version && item.memoryId === (result.memory_id || '')),
        success: accept ? '已确认，可返回我的记忆查看。' : '已拒绝这条候选。'
      })
  }
}

module.exports = { memoryHandlers, memoryData, memoryFilter, readMemoryCandidates }
