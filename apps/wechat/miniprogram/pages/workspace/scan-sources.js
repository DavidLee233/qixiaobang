// 创建扫描只接受本人活动对话里的原始输入。浏览时过滤助手消息，选材不读生成记录；
// 提交前按原页重新读取 ID 和版本，避免失效选材或页面滚动被替换成另一条消息。
const { pageOf } = require('../../workspace')
const { valid, check } = require('./op-guard')
const { rules } = require('./scan-result')
const version = n => Number.isSafeInteger(n) && n > 0
const text = v => typeof v === 'string' && v.trim() && !v.includes('\0')

function bytesOf(value) {
  let n = 0
  for (const char of value) {
    const cp = char.codePointAt(0)
    check(cp < 0xd800 || cp > 0xdfff)
    n += cp <= 127 ? 1 : cp <= 2047 ? 2 : cp <= 65535 ? 3 : 4
  }
  return n
}

// 设置版本包含关联授权；方向使用独立行版本，不能只比较条数。同意范围只用于展示
// 与发送前比对，不作为授权参数写回。最终处理资格和实际关联内容由服务端事务复核。
async function policy(api, current) {
  const settings = await api.get('/intelligence/settings')
  current()
  check(settings.data && settings.data.enabled === true && version(settings.version), '请先启用情报，再创建扫描。')
  const a = settings.data.association
  check(a === undefined || (a && typeof a.use_company_profile === 'boolean' && typeof a.use_memories === 'boolean' &&
    Object.keys(rules).includes(a.change_rule)), '无法核对关联授权，请刷新设置。')
  const topics = []
  const seen = new Set()
  let total, enabled
  for (let page = 1; ; page++) {
    const res = await api.get('/intelligence/topics?page=' + page + '&page_size=20')
    current()
    if (page === 1) {
      total = res.total
      enabled = res.enabled_count
      check(version(enabled) && enabled <= 64, '请先启用 1 至 64 个关注方向。')
    }
    check(version(total) && enabled <= total && res.enabled_count === enabled && res.total === total &&
      res.page === page && res.page_size === 20 && Array.isArray(res.items) &&
      res.items.length === Math.min(20, total - (page - 1) * 20))
    for (const row of res.items) {
      check(row && valid(row.id) && !seen.has(row.id) && ['active', 'disabled'].includes(row.status))
      seen.add(row.id)
      if (row.status === 'disabled') continue
      check(version(row.version) && row.data && text(row.data.text) && Array.from(row.data.text).length <= 500)
      topics.push({ id: row.id, version: row.version, title: row.data.text })
    }
    if (topics.length >= enabled || page * 20 >= total) break
  }
  check(topics.length === enabled)
  const context = []
  if (a && a.use_company_profile) context.push('已发布企业档案')
  if (a && a.use_memories) context.push('本人已确认记忆')
  return { version: settings.version, topics, rule: rules[a ? a.change_rule : 'legacy'],
    background: context.join('、') || '不关联私有背景' }
}

async function browse(api, conversation, number) {
  check(!conversation || valid(conversation.id))
  const path = conversation ? '/conversations/' + conversation.id + '/messages' : '/conversations'
  const scope = api.meetingScope && api.meetingScope()
  const seen = new Set()
  const result = await pageOf(api, path, number, row => {
    check(row && valid(row.id) && !seen.has(row.id) && row.status === 'active' && row.data &&
      (!scope || (row.owner_id === scope[2] && row.tenant_id === scope[1])))
    seen.add(row.id)
    if (!conversation) {
      check(text(row.data.title))
      return { id: row.id, title: row.data.title }
    }
    check(row.conversation_id === conversation.id)
    if (row.data.role === 'assistant') return null
    check(row.data.role === 'user' && text(row.data.content) && version(row.version))
    return { id: row.id, version: row.version, title: row.data.content, bytes: bytesOf(row.data.content) }
  })
  check(result.rows.length <= Math.max(0, result.total - (number - 1) * 8))
  return { ...result, rows: result.rows.filter(Boolean), conversation }
}

function selectedScan(draft, action, id, rev) {
  const { picker } = draft
  const index = draft.selected.findIndex(r => r.id === id && r.version === rev)
  const selected = draft.selected.slice()
  if (action === 'add') {
    const row = picker.rows.find(r => r.id === id && r.version === rev)
    if (!picker.conversation || !row) return
    check(!selected.some(r => r.id === id), '这条消息已选，请勿重复添加。')
    check(selected.length < 16, '最多选择 16 条原始消息。')
    check(draft.bytes + row.bytes <= 65536, '所选消息超过 64 KiB，请减少选材。')
    selected.push({ ...row, conversation: picker.conversation, page: picker.number })
  } else if (action === 'remove' && index >= 0) selected.splice(index, 1)
  else if (action === 'up' && index > 0) selected.splice(index - 1, 0, selected.splice(index, 1)[0])
  else return
  return { ...draft, selected, bytes: selected.reduce((n, row) => n + row.bytes, 0) }
}

async function verifyScan(api, current, draft) {
  const selected = draft.selected
  check(selected.length && selected.length <= 16 && new Set(selected.map(r => r.id)).size === selected.length)
  const pages = new Map()
  let bytes = 0
  for (const ref of selected) {
    const key = ref.conversation.id + ':' + ref.page
    if (!pages.has(key)) {
      const fresh = await browse(api, ref.conversation, ref.page)
      current()
      pages.set(key, fresh.rows)
    }
    const row = pages.get(key).find(r => r.id === ref.id && r.version === ref.version)
    check(row && row.title === ref.title)
    bytes += row.bytes
  }
  check(bytes <= 65536 && JSON.stringify(await policy(api, current)) === JSON.stringify(draft.policy))
}

module.exports = { browse, policy, selectedScan, verifyScan }
