// 返回时只恢复分类和页码，重新请求当前可见数据。不能把旧列表、正文或快捷操作
// 存进返回栈；也不从点击事件接收外部编号、接口路径或权限标记。
const { ready } = require('./enterprise-write')
const { readDashboard, readIntelligence } = require('../../dashboard')

const emptyDashboard = { dashboardSection: '', dashboardReturn: null, dashboardHome: 1,
  dashboardDirect: false, dashboardFocus: '' }
const usable = page => ready(page, 'dashboard') && page.api.isAdmin() && page.data.view

function route(state, focus = '') {
  const { title, dashboardSection, dashboardHome, number } = state
  return { detail: 'dashboard', title, dashboardSection, dashboardHome, number,
    dashboardFocus: dashboardSection ? '' : focus }
}

async function loadDashboard(api, state) {
  const { dashboardFocus } = state
  const view = await readDashboard(api, state)
  // 只在返回首页且新视图已包含目标栏时定位。即使最后一项已处理，也能看到该栏空态；
  // 焦点使用一次即清空，用户随后点刷新仍从顶部查看全局变化。
  const focus = view.groups.some(group => group.key === dashboardFocus)
  return { view, dashboardDenied: false, dashboardFocus: '', anchor: focus ? 'dash-' + dashboardFocus : 'start' }
}

const dashboardHandlers = {
  openDashboard() {
    if (!ready(this, '') || this.data.tab !== 0 || this.data.dashboardDenied || !this.api.isAdmin()) return
    return this.navigate({ detail: 'dashboard', title: '老板驾驶舱', dashboardHome: this.data.number })
  },
  backDashboard() {
    const { detail, dashboardReturn, dashboardSection, dashboardHome } = this.data
    if (detail === 'intelligence') return this.navigate(dashboardReturn)
    if (dashboardSection) return this.navigate({ detail: 'dashboard', title: '老板驾驶舱',
      dashboardHome, dashboardFocus: dashboardSection })
    return this.navigate({ number: dashboardHome })
  },
  jumpDashboard(event) {
    if (!usable(this) || this.data.dashboardSection) return
    const key = event.currentTarget.dataset.section
    if (key && !this.data.view.groups.some(group => group.key === key)) return
    // 同一个锚点也允许反复定位，方便用户手动滚动后从计数区再次跳回对应栏。
    this.setData({ anchor: '' })
    this.setData({ anchor: key ? 'dash-' + key : 'start' })
  },
  moreDashboard(event) {
    if (!usable(this) || this.data.dashboardSection) return
    const group = this.data.view.groups.find(item => item.key === event.currentTarget.dataset.section)
    if (!group || group.pages < 2) return
    return this.navigate({ ...route(this.data), title: group.label, dashboardSection: group.key, number: 2 })
  },
  dashboardHealth() {
    if (!usable(this) || !this.data.view.health) return
    return this.navigate({ detail: 'metrics', title: '经营指标中心', dashboardReturn: route(this.data) })
  },
  openDashboardItem(event) {
    if (!usable(this)) return
    const { section, index } = event.currentTarget.dataset
    const group = this.data.view.groups.find(item => item.key === section)
    const row = group && group.rows[index]
    if (!row || !row.id) return
    const back = route(this.data, section)
    const itemId = row.id
    // 以最新详情决定是否仍可办理。驾驶舱的摘要版本既不选中旧快照，也不触发写入。
    if (section === 'approvals') return this.navigate({ detail: 'matter', title: '决策卡', itemId, matterReturn: back })
    if (section === 'overdue') return this.navigate({ detail: 'actionDetail', title: '行动详情', itemId, actionOrigin: back })
    if (section === 'risks') return this.navigate({ detail: 'metric', title: '指标详情', itemId,
      dashboardReturn: back, dashboardDirect: true })
    if (section === 'reviews') return this.navigate({ detail: 'review', title: '经营复盘', itemId, reviewBack: back,
      reviewRef: { action_id: itemId, action_version: row.version, fromDashboard: true } })
    if (section === 'intelligence') return this.navigate({ detail: 'intelligence', title: '情报变化', itemId,
      dashboardReturn: back })
  }
}

module.exports = { dashboardHandlers, emptyDashboard, loadDashboard, readIntelligence }
