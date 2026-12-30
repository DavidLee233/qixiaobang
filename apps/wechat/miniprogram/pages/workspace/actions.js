// 在线行动中心仅保存导航所需的编号、页码和筛选。正文、凭证和成员列表只存在当前视图。
// 复用在线页的请求互斥、会话轮换与页面序号，避免旧请求在退出或换号后回填。
const { errorText } = require('../../api')
const { randomHex } = require('../../device')
const { filters, deadlines, actionList, readAction, assignees, dispatchBody, eventBody, writeAction,
  currentMember } = require('../../actions')
const { emptySelection, release, selectOptions, download } = require('./evidence')

const isAction = detail => ['actions', 'actionDetail', 'dispatch'].includes(detail)
const emptyActionForm = {
  ...emptySelection,
  operation: '', operationLabel: '', actionError: '', actionRetry: false, memberIndex: -1, dueDate: ''
}
const emptyActions = {
  ...emptyActionForm, actionOrigin: null, actionStatus: '', actionDeadline: '', dispatchVersion: 0, myMemberNumber: ''
}
const ready = page => page.api && page.data.signedIn && !page.hiddenPage && !page.data.covered &&
  !page.data.loading && !page.data.busy && !page.actionPrompt && page.data.view

async function readActions(page) {
  const { api, data: state, revision } = page
  const { detail, itemId, number, actionOrigin, actionStatus, dispatchVersion } = state
  if (detail === 'actionDetail') {
    const view = await readAction(api, itemId)
    if (revision === page.revision) page.currentAssignee = currentMember(view)
    return view
  }
  if (detail === 'dispatch') {
    const { ids, view } = await assignees(api, actionOrigin.itemId, dispatchVersion)
    // 完整成员编号只在本次派发期间供请求使用。旧请求不能覆盖新账号或新版本的选人顺序。
    if (revision === page.revision) page.assigneeIds = ids
    return view
  }
  return actionList(api, number, actionOrigin.itemId, actionStatus, state.actionDeadline)
}

function backAction(page) {
  const { detail, actionOrigin, actionStatus, listNumber } = page.data
  if (detail === 'actionDetail') {
    if (actionOrigin && actionOrigin.detail === 'dashboard') return page.navigate(actionOrigin)
    return page.navigate({ detail: 'actions', title: '行动中心', actionOrigin, actionStatus,
      actionDeadline: page.data.actionDeadline, number: listNumber })
  }
  return page.navigate(actionOrigin)
}

function origin(state) {
  const { itemId, number, listNumber, matterSource, matterReturn, detail, title } = state
  return { itemId, number, listNumber, matterSource, matterReturn, detail, title }
}

// 选人和派发之间，批准版本可能已失效。冲突后只查询本人可见的关联行动，
// 不自动打开原卡，也不把旧的选人结果或确认带入新的批准版本。
function verificationTarget(page) {
  return page.data.detail === 'dispatch'
    ? { detail: 'actions', title: '行动中心', dispatchVersion: 0, number: 1 } : {}
}

function refreshConflict(page, message) {
  page.setData({ ...emptyActionForm, ...verificationTarget(page), view: null, busy: false, anchor: '' })
  if (page.hiddenPage) return
  if (page.resumePending) return page.resume()
  return page.reload(message + ' 请核对最新记录。', true)
}

// 同一笔意图只生成一次随机键。未知结果时锁定表单，用户可刷新，或明确按原内容重试。
// 旧键、说明和凭证不下发到页面数据，不写本地存储。离开、刷新、失效及卸载都会清理。
async function send(page, view, body, revision) {
  if (!page.actionAttempt) {
    let key
    try {
      key = await randomHex()
    } catch (_) {
      return { actionError: '未生成请求标识，操作尚未提交，请重试。' }
    }
    if (revision !== page.revision || page.hiddenPage || page.data.covered) return
    page.actionAttempt = { key, body }
  }
  try {
    const updated = await writeAction(page.api, view, body, page.actionAttempt.key,
      page.currentAssignee, page.data.selectedFile)
    if (revision !== page.revision) return
    page.clearActionInput()
    page.currentAssignee = currentMember(updated)
    const recorded = body.operation ? body.version + 1 : 1
    const hint = updated.version > recorded
      ? '已核实 V' + recorded + ' 的操作，当前显示最新版本 V' + updated.version + '。'
      : body.operation ? '已记录本次操作。' : '行动已派发。'
    return { ...emptyActionForm, view: updated, detail: 'actionDetail', title: '行动详情',
      itemId: updated.id, dispatchVersion: 0, anchor: 'start', hint }
  } catch (error) {
    if (revision !== page.revision) return
    const message = errorText(error)
    // 网络结果未知时允许本人按原键重试一次。回执不匹配或再次失败后，清掉旧键和表单，
    // 只能通过刷新核对当前行动（新派发则核对关联列表），不能把最新版本用于重放旧操作。
    if (!page.data.actionRetry && (error.network || error.status === 408 || error.status >= 500)) {
      return { actionRetry: true, actionError: message + ' 结果待核对，可刷新或按原内容重试。' }
    }
    if (![400, 403, 404, 409, 422, 429].includes(error.status)) {
      page.clearActionInput()
      return { ...emptyActionForm, ...verificationTarget(page), view: null, anchor: 'start',
        problem: body.operation ? '无法确认操作结果，请刷新核对行动记录。' : '无法确认派发结果，请刷新核对关联行动。' }
    }
    page.actionAttempt = null
    if ([403, 404, 409].includes(error.status)) page.clearActionInput()
    if (error.status === 409) {
      // 旧事件刷新当前行动，重复派发或决定版本过期则查关联行动。均不自动重放写请求，
      // 也不继续持有旧的成员清单。若刚好切入后台，交给前台轮换后重读。
      return refreshConflict(page, message)
    }
    if ([403, 404].includes(error.status)) {
      return { ...emptyActionForm, view: null, problem: message, anchor: 'start' }
    }
    if (error.status === 422 && body.attachment_id) {
      release(page)
      return { ...emptySelection, actionRetry: false, actionError: message + ' 请重新选择附件或仅提交文字凭证。' }
    }
    return { actionRetry: false, actionError: message }
  }
}

function confirmAction(page, body) {
  const { view, operationLabel, memberIndex } = page.data
  const revision = page.revision
  const execute = () => page.perform(() => send(page, view, body, revision))
  page.setData({ actionError: page.data.actionRetry ? page.data.actionError : '', anchor: '', hint: '' })
  wx.hideKeyboard()
  if (!body.confirmed) return execute()
  const label = body.operation ? operationLabel : '派发行动'
  let content = body.operation
    ? view.title + ' · V' + body.version + (body.due_date ? '\n新截止日：' + body.due_date : '') +
      (body.operation === 'accept' ? '\n通过后进度将更新为 100%，行动结束。' :
        body.operation === 'cancel' ? '\n取消后无法继续推进。' : '\n本次操作将写入行动记录。')
    : body.title + '\n负责人：' + view.items[memberIndex].label + '\n截止日：' + body.due_date +
      '\n关联已批准的 V' + body.matter_version + '，负责人将看到行动内容，不会获得原件或决策卡权限。'
  if (body.operation === 'reassign') {
    content = view.title + ' · V' + body.version + '\n' + view.assignee_label + ' → ' +
      page.data.candidates[memberIndex].label + '。保留进度，新负责人可见历史文字，不继承他人附件权限。' +
      (view.status === 'pending_review' ? '待验收将转回进行中，需重新提交凭证。' : '')
  }
  if (body.attachment_id) content += '\n附件「' + page.data.selectedFile.name + '」将对派发人可见。'
  page.actionPrompt = body
  wx.showModal({
    title: '确认' + label + '？', content, confirmText: '确认',
    success: answer => {
      if (page.actionPrompt !== body) return
      page.actionPrompt = null
      if (answer.confirm && revision === page.revision && ready(page) && page.data.view === view) return execute()
    },
    fail: () => {
      if (page.actionPrompt !== body) return
      page.actionPrompt = null
      page.setData({ actionError: '未能打开确认窗口，请重试。' })
    }
  })
}

const actionHandlers = {
  clearActionInput() {
    release(this)
    this.currentAssignee = null
    this.assigneeIds = null
    this.actionAttempt = null
    this.actionPrompt = null
  },
  openActions() {
    const state = this.data
    if (state.detail === 'matter' ? !ready(this) : state.detail || state.tab !== 0) return
    return this.navigate({ detail: 'actions', title: '行动中心', actionOrigin: origin(state) })
  },
  openDispatch() {
    const state = this.data
    if (!ready(this) || state.detail !== 'matter' || !state.view.canDispatch || state.snapshotVersion ||
        state.view.status !== 'approved' || !this.api.isSelf(state.view.approver_id)) return
    return this.navigate({ detail: 'dispatch', title: '派发行动', actionOrigin: origin(state),
      dispatchVersion: state.view.version })
  },
  filterActions(event) {
    const actionStatus = event.currentTarget.dataset.status
    if (this.data.detail !== 'actions' || this.data.loading || this.data.busy || this.data.covered ||
        !filters.some(item => item.value === actionStatus)) return
    this.setData({ actionStatus, number: 1, anchor: '' })
    return this.reload()
  },
  filterDeadline(event) {
    const actionDeadline = event.currentTarget.dataset.deadline
    if (this.data.detail !== 'actions' || this.data.loading || this.data.busy || this.data.covered ||
        !deadlines.some(item => item.value === actionDeadline)) return
    this.setData({ actionDeadline, number: 1, anchor: '' })
    return this.reload()
  },
  openAction(event) {
    if (!ready(this) || this.data.detail !== 'actions') return
    const { view, number, actionOrigin, actionStatus } = this.data
    const row = view.rows[event.currentTarget.dataset.index]
    if (!row) return
    return this.navigate({ detail: 'actionDetail', title: '行动详情', itemId: row.id,
      listNumber: number, actionOrigin, actionStatus, actionDeadline: this.data.actionDeadline })
  },
  chooseOperation(event) {
    if (!ready(this) || this.data.detail !== 'actionDetail' || this.data.actionRetry) return
    const selected = this.data.view.operations.find(item => item.operation === event.currentTarget.dataset.operation)
    if (!selected || (selected.operation === this.data.operation && selected.operation !== 'reassign')) return
    release(this)
    this.assigneeIds = null
    this.setData({ ...emptyActionForm, operation: selected.operation, operationLabel: selected.label, hint: '' })
    if (selected.operation === 'reassign') return selectOptions(this)
  },
  chooseMember(event) {
    if (!ready(this) || this.data.actionRetry || (this.data.detail !== 'dispatch' && this.data.operation !== 'reassign')) return
    const memberIndex = Number(event.detail.value)
    if (Number.isInteger(memberIndex) && this.assigneeIds && this.assigneeIds[memberIndex]) {
      this.setData({ memberIndex, actionError: '' })
    }
  },
  browseEvidence(event) {
    if (!ready(this) || this.data.operation !== 'submit' || this.data.actionRetry) return
    const step = Number(event.currentTarget.dataset.step)
    const { filePage, fileMore } = this.data
    if (![1, -1].includes(step) || (step === 1 && filePage && !fileMore) || filePage + step < 1) return
    return selectOptions(this, filePage + step)
  },
  chooseEvidence(event) {
    if (!ready(this) || this.data.operation !== 'submit' || this.data.actionRetry) return
    const index = Number(event.currentTarget.dataset.index)
    if (index === -1) {
      this.selectedFileId = null
      return this.setData({ selectedFile: null })
    }
    if (!Number.isInteger(index) || !this.fileIds || !this.fileIds[index]) return
    this.selectedFileId = this.fileIds[index]
    this.fileIds = null
    this.setData({ ...emptySelection, selectedFile: this.data.fileRows[index], actionError: '' })
  },
  downloadEvidence(event) {
    if (!ready(this) || this.data.detail !== 'actionDetail' || this.data.actionRetry) return
    const version = Number(event.currentTarget.dataset.version)
    const entry = this.data.view.history.find(item => item.version === version && item.attachment)
    if (entry) return this.perform(() => download(this, entry))
  },
  chooseDueDate(event) {
    if (!ready(this) || this.data.actionRetry ||
        (this.data.detail !== 'dispatch' && this.data.operation !== 'extend')) return
    this.setData({ dueDate: event.detail.value })
  },
  submitAction(event) {
    if (!ready(this) || this.data.actionRetry) return
    const { view, detail, operation, memberIndex, dueDate } = this.data
    if (detail !== 'dispatch' && detail !== 'actionDetail') return
    let body
    try {
      const form = event.detail.value
      body = detail === 'dispatch' ? dispatchBody(view, this.assigneeIds && this.assigneeIds[memberIndex], dueDate, form) :
        eventBody(view, operation, dueDate, form, this.assigneeIds && this.assigneeIds[memberIndex], this.selectedFileId)
    } catch (error) {
      return this.setData({ actionError: errorText(error) })
    }
    return confirmAction(this, body)
  },
  retryAction() {
    if (!ready(this) || !this.data.actionRetry || !this.actionAttempt) return
    return confirmAction(this, this.actionAttempt.body)
  }
}

module.exports = { actionHandlers, filters, deadlines, emptyActions, emptyActionForm, isAction, readActions, backAction, refreshConflict }
