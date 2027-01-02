// 问答的本次选择只在当前对话页存活。读目录和配置不发起生成，不修改企业设置。
const { ready, field } = require('./op-guard')
const { errorText } = require('../../api')
const { selected, builtins, skills, settings, documents, publicWords, confirmSources } = require('../../chat-options')

const emptyOptions = { chatFlags: {}, chatSemantic: false, chatSkill: builtins[0], chatBuiltins: builtins,
  chatSkills: null, chatGrant: null, chatExternal: null, chatFiles: null }

function editing(p) {
  const d = p.data
  return ready(p) && !p.chatAttempt && !p.chatPrompt && !p.shortVoice && d.tab === 0 && d.detail === 'item' &&
    d.view && d.view.item && d.view.item.id === d.itemId && d.view.item.version && !d.view.activeRun &&
    !d.chatVoice && !d.chatConfirming && !d.chatEditing && !d.sharePicking && !d.chatRetry
}

function load(p, read) {
  const { revision, api, data: { itemId, view } } = p
  return p.perform(async () => {
    const result = await read(api)
    if (p.api === api && revision === p.revision && p.data.view === view && p.data.itemId === itemId &&
        p.data.signedIn && !p.hiddenPage && !p.data.covered && !p.resumePending) return result
  })
}

function update(p, fields) {
  p.setData({ chatExternal: { ...p.data.chatExternal, ...fields }, error: '' })
}

const optionHandlers = {
  toggleChatOption(e) {
    if (!editing(this)) return
    const { key } = field(e)
    const value = e.detail.value
    const flags = { ...this.data.chatFlags }
    if (!selected.includes(key) || typeof value !== 'boolean') return
    if (key === 'semantic_memories' && (!flags.use_memories || !this.data.chatSemantic)) return
    flags[key] = value
    if (key === 'use_memories') flags.semantic_memories = false
    this.setData({ chatFlags: flags, error: '' })
    if (key === 'use_memories') {
      this.setData({ chatSemantic: false })
      if (value) return load(this, async api => {
        try {
          const caps = await api.get('/chat-capabilities')
          return { chatSemantic: caps.semantic_memories === true }
        } catch (_) {
          return { error: '无法核对语义检索能力，仍可使用已确认记忆的关键词检索。' }
        }
      })
    }
  },
  loadChatSkills(e) {
    if (!editing(this)) return
    const { delta } = field(e)
    const previous = this.data.chatSkills
    if (![0, 1, -1].includes(delta) || (delta && (!previous || (delta === 1 && !previous.more)))) return
    const page = delta ? previous.page + delta : 1
    if (page < 1) return
    this.setData({ chatSkills: null })
    return load(this, async api => ({ chatSkills: await skills(api, page) }))
  },
  chooseChatSkill(e) {
    if (!editing(this)) return
    const { id } = field(e)
    const list = this.data.chatSkills
    const skill = builtins.find(row => row.id === id) || (list && list.rows.find(row => row.id === id))
    if (skill) this.setData({ chatSkill: skill, chatSkills: null, error: '' })
  },
  editExternal() {
    if (!editing(this)) return
    // 刷新接收方时撤销旧许可。旧关键词仅作为可编辑输入，不继承同意。
    const old = this.data.chatExternal || this.data.chatGrant
    this.setData({ chatExternal: null, chatFiles: null, chatGrant: null })
    return load(this, async api => {
      const config = await settings(api)
      if (!config.search && !config.document) return { error: '当前未开放外部资料。' }
      return { chatExternal: { config, query: config.search && old ? old.query : '',
        search: false, web: false, document: false, file: null } }
    })
  },
  editPublicQuery(e) {
    const draft = this.data.chatExternal
    if (!editing(this) || !draft || !draft.config.search || typeof e.detail.value !== 'string') return
    if (draft.query !== e.detail.value) update(this, { query: e.detail.value, search: false, web: false })
  },
  toggleExternal(e) {
    const draft = this.data.chatExternal
    const { key } = field(e)
    const value = e.detail.value
    if (!editing(this) || !draft || !['search', 'web', 'document'].includes(key) ||
        !draft.config[key] || typeof value !== 'boolean') return
    if (value && ((key === 'web' && !draft.search) || (key === 'document' && !draft.file))) return
    if (key === 'search' && value) {
      try { publicWords(draft.query) } catch (error) {
        update(this, { search: false, web: false })
        return this.setData({ error: errorText(error) })
      }
    }
    update(this, { [key]: value, ...(key === 'search' && !value ? { web: false } : {}) })
  },
  loadChatFiles(e) {
    const draft = this.data.chatExternal
    if (!editing(this) || !draft || !draft.config.document) return
    const { delta } = field(e)
    const previous = this.data.chatFiles
    if (![0, 1, -1].includes(delta) || (delta && (!previous || (delta === 1 && !previous.more)))) return
    const offset = delta ? previous.offset + delta * 20 : 0
    if (offset < 0) return
    this.setData({ chatFiles: null })
    update(this, { file: null, document: false })
    return load(this, async api => ({ chatFiles: await documents(api, offset) }))
  },
  chooseChatFile(e) {
    const { chatExternal, chatFiles } = this.data
    if (!editing(this) || !chatExternal || !chatExternal.config.document) return
    const { id } = field(e)
    const file = id === '' ? null : chatFiles && chatFiles.rows.find(row => row.id === id)
    if (id !== '' && !file) return
    update(this, { file, document: false })
    this.setData({ chatFiles: null })
  },
  confirmExternal() {
    const draft = this.data.chatExternal
    if (!editing(this) || !draft) return
    try {
      confirmSources(draft)
      this.setData({ chatGrant: draft, chatExternal: null, chatFiles: null, error: '' })
    } catch (error) { this.setData({ error: errorText(error) }) }
  },
  removeExternal() {
    if (editing(this)) this.setData({ chatExternal: null, chatGrant: null, chatFiles: null, error: '' })
  }
}
module.exports = { emptyOptions, optionHandlers }
