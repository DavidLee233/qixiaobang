// 个人记忆仅使用本人接口。列表不携带正文，详情重新鉴权；不将来源摘要、授权戳、
// 模型任务或原始响应放进页面。候选只提交服务端版本，事实和来源由服务端重验。
const { check } = require('./api')
const categories = ['user_profile', 'user_preference', 'business', 'strategy', 'knowledge']
const labels = ['用户画像', '用户偏好', '业务信息', '战略规划', '经验知识']
const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const versioned = n => Number.isSafeInteger(n) && n > 0
const text = s => typeof s === 'string' ? s : ''
const categoryName = key => labels[categories.indexOf(key)]
const pageSize = 8

function summary({ id, status, data }) {
  check(validId(id) && status !== 'deleted' && data && text(data.key).trim() && categoryName(data.category))
  const expired = data.valid_until && Date.parse(data.valid_until) <= Date.now()
  const state = status === 'disabled' ? '已停用' : status !== 'active' ? '状态待核对' : expired ? '已过期' : '已激活'
  return { id, title: data.key, meta: categoryName(data.category) + ' · ' + state }
}

function detail(row, id) {
  const { status, version, data } = row
  check(row.id === id && status !== 'deleted' && data && text(data.value).trim())
  const item = summary(row)
  if (validId(data.review_id)) item.review_id = data.review_id
  const kind = data.source && data.source.kind
  const source = item.review_id ? '经营复盘' : kind === 'message' ? '咨询消息' :
    kind === 'meeting' ? '会议' : kind === 'manual' ? '手工添加' : '未标明'
  const until = text(data.valid_until)
  // 老记录仍可查阅，缺版本、状态或期限异常时不可用默认值覆盖。
  const writable = versioned(version) && ['active', 'disabled'].includes(status) &&
    (data.valid_until == null || data.valid_until === '' || (/(Z|[+-]\d\d:\d\d)$/.test(until) &&
      Number.isFinite(Date.parse(until))))
  return { item: { ...item, source, until, category: data.category, active: status === 'active',
    version: versioned(version) ? version : 0, writable: !!writable },
    rows: [{ id: 0, title: '记忆内容', body: data.value }], number: 1, pages: 1, total: 1 }
}

const states = new Map([['pending', '待确认'], ['stale', '来源或授权已变化'], ['accepted', '已确认'],
  ['rejected', '已拒绝'], ['queued', '等待提取'], ['suppressed', '已跳过'], ['unsupported', '未提取到适用事实']])
function candidate({ id, status, version, fact, reason, memory_id: memoryId }) {
  check(validId(id) && versioned(version))
  const pending = status === 'pending' && !!fact
  const row = { id, status, version, state: states.get(status) || '状态待核对', pending,
    memoryId: status === 'accepted' && validId(memoryId) ? memoryId : '' }
  if (!pending) return row
  const valid = categoryName(fact.category) && text(fact.field).trim() && text(fact.value).trim() && text(fact.excerpt).trim()
  if (!valid) return { ...row, state: '候选内容不完整，仅可拒绝' }
  return { ...row, title: fact.field, category: categoryName(fact.category), body: fact.value,
    excerpt: fact.excerpt, until: text(fact.valid_until), conflict: reason === 'memory_conflict' }
}

async function readMemories(api, id, number, filter = {}, candidates = false) {
  if (id) {
    check(validId(id))
    return detail(await api.get('/memories/' + id), id)
  }
  check(versioned(number))
  let path = (candidates ? '/memory-candidates' : '/memories') + '?page=' + number + '&page_size=' + pageSize
  if (!candidates && filter.category) path += '&category=' + categories[filter.category - 1]
  if (!candidates && filter.query) path += '&q=' + encodeURIComponent(filter.query)
  const page = await api.get(path)
  check(page.page === number && page.page_size === pageSize && Number.isSafeInteger(page.total) &&
    Array.isArray(page.items) && page.items.length <= pageSize && page.items.length <= page.total)
  const rows = page.items.map(candidates ? candidate : summary)
  check(new Set(rows.map(row => row.id)).size === rows.length)
  const view = { rows, total: page.total, pages: Math.ceil(page.total / pageSize), number }
  if (!candidates && Number.isInteger(page.page_active_count) && page.page_active_count >= 0 &&
      page.page_active_count <= rows.length) view.activeCount = page.page_active_count
  return view
}

function fields(view) {
  const item = view && view.item
  return item ? { category: item.category, key: item.title, value: view.rows[0].body,
    status: item.active ? 'active' : 'disabled', valid_until: item.until || null, version: item.version } :
    { category: 'business', key: '', value: '', status: 'active', valid_until: null }
}

function edited(view, form) {
  const body = fields(view)
  body.key = text(form.key).trim()
  body.value = text(form.value).trim()
  body.category = categories[Number(form.category)]
  check(body.category && body.key && Array.from(body.key).length <= 200 && body.value &&
    Array.from(body.value).length <= 10000, '请选择分类，填写名称（最多 200 字）和内容（最多 10000 字）。')
  // 日期按北京时间当天结束。未改日期时逐字保留旧时间及偏移，尤其不能缩短复盘有效期。
  check(typeof form.until === 'string' || !body.valid_until, '未读取到原有效期，请重新核对。')
  const date = text(form.until).trim()
  if (date !== (body.valid_until || '')) {
    check(!view.item || !view.item.review_id || date, '复盘经验不能直接清空原有效期。')
    if (date) {
      const day = new Date(date + 'T00:00:00Z')
      check(/^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(day.getTime()) &&
        day.toISOString().slice(0, 10) === date, '请填写有效日期，例如 2028-12-31。')
    }
    body.valid_until = date ? date + 'T23:59:59+08:00' : null
  }
  return body
}

function matches(row, body) {
  return row.status === body.status && row.data && row.data.category === body.category &&
    row.data.key === body.key && row.data.value === body.value && (row.data.valid_until || null) === body.valid_until
}

module.exports = { readMemories, categories, labels, fields, edited, matches, validId }
