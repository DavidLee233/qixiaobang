// 任务行版本用于提交，执行版本用于判定进度；账目版本不代表重试次数。
// 语音、会议、报告共用同一执行接口，服务端仍逐次核对本人授权与原始来源。
const { valid, check } = require('./op-guard')
const states = new Map([['held', '预算已预留'], ['dispatched', '已许可执行'], ['review', '用量待核对'],
  ['settled', '已结算'], ['released', '预留已释放']])
const stages = new Map([['transcribe', '音频转写'], ['minutes', '会议纪要'], ['report', '报告生成']])
const positive = n => Number.isSafeInteger(n) && n > 0
function sourceUnavailable(row) {
  return row.available === false || row.data.available === false || row.data.blocked_reason === 'source_deleted' ||
    (row.status === 'blocked' && row.data.execution_status === 'succeeded')
}

function execution(row) {
  const { status, data, version } = row
  // 读时重新验源失败只覆盖宿主状态、收回成果，不回滚已完成的执行事实。
  // 此时只能查询用量；绝不按“成功”交付正文或按普通阻塞恢复写权限。
  const restricted = status === 'blocked' && data.execution_status === 'succeeded'
  const state = restricted ? 'blocked' : data.execution_status || status
  const executionVersion = positive(data.execution_version) ? data.execution_version : 0
  const legacy = data.execution_status == null && data.execution_version == null
  const writable = positive(version) && (legacy || (executionVersion && status === data.execution_status)) &&
    data.result == null && !sourceUnavailable(row)
  return { state, executionVersion, usageState: states.get(data.usage_state) || '',
    retryable: !!writable && !legacy && data.usage_state !== 'review' &&
      data.retry_allowed === true && ['blocked', 'failed'].includes(state),
    // 执行器在外发许可时就把用量标为 review，运行中仍可请求停止；
    // 一旦转为 unknown 只允许查账，不能重试或重复取消。
    cancellable: !!writable && ['blocked', 'queued', 'running'].includes(state) }
}

function matches(event, item) {
  return event.id === item.id && Number(event.version) === item.version &&
    Number(event.execution) === item.executionVersion
}

function receiptOf(row, before, kind, action) {
  check(row && row.id === before.id && row.kind === kind && row.data &&
    positive(row.version) && row.version > before.version, '操作回执与原任务不一致，请刷新。')
  const { state, executionVersion } = execution(row)
  check((state === row.status || (state === 'unknown' && row.status === 'blocked')) &&
    (action === 'retry' ? ['queued', 'blocked'] : ['cancelled', 'unknown']).includes(state))
  return { version: row.version, state, executionVersion }
}

function advanced(before, receipt, latest) {
  if (before.executionVersion && receipt.executionVersion <= before.executionVersion) return false
  if (latest.version < receipt.version || latest.executionVersion < receipt.executionVersion) return false
  if (latest.version === receipt.version && latest.executionVersion !== receipt.executionVersion) return false
  // worker 可能在回读前已领取；相同执行版本则绝不能出现不同状态。
  return latest.state === receipt.state ||
    (receipt.state === 'queued' && latest.executionVersion > receipt.executionVersion &&
      ['running', 'succeeded', 'failed', 'cancelled', 'unknown', 'blocked'].includes(latest.state))
}

function amount(value, missing = '未提供') {
  if (value == null) return missing
  check(Number.isSafeInteger(value) && value >= 0)
  return value
}

// 每条费用按独立账目显示，不合并同阶段的多段、分章或重试。索引为零基；
// 音频与生成的计量不可混用，未知不按零显示，不据此计算扣费或判断任务成功。
async function readUsage(api, id, kind) {
  check(valid(id))
  const rows = await api.get('/tasks/' + id + '/usage')
  check(Array.isArray(rows) && new Set(rows.map(r => r.id)).size === rows.length)
  return rows.map(r => {
    const audio = r.stage === 'transcribe'
    const allowed = kind === 'meeting' ? ['transcribe', 'minutes'] : [kind === 'voice' ? 'transcribe' : 'report']
    check(valid(r.id) && r.task_id === id && allowed.includes(r.stage) && states.has(r.state) &&
      r.unit === (audio ? 'audio_ms' : 'token') && typeof r.quota_day === 'string' &&
      /^\d{4}-\d\d-\d\d$/.test(r.quota_day) && (audio || r.segment_index == null) &&
      (r.stage === 'report' || r.report_section_index == null))
    let stage = stages.get(r.stage)
    const index = audio ? r.segment_index : r.report_section_index
    if (index != null) {
      check(Number.isSafeInteger(index) && index >= 0 && index < (audio ? (kind === 'voice' ? 1 : 24) : 16))
      stage += ' · 第 ' + (index + 1) + (audio ? ' 段' : ' 章')
    }
    const measure = audio ? '音频（毫秒）：' + amount(r.audio_ms) :
      '输入 Token：' + amount(r.input_tokens) + ' · 输出 Token：' + amount(r.output_tokens)
    return { id: r.id, day: r.quota_day, state: states.get(r.state), stage, measure,
      reserved: amount(r.reserved_points), settled: amount(r.settled_points, '尚未结算') }
  })
}

module.exports = { execution, matches, receiptOf, advanced, readUsage, sourceUnavailable }
