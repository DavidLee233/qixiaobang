// 老板驾驶舱只有两个聚合读入口。首页一次取齐五栏和健康度，分类翻页只取当前页。
// 不合并旧数据、不额外读取来源；每次进入业务详情仍由原接口重新检查本人和企业授权。
const { check } = require('./api')
const { dateOk, filters } = require('./actions')
const { metricHealth } = require('./metrics')

const sections = [
  ['approvals', '待我审批', '等待我决定的经营事项', '暂无待我决定的事项'],
  ['overdue', '逾期行动', '我派发或负责的未结束行动', '暂无逾期行动'],
  ['risks', '重大风险', '每个同名指标只看最新一期', '暂无严重偏离指标'],
  ['intelligence', '最新情报', '本人最近 20 条成功情报中仍可查看的新变化', '近期暂无可查看的新变化'],
  ['reviews', '待复盘行动', '我可复盘的已验收行动', '暂无待复盘行动']
].map(([key, label, hint, empty]) => ({ key, label, hint, empty }))
const positive = n => Number.isSafeInteger(n) && n > 0
const identifier = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const text = value => typeof value === 'string' && value.trim()

// 北京时间只用于展示更新时间；业务日期、是否逾期和天数直接采用服务端判定。
function beijing(value) {
  check(text(value) && /^\d{4}-\d\d-\d\dT/.test(value) && Number.isFinite(Date.parse(value)))
  return new Date(Date.parse(value) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ')
}

function project(key, item) {
  const { id, title, version, status, due_date, overdue_days, period_end, updated_at } = item
  check(identifier(id) && text(title) && positive(version))
  const updated = beijing(updated_at)
  let label, meta
  if (key === 'overdue') {
    const action = filters.find(option => option.value === status)
    check(action && status && !['completed', 'cancelled'].includes(status) && dateOk(due_date) && positive(overdue_days))
    label = '逾期 ' + overdue_days + ' 天'
    meta = action.label + ' · 截止 ' + due_date
  } else if (key === 'risks') {
    check(status === 'critical' && dateOk(period_end))
    label = '严重偏离'
    meta = '期间截止 ' + period_end
  } else if (key === 'reviews') {
    // draft 是驾驶舱的待确认分组，version 属于行动，不能当作复盘版本发给确认接口。
    check(['not_started', 'draft'].includes(status) && dateOk(due_date))
    label = status === 'draft' ? '待确认' : '未开始'
    meta = '行动截止 ' + due_date
  } else {
    check(status === (key === 'approvals' ? 'pending' : 'succeeded'))
    label = key === 'approvals' ? '待决策' : '有变化'
    meta = updated + ' 更新'
  }
  return { id, title, version, label, meta }
}

function pageOf(section, data, number) {
  check(data && data.page === number && data.page_size === 5 && Array.isArray(data.items) &&
    Number.isSafeInteger(data.total) && data.total >= 0 && data.items.length <= Math.min(data.total, 5))
  const rows = data.items.map(item => project(section.key, item))
  return { ...section, rows, total: data.total, page: number, pages: Math.ceil(data.total / 5) }
}

async function readDashboard(api, state) {
  check(api.isAdmin(), '仅在职企业管理员可查看老板驾驶舱。')
  const { dashboardSection, number } = state
  if (dashboardSection) {
    const section = sections.find(item => item.key === dashboardSection)
    check(section && positive(number))
    const data = await api.get('/dashboard/' + section.key + '?page=' + number + '&page_size=5')
    const group = pageOf(section, data, number)
    // 处理完最后一条时当前页可能变空，保留上一页和总览入口，不自动重试。
    return { groups: [group], total: group.total, pages: group.pages }
  }
  const data = await api.get('/dashboard')
  check(dateOk(data.business_date))
  const health = metricHealth(data.health)
  // 和手机及桌面保持相同的阅读顺序，不改变指标中心原有筛选项的索引。
  const order = ['critical', 'warning', 'healthy', 'pending']
  health.totals.sort((a, b) => order.indexOf(a.value) - order.indexOf(b.value))
  // 空企业尚未建指标，不能误导为已建指标缺少实绩。
  if (health.totals.every(item => item.count === 0)) health.overall = '暂无指标'
  return { date: data.business_date, updated: beijing(data.as_of), health,
    groups: sections.map(section => pageOf(section, data[section.key], 1)) }
}

// 小程序原本从通知进入情报。驾驶舱直接携带任务编号，仍走同一个任务详情接口；
// 每次翻页都重新授权，只投影可见摘要，不保留原始引用、资料编号或历史执行结果。
async function readIntelligence(api, id, number) {
  check(api.isAdmin() && identifier(id) && positive(number), '无法查看这条情报。')
  const task = await api.get('/tasks/' + id)
  const data = task.data
  const result = data && data.result
  check(task.id === id && task.kind === 'intelligence' && task.status === 'succeeded' &&
    data && text(data.title) && positive(data.execution_version) &&
    (!data.execution_status || data.execution_status === 'succeeded') && result && result.no_update === false &&
    Array.isArray(result.items) && result.items.length, '情报已失效或暂无新变化，请返回刷新。')
  const total = result.items.length
  const offset = (number - 1) * 8
  const rows = result.items.slice(offset, offset + 8).map((entry, index) => {
    check(text(entry.summary))
    return { id: offset + index, title: entry.change_type === 'fact_change' ? '事实变化' : '情报摘要',
      body: entry.summary }
  })
  return { item: { title: data.title, meta: '最新可见成果 · 共 ' + total + ' 条变化' },
    rows, source: { kind: 'intelligence', id }, sourceVersion: task.version || 0, pages: Math.ceil(total / 8), total }
}

module.exports = { readDashboard, readIntelligence }
