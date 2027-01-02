// 企业设置独立于平台发布。仅显式确认的固定版本进入 PUT；列表刷新、登录和翻页都只读。
const { check, ready, field, valid, rowOf, change, confirm } = require('./op-guard')
const { versionOk } = require('../../matter-author')
const paths = { skill: 'skills', mcp: 'mcp-services' }
const root = (kind, manage) => (manage ? '/company' : '') + '/capabilities/' + paths[kind]
const emptyCatalog = { catalogKind: 'skill', catalogManage: false }

async function access(api) {
  const result = await api.get('/capabilities/access')
  check(result && typeof result.is_company_admin === 'boolean' && result.mcp_execution_enabled === false)
  return result
}

function project(row, kind, manage) {
  const live = row.status === (kind === 'skill' ? 'published' : 'approved')
  check(valid(row.id) && row.kind === kind && (live || row.status === 'disabled') &&
    (kind !== 'mcp' || row.execution_enabled === false) &&
    typeof row.title === 'string' && typeof row.description === 'string' &&
    versionOk(row.active_revision) && (row.setting_version === 0 || versionOk(row.setting_version)) &&
    typeof row.enabled === 'boolean' && row.available === (row.enabled && live) &&
    (manage || row.available) && (versionOk(row.selected_revision) ||
      (!row.enabled && row.selected_revision === null)))
  return { id: row.id, title: row.title, description: row.description, live,
    selected: row.selected_revision, active: row.active_revision, version: row.setting_version,
    enabled: row.enabled, available: row.available }
}

async function readCatalog(api, data) {
  const { catalogKind: kind, catalogManage: manage, number } = data
  check(kind === 'skill' || kind === 'mcp')
  const rights = await access(api)
  const admin = rights.is_company_admin
  check(!manage || admin, '企业权限已变更，请返回后查看获授权目录。')
  const result = await api.get(root(kind, manage) + '?page=' + number + '&page_size=20')
  check(result && result.page === number && result.page_size === 20 && Number.isSafeInteger(result.total) &&
    result.total >= 0 && Array.isArray(result.items) && result.items.length <= 20 &&
    result.items.length <= Math.max(0, result.total - (number - 1) * 20))
  const rows = result.items.map(item => project(item, kind, manage))
  check(new Set(rows.map(r => r.id)).size === rows.length)
  return { view: { admin, operator: rights.is_platform_admin === true, kind, manage,
    rows, pages: Math.ceil(result.total / 20), total: result.total } }
}

const catalogHandlers = {
  openCatalog(e) {
    if (!ready(this) || this.data.tab !== 4) return
    const { detail, view } = this.data
    if (detail && (detail !== 'catalog' || !view)) return
    const kind = detail ? field(e).kind : 'skill'
    const manage = !!detail && field(e).manage === true
    if (!['skill', 'mcp'].includes(kind) || (manage && !view.admin)) return
    return this.navigate({ detail: 'catalog', title: '技能与 MCP 服务', catalogKind: kind,
      catalogManage: manage, listNumber: detail ? this.data.listNumber : this.data.number })
  },
  configureCatalog(e) {
    const { tab, detail, view } = this.data
    if (!ready(this) || tab !== 4 || detail !== 'catalog' || !view || !view.admin || !view.manage) return
    const row = rowOf(this, e)
    const { version, id, kind } = field(e)
    if (!row || row.version !== version || kind !== view.kind) return
    const enabled = field(e).operation === 'pin'
    const value = enabled ? e.detail.value : {}
    const revision = enabled ? Number(value.revision) : null
    if (enabled && (!row.live || !/^[1-9][0-9]{0,9}$/.test(value.revision) || !versionOk(revision))) {
      return this.setData({ error: '请填写已发布或已批准的正整数版本号。' })
    }
    if (!enabled && (field(e).operation !== 'stop' || !row.enabled)) return
    if (enabled && row.enabled && row.selected === revision) return this.setData({ error: '当前已固定该版本。' })
    const action = enabled ? '启用并固定 V' + revision : '停用'
    confirm(this, '确认修改企业授权？', row.title + ' · ' + action + '\n影响本企业成员。' +
      (kind === 'mcp' ? '仅登记授权，不执行工具。' : '不会自动升级。'), () =>
      change(this, async current => {
        const admin = (await access(this.api)).is_company_admin
        current()
        if (!admin) throw Object.assign(new Error(), { status: 403 })
        const result = await this.api.business(root(kind, true) + '/' + id, 'PUT', { version, enabled, revision })
        check(result && result.capability_id === id && result.version === version + 1 &&
          result.enabled === enabled && result.selected_revision === (enabled ? revision : row.selected) &&
          result.execution_enabled === false, '未确认提交结果，请刷新核对。')
      }, '已' + action + '。', null, fresh => fresh.rows.some(r => r.id === id &&
        r.version === version + 1 && r.enabled === enabled && r.selected === (enabled ? revision : row.selected))))
  }
}
module.exports = { emptyCatalog, catalogHandlers, readCatalog }
