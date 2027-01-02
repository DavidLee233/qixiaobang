// 只从成员受权目录读取发布中的企业固定版。目录版本、最新修订及当前发布版
// 均不能替代 selected_revision。分页漂移时请用户重新选，不猜测同名技能。
const { check } = require('./api')
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const builtins = [
  { id: 'general', title: '通用决策' }, { id: 'pricing', title: '定价评估' }, { id: 'cashflow', title: '现金流复盘' }
]
const skillError = '企业技能已停用、换版或不可用，请刷新目录并重新选择。'
const sourceError = '外部资料或接收方已变化，请重新选择并确认。'
const selected = ['use_knowledge', 'use_company_profile', 'use_memories', 'semantic_memories']

async function skills(api, page) {
  check(Number.isSafeInteger(page) && page > 0)
  const data = await api.get('/capabilities/skills?page=' + page + '&page_size=20')
  check(data && data.page === page && data.page_size === 20 && Number.isSafeInteger(data.total) &&
    data.total >= 0 && Array.isArray(data.items) && data.items.length <= 20 &&
    data.items.length <= Math.max(0, data.total - (page - 1) * 20), skillError)
  const seen = new Set()
  const rows = []
  for (const item of data.items) {
    if (!item || item.kind !== 'skill' || typeof item.id !== 'string' || !uuid.test(item.id)) continue
    check(!seen.has(item.id), skillError)
    seen.add(item.id)
    const rev = item.selected_revision
    if (item.enabled !== true || item.available !== true || item.status !== 'published' ||
        !Number.isSafeInteger(rev) || rev < 1 || rev > 999999999 ||
        typeof item.title !== 'string' || !item.title.trim()) continue
    rows.push({ id: 'capability:' + item.id + ':' + rev, title: item.title + ' · 固定版 ' + rev, page })
  }
  return { page, rows, more: data.total > page * 20 }
}

async function documents(api, offset) {
  check(Number.isSafeInteger(offset) && offset >= 0 && offset % 20 === 0)
  const data = await api.readyFiles(offset)
  check(Array.isArray(data) && data.length <= 20)
  // readyFiles 只读本人文件。原件、路径及临时链接不下发给视图，提交也只传编号。
  const rows = data.filter(f => f && typeof f.id === 'string' && uuid.test(f.id) &&
    f.state === 'ready' && f.purpose === 'document' && typeof f.name === 'string' &&
    /\.pdf$/i.test(f.name) && Number.isSafeInteger(f.size_bytes) && f.size_bytes > 0 &&
    f.size_bytes <= 10 * 1024 * 1024).map(f => ({ id: f.id, name: f.name, size: f.size_bytes, offset }))
  return { rows, offset, more: data.length === 20 }
}

function recipient(value) {
  if (value === undefined) return null
  check(value && typeof value.id === 'string' && /^[a-z][a-z0-9-]{0,31}$/.test(value.id) &&
    typeof value.stamp === 'string' && /^[a-f0-9]{64}$/.test(value.stamp), sourceError)
  return { id: value.id, stamp: value.stamp }
}

async function settings(api) {
  const data = await api.get('/chat-sources/settings')
  check(data && ['search', 'web', 'document'].every(key => typeof data[key] === 'boolean'), sourceError)
  const search = recipient(data.search_recipient)
  const document = recipient(data.document_recipient)
  return { search: data.search, web: data.search && data.web, document: data.document,
    searchRecipient: search, documentRecipient: document,
    searchName: search ? search.id : '博查', documentName: document ? document.id : 'MinerU' }
}

function publicWords(value) {
  const query = value.trim()
  check(query && Array.from(query).length <= 160 &&
    !/[:：][/／]{2}|@|[\x00-\x1f\x7f-\x9f]|\bwww\.|[^\s/]+\.[a-z]{2,}(?:[/?#\s]|$)/i.test(value),
  '请单独填写 1 至 160 字公开关键词，不含网址、邮箱、换行或控制字符。')
  return query
}

// 同意只针对屏幕上的精确内容。关键词与 PDF 独立授权，读取命中网页另需搜索同意。
// 未选中的字段与接收方完全省略，不把问题、档案或记忆当作公开搜索词。
function confirmSources(draft) {
  const { config, query, file, search, web, document } = draft
  check(search || document, '请至少确认一种资料，或取消添加。')
  check(!query.trim() || search, '请确认公开搜索或清空关键词。')
  check(!file || document, '请确认交给外部服务解析或移除 PDF。')
  const sources = { confirm_external: true }
  if (search) {
    check(config.search, sourceError)
    sources.public_query = publicWords(query)
    if (config.searchRecipient) sources.search_recipient = config.searchRecipient
  }
  if (web) {
    check(search && config.web, '读取网页须先确认公开搜索。')
    sources.read_web = true
  }
  if (document) {
    check(config.document && file && uuid.test(file.id), '请先选择本人的就绪 PDF。')
    sources.document_id = file.id
    if (config.documentRecipient) sources.document_recipient = config.documentRecipient
  }
  return sources
}

// 从已校验的页面选项生成独立的请求快照。控件本身不参与重试组包，首次发出后
// 不再按新目录、接收方或流式能力改写同一 client_id 的去重指纹。
function snapshot(data) {
  check(!data.chatExternal, '请先确认或取消正在编辑的外部资料。')
  const options = {}
  const flags = data.chatFlags || {}
  for (const name of selected) if (flags[name] === true) options[name] = true
  check(!options.semantic_memories || (options.use_memories && data.chatSemantic), '请先核对记忆与语义检索授权。')
  const skill = data.chatSkill || builtins[0]
  if (skill.id !== 'general') options.skill_id = skill.id
  const grant = data.chatGrant
  if (grant) options.sources = confirmSources(grant)
  return { options: JSON.parse(JSON.stringify(options)), skill, grant }
}

async function verifyChoices(api, op, current) {
  const { skill, grant, options } = op
  if (!builtins.some(row => row.id === skill.id)) {
    const catalog = await skills(api, skill.page)
    check(current() && catalog.rows.some(row => row.id === skill.id && row.title === skill.title), skillError)
  }
  if (grant) {
    const config = await settings(api)
    check(current() && JSON.stringify(confirmSources({ ...grant, config })) === JSON.stringify(options.sources), sourceError)
    if (grant.file) {
      const file = grant.file
      const page = await documents(api, file.offset)
      check(current() && page.rows.some(row => row.id === file.id && row.name === file.name && row.size === file.size),
        '所选 PDF 已变化或不可用，请重新选择并确认。')
    }
  }
}

module.exports = { selected, builtins, skills, settings, documents, confirmSources, publicWords, snapshot, verifyChoices }
