// 版本列表和审阅正文来自平台接口。只允许编辑草稿，发布/送审/审核永远针对已保存版本。
// MCP 登记受控符号和只读契约，既不接受命令行或服务凭据，也不加载远程架构。
const { check, valid } = require('./op-guard')
const { field, note, command, version } = require('./operator-form')

function tools(value) {
  let list
  try { list = JSON.parse(value) } catch (_) { check(false, '请填写只读工具 JSON 数组。') }
  check(Array.isArray(list) && list.length && list.length <= 20, '请登记 1 至 20 个只读工具。')
  return list.map(item => {
    check(item && Object.keys(item).length === 5 && item.read_only === true &&
      typeof item.name === 'string' && typeof item.description === 'string' &&
      item.input_schema?.type === 'object' && item.output_schema?.type === 'object', '请核对工具字段及只读声明。')
    return item
  })
}
const example = '[{"name":"lookup","description":"查询摘要","read_only":true,"input_schema":{"type":"object"},"output_schema":{"type":"object"}}]'
function form(skill, row = {}) {
  return skill ? [note('plain_prompt', '纯文本提示词', row.plain_prompt, 24000)] : [
    field('connector_key', '受控连接器标识', row.connector_key),
    note('tools', '只读工具 JSON 数组（请替换示例）', row.tools ? JSON.stringify(row.tools) : example, 100000)]
}
function prepare(b) {
  if (b.tools !== undefined) b.tools = tools(b.tools)
  return b
}
const reason = [field('reason', '填写依据（不含凭据）', '', 'text', 2000)]

async function publication(get, kind, id, page) {
  const skill = kind === 'skill'
  const path = '/admin/capabilities/' + (skill ? 'skills' : 'mcp-services')
  const listing = '?page=' + page + '&page_size=20'
  const rows = []
  const root = id ? path + '/' + id : path
  const parent = id && await get(root)
  const data = await get(root + (id ? '/versions' : '') + listing)
  check(data.page === page && data.page_size === 20 && version(data.total) >= data.items.length && data.items.length <= 20)
  const pager = { total: data.total, pages: Math.ceil(data.total / 20) }
  if (!id) {
    rows.push(command('新建草稿', [field('slug', '唯一标识'), field('title', '名称'),
      note('description', '说明', '', 2000), ...form(skill)], path, 'POST', prepare,
    (r, b) => r.kind === kind && valid(r.id) && r.slug === b.slug && r.status === 'draft'))
    for (const r of data.items) {
      check(valid(r.id) && r.kind === kind)
      rows.push({ title: r.title, description: '最新 V' + r.latest_revision + ' · ' +
        (r.status === 'disabled' ? '已停用' : r.active_revision ? '生效 V' + r.active_revision : '未发布'), ref: r.id })
    }
    return { rows, ...pager }
  }
  check(parent.kind === kind && parent.id === id && version(parent.version) > 0)
  const v = parent.version
  const draft = row => command(row ? '编辑草稿 V' + row.revision : '新增版本', form(skill, row),
    root + '/versions' + (row ? '/' + row.revision : ''), row ? 'PUT' : 'POST',
    b => ({ ...prepare(b), version: v }), r => r.capability_id === id && r.catalog_version === v + 1 && r.state === 'draft')
  rows.push(draft())
  for (const r of data.items) {
    check(r.capability_id === id && r.catalog_version === v && version(r.revision) > 0)
    const detail = skill ? r.plain_prompt : r.connector_key + '\n' + JSON.stringify(tools(JSON.stringify(r.tools)))
    check(typeof detail === 'string' && detail.length > 0)
    const label = ' V' + r.revision
    const step = (title, action, decision) => {
      const cmd = command(title + label, decision ? reason : [], root + '/versions/' + r.revision + '/' + action,
        'POST', b => decision ? { ...b, decision, version: v } : { version: v },
        x => x.id === id && x.version === v + 1 && (!(action === 'publish' || decision === 'approve') || x.active_revision === r.revision))
      rows.push({ ...cmd, preview: detail })
    }
    if (r.state === 'draft') rows.push(draft(r))
    if (skill && ['draft', 'published'].includes(r.state)) step('发布技能', 'publish')
    else if (!skill && r.state === 'draft') step('提交只读审核', 'submit')
    else if (!skill && r.state === 'pending') {
      step('审核通过', 'review', 'approve')
      step('驳回', 'review', 'reject')
    } else rows.push({ title: ({ approved: '已批准', rejected: '已驳回' })[r.state] + label, preview: detail })
  }
  if (parent.status !== 'disabled') rows.push(command('停用目录项', reason, root + '/disable', 'POST',
    b => ({ ...b, version: v }), r => r.id === id && r.version === v + 1 && r.status === 'disabled'))
  return { rows, heading: parent.title, ...pager }
}
module.exports = { publication }
