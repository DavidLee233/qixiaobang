// 作者使用完整卡片替换草稿。只序列化编辑字段，旧决定、操作者、权限及展示标签均不回传。
// 字段上限按服务端 Unicode 字符计数；空草稿只要求标题、问题、目标，提审再校验比较依据。
const { check } = require('./api')
const { kinds, matterDetail } = require('./matters')

const field = (key, label, hint, max = 2000) => ({ key, label, hint, max })
const basics = [
  field('title', '事项标题', '例如：门店定价试点', 100),
  field('question', '经营问题', '这次需要决定什么？'),
  field('goal', '目标', '希望在什么时间内达到什么结果？', 1000)
]
const evidence = [
  field('assumptions', '待验证假设', '哪些判断还需要验证？'),
  field('gaps', '信息缺口', '没有事实时，请说明还缺哪些资料'),
  field('inference', '推断', '事实和假设如何支持各个方案？')
]
const conclusion = [
  field('recommendation', '建议', '建议选择哪个方案，为什么？'),
  field('dissent', '反方意见', '保留不同意见和备选理由（选填）'),
  field('next_step', '下一步', '决定后先做什么？'),
  field('metric', '目标指标', '例如：两周后毛利率达到 27%')
]
const options = [field('name', '方案名称', '用不同名称区分方案', 100),
  field('benefit', '收益', '预期改善'), field('cost', '成本', '投入、工时或机会成本'),
  field('risk', '风险', '可能的不利影响')]
const facts = [field('statement', '事实', '只写可核对的信息', 1000),
  field('source', '手填出处', '会随卡片共享，例如月报第 3 页', 500)]
const fields = [...basics, ...evidence, ...conclusion]
const editorFields = { basics, evidence, conclusion, options, facts }
const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const versionOk = value => Number.isSafeInteger(value) && value > 0 && value <= 2147483646

function readText(value, spec, required, prefix = '') {
  const label = prefix + spec.label
  check(typeof value === 'string' && !value.includes('\0'), label + '含有无效字符。')
  const clean = value.trim()
  check(!required || clean, '请填写' + label + '。')
  check(Array.from(clean).length <= spec.max, label + '最多 ' + spec.max + ' 个字。')
  return clean
}

function cardBody(input) {
  const card = {}
  for (const spec of fields) card[spec.key] = readText(input[spec.key], spec, basics.includes(spec))
  check(input.facts.length <= 12 && input.options.length <= 5 && input.sources.length <= 12)
  card.facts = input.facts.map((row, index) => {
    const prefix = '第 ' + (index + 1) + ' 条'
    check(typeof row.verified === 'boolean')
    return { statement: readText(row.statement, facts[0], true, prefix),
      source: readText(row.source, facts[1], true, prefix), verified: row.verified }
  })
  const ids = new Set()
  card.options = input.options.map((row, index) => {
    check(validId(row.id) && !ids.has(row.id), '方案编号异常，请刷新核对。')
    ids.add(row.id)
    const option = { id: row.id }
    for (const spec of options) {
      option[spec.key] = readText(row[spec.key], spec, spec.key === 'name', '方案 ' + (index + 1) + ' 的')
    }
    return option
  })
  // 原件必须来自当前读取的本人记录。保留来源顺序和工作区版本，禁止用执行代次代替。
  const linked = new Set()
  card.sources = input.sources.map(({ kind, id, version }) => {
    const key = kind + ':' + id
    check(Object.prototype.hasOwnProperty.call(kinds, kind) && validId(id) && versionOk(version) &&
      !linked.has(key), '关联来源有误，请移除后再保存。')
    linked.add(key)
    return { kind, id, version }
  })
  return card
}

function forApproval(card) {
  check(card.options.length >= 2, '请先编辑草稿，至少提供两个方案。')
  const names = new Set(card.options.map(o => o.name.normalize('NFKC').toLowerCase()))
  check(names.size === card.options.length, '请为不同方案使用不同名称。')
  check(card.options.every(o => o.benefit && o.cost && o.risk), '请补齐每个方案的收益、成本和风险。')
  check(card.facts.length || card.gaps, '请填写事实与出处，或说明信息缺口。')
  check(card.inference && card.recommendation && card.next_step && card.metric,
    '请补齐推断、建议、下一步和目标指标。')
}

async function approvers(api) {
  const { items } = await api.get('/matters/approvers')
  check(Array.isArray(items) && items.length, '暂无可选的在职企业管理员，请稍后重试。')
  const seen = new Set()
  return items.map(({ id, label, is_self }) => {
    check(validId(id) && !seen.has(id) && typeof label === 'string' && label.trim() &&
      is_self === api.isSelf(id), '无法确认审批人，请重新读取名单。')
    seen.add(id)
    return { id, label: label + (is_self ? '（本人）' : '') }
  })
}

async function writeCard(api, attempt) {
  const { operation, id, body, key, expected } = attempt
  const row = await api.writeMatter(operation, id, { ...body, request_key: key })
  const submitted = operation === 'submit'
  // 重试可能返回另一端继续修改后的最新版本。只接受本次的精确回执，其余要求重新读取。
  const view = matterDetail(api, row, id || row.id, 0)
  check(validId(view.id) && view.is_owner && view.version === (body.version || 0) + 1 &&
    view.status === (submitted ? 'pending' : 'draft') && view.approver_id === (body.approver_id || null) &&
    view.reason === null && JSON.stringify(cardBody(view.card)) === JSON.stringify(expected),
  '保存结果与本次操作不一致，请刷新核对。')
  return view
}

module.exports = { editorFields, fields, cardBody, forApproval, approvers, writeCard, versionOk }
