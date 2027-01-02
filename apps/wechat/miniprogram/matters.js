// 微信在线经营事项的读取与决策人处理。作者写入复用本模块的详情投影和权限检查。
// 视图不接收原始响应。历史条目只提供索引，展开时重新请求该版本，撤权后不回退缓存。
const { check } = require('./api')

const outcomes = [
  { value: 'approved', label: '批准' }, { value: 'rejected', label: '驳回' },
  { value: 'deferred', label: '暂缓' }, { value: 'needs_info', label: '退回补证' }
]
const labels = { draft: '草稿', pending: '待决策' }
for (const item of outcomes) labels[item.value] = item.label
const kinds = { message: '消息', meeting: '会议', report: '报告', intelligence: '情报' }
const known = (map, key) => typeof key === 'string' && Object.prototype.hasOwnProperty.call(map, key)
const positive = number => Number.isSafeInteger(number) && number > 0
const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id)
const validTime = value => typeof value === 'string' && Number.isFinite(Date.parse(value))
const nonempty = value => typeof value === 'string' && value.trim().length > 0

function summary(row) {
  check(row && validId(row.id) && nonempty(row.title) && known(labels, row.status) &&
    positive(row.version) && validTime(row.updated_at) &&
    typeof row.is_owner === 'boolean' && typeof row.can_decide === 'boolean')
  check(row.is_owner || row.status !== 'draft', '该事项已不可访问，请刷新列表。')
  const { id, title, status, version, updated_at, is_owner, can_decide } = row
  return { id, title, status, version, updated_at, is_owner, can_decide: status === 'pending' && can_decide,
    label: labels[status], date: updated_at.slice(0, 10) }
}

async function matterList(api, page, source) {
  check(positive(page))
  let path = '/matters?page=' + page + '&page_size=20'
  // 查询参数来自已读取的原件。类型和编号必须成对发送，避免筛选条件无效时误展示全部。
  if (source) {
    check(known(kinds, source.kind) && validId(source.id))
    path += '&source_kind=' + source.kind + '&source_id=' + encodeURIComponent(source.id)
  }
  const data = await api.get(path)
  check(data.page === page && data.page_size === 20 && Number.isSafeInteger(data.total) &&
    data.total >= 0 && Array.isArray(data.items) && data.items.length <= 20)
  return { rows: data.items.map(summary), pages: Math.ceil(data.total / 20), total: data.total,
    sourceLabel: source ? kinds[source.kind] : '' }
}

function entries(items = [], limit) {
  check(Array.isArray(items) && items.length <= limit)
  return items
}

function fields(row, names) {
  const result = {}
  for (const key of names) {
    check(row[key] === undefined || typeof row[key] === 'string')
    result[key] = row[key] || ''
  }
  return result
}

function cardView(card, owner) {
  check(card && [card.title, card.question, card.goal].every(nonempty))
  const facts = entries(card.facts, 12).map(({ statement, source, verified }, index) => {
    check(nonempty(statement) && nonempty(source) && typeof verified === 'boolean')
    return { statement, source, verified, index }
  })
  const options = entries(card.options, 5).map(option => {
    check(validId(option.id) && option.id.length <= 36 && nonempty(option.name))
    return { id: option.id, ...fields(option, ['name', 'benefit', 'risk', 'cost']) }
  })
  check(new Set(options.map(item => item.id)).size === options.length)
  // 手填出处属于共享卡片正文。原件编号仅作者可见，也不在此处请求原始私聊或文件。
  const sources = owner ? entries(card.sources, 12).map(({ kind, id, version }, index) => {
    check(known(kinds, kind) && nonempty(id) && Number.isSafeInteger(version))
    return { kind, id, version, label: kinds[kind], index }
  }) : []
  return { ...fields(card, ['title', 'question', 'goal', 'assumptions', 'gaps', 'inference',
    'recommendation', 'dissent', 'next_step', 'metric']), facts, options, sources }
}

function historyView(history, current) {
  check(Array.isArray(history))
  // 作者可回看历次修订。决策人只展示本轮提交与处理，不从版本差值补造缺失的历史。
  // 历史中的方案编号只解释对应版本，不能套用修订后的同名方案。
  return history.filter(entry => current.is_owner ||
    (entry.version === current.version && entry.status === current.status) ||
    (current.status !== 'pending' && entry.version === current.version - 1 && entry.status === 'pending')
  ).map(({ version, status, actor_id, at, reason, selected_option_id }) => {
    check(positive(version) && known(labels, status) && nonempty(actor_id) && validTime(at))
    check((reason === null || typeof reason === 'string') &&
      (selected_option_id === null || validId(selected_option_id)))
    return { version, status, label: labels[status], actor_id, at, selected_option_id,
      reason: reason && reason.length > 80 ? Array.from(reason).slice(0, 80).join('') + '…' : reason }
  })
}

function matterDetail(api, row, id, snapshot) {
  const item = summary(row)
  check(item.id === id && (!snapshot || item.version === snapshot))
  const { approver_id, reason, selected_option_id } = row
  check(approver_id === null || nonempty(approver_id))
  check(item.is_owner || api.isSelf(approver_id), '当前账号已无权查看此事项。')
  const card = cardView(row.card, item.is_owner)
  check(card.title === item.title && (reason === null || typeof reason === 'string'))
  const selected = card.options.find(option => option.id === selected_option_id)
  check(item.status === 'approved' ? !!selected : selected_option_id === null)
  // 自选管理员也要同时满足服务端授权、本人身份、当前待决策三项条件。快照永远只读。
  return { ...item, card, approver_id, selected_option_id, reason,
    // 这里只判断当前版本和批准人。企业管理员在职资格还要由选人接口和派发事务分别复核。
    canDispatch: !snapshot && item.status === 'approved' && api.isSelf(approver_id),
    approverLabel: approver_id ? '企业管理员 · ' + approver_id.slice(0, 8) : '',
    selectedName: selected ? selected.name : '', can_decide: !snapshot && item.can_decide && api.isSelf(approver_id),
    history: historyView(row.history, item) }
}

async function readMatter(api, id, snapshot) {
  check(validId(id) && (snapshot === 0 || positive(snapshot)))
  const path = '/matters/' + id + (snapshot ? '/versions/' + snapshot : '')
  return matterDetail(api, await api.get(path), id, snapshot)
}

function decision(view, outcome, optionId, input) {
  check(view.status === 'pending' && view.can_decide && outcomes.some(item => item.value === outcome),
    '请选择处理结果。')
  const reason = typeof input === 'string' ? input.trim() : ''
  check(reason && Array.from(reason).length <= 2000, '请填写处理理由，最多 2000 个字。')
  const body = { version: view.version, outcome, reason }
  if (outcome === 'approved') {
    check(view.card.options.some(option => option.id === optionId), '请选择本次批准的方案。')
    body.selected_option_id = optionId
  }
  return body
}

async function decide(api, id, body, requestKey) {
  const row = await api.decideMatter(id, { ...body, request_key: requestKey, confirmed: true })
  const view = matterDetail(api, row, id, 0)
  // 仅认同一事项的下一版回执。超时、意外版本、错误方案都不能在本机合成成功状态。
  check(view.version === body.version + 1 && view.status === body.outcome &&
    view.selected_option_id === (body.selected_option_id || null) && view.reason === body.reason,
  '未能核实处理结果，请刷新查看最新版本。')
  return view
}

module.exports = { labels, outcomes, kinds, matterList, matterDetail, readMatter, decision, decide }
