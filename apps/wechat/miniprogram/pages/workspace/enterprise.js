// 企业库从记忆页进入，综合复盘从最新决策卡进入。路由只保留筛选、版本和返回位置；
// 刷新、切号和返回均走在线工作区的重新验权流程，不把旧列表当作详情授权。
const { check } = require('../../api')
const { earliestDate } = require('../../actions')
const { readSummary, summaryBody } = require('../../summary')
const { scopes, operations, readLessons, shareBody, operationBody, departments, departmentName } = require('../../lessons')
const { emptyReviewInput, editor } = require('./review')
const { emptyEnterpriseInput, ready, prompt, confirmWrite } = require('./enterprise-write')

const isEnterprise = detail => ['lessons', 'lesson', 'departments', 'summary'].includes(detail)
const emptyEnterprise = { ...emptyEnterpriseInput, enterpriseBack: null, lessonScope: 'library',
  lessonQuery: '', summaryVersion: 0, lessonAdmin: false }
const enterpriseData = { lessonScopes: Object.keys(scopes).map(value => ({ value, label: scopes[value] })),
  lessonOperations: operations, summaryParagraphs: [
    { key: 'source', label: '综合数据出处', hint: '列出统一口径的报表与数据位置' },
    { key: 'analysis', label: '综合分析', hint: '结合各行动的执行情况，说明整体结果和原因' }
  ] }
const dataset = event => event.currentTarget.dataset
const scopeText = department => department ? '仅限部门「' + department + '」' : '本企业全体成员'

async function readEnterprise(page) {
  const { api, data, revision } = page
  // 前台轮换可带回新角色。即使仍停在原管理页，也不能以旧入口继续读取名单或综合结果。
  if (['summary', 'departments'].includes(data.detail)) check(api.isAdmin(), '当前账号已无管理员权限。')
  if (data.detail === 'summary') return readSummary(api, data.itemId, data.summaryVersion)
  if (data.detail === 'departments') {
    const result = departments(api, await api.get('/lessons/departments'))
    if (page.revision === revision) page.departmentIds = result.ids
    return result.view
  }
  return readLessons(api, data)
}

function listRoute(state) {
  const { lessonScope, lessonQuery, number, enterpriseBack } = state
  return { detail: 'lessons', title: '企业经验库', lessonScope, lessonQuery, number, enterpriseBack }
}

const enterpriseHandlers = {
  clearEnterprise() {
    this.departmentIds = null
    this.enterpriseAttempt = null
    this.enterprisePrompt = null
  },
  retryEnterprise() {
    if (ready(this, this.data.detail) && this.data.enterpriseRetry && this.enterpriseAttempt) {
      return prompt(this, this.enterpriseAttempt)
    }
  },
  openLessons() {
    if (!ready(this, '') || this.data.tab !== 3) return
    return this.navigate({ detail: 'lessons', title: '企业经验库', enterpriseBack: { number: this.data.number } })
  },
  lessonFilter(event) {
    if (!ready(this, 'lessons')) return
    const scope = dataset(event).scope
    if (!Object.prototype.hasOwnProperty.call(scopes, scope) || (scope === 'audit' && !this.api.isAdmin())) return
    return this.navigate({ ...listRoute(this.data), lessonScope: scope, number: 1 })
  },
  searchLessons(event) {
    if (!ready(this, 'lessons')) return
    const query = event.detail.value.q.trim()
    return this.navigate({ ...listRoute(this.data), lessonQuery: query, number: 1 })
  },
  openLesson(event) {
    if (!ready(this, 'lessons') || !this.data.view) return
    const row = this.data.view.rows[dataset(event).index]
    if (row) return this.navigate({ detail: 'lesson', title: '经验详情', itemId: row.id,
      lessonScope: this.data.lessonScope, enterpriseBack: listRoute(this.data) })
  },
  openDepartments() {
    if (!ready(this, 'lessons') || !this.api.isAdmin()) return
    return this.navigate({ detail: 'departments', title: '部门授权', enterpriseBack: listRoute(this.data) })
  },
  // 保留服务端原序号和版本映射。只匹配屏幕上的编号、部门，不按完整内部 ID 搜索。
  filterDepartment(event) {
    if (!ready(this, 'departments') || !this.api.isAdmin() || !this.data.view) return
    const departmentQuery = event.detail.value
    const query = departmentQuery.trim().toLowerCase()
    const departmentHits = query ? this.data.view.rows.map(row =>
      row.label.toLowerCase().includes(query) || (row.department || '未分配').toLowerCase().includes(query)) : null
    this.setData({ departmentQuery, departmentHits, departmentIndex: -1,
      enterpriseError: departmentHits && !departmentHits.some(Boolean) ? '没有匹配的成员或部门。' : '' })
  },
  selectDepartment(event) {
    if (!ready(this, 'departments') || !this.data.view) return
    const index = Number(dataset(event).index)
    if (!this.api.isAdmin() || !Number.isInteger(index) || (index !== -1 &&
        (!this.data.view.rows[index] || (this.data.departmentHits && !this.data.departmentHits[index])))) return
    this.setData({ departmentIndex: index, enterpriseError: '', anchor: index < 0 ? 'start' : 'departmentForm' })
  },
  saveDepartment(event) {
    confirmWrite(this, 'departments', view => {
      const index = this.data.departmentIndex
      check(!this.data.departmentHits || this.data.departmentHits[index])
      const row = view.rows[index]
      check(row && this.api.isAdmin() && this.departmentIds && this.departmentIds[index])
      const department = departmentName(event.detail.value.department)
      check(department !== row.department, '部门未变更。')
      return { title: department ? '确认分配部门？' : '确认清空部门？',
        content: '成员 ' + row.label + '：' + (row.department || '未分配') + ' → ' + (department || '未分配') +
          '。将改变该成员可查阅和复用的部门经验范围。',
        body: { id: this.departmentIds[index], department, version: row.version, confirmed: true } }
    })
  },
  toggleSharing() {
    if (!ready(this, 'review') || !this.api.isAdmin() || !this.data.view || this.data.enterpriseRetry) return
    const { review } = this.data.view
    if (!review || review.status !== 'confirmed' || this.data.reviewEditing) return
    if (!this.data.shareEditing && review.valid_until < earliestDate()) {
      return this.setData({ reviewError: '经验已过期，不能申请共享。' })
    }
    this.setData({ shareEditing: !this.data.shareEditing, enterpriseError: '', reviewError: '', hint: '', anchor: 'start' })
  },
  submitSharing(event) {
    if (!this.data.shareEditing || !this.api.isAdmin()) return
    confirmWrite(this, 'review', view => {
      const body = shareBody(view.review, event.detail.value)
      check(body.action_id === this.data.itemId)
      return { body, expiry: view.review.valid_until, title: '已脱敏，提交审核？',
        content: '《' + body.title + '》由另一位企业管理员审核，通过后可见范围：' +
          scopeText(body.department) + '。有效至 ' + view.review.valid_until +
          '（含当天）。仅提交手填共享版，请确认已去除个人信息和敏感数据。' }
    })
  },
  chooseLessonOperation(event) {
    if (!ready(this, 'lesson') || !this.data.view || this.data.enterpriseRetry) return
    const { operation } = dataset(event)
    if (!this.data.view.actions.some(item => item.value === operation)) return
    this.setData({ lessonOperation: operation, enterpriseError: '', hint: '' })
  },
  processLesson(event) {
    confirmWrite(this, 'lesson', view => {
      const operation = this.data.lessonOperation
      const body = operationBody(view, operation, event.detail.value.note)
      const effects = { approve: '通过后共享版可见范围：' + scopeText(view.department) + '。',
        reject: '驳回后不发布，作者可重新申请。', revoke: '撤销后停止共享，作者可重新申请。',
        reuse: '仅登记本次用途，每人限一次，不复制到个人记忆。' }
      return { body, expiry: view.valid_until, title: '确认' + operations[operation] + '？',
        content: '《' + view.title + '》V' + view.version + '。' + effects[operation] }
    })
  },
  openSummary() {
    if (!ready(this, 'matter') || !this.api.isAdmin()) return
    const { view, snapshotVersion, itemId, detail, title, listNumber, matterSource, matterReturn } = this.data
    if (!view || !view.canDispatch || snapshotVersion || view.id !== itemId ||
        view.status !== 'approved' || !this.api.isSelf(view.approver_id)) return
    return this.navigate({ detail: 'summary', title: '综合复盘', itemId, summaryVersion: view.version,
      enterpriseBack: { detail, title, itemId, listNumber, matterSource, matterReturn } })
  },
  editSummary() {
    if (!ready(this, 'summary') || !this.data.view || this.data.view.blocked || this.data.enterpriseRetry) return
    const editing = !this.data.reviewEditing
    this.setData({ ...(editing ? editor(this.data.view.evaluation) : emptyReviewInput),
      enterpriseError: '', hint: '', anchor: editing ? 'summaryForm' : 'start' })
  },
  saveSummary(event) {
    if (!this.data.reviewEditing) return
    confirmWrite(this, 'summary', view => {
      const body = summaryBody(view, { ...event.detail.value, ...this.data.reviewPick })
      const direction = body.direction === 'at_least' ? '至少' : '不超过'
      return { body, title: body.version ? '确认重新评价？' : '确认综合评价？',
        content: '批准版本 V' + body.matter_version + '，共 ' + view.total + ' 项行动（取消 ' + view.cancelled +
          ' 项）。' + body.period_start + ' 至 ' + body.period_end + '，' + body.indicator + '：目标' +
          direction + body.target + body.unit + '，实际 ' + body.actual + body.unit + '。请确认已按统一口径核对。' }
    })
  }
}

module.exports = { enterpriseHandlers, enterpriseData, emptyEnterprise, emptyEnterpriseInput, isEnterprise, readEnterprise }
