// 作者操作只在已登录的在线事项页生效。草稿、候选人和重试均为本页临时状态，
// 离开或重新取数后作废。弹窗、随机数和回执分别核对页面代次，防止旧账号回填。
const { errorText } = require('../../api')
const { randomHex } = require('../../device')
const { kinds } = require('../../matters')
const { sourceHandlers, sourceChange, verifyTask } = require('./matter-sources')
const { editorFields, fields, cardBody, forApproval, approvers, writeCard, versionOk } = require('../../matter-author')

const emptyAuthor = { authorDraft: null, authorError: '', authorRetry: false, approverRows: null,
  approverIndex: -1, authorDirty: false, sourcePicker: null }
const clean = { ...emptyAuthor, hint: '', error: '', anchor: 'start' }
const allowed = (page, op, performing = false) => {
  const { signedIn, busy, covered, loading, detail, view, itemId, snapshotVersion } = page.data
  if (!page.api || page.hiddenPage || !signedIn || (busy && !performing) || covered || loading ||
      !view || snapshotVersion || page.matterPrompt || page.matterAttempt) return false
  if (op === 'create') return detail === 'matters' && !itemId
  if (detail !== 'matter' || !view.is_owner || itemId !== view.id || !versionOk(view.version)) return false
  if (op === 'edit') return view.status !== 'pending'
  if (op === 'submit') return view.status === 'draft'
  return op === 'withdraw' && view.status === 'pending'
}
const saving = page => page.data.detail === 'matters' ? 'create' : 'edit'
const editing = page => page.data.authorDraft && !page.data.authorRetry && allowed(page, saving(page))
const rowsOf = (draft, group) => ['options', 'facts', 'sources'].includes(group) && draft[group]
const indexOk = (rows, index) => Number.isInteger(index) && index >= 0 && index < rows.length
const tips = { create: '已保存私人草稿。', edit: '已保存新版本，请重新发起审批。',
  submit: '已提交，等待指定管理员处理。', withdraw: '已撤回，当前版本仅自己可见。' }

function resetAuthor(page) {
  page.authorAttempt = null
  page.approverList = null
  page.authorSerial = 0
}

function discard(page) {
  if (page.data.busy || page.data.covered || page.hiddenPage || page.matterPrompt) return
  const close = () => {
    resetAuthor(page)
    page.setData(clean)
  }
  if (!page.data.authorDirty) return close()
  const token = {}
  page.matterPrompt = token
  wx.hideKeyboard()
  wx.showModal({
    title: '放弃本次编辑？', content: '离开后，未保存的内容会丢失。', confirmText: '放弃',
    success: result => {
      if (page.matterPrompt !== token) return
      page.matterPrompt = null
      if (result.confirm && editing(page)) close()
    },
    fail: () => { if (page.matterPrompt === token) page.matterPrompt = null }
  })
}

async function persist(page, attempt, revision) {
  const { api, data: { view, authorDraft } } = page
  // perform 在确认后已占用 busy。复核每个异步边界的原页面、作者权限、草稿和卡片版本，
  // 避免中途撤权或切页后继续请求下一份私有原件，或将旧确认用于另一份卡片。
  const current = () => page.revision === revision && page.api === api && page.data.view === view &&
    page.data.authorDraft === authorDraft && allowed(page, attempt.operation, true) &&
    (attempt.operation === 'create' || (view.id === attempt.id && view.version === attempt.body.version))
  if (!current()) return
  if (!attempt.key) {
    // 手填期间来源可能变化。首次保存前逐条复核本次追加的任务，失败保留表单并停止；
    // 不是事务锁，仍由后端写入时对全部引用做最终核验。结果未知的重试只走原键。
    for (const ref of attempt.additions || []) {
      try {
        await verifyTask(api, ref)
      } catch (_) {
        if (!current()) return
        return { authorError: '无法核实' + ref.label + '「' + ref.title +
          '」，本次未保存。请重试或移除后重新选择。', anchor: 'card-error' }
      }
      if (!current()) return
    }
    try {
      attempt.key = await randomHex()
    } catch (_) {
      if (!current()) return
      return { authorError: '未能生成请求标识，本次尚未发送，请重试。' }
    }
    if (!current()) return
  }
  try {
    const saved = await writeCard(api, attempt)
    if (!current()) return
    resetAuthor(page)
    return { ...clean, outcome: '', selected_option_id: '', decisionError: '',
      detail: 'matter', title: '决策卡', itemId: saved.id, view: saved,
      number: 1, listNumber: attempt.operation === 'create' ? page.data.number : page.data.listNumber,
      hint: tips[attempt.operation] }
  } catch (error) {
    if (!current()) return
    const message = errorText(error)
    if (error.network || error.status === 408 || error.status >= 500) {
      // 未知结果锁住原输入。恢复只重发原键、原版本、原接收人，不因再次点击构造新请求。
      page.authorAttempt = attempt
      return { authorRetry: true, authorError: '结果待核对。请刷新查看，或按原内容重试。', anchor: 'start' }
    }
    page.authorAttempt = null
    if ([400, 422, 429].includes(error.status)) {
      page.approverList = null
      return { authorError: message, approverRows: null, approverIndex: -1, authorRetry: false }
    }
    resetAuthor(page)
    if (error.status === 409) {
      // 丢弃旧表单，按原路径只读一次。冲突既可能来自另一端修订，也可能来自来源变更。
      page.setData({ ...clean, busy: false, view: null })
      if (page.hiddenPage) return
      if (page.resumePending) return page.resume()
      return page.reload(message + ' 请核对最新版本和关联来源。', true)
    }
    return { ...clean, view: null, problem: [403, 404].includes(error.status) ? message :
      '无法核实操作回执，请刷新查看最新记录。' }
  }
}

function confirm(page, attempt) {
  const { revision, data: { view } } = page
  const token = {}
  page.matterPrompt = token
  wx.hideKeyboard()
  wx.showModal({
    title: attempt.title, content: attempt.content, confirmText: '确认',
    success: result => {
      if (page.matterPrompt !== token) return
      page.matterPrompt = null
      if (!result.confirm || page.revision !== revision || view !== page.data.view ||
          !allowed(page, attempt.operation)) return
      return page.perform(() => persist(page, attempt, revision))
    },
    fail: () => {
      if (page.matterPrompt !== token) return
      page.matterPrompt = null
      page.setData({ authorError: '未打开确认窗口，本次未提交。' })
    }
  })
}

const authorHandlers = {
  ...sourceHandlers(editing),
  editCard() {
    const { view, matterSource, authorDraft, authorRetry, approverRows } = this.data
    const op = saving(this)
    if (!allowed(this, op) || authorDraft || authorRetry || approverRows) return
    let draft
    if (op === 'edit') {
      draft = { ...view.card, facts: view.card.facts.map(f => ({ ...f, uid: ++this.authorSerial })),
        options: view.card.options.map(option => ({ ...option })), sources: view.card.sources.slice() }
    } else {
      draft = { facts: [], options: [], sources: [] }
      for (const spec of fields) draft[spec.key] = ''
      if (matterSource) {
        if (!versionOk(matterSource.version)) return this.setData({ authorError: '该来源暂无有效版本，请返回原件刷新。' })
        const { kind, id, version } = matterSource
        draft.sources.push({ kind, id, version, label: kinds[kind], index: 0 })
      }
    }
    this.setData({ ...clean, privateSource: null, authorDraft: draft })
  },
  cardInput(event) {
    if (!editing(this)) return
    const { group, index, key } = event.currentTarget.dataset
    const value = event.detail.value
    let path = 'authorDraft.'
    if (group) {
      if (!['facts', 'options'].includes(group) || !indexOk(this.data.authorDraft[group], index)) return
      if (key === 'verified' && group === 'facts') {
        if (typeof value !== 'boolean') return
      } else if (!editorFields[group].some(spec => spec.key === key) || typeof value !== 'string') return
      path += group + '[' + index + '].'
    } else if (!fields.some(spec => spec.key === key) || typeof value !== 'string') return
    this.setData({ [path + key]: value, authorError: '', authorDirty: true })
  },
  changeCardRows(event) {
    if (!editing(this)) return
    const { group, index } = event.currentTarget.dataset
    const draft = this.data.authorDraft
    const rows = rowsOf(draft, group)
    if (!rows) return
    const list = rows.slice()
    if (index !== undefined) {
      if (!indexOk(list, index)) return
      if (group === 'sources') {
        const { id, kind, version } = event.currentTarget.dataset
        const row = list[index]
        if ((this.data.sourcePicker && this.data.sourcePicker.checking) || (id !== undefined &&
            (row.id !== id || row.kind !== kind || row.version !== version))) return
        list.splice(index, 1)
        return this.setData(sourceChange(this, list))
      }
      list.splice(index, 1)
    } else if (group === 'facts' && list.length < 12) {
      list.push({ uid: ++this.authorSerial, statement: '', source: '', verified: false })
    } else if (group === 'options' && list.length < 5) {
      let id
      // 同一次修订中删掉的旧方案也不能被新方案冒用，防止比较历史时误认同一项。
      const previous = saving(this) === 'edit' ? this.data.view.card.options : []
      do { id = 'option-' + (++this.authorSerial) } while (previous.some(row => row.id === id))
      list.push({ id, name: '', benefit: '', cost: '', risk: '' })
    } else return
    this.setData({ ['authorDraft.' + group]: list, authorDirty: true, authorError: '' })
  },
  cancelCard() {
    if (this.data.sourcePicker) return this.closeCardSources()
    if (!this.data.authorRetry && (this.data.authorDraft || this.data.approverRows)) return discard(this)
  },
  saveCard() {
    if (!editing(this) || (this.data.sourcePicker && this.data.sourcePicker.checking)) return
    try {
      const { view, itemId, authorDraft } = this.data
      const card = cardBody(authorDraft)
      const operation = saving(this)
      const revise = operation === 'edit'
      if (this.data.sourcePicker) this.closeCardSources()
      confirm(this, { operation, id: itemId, body: revise ? { card, version: view.version } : { card },
        additions: authorDraft.sources.filter(ref => ref.execution !== undefined),
        expected: card, title: revise ? '保存为新版本？' : '保存私人草稿？',
        content: card.title + (revise ? '\n基于 V' + view.version + ' 修订，原决定留在历史，新版需重新审批。' :
          '\n仅自己可见，保存后可另行提交审批。') + (card.sources.length ? '\n保留 ' + card.sources.length + ' 条私有来源。' : '') })
    } catch (error) {
      this.setData({ authorError: errorText(error), anchor: 'card-error' })
    }
  },
  chooseApprover() {
    const { view, authorDraft, authorRetry, approverRows } = this.data
    if (!allowed(this, 'submit') || authorDraft || authorRetry || approverRows) return
    const revision = this.revision
    return this.perform(async () => {
      try {
        forApproval(cardBody(view.card))
        const rows = await approvers(this.api)
        if (revision !== this.revision || this.hiddenPage || this.data.covered) return
        this.approverList = rows
        // 首行只是提示。仅一位管理员时也必须主动点选，防止默认选中首人。
        return { ...clean, approverRows: ['请选择在职管理员', ...rows.map(row => row.label)] }
      } catch (error) {
        if ([403, 404].includes(error.status)) return { ...clean, view: null, problem: errorText(error) }
        return { authorError: errorText(error) }
      }
    })
  },
  pickApprover(event) {
    if (!allowed(this, 'submit') || this.data.authorRetry || !this.approverList) return
    const index = Number(event.detail.value) - 1
    this.setData({ approverIndex: indexOk(this.approverList, index) ? index : -1, authorError: '' })
  },
  submitCard() {
    const { view, approverIndex, authorRetry, authorDraft } = this.data
    if (!allowed(this, 'submit') || authorRetry || authorDraft || !this.approverList) return
    const target = this.approverList[approverIndex]
    if (!target) return this.setData({ authorError: '请先选择本企业审批人。' })
    confirm(this, { operation: 'submit', id: view.id, expected: cardBody(view.card),
      body: { version: view.version, approver_id: target.id, confirmed: true }, title: '确认发起审批？',
      content: view.title + ' · V' + view.version + '\n' + target.label + '\n编号 ' + target.id +
        '\n该管理员将看到整张卡片，包括手填出处。私有来源编号和原件不会共享。' })
  },
  withdrawCard() {
    if (!allowed(this, 'withdraw') || this.data.authorRetry) return
    const { view } = this.data
    let expected
    try {
      expected = cardBody(view.card)
    } catch (error) {
      return this.setData({ authorError: errorText(error) + ' 请刷新核对。' })
    }
    confirm(this, { operation: 'withdraw', id: view.id, expected,
      body: { version: view.version }, title: '撤回审批？',
      content: view.title + ' · V' + view.version + '\n撤回后恢复为私人草稿，原审批人不能继续处理。' })
  },
  retryCard() {
    const attempt = this.authorAttempt
    if (attempt && this.data.authorRetry && allowed(this, attempt.operation)) confirm(this, attempt)
  }
}

module.exports = { emptyAuthor, editorFields, authorHandlers, resetAuthor }
