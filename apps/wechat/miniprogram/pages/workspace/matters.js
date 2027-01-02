// 事项沿用在线页的 revision、perform 和前台轮换机制。返回栈只保存路由和页码，
// 不保存旧卡片。进入列表、详情、历史和返回上一级都独立请求，交给服务端重新验权。
const { errorText } = require('../../api')
const { randomHex } = require('../../device')
const { outcomes, matterList, readMatter, decision, decide } = require('../../matters')
const { emptyAuthor, authorHandlers, resetAuthor, editorFields } = require('./matter-author')

const emptyDecision = { outcome: '', selected_option_id: '', decisionError: '', privateSource: null, ...emptyAuthor }
const emptyMatters = {
  ...emptyDecision, matterSource: null, matterReturn: null, snapshotVersion: 0
}
const isMatter = detail => ['matters', 'matter', 'snapshot'].includes(detail)
const canEdit = page => {
  const { signedIn, busy, loading, covered, detail, view } = page.data
  return signedIn && !busy && !loading && !covered && !page.hiddenPage &&
    detail === 'matter' && view && view.status === 'pending' && view.can_decide && !page.data.authorRetry
}

function readMatters(api, state) {
  return state.detail === 'matters'
    ? matterList(api, state.number, state.matterSource)
    : readMatter(api, state.itemId, state.snapshotVersion)
}

function route(state) {
  const { itemId, listNumber, matterSource, matterReturn } = state
  return { itemId, listNumber, matterSource, matterReturn }
}

function backMatter(page) {
  const state = page.data
  if (!state.authorRetry && (state.authorDraft || state.approverRows)) return page.cancelCard()
  if (state.detail === 'snapshot') {
    return page.navigate({ ...route(state), detail: 'matter', title: '决策卡' })
  }
  if (state.detail === 'matter') {
    // 从指标关联进入单张本人决策卡，返回时按指标编号重新取详情，保留原筛选与页码。
    if (state.matterReturn && ['metric', 'dashboard'].includes(state.matterReturn.detail)) {
      return page.navigate(state.matterReturn)
    }
    return page.navigate({ ...route(state), itemId: '', detail: 'matters',
      number: state.listNumber, title: '经营事项' })
  }
  return page.navigate(state.matterReturn || {})
}

// 请求键与本次确认的完整内容绑定，只存在页面实例内。未知结果允许用户核对后
// 用同一内容、同一键再次确认。改动理由、方案或结果必须先刷新，防止两种决定竞相生效。
function sameRequest(previous, body) {
  return previous.version === body.version && previous.outcome === body.outcome &&
    previous.reason === body.reason && previous.selected_option_id === body.selected_option_id
}

async function sendDecision(page, view, body, revision) {
  if (!page.matterAttempt) {
    let key
    try {
      key = await randomHex()
    } catch (_) {
      // 键生成失败时请求还未发出，允许用户原地重试，不能用设备编号或时间戳替代。
      return { decisionError: '无法生成本次请求标识，处理尚未提交，请重试。' }
    }
    if (page.revision !== revision || page.hiddenPage || page.data.covered) return
    page.matterAttempt = { key, body }
  }
  try {
    const updated = await decide(page.api, view.id, body, page.matterAttempt.key)
    if (page.revision !== revision) return
    page.matterAttempt = null
    return { view: updated, ...emptyDecision, hint: '已记录处理结果。', anchor: 'start' }
  } catch (error) {
    if (page.revision !== revision) return
    const message = errorText(error)
    if ([403, 404, 409].includes(error.status)) {
      // 撤权、撤回、修订均不得保留可操作旧卡，也不把旧理由自动重放到新版本。
      page.matterAttempt = null
      return { view: null, ...emptyDecision, anchor: 'start', problem: message +
        (error.status === 409 ? ' 请刷新并核对最新版本。' : ' 请返回事项列表。') }
    }
    if ([400, 422, 429].includes(error.status)) {
      page.matterAttempt = null
      return { decisionError: message }
    }
    return { decisionError: message + ' 结果待核对，请刷新或按原内容重试。' }
  }
}

const matterActions = {
  inspectSource: require('./matter-sources').inspectSource,
  ...authorHandlers,
  clearMatterInput() {
    resetAuthor(this)
    this.matterAttempt = null
    this.matterPrompt = null
  },
  openMatters(event) {
    const { detail, tab, itemId, title, number, listNumber, view } = this.data
    let matterSource = null
    if (detail === 'intelligence' && view && this.api.isAdmin()) {
      if (!view.source || view.source.kind !== 'intelligence') return
      matterSource = { ...view.source, version: view.sourceVersion || 0 }
    } else if (detail === 'item' && view) {
      const row = tab === 0 ? view.rows[event.currentTarget.dataset.index] : view
      if (!row || !row.source) return
      matterSource = { ...row.source, version: row.sourceVersion || 0 }
    } else if (detail || tab !== 0) return
    return this.navigate({ detail: 'matters', title: '经营事项', matterSource,
      matterReturn: { detail, itemId, title, number, listNumber, onlyUnread: this.data.onlyUnread,
        dashboardReturn: this.data.dashboardReturn } })
  },
  openMatter(event) {
    const state = this.data
    if (state.detail !== 'matters' || !state.view || state.authorDraft) return
    const row = state.view.rows[event.currentTarget.dataset.index]
    if (!row) return
    return this.navigate({ ...route(state), detail: 'matter', title: '决策卡',
      itemId: row.id, listNumber: state.number })
  },
  openVersion(event) {
    const state = this.data
    if (state.detail !== 'matter' || !state.view || state.authorDraft) return
    const entry = state.view.history[event.currentTarget.dataset.index]
    if (!entry) return
    return this.navigate({ ...route(state), detail: 'snapshot', title: '版本记录', snapshotVersion: entry.version })
  },
  chooseOutcome(event) {
    const outcome = event.currentTarget.dataset.outcome
    if (!canEdit(this) || this.matterPrompt || !outcomes.some(item => item.value === outcome)) return
    if (outcome !== this.data.outcome) this.setData({ ...emptyDecision, outcome })
  },
  chooseOption(event) {
    if (!canEdit(this) || this.matterPrompt || this.data.outcome !== 'approved') return
    const option = this.data.view.card.options[event.currentTarget.dataset.index]
    if (option) this.setData({ selected_option_id: option.id, decisionError: '' })
  },
  confirmDecision(event) {
    if (!canEdit(this) || this.matterPrompt) return
    const { view, outcome, selected_option_id } = this.data
    let body
    try {
      body = decision(view, outcome, selected_option_id, event.detail.value.reason)
    } catch (error) {
      return this.setData({ decisionError: errorText(error) })
    }
    if (this.matterAttempt && !sameRequest(this.matterAttempt.body, body)) {
      return this.setData({ decisionError: '上次结果尚未确认，请先刷新查看最新版本。' })
    }
    const revision = this.revision
    const label = outcomes.find(item => item.value === outcome).label
    const option = view.card.options.find(item => item.id === body.selected_option_id)
    this.setData({ decisionError: '', anchor: '' })
    wx.hideKeyboard()
    this.matterPrompt = body
    wx.showModal({
      title: '确认' + label + '？', confirmText: '确认',
      content: view.title + ' · V' + view.version + (option ? '\n批准方案：' + option.name : '') +
        '\n处理理由将随此版本记录，提交后如有修订需重新决策。',
      success: answer => {
        if (this.matterPrompt !== body) return
        this.matterPrompt = null
        if (!answer.confirm || revision !== this.revision || !canEdit(this) || view !== this.data.view) return
        return this.perform(() => sendDecision(this, view, body, revision))
      },
      fail: () => {
        if (this.matterPrompt !== body) return
        this.matterPrompt = null
        this.setData({ decisionError: '未能打开确认窗口，请重试。' })
      }
    })
  }
}

module.exports = { matterActions, emptyMatters, emptyDecision, outcomes, isMatter, readMatters, backMatter, editorFields }
