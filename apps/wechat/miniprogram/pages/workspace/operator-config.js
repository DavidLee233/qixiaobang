// 仅配置控制面。无诊断、试发、探测或执行路径，客户端也不改部署总开关。
const { check, valid } = require('./op-guard')
const { field, flag, secret, count, select, version, command, keyFields } = require('./operator-form')
const enabled = row => flag('enabled', '启用配置', row.enabled)
const timeout = row => count('timeout_seconds', '超时秒数', row.timeout_seconds || 30, 5, 60)
const target = row => [field('base_url', '受信 HTTPS 地址', row.base_url), field('model_id', '模型标识', row.model_id)]
const mode = row => (row.enabled ? '已启用' : '已停用') + (row.has_api_key ? ' · 有密钥' : ' · 无密钥')

async function channels(get) {
  const path = '/admin/auth-channels'
  const data = await get(path)
  return ['phone', 'email'].map(channel => {
    const sms = channel === 'phone'
    const row = data.items.find(r => r.channel === channel) || { version: 0 }
    const v = version(row.version)
    return command(sms ? '短信验证码' : '邮件验证码', [
      select('vendor', '服务商', row.vendor || (sms ? 'aliyun' : 'smtp'), sms ? ['aliyun', 'tencent'] : ['smtp']),
      field('signature', sms ? '短信签名' : '发件邮箱', row.signature),
      ...(sms ? [field('template', '模板编号', row.template), field('app_id', '腾讯云应用编号', row.app_id)] : []),
      count('daily_limit', '每日上限', row.daily_limit || 100, 1, 10000), enabled(row),
      secret('key_id', sms ? '密钥 ID' : '邮件账号', 256), secret('secret', '凭据（两项同时留空保留）', 512),
      flag('clear', '停用并清除凭据'), secret('password', '当前账号密码确认', 256)
    ], path, 'PUT', b => {
      check(b.password && b.password.length >= 10 && !!b.key_id === !!b.secret && !(b.clear && (b.secret || b.enabled)),
        '请核对密码、成对凭据及清除状态。')
      return { ...b, version: v }
    }, (r, b) => r.channel === channel && r.version === v + 1 && r.vendor === b.vendor && r.enabled === b.enabled,
    mode({ enabled: row.enabled, has_api_key: row.has_key }) + (data.live ? ' · 投递总开关已开启' : ' · 实际投递关闭'))
  })
}

const purposes = { decision: '决策', report: '报告', meeting_summary: '会议摘要',
  memory_extraction: '记忆提取', intelligence: '情报' }
async function models(get) {
  const root = '/admin/models'
  const data = await get(root)
  const routes = await get(root + '/task-routing')
  const rows = data.items
  check(rows.every(r => valid(r.id) && version(r.version) > 0))
  const commands = [{}, ...rows].map(r => command(r.id ? '编辑 · ' + r.name : '新增模型接入', [
    field('name', '配置名称', r.name), select('vendor', '厂商', r.vendor || 'custom',
      ['deepseek', 'qwen', 'minimax', 'kimi', 'glm', 'anthropic', 'openai', 'custom']),
    select('protocol', '协议', r.protocol || 'openai_chat', ['openai_chat', 'openai_responses', 'anthropic_messages']),
    ...target(r), select('output_limit_field', '输出长度字段', r.output_limit_field || 'max_tokens',
      ['max_tokens', 'max_completion_tokens', 'max_output_tokens']),
    count('configured_tpm', '每分钟令牌配额（可空）', r.configured_tpm, 1, 2147483647, true),
    count('configured_rpm', '每分钟请求配额（可空）', r.configured_rpm, 1, 1000000, true),
    timeout(r), enabled(r), ...keyFields(r.has_api_key)
  ], r.id ? root + '/' + r.id : root, r.id ? 'PUT' : 'POST',
  b => r.id ? { ...b, version: r.version } : b,
  (x, b) => valid(x.id) && (!r.id || x.id === r.id) && x.version === (r.version || 0) + 1 && x.model_id === b.model_id,
  r.id ? mode(r) : '仅保存配置，不测试厂商'))
  const choices = [{ id: '', text: '取消绑定' }, ...rows.filter(r => r.enabled && r.has_api_key)
    .map(r => ({ id: r.id, text: r.name + ' · ' + r.model_id }))]
  function route(row, purpose) {
    const k = purpose ? 'profile_id' : 'default_profile_id'
    const path = purpose ? '/task-routing/' + purpose : '/routing'
    const v = version(row.version)
    return command((purpose ? purposes[purpose] : '默认') + '路由', [
      select(k, '目标模型', row[k] || '', choices)
    ], root + path, 'PUT', b => ({ version: v, [k]: b[k] || null }),
    (r, b) => r.version === v + 1 && r[k] === b[k] && (!purpose || r.purpose === purpose),
    choices.find(c => c.id === row[k])?.text || '未绑定')
  }
  commands.push(route(data.routing))
  for (const purpose of Object.keys(purposes)) commands.push(route(routes.find(r => r.purpose === purpose), purpose))
  return commands
}

async function semantic(get, purpose) {
  const path = '/admin/semantic/configurations/' + purpose
  const row = await get(path)
  check(row.purpose === purpose)
  const v = version(row.version)
  const c = row.configuration || {}
  const embed = purpose === 'memory_embedding'
  return [command(embed ? '嵌入索引' : '语义重排', [...target(c), timeout(c),
    ...(embed ? [field('index_version', '索引版本', c.index_version), count('dimensions', '向量维数', c.dimensions, 1, 8192)]
      : [select('usage_unit', '核算单位', c.usage_unit || 'token', ['token', 'request'])]),
    enabled(row), ...keyFields(row.has_api_key)
  ], path, 'PUT', b => ({ version: v, protocol: embed ? 'openai_embeddings' : 'generic_rerank_v1',
    usage_unit: 'token', ...b }), (r, b) => r.purpose === purpose && r.version === v + 1 && r.enabled === b.enabled,
  mode(row) + ' · V' + v)]
}

async function evidence(get, kind) {
  const path = '/admin/evidence/configurations/' + kind
  const row = await get(path)
  check(row.kind === kind)
  const v = version(row.version)
  const c = row.draft || row.published || {}
  const limits = c.limits || {}
  const providers = (row.providers || []).map(({ id, adapter, endpoint, stamp }) => ({ id, adapter, endpoint, stamp }))
  const web = kind === 'web'
  const host = web || kind === 'ocr'
  const fields = [
    ...(!host ? [select('provider', '接收方', c.provider ? c.provider.id : '', [{ id: '', text: '内置 · ' + row.endpoint },
      ...providers.map(p => ({ id: p.id, text: p.id + ' · ' + p.endpoint }))])] : []),
    ...(web ? [] : [select('credential', '凭据来源（自定义接收方须用保险库）', c.credential || 'deployment',
      [{ id: 'deployment', text: '部署挂载' }, { id: 'vault', text: '保险库' }]), ...keyFields(c.has_api_key)]),
    ...(host ? [field('hosts', web ? '域名（逗号分隔）' : '单一识别域名', (c.hosts || []).join(','), 'text', 5000)] : []),
    count('timeout_seconds', '超时秒数', c.timeout_seconds || 5, 1, 8),
    count('daily_runs', '每日运行上限', c.daily_runs || 10, 1, 1000),
    ...(['search', 'web'].includes(kind) ? [count('daily_scans', '每日扫描上限', c.daily_scans || 24, 1, 24)] : []),
    count('max_concurrent', '最大并发', limits.max_concurrent || 4, 1, 32),
    count('daily_calls', '每日调用上限', limits.daily_calls || 1000, 1, 100000),
    count('unit_cost_fen', '单次成本（分，可空）', limits.unit_cost_fen, 0, 1000000, true),
    count('daily_budget_fen', '每日预算（分，可空）', limits.daily_budget_fen, 0, 1000000000, true)
  ]
  const commands = [command('保存服务草稿', fields, path, 'PUT', b => {
    const { provider, hosts, max_concurrent, daily_calls, unit_cost_fen, daily_budget_fen, ...options } = b
    check((unit_cost_fen == null) === (daily_budget_fen == null), '单价和预算须同时填写或留空。')
    return { version: v, credential: 'none', daily_scans: 24, ...options,
      hosts: hosts ? hosts.split(/[,，]/).map(s => s.trim()) : [],
      provider: providers.find(p => p.id === provider) || null,
      limits: { max_concurrent, daily_calls, unit_cost_fen, daily_budget_fen } }
  }, r => r.kind === kind && r.version === v + 1 && !!r.draft,
  '当前状态 ' + row.state + ' · V' + v + (host ? ' · 允许域名：' + row.allowed_hosts.join('、') : ''))]
  const transition = (action, title, state, summary) => command(title, [], path + '/' + action, 'POST',
    () => ({ version: v, confirmed: true }), r => r.kind === kind && r.version === v + 1 && r.state === state, summary)
  if (row.draft) commands.push(transition('publish', '发布已保存草稿', 'enabled',
    'V' + v + ' · ' + (c.provider ? c.provider.endpoint : c.hosts.join('、') || row.endpoint) +
    ' · 每日 ' + limits.daily_calls + ' 次 · 预算（分）' + (limits.daily_budget_fen ?? '未设定')))
  if (row.state !== 'disabled') commands.push(transition('disable', '停用服务', 'disabled', '停止后续使用'))
  return commands
}
module.exports = { channels, models, semantic, evidence }
