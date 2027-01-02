// 列表只保存摘要；检索结果是已授权片段，不是可直接编辑的文档。
// 进入详情必须重新按编号读取。编辑范围与版本只来自详情，不接受表单指定身份或版本。
const { ready, rowOf, check, valid, confirm, change } = require('./op-guard')
const root = '/knowledge-documents'
const nonblank = s => typeof s === 'string' && !!s.trim() && !s.includes('\0')
const digest = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s)
const version = n => Number.isSafeInteger(n) && n > 0
const visible = scope => scope === 'private' ? '仅本人' : '企业成员'
const writable = (api, scope) => scope === 'private' || (scope === 'company' && api.isAdmin())

function summary(api, r) {
  check(r && valid(r.id) && nonblank(r.title) && version(r.version) && digest(r.fingerprint) &&
    ['active', 'inactive'].includes(r.status) && ['txt', 'md'].includes(r.kind) && nonblank(r.author_id))
  check(r.scope === 'private' ? api.isSelf(r.owner_id) && api.isSelf(r.author_id) :
    r.scope === 'company' && r.owner_id === '', '无法确认知识归属，请刷新核对。')
  return { id: r.id, key: r.id, title: r.title, kind: r.kind, version: r.version, scope: r.scope,
    audience: visible(r.scope), active: r.status === 'active', writable: writable(api, r.scope) }
}

function material(api, r, id) {
  const item = summary(api, r)
  check(item.id === id && nonblank(r.content))
  return { ...item, content: r.content, fingerprint: r.fingerprint }
}

async function readLibrary(api, { itemId, number }) {
  if (itemId) {
    check(valid(itemId))
    return { view: { item: material(api, await api.get(root + '/' + itemId), itemId) } }
  }
  check(version(number))
  const page = await api.get(root + '?page=' + number + '&page_size=8')
  check(page.page === number && page.page_size === 8 && Number.isSafeInteger(page.total) && page.total >= 0 &&
    Array.isArray(page.items) && page.items.length <= 8)
  const rows = page.items.map(r => summary(api, r))
  return { view: { rows, pages: Math.ceil(page.total / 8), total: page.total } }
}

function entry(p) {
  return ready(p) && p.data.detail === 'knowledge' && p.data.view
}

function route(p, id, page) {
  return { detail: 'knowledge', title: id ? '知识详情' : '知识库', itemId: id,
    listNumber: p.data.listNumber, number: id ? 1 : page, knowledgePage: page }
}

function current(p, view) {
  const item = view && view.item
  return item && item.id === p.data.itemId && writable(p.api, item.scope) ? item : null
}

// 确认写入后只读一次详情；即使回执正确，也不能把后来被停用、修改的版本报成已核对。
async function reread(p, expected) {
  const loading = p.navigate(route(p, expected.id, p.data.knowledgePage))
  const rev = p.revision
  await loading
  if (p.revision !== rev || p.hiddenPage) return
  const item = p.data.view && p.data.view.item
  if (item && ['id', 'version', 'scope', 'active', 'kind', 'title', 'content', 'fingerprint']
    .every(k => item[k] === expected[k])) {
    p.setData({ hint: item.active ? '已保存并核对知识内容。' : '已停用，不再用于检索。' })
  } else if (!p.data.problem) p.setData({ error: '回读与提交结果不一致，请核对当前版本。' })
}

function fits(s) {
  if (!nonblank(s)) return false
  let bytes = 0
  for (const ch of s) {
    const cp = ch.codePointAt(0)
    if (cp >= 0xd800 && cp <= 0xdfff) return false
    bytes += cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4
    if (bytes > 204800) return false
  }
  return true
}

const libraryHandlers = {
  openLibrary() {
    if (ready(this)) return this.navigate({ tab: 4, detail: 'knowledge', title: '知识库', listNumber: this.data.number })
  },
  backLibrary() {
    const view = this.data.view
    if (this.data.detail !== 'knowledge' || this.data.busy) return
    if (view && view.editing && this.data.itemId) return this.reload()
    return this.navigate(route(this, '', this.data.knowledgePage))
  },
  searchLibrary(e) {
    const view = entry(this)
    if (!view || this.data.itemId || view.editing) return
    const raw = e.detail.value.query
    const query = typeof raw === 'string' ? raw.trim() : ''
    if (!nonblank(query) || Array.from(query).length > 200) return this.setData({ error: '请输入 1 至 200 字关键词。' })
    this.setData({ number: 1, view: { rows: [], search: true } })
    return this.perform(async () => {
      const hits = await this.api.business(root + '/search', 'POST', { query, limit: 8 })
      check(Array.isArray(hits) && hits.length <= 8)
      const rows = hits.map((r, index) => {
        check(r.kind === 'knowledge' && valid(r.source_id) && version(r.version) && nonblank(r.title) &&
          nonblank(r.text) && nonblank(r.locator) && digest(r.fingerprint) &&
          (r.owner_id === '' || this.api.isSelf(r.owner_id)))
        return { id: r.source_id, key: r.source_id + ':' + index, title: r.title, version: r.version, active: true, text: r.text,
          locator: r.locator, audience: r.owner_id === '' ? '企业成员' : '仅本人' }
      })
      return { view: { search: true, rows, query } }
    })
  },
  openKnowledge(e) {
    const view = entry(this)
    if (!view || !view.rows || view.editing) return
    const row = rowOf(this, e)
    if (!row || row.version !== Number(e.currentTarget.dataset.version)) return
    return this.navigate(route(this, row.id, this.data.number))
  },
  editKnowledge() {
    const view = entry(this)
    if (!view || view.editing) return
    const item = current(this, view)
    if (this.data.itemId && (!item || !item.active)) return
    this.setData({ view: { editing: true, item }, number: 1, error: '', hint: '',
      knowledgePage: item ? this.data.knowledgePage : this.data.number })
  },
  saveKnowledge(e) {
    const view = entry(this)
    if (!view || !view.editing) return
    const old = current(this, view)
    if (this.data.itemId && (!old || !old.active)) return
    const form = e.detail.value
    const scope = old ? old.scope : form.scope
    const title = typeof form.title === 'string' ? form.title.trim() : ''
    const { content, kind } = form
    if (!writable(this.api, scope) || !nonblank(title) || Array.from(title).length > 120 ||
        !fits(content) || !['txt', 'md'].includes(kind)) {
      return this.setData({ error: '请核对范围、格式、标题（1 至 120 字）和正文（非空且不超过 200 KiB）。' })
    }
    const body = { title, content, kind, confirmed: true, ...(old ? { version: old.version } : { scope }) }
    let saved
    return confirm(this, old ? '保存修订？' : '新建知识？', '「' + title + '」' + visible(scope) + '可见。', () =>
      change(this, async guard => {
        // 微信原生请求沿用 PUT；旧服务返回 405 时保留表单，不以新建、删除代替修订。
        const row = await this.api.business(old ? root + '/' + old.id : root, old ? 'PUT' : 'POST', body)
        guard()
        saved = material(this.api, row, old ? old.id : row.id)
        check(saved.version === (old ? old.version + 1 : 1) && saved.active && saved.kind === kind &&
          saved.title === title && saved.scope === scope && saved.content === content &&
          (old || this.api.isSelf(row.author_id)), '无法确认保存结果，请返回列表核对。')
      }, '', () => reread(this, saved)))
  },
  manageKnowledge(e) {
    const view = entry(this)
    const item = current(this, view)
    if (!item || view.editing) return
    const action = e.currentTarget.dataset.action
    const remove = action === 'delete'
    if (!remove && (action !== 'deactivate' || !item.active)) return
    const path = root + '/' + item.id
    let saved
    const message = remove ? '将删除正文和历史版本，不可恢复。' : '将停止检索，停用后不能重新启用或编辑。'
    return confirm(this, remove ? '永久删除知识？' : '停用知识？',
      '「' + item.title + '」 · ' + item.audience + '可见。' + message, () => change(this, async guard => {
        if (remove) {
          const ack = await this.api.business(path + '?version=' + item.version, 'DELETE')
          guard()
          check(ack.id === item.id && ack.version === item.version + 1 && ack.status === 'deleted')
          this.setData({ view: null })
          // 删除不返回正文。确认旧编号已不可读；超时、403 等均不能代替 404。
          try {
            await this.api.get(path)
          } catch (error) {
            if (error.status === 404) return
            throw error
          }
          check(false, '记录仍可读取，请刷新核对。')
        } else {
          const row = await this.api.business(path + '/deactivate', 'POST', { version: item.version })
          guard()
          saved = material(this.api, row, item.id)
          check(!saved.active && saved.version === item.version + 1 && saved.scope === item.scope &&
            saved.content === item.content && saved.title === item.title && saved.fingerprint === item.fingerprint)
        }
      }, '', () => remove ? this.navigate(route(this, '', 1)) : reread(this, saved)))
  }
}
module.exports = { libraryHandlers, readLibrary }
