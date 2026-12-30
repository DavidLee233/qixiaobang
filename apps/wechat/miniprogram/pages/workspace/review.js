// 页面仅持有当前复盘和返回路由。待确认稿展示与编辑互斥，确认只针对刚读到的已保存版本。
// 所有写入复用在线页的互斥和会话代次检查。关闭、换号或刷新后不得继续使用旧弹窗与重试键。
const { errorText } = require('../../api')
const { randomHex } = require('../../device')
const { earliestDate } = require('../../actions')
const { choices, paragraphs, memoryFields, readReview, dashboardReview, saveBody, writeReview } = require('../../review')

const emptyReviewInput = {
  reviewEditing: false, reviewRetry: false, reviewError: '', reviewPick: {}, reviewToday: ''
}
const reviewData = {
  reviewChoices: choices, reviewParagraphs: paragraphs, memoryFields,
  memoryControl: '可在支持记忆管理的客户端中停用或删除，过期、停用或删除后停止召回。',
  periodFields: [{ key: 'period_start', label: '开始日期' }, { key: 'period_end', label: '结束日期' }],
  valueFields: [{ key: 'target', label: '目标值' }, { key: 'actual', label: '实际值' }]
}

function available(page, detail) {
  const d = page.data
  return page.api && d.signedIn && d.detail === detail && d.view && !page.hiddenPage &&
    !d.busy && !d.loading && !d.covered && !page.reviewPrompt
}

function editable(page) {
  if (!available(page, 'review') || page.data.reviewRef.memoryId || page.data.shareEditing) return false
  const review = page.data.view.review
  return !review || review.status === 'pending'
}

function editor(review) {
  const { period_start = '', period_end = '', valid_until = '', direction = '', next_step = '' } = review || {}
  return { ...emptyReviewInput, reviewEditing: true, reviewToday: earliestDate(),
    reviewPick: { period_start, period_end, valid_until, direction, next_step } }
}

async function loadReview(api, ref) {
  const result = ref.fromDashboard ? await dashboardReview(api, ref) : { view: await readReview(api, ref) }
  return { ...result, ...(result.view.review ? emptyReviewInput : editor(null)) }
}

// 新复盘与原稿共用保存接口，确认和放弃的正文没有表单字段。只有用户在独立弹窗确认后才调用。
// 超时后只允许一次相同正文、同键的人工重试，版本冲突只刷新读取，不能向新稿重放旧操作。
async function send(page, operation, body, revision) {
  const { reviewRef, view, reviewRetry } = page.data
  if (!page.reviewAttempt) {
    let key
    try {
      key = await randomHex()
    } catch (_) {
      return { reviewError: '无法生成请求标识，尚未提交，请重试。' }
    }
    if (page.revision !== revision || page.hiddenPage || page.data.covered) return
    page.reviewAttempt = { operation, body, key }
  }
  try {
    const { updated, advanced } = await writeReview(page.api, reviewRef, view, operation, body, page.reviewAttempt.key)
    if (revision !== page.revision) return
    page.clearReviewInput()
    const result = { ...emptyReviewInput, view: updated, anchor: 'start' }
    if (advanced) return { ...result, error: '复盘已有后续更新，请核对当前版本和处理状态。' }
    const hints = {
      save: '已保存复盘，尚未写入记忆。', confirm: '已将经验和适用条件写入本人在本企业的经营记忆。',
      dismiss: '已放弃沉淀，复盘保留供查阅。'
    }
    return { ...result, hint: hints[operation] }
  } catch (error) {
    if (revision !== page.revision) return
    const message = errorText(error)
    if (!reviewRetry && (error.network || error.status === 408 || error.status >= 500)) {
      return { reviewRetry: true, reviewError: '结果待核对。请刷新或按原内容重试一次。' }
    }
    page.clearReviewInput()
    if (error.status === 409) {
      // 版本冲突即刻销毁旧稿与授权信息。GET 若再报冲突或已撤权，只显示错误，避免循环刷新。
      page.setData({ ...emptyReviewInput, view: null, busy: false, anchor: '' })
      if (page.hiddenPage) return
      if (page.resumePending) return page.resume()
      return page.reload(message + ' 请核对最新复盘。', true)
    }
    if ([400, 422, 429].includes(error.status)) {
      return { reviewRetry: false, reviewError: message, reviewToday: earliestDate() }
    }
    const problem = [403, 404].includes(error.status) ? message : '未能核实操作结果，请刷新核对复盘。'
    return { ...emptyReviewInput, view: null, problem, anchor: 'start' }
  }
}

function submit(page, operation, body) {
  const { view, reviewRetry } = page.data
  const revision = page.revision
  const execute = () => page.perform(() => send(page, operation, body, revision))
  page.setData({ anchor: '', hint: '', error: '', reviewError: reviewRetry ? page.data.reviewError : '' })
  wx.hideKeyboard()
  if (operation === 'save') return execute()
  const confirm = operation === 'confirm'
  const review = view.review
  const prompt = { operation, version: review.version }
  page.reviewPrompt = prompt
  wx.showModal({
    title: confirm ? '确认写入经营记忆？' : '放弃沉淀这份经验？',
    confirmText: confirm ? '确认写入' : '放弃沉淀',
    content: '复盘 V' + review.version + ' · ' + review.indicator + '\n' + (confirm
      ? '仅将经验和适用条件写入本人在本企业的经营记忆，不共享给同事。有效至 ' + review.valid_until +
        '（含当天）。' + reviewData.memoryControl + '确认后复盘只读。'
      : '本次不写入记忆。复盘仍可查阅，放弃后无法修改或再次确认。'),
    success: answer => {
      if (page.reviewPrompt !== prompt) return
      page.reviewPrompt = null
      if (!answer.confirm || revision !== page.revision || !editable(page) ||
          page.data.reviewEditing || page.data.view !== view || view.review.version !== body.version) return
      if (confirm && !reviewRetry && review.valid_until < earliestDate()) {
        return page.setData({ reviewError: '经验已到期，请修改有效期并重新保存。' })
      }
      return execute()
    },
    fail: () => {
      if (page.reviewPrompt !== prompt) return
      page.reviewPrompt = null
      page.setData({ reviewError: '未能打开确认窗口，请重试。' })
    }
  })
}

const reviewHandlers = {
  clearReviewInput() {
    this.reviewAttempt = null
    this.reviewPrompt = null
  },
  openReview() {
    if (!available(this, 'actionDetail')) return
    const { view, itemId, actionOrigin, actionStatus, actionDeadline, listNumber } = this.data
    if (view.status !== 'completed' || !view.is_dispatcher || view.id !== itemId) return
    return this.navigate({ detail: 'review', title: '经营复盘', itemId,
      reviewRef: { action_id: itemId, action_version: view.version,
        matter_id: view.matter_id, matter_version: view.matter_version },
      reviewBack: { detail: 'actionDetail', title: '行动详情', itemId, actionOrigin, actionStatus, actionDeadline, listNumber } })
  },
  openMemoryReview() {
    if (!available(this, 'item') || this.data.tab !== 3) return
    const { view, title, itemId, listNumber, number } = this.data
    if (!view.item || !view.item.review_id || view.item.id !== itemId) return
    return this.navigate({ detail: 'review', title: '经营复盘', itemId: view.item.review_id,
      reviewRef: { action_id: view.item.review_id, memoryId: itemId },
      reviewBack: { detail: 'item', title, itemId, listNumber, number } })
  },
  editReview() {
    if (!editable(this) || !this.data.view.review || this.data.reviewRetry) return
    this.setData({ ...(this.data.reviewEditing ? emptyReviewInput : editor(this.data.view.review)),
      hint: '', error: '', anchor: 'reviewBody' })
  },
  pickReview(event) {
    const summary = available(this, 'summary') && !this.data.view.blocked && !this.enterprisePrompt
    if ((!summary && !editable(this)) || !this.data.reviewEditing || this.data.reviewRetry || this.data.enterpriseRetry) return
    const { field, value } = event.currentTarget.dataset
    const select = ['direction', 'next_step'].includes(field)
    if (select ? !choices[field].some(item => item.value === value)
      : !['period_start', 'period_end', 'valid_until'].includes(field)) return
    this.setData({ reviewPick: { ...this.data.reviewPick, [field]: select ? value : event.detail.value },
      reviewError: '' })
  },
  saveReview(event) {
    if (!editable(this) || !this.data.reviewEditing || this.data.reviewRetry) return
    const { reviewRef, view, reviewPick } = this.data
    let body
    try {
      body = saveBody(reviewRef, view.review, { ...event.detail.value, ...reviewPick })
    } catch (error) {
      return this.setData({ reviewError: errorText(error), reviewToday: earliestDate() })
    }
    return submit(this, 'save', body)
  },
  resolveReview(event) {
    if (!editable(this) || this.data.reviewEditing || this.data.reviewRetry) return
    const { review } = this.data.view
    const { operation } = event.currentTarget.dataset
    if (!review || !['confirm', 'dismiss'].includes(operation)) return
    if (operation === 'confirm' && review.valid_until < earliestDate()) {
      return this.setData({ reviewError: '经验已到期，请修改有效期并重新保存。' })
    }
    return submit(this, operation, { version: review.version, confirmed: true })
  },
  retryReview() {
    if (!editable(this) || !this.data.reviewRetry || !this.reviewAttempt) return
    const { operation, body } = this.reviewAttempt
    return submit(this, operation, body)
  }
}

module.exports = { reviewHandlers, reviewData, emptyReviewInput, loadReview, editor }
