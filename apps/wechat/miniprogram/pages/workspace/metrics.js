// 经营指标中心使用在线页的会话代次和写入互斥。路由只保留编号、筛选与页码；
// 指标表单、情报选择、分析和请求键随刷新、后台轮换、换号和离开清空。
const { check, errorText } = require('../../api')
const { choices } = require('../../review')
const { earliestDate } = require('../../actions')
const { ready, confirmWrite } = require('./enterprise-write')
const { metricData, readMetrics, intelligencePage, analysisBody, analyze, metricBody,
  metricUnits, metricText } = require('../../metrics')

const isMetric = detail => detail === 'metrics' || detail === 'metric'
const emptyAnalysis = { metricTasks: null, metricTask: null, metricImpact: '', metricReason: '', metricAnalysis: null }
const emptyMetricInput = { ...emptyAnalysis, metricEditing: false, metricPick: {}, metricToday: '',
  metricInputUnits: metricUnits('') }
const dataset = event => event.currentTarget.dataset
const usable = (page, detail) => ready(page, detail) && page.api.isAdmin() && page.data.view && !page.data.enterpriseRetry
const canAnalyze = page => usable(page, 'metric') && !page.data.metricEditing
const clean = { enterpriseError: '', error: '', hint: '' }

function metricRoute(state) {
  const { metricRisk, metricHome, itemId, listNumber, dashboardReturn, dashboardDirect } = state
  return { detail: 'metric', title: '指标详情', itemId, metricRisk, metricHome, listNumber, dashboardReturn, dashboardDirect }
}

// 获取情报和传入分析均只读，不带确认标志和请求键。冲突后废弃旧分析；
// 情报撤权不自动降级为不带情报的决策，须由本人重新选择生成方式。
function readImpact(page, work) {
  const revision = page.revision
  page.setData({ enterpriseError: '', metricAnalysis: null })
  return page.perform(async () => {
    try {
      return await work()
    } catch (error) {
      if (revision !== page.revision) return
      const message = errorText(error)
      if (error.status === 409) {
        page.setData({ ...emptyMetricInput, view: null, busy: false })
        if (page.hiddenPage) return
        if (page.resumePending) return page.resume()
        return page.reload(message + ' 请重新核对指标和情报。', true)
      }
      if ([403, 404].includes(error.status)) {
        return { ...emptyMetricInput, view: null, problem: message, anchor: 'start' }
      }
      return { enterpriseError: message }
    }
  })
}

const metricHandlers = {
  openMetrics() {
    if (!ready(this, '') || !this.api.isAdmin() || this.data.tab !== 0) return
    return this.navigate({ detail: 'metrics', title: '经营指标中心', metricHome: this.data.number })
  },
  backMetric() {
    const { detail, metricHome, metricRisk, listNumber, metricEditing, enterpriseRetry } = this.data
    if (metricEditing && !enterpriseRetry) return this.editMetric()
    // 风险条目直达单个指标；健康度先到指标中心，两条路径的返回层级不同。
    const { dashboardReturn, dashboardDirect } = this.data
    if (dashboardReturn && (dashboardDirect || detail === 'metrics')) return this.navigate(dashboardReturn)
    if (detail === 'metrics') return this.navigate({ number: metricHome })
    return this.navigate({ detail: 'metrics', title: '经营指标中心', metricRisk, metricHome, number: listNumber,
      dashboardReturn })
  },
  filterMetrics(event) {
    const metricRisk = dataset(event).risk
    if (!ready(this, 'metrics') || !this.api.isAdmin() || this.data.metricEditing ||
        !metricData.metricFilters.some(item => item.value === metricRisk)) return
    this.setData({ metricRisk, number: 1, anchor: '' })
    return this.reload()
  },
  openMetric(event) {
    if (!usable(this, 'metrics') || this.data.metricEditing) return
    const row = this.data.view.rows[dataset(event).index]
    if (row) return this.navigate({ ...metricRoute(this.data), itemId: row.id, listNumber: this.data.number })
  },
  editMetric() {
    const { detail, metricEditing } = this.data
    if (!isMetric(detail) || !usable(this, detail)) return
    this.setData({ ...clean, ...emptyMetricInput, metricEditing: !metricEditing, metricToday: earliestDate(),
      metricInputUnits: metricUnits(!metricEditing && detail === 'metric' ? this.data.view.unit : ''),
      anchor: 'start' })
  },
  metricUnitInput(event) {
    if (!usable(this, 'metrics') || !this.data.metricEditing) return
    this.setData({ metricInputUnits: metricUnits(event.detail.value.trim()) })
  },
  pickMetric(event) {
    if (!usable(this, 'metrics') || !this.data.metricEditing) return
    const { field, value } = dataset(event)
    if (field === 'direction' ? !choices.direction.some(item => item.value === value) :
      !['period_start', 'period_end'].includes(field)) return
    this.setData({ metricPick: { ...this.data.metricPick, [field]: field === 'direction' ? value : event.detail.value },
      enterpriseError: '' })
  },
  saveMetric(event) {
    const { detail, metricPick, metricEditing } = this.data
    if (!isMetric(detail) || !metricEditing || !this.api.isAdmin()) return
    confirmWrite(this, detail, view => {
      const create = detail === 'metrics'
      const input = event.detail.value
      const values = { target: input.target, actual: input.actual, threshold: input.threshold, source: input.source }
      const body = create ? metricBody({ ...values, ...metricPick, name: input.name, unit: input.unit }) :
        metricBody(values, view)
      const basis = create ? body : view
      const display = metricText(basis.unit, body)
      const direction = basis.direction === 'at_least' ? '至少' : '不超过'
      return { metricOperation: create ? 'create' : 'update', clearInput: emptyMetricInput,
        title: create ? '确认新增指标？' : '确认调整本期指标？',
        content: basis.name + ' · ' + basis.period_start + ' 至 ' + basis.period_end +
          '。目标' + direction + display.targetText + '，实绩' + display.actualText + '，阈值 ' + display.thresholdText +
          '。本企业管理员可见。' + (create ? '' : '将生成新版本，原决策关联保留。'),
        body: { ...body, confirmed: true } }
    })
  },
  browseMetricTasks(event) {
    if (!canAnalyze(this)) return
    const { metricTasks } = this.data
    const step = Number(dataset(event).step)
    const number = (metricTasks ? metricTasks.page : 0) + step
    if (![1, -1].includes(step) || number < 1 || (metricTasks && number > metricTasks.pages)) return
    return readImpact(this, async () => ({ ...emptyAnalysis, metricTasks: await intelligencePage(this.api, number),
      anchor: 'metricContext' }))
  },
  selectMetricTask(event) {
    if (!canAnalyze(this) || !this.data.metricTasks) return
    const metricTask = this.data.metricTasks.rows[dataset(event).index]
    if (metricTask) this.setData({ ...clean, ...emptyAnalysis, metricTask, anchor: 'metricContext' })
  },
  clearMetricTask() {
    if (canAnalyze(this)) this.setData({ ...emptyAnalysis, ...clean })
  },
  pickImpact(event) {
    if (!canAnalyze(this) || !this.data.metricTask) return
    const metricImpact = dataset(event).impact
    if (metricData.metricImpacts.some(item => item.value === metricImpact)) {
      this.setData({ metricImpact, metricAnalysis: null, enterpriseError: '' })
    }
  },
  reasonInput(event) {
    if (!canAnalyze(this) || !this.data.metricTask) return
    this.setData({ metricReason: event.detail.value, metricAnalysis: null, enterpriseError: '' })
  },
  analyzeMetric() {
    if (!canAnalyze(this) || !this.data.metricTask) return
    const { view, metricTask, metricImpact, metricReason } = this.data
    return readImpact(this, async () => {
      const body = analysisBody(view, metricTask, metricImpact, metricReason)
      const result = await analyze(this.api, view, body)
      return { metricAnalysis: { ...result, body }, anchor: 'metricResult' }
    })
  },
  draftFromMetric() {
    if (!canAnalyze(this) || this.data.view.linked) return
    confirmWrite(this, 'metric', view => {
      const { metricTask, metricAnalysis, metricImpact, metricReason, metricTasks } = this.data
      check(!metricTasks, '请先选择并分析情报，或关闭情报选择。')
      const basis = metricTask ? analysisBody(view, metricTask, metricImpact, metricReason) : { version: view.version }
      if (metricTask) check(metricAnalysis && Object.keys(basis).every(key => metricAnalysis.body[key] === basis[key]),
        '请先分析当前情报，再生成决策草稿。')
      return { metricOperation: 'matter', clearInput: emptyMetricInput, title: '确认生成决策草稿？',
        content: view.name + ' · 指标 V' + view.version + '。' +
          (metricTask ? '引用「' + metricTask.title + '」V' + metricTask.version +
            '，分析原文和个人理由不写入共享卡片。' : '不关联情报。') +
          '此版本仅可生成一张本人草稿，不自动提交审批或派发行动。',
        body: { ...basis, confirmed: true } }
    })
  },
  openMetricLink(event) {
    if (!canAnalyze(this)) return
    const { index, target } = dataset(event)
    const link = this.data.view.links[index]
    if (!link) return
    // 关联只指向本人的事项。打开时取最新决策卡或重新按事项过滤本人行动，不继承
    // 指标页的管理员权限，也不使用旧关联的版本决定当前是否可以审批、派发。
    const matter = { detail: 'matter', title: '决策卡', itemId: link.matter_id, matterReturn: metricRoute(this.data) }
    if (target === 'matter') return this.navigate(matter)
    if (target === 'actions') return this.navigate({ detail: 'actions', title: '行动中心', actionOrigin: matter })
  }
}

module.exports = { metricHandlers, metricData, emptyMetricInput, isMetric, readMetrics }
