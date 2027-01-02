// 候选、模型任务与正式记忆各有版本。这里只投影当前页需要的字段，不把原始请求、
// 来源摘要、执行错误或授权信息挂入视图。所有写入仍由后端按本人、来源和版本裁决。
const { check, valid } = require('./op-guard')
const { categories, labels } = require('../../memories')
const versioned = n => Number.isSafeInteger(n) && n > 0
const text = s => typeof s === 'string' && !!s.trim()
const states = new Map([['pending', '待确认'], ['stale', '来源或授权已变化'], ['accepted', '已确认'],
  ['rejected', '已拒绝'], ['queued', '等待提取'], ['suppressed', '已跳过'], ['unsupported', '未提取到适用事实']])
const runs = new Map([['queued', '提取已排队'], ['running', '提取中'], ['succeeded', '提取已结束'],
  ['failed', '提取失败，不会重发'], ['cancelled', '提取已停止'], ['unknown', '执行结果未知，不会重发']])
const usageStates = new Map([['not_sent', '尚未发送'], ['held', '已预留'], ['dispatched', '已许可执行'],
  ['review', '用量待平台核对，预留暂时保留'], ['settled', '已结算'], ['released', '预留已释放']])

// 回执丢失时只许查询。记录只存在页面 API 的内存中，跨翻页、前后台凭据轮换保留，
// 不保存原文或凭据。服务地址、企业、成员切换后，新身份不能消费旧意图。
const pending = new WeakMap()
function attempts(api) {
  const scope = JSON.stringify(api.meetingScope())
  let state = pending.get(api)
  if (!state || state.scope !== scope) {
    state = { scope, meetings: new Map(), models: new Map() }
    pending.set(api, state)
  }
  return state
}

// 弹窗与在途回执都绑定本次读取；离开、换号、遮盖或替换视图后不发后续请求。
function guard(page) {
  const { api, revision } = page
  const { view, tab, detail, itemId, number } = page.data
  const generation = api.meetingGeneration()
  return () => {
    const d = page.data
    return generation && page.api === api && api.meetingGeneration() === generation &&
      page.revision === revision && !page.hiddenPage && !page.resumePending && d.signedIn &&
      !d.covered && d.view === view && d.tab === tab && d.detail === detail &&
      d.itemId === itemId && d.number === number
  }
}

function summary(row) {
  check(row && valid(row.id) && versioned(row.version) && states.has(row.status), '候选状态异常，请刷新核对。')
  return { id: row.id, version: row.version, status: row.status, state: states.get(row.status) }
}

function modelRun(row, id) {
  check(row && row.id === id && versioned(row.version) && runs.has(row.status) &&
    usageStates.has(row.usage_state), '无法核对模型提取状态，请刷新。')
  return { version: row.version, status: row.status, state: runs.get(row.status),
    usageState: usageStates.get(row.usage_state),
    canCancel: ['queued', 'running'].includes(row.status) && ['not_sent', 'held', 'dispatched'].includes(row.usage_state) }
}

function outdated(attempt, run) {
  return !!attempt && (!run || run.version <= attempt.cancelVersion ||
    run.version < attempt.version || (!!attempt.terminal && attempt.terminal !== run.status))
}

// 详情、写回执和分页列表可能来自不同时间点。先到的终态不能被旧列表覆盖，
// 但平台核账结案后仍可接收同一终态下更高版本的用量。
function rememberRun(models, id, run) {
  if (outdated(models.get(id), run)) return
  models.set(id, { version: run.version, cancelVersion: 0,
    terminal: ['queued', 'running'].includes(run.status) ? '' : run.status })
}

function candidate(item, enabled, models) {
  const row = summary(item)
  const run = item.model_run == null ? null : modelRun(item.model_run, row.id)
  const attempt = models.get(row.id)
  const uncertain = outdated(attempt, run)
  if (uncertain && run) run.canCancel = false
  row.run = run
  row.uncertain = uncertain
  row.canExtract = enabled && item.can_extract_model === true && item.model_run === null &&
    !attempt && !item.memory_id && !item.fact && ['queued', 'unsupported'].includes(row.status)
  row.memoryId = row.status === 'accepted' && valid(item.memory_id) ? item.memory_id : ''
  row.pending = row.status === 'pending' && !!item.fact && !item.memory_id && !uncertain &&
    (!run || (run.status === 'succeeded' && ['settled', 'released'].includes(item.model_run.usage_state)))
  if (!row.pending) return row
  const fact = item.fact
  const category = labels[categories.indexOf(fact.category)]
  // 模型事实必须有相同原文中的逐字证据。最终确认仍由服务端回查全量原文及偏移。
  if (!category || !text(fact.field) || !text(fact.value) || !text(fact.excerpt) ||
      ((run || fact.extractor_version === 'model-evidence-v1') &&
        (!run || !fact.excerpt.includes(fact.field) || !fact.excerpt.includes(fact.value)))) {
    return { ...row, state: '候选证据不完整，仅可拒绝' }
  }
  return { ...row, category, title: fact.field, body: fact.value, excerpt: fact.excerpt,
    until: text(fact.valid_until) ? fact.valid_until : '', conflict: item.reason === 'memory_conflict' }
}

async function readMemoryCandidates(api, number) {
  check(versioned(number))
  const models = attempts(api).models
  const data = await api.get('/memory-candidates?page=' + number + '&page_size=8')
  check(data && data.page === number && data.page_size === 8 && Number.isSafeInteger(data.total) &&
    Array.isArray(data.items) && data.items.length <= 8 && data.items.length <= data.total)
  const enabled = data.model_extraction_enabled === true
  const rows = data.items.map(item => candidate(item, enabled, models))
  check(new Set(rows.map(row => row.id)).size === rows.length)
  // 另一台设备也可能发起过提取，整页校验通过后再记录这些执行。
  for (const { id, run } of rows) {
    if (run) rememberRun(models, id, run)
  }
  return { rows, number, total: data.total, pages: Math.ceil(data.total / 8), modelEnabled: enabled }
}

module.exports = { attempts, guard, summary, modelRun, rememberRun, readMemoryCandidates, usageStates, versioned }
