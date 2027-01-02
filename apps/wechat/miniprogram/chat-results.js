// 只投影问答接口允许展示的字段。错误码、来源状态和类型均按本地词表解释，
// 不把供应商诊断、凭据、全文片段、内部来源编号或请求元数据传至渲染层。
const { check } = require('./api')
const reasons = {
  generation_not_connected: '问题已保存，生成服务尚未接通',
  source_or_consent_unavailable: '参考资料或授权已失效，回答不可查看',
  skill_unavailable: '企业技能已停用或固定版本不可用，请重新选择',
  semantic_disabled: '远端语义检索未开放，请核对本次选项',
  semantic_result_unavailable: '记忆检索未完成，用量可能待核对，请勿重复发送',
  external_sources_unavailable: '外部资料不可用或接收方已变化，请重新核对授权',
  document_unavailable: '所选 PDF 已不可用，请核对本人文件',
  external_sources_failed: '外部资料处理失败，请查看各来源状态',
  external_sources_interrupted: '外部资料处理中断，请核对任务，避免重复提交',
  external_sources_budget_exhausted: '今日外部资料额度已用完',
  external_sources_busy: '外部资料服务繁忙，请稍后再试',
  external_sources_duplicate: '资料请求已处理，请查看原任务',
  document_submission_unknown: 'PDF 提交结果待核对，请勿重复提交',
  external_sources_preflight_failed: '外部资料未通过检查，请核对权限、接收方与 PDF',
  execution_preflight_failed: '配置或授权已变化，请核对本次选择',
  chat_not_authorized: '当前账号无权使用此对话',
  model_not_ready: '决策模型尚未就绪',
  daily_budget_exhausted: '今日额度已用完或有用量待核对',
  insufficient_points: '帮豆不足',
  usage_review_required: '用量待核对，请勿重复发送',
  usage_reconciled_no_answer: '用量已核对，原任务没有可恢复的回答',
  stop_requested: '已申请停止，等待核对用量',
  stop_requested_usage_unknown: '停止后的用量待核对，请勿重复发送',
  cancelled: '已取消'
}
const states = {
  search: { pending: '等待搜索', completed: '已返回摘要', no_results: '没有结果', failed: '搜索失败', stopped: '已停止' },
  web: { pending: '等待读取', read: '已读取网页', summary_only: '仅有摘要，未取得正文', stopped: '已停止' },
  document: { pending: '等待解析', processing: '正在解析', parsed: '已解析', failed: '解析失败', stopped: '已停止' }
}
const kinds = { search: '公开搜索', web: '网页', document: 'PDF', knowledge: '知识库',
  company_profile: '已发布企业档案', memory: '已确认记忆' }
const own = (map, name) => typeof name === 'string' && Object.prototype.hasOwnProperty.call(map, name)
const text = value => typeof value === 'string' ? value.trim() : ''

function citation(ref) {
  if (!ref || !text(ref.title)) return ''
  const kind = own(kinds, ref.kind) ? kinds[ref.kind] : '参考资料'
  const url = text(ref.url).split(/[?#]/)[0]
  const external = ref.kind === 'web' || ref.kind === 'search'
  const location = text(ref.locator)
  return [text(ref.label), kind, text(ref.title),
    Number.isSafeInteger(ref.version) && ref.version > 0 ? '版本 ' + ref.version : '',
    external ? location.split(/[?#]/)[0] : location,
    external && /^https:\/\/[a-z0-9.-]+(?::443)?(?:\/[^\s\\]*)?$/i.test(url) ? url : '',
    text(ref.fetched_at)].filter(Boolean).join(' · ')
}

function resultFields(row, label) {
  const code = row.error_code
  const unavailable = code === 'source_or_consent_unavailable' || row.available === false
  const failed = code != null || unavailable
  if (unavailable) label = reasons.source_or_consent_unavailable
  else if (own(reasons, code)) label = reasons[code]
  else if (failed && row.status === 'completed') label = '结果异常，回答不可查看'
  const sourceLabels = []
  let invalid = false
  if (row.source_status != null) {
    for (const key of Object.keys(states)) {
      const state = row.source_status[key]
      if (state === 'not_requested') continue
      if (!own(states[key], state)) invalid = true
      else {
        sourceLabels.push(kinds[key] + ' · ' + states[key][state])
        if (['pending', 'processing', 'failed', 'stopped'].includes(state)) invalid = true
      }
    }
  }
  const fields = { label, sourceLabels }
  if (failed || row.status !== 'completed' || !text(row.answer)) return fields
  const references = Array.isArray(row.evidence) ? row.evidence.map(citation) : []
  if (invalid || references.some(line => !line) || (row.evidence != null && !Array.isArray(row.evidence))) {
    return { ...fields, label: '资料状态待核对，回答暂不可查看' }
  }
  if (sourceLabels.length || references.length) {
    fields.sourcedAnswer = row.answer
    fields.citations = references
  }
  return fields
}

const usageStates = { held: '预留中', dispatched: '已许可执行', settled: '已结算',
  released: '已释放预留', review: '用量待核对', not_admitted: '未获执行许可' }
const count = (n, unit = '', missing = '未提供') =>
  Number.isSafeInteger(n) && n >= 0 ? n + unit : missing

// 预留不是实际结算。未知用量不能以零补齐，语义请求按服务端单位单列，不合并推算费用。
function usageLine(row, memory = false) {
  check(row && typeof row === 'object' && !Array.isArray(row))
  const stages = { memory_embedding: '记忆向量检索', memory_rerank: '记忆结果重排' }
  check(!memory || own(stages, row.stage))
  return [memory ? stages[row.stage] : '决策模型',
    own(usageStates, row.state) ? usageStates[row.state] : '状态待核对',
    '预留 ' + count(row.reserved_points, ' 帮豆'), '结算 ' + count(row.settled_points, ' 帮豆', '待核对'),
    memory && row.unit === 'request' ? '请求 ' + count(row.request_count, ' 次') :
      '输入 ' + count(row.input_tokens, ' tokens') + ' · 输出 ' + count(row.output_tokens, ' tokens'),
    memory ? text(row.quota_day) : text(row.prompt_version) && '提示词版本 ' + row.prompt_version,
    !memory && text(row.pricing_version) && '计价版本 ' + row.pricing_version].filter(Boolean).join(' · ')
}
module.exports = { resultFields, usageLine }
