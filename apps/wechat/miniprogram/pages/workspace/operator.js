const { check, errorText } = require('../../api')
const { randomHex } = require('../../device')
const { ready, field, valid, confirm } = require('./op-guard')
const { channels, models, semantic, evidence } = require('./operator-config')
const { publication } = require('./operator-publish')
const { usage } = require('./operator-usage')

const emptyOperator = { operatorSection: '', operatorRef: '', operatorPage: 1, operatorSelected: -1, operatorRetry: false }
const sections = { channels: '短信与邮件', models: '模型接入与路由', memory_embedding: '记忆嵌入',
  memory_rerank: '语义重排', search: '联网搜索', web: '网页读取', document: '文档解析', ocr: '扫描件识别',
  skill: '技能发布', mcp: 'MCP 只读审核', chat: '问答用量核对', task: '任务用量核对' }
const known = key => Object.prototype.hasOwnProperty.call(sections, key)
const isUsage = key => key === 'chat' || key === 'task'
const active = p => p.data.tab === 4 && p.data.detail === 'operator' && p.data.signedIn &&
  !p.hiddenPage && !p.data.covered && !p.resumePending
async function authorize(api, current) {
  const rights = await api.get('/admin/model-access')
  if (!current() || rights.is_platform_admin !== true) throw Object.assign(new Error(), { status: 403 })
}

async function readOperator(p) {
  const { api, revision } = p
  const { operatorSection: k, operatorRef: ref, number } = p.data
  // API 实例可在页面刷新前完成重新登录。配置凭据、核账依据和重试键只属于
  // 读取本页时的登录代次，即使新账号也在平台名单内，仍须重新读取和确认。
  const generation = api.meetingGeneration()
  const current = () => active(p) && api === p.api && revision === p.revision &&
    generation != null && generation === api.meetingGeneration()
  const get = async path => {
    check(current())
    const data = await api.get(path)
    check(current())
    return data
  }
  try {
    await authorize(api, current)
    check((!k || known(k)) && (!ref || valid(ref)) && Number.isSafeInteger(number) && number > 0)
    let block
    if (!k) block = { rows: Object.keys(sections).map(section => ({ title: sections[section], section })) }
    else if (k === 'skill' || k === 'mcp') block = await publication(get, k, ref, number)
    else if (isUsage(k)) block = await usage(get, k, ref, number)
    else if (k === 'channels') block = { rows: await channels(get) }
    else if (k === 'models') block = { rows: await models(get) }
    else if (k.startsWith('memory_')) block = { rows: await semantic(get, k) }
    else block = { rows: await evidence(get, k) }
    check(current())
    // 页面不持有命令、密钥、请求或原始响应。列表只带标题，按需挂载一份原生表单。
    p.operatorCurrent = current
    p.operatorCommands = block.rows
    return { view: { serial: revision, heading: block.heading || sections[k] || '平台运营中心',
      pages: block.pages || 1, total: block.total ?? null, rows: block.rows.map(({ title, description }, index) =>
        ({ rowKey: revision + ':' + index, title, description: description || '' })) } }
  } catch (err) {
    if (err.status === 403) check(false, '平台权限已失效，请返回。')
    throw err
  }
}
function route(p, operatorSection = '', operatorRef = '', number = 1) {
  return p.navigate({ detail: 'operator', title: '平台运营中心', operatorSection, operatorRef, number,
    operatorPage: operatorRef ? p.data.number : 1, listNumber: p.data.listNumber })
}
function validView(p) {
  if (!p.operatorCurrent) return false
  if (p.operatorCurrent()) return true
  p.clearOperator()
  return false
}
function selected(p, event) {
  const { index, serial } = field(event)
  if (ready(p) && validView(p) && p.operatorCommands && serial === p.revision &&
      p.data.view?.serial === serial && Number.isInteger(index)) return p.operatorCommands[index]
}

// 事务提交前再核验平台名单，服务端仍在每次写入时做最终鉴权。仅核账允许以原键
// 主动重试，身份、路由或版本变化均作废；其他配置写入不明时要求回读，不自动重放。
async function submit(p, intent) {
  if (!validView(p)) return
  const { api, operatorCurrent: current } = p
  const { operatorSection: k } = p.data
  let success = false, sent = false
  await p.perform(async () => {
    try {
      if (isUsage(k) && !intent.key) intent.key = await randomHex()
      check(current())
      await authorize(api, current)
      check(current())
      sent = true
      const result = await api.business(intent.path, intent.method, intent.body, intent.key)
      check(current() && intent.verify(result))
      success = true
    } catch (e) {
      if (!current()) {
        if (p.operatorCurrent === current) p.clearOperator()
        return
      }
      if ([403, 404, 409].includes(e.status)) {
        p.clearOperator()
        return { problem: '权限或版本已变化，请刷新后核对。' }
      }
      if (sent && isUsage(k) && (!e.status || e.status >= 500 || e.status === 408)) {
        p.operatorIntent = intent
        return { operatorRetry: true, error: '回执尚未确认，请核对历史或按原内容重试。' }
      }
      p.operatorIntent = null
      return { operatorRetry: false, error: e.status === 422 ? '请检查表单、凭据和部署允许名单。' :
        '无法确认操作结果，请刷新核对。' }
    }
  })
  if (!current() || !success) return
  p.operatorIntent = null
  if (isUsage(k)) p.setData({ operatorRef: '', number: 1, operatorPage: 1 })
  return p.reload(isUsage(k) ? '已核对结案，请查看回执。' : '操作已确认，已重新读取。')
}

const operatorHandlers = {
  clearOperator() {
    this.operatorCommands = this.operatorIntent = this.operatorCurrent = null
    if (this.data.detail === 'operator') this.setData({ view: null, operatorSelected: -1, operatorRetry: false })
  },
  openOperator() {
    if (ready(this) && this.data.tab === 4 && this.data.detail === 'catalog' && this.data.view?.operator === true) {
      return route(this)
    }
  },
  backOperator() {
    const d = this.data
    if (d.operatorSelected >= 0) return this.reload()
    if (d.operatorRef) return route(this, d.operatorSection, '', d.operatorPage)
    if (d.operatorSection) return route(this)
    return this.navigate({ detail: 'catalog', title: '技能与 MCP 服务', listNumber: d.listNumber })
  },
  selectOperator(e) {
    const cmd = selected(this, e)
    if (!cmd || this.data.operatorSelected >= 0) return
    if (cmd.section) return route(this, cmd.section)
    if (cmd.ref) return route(this, this.data.operatorSection, cmd.ref)
    if (!cmd.build && !cmd.preview) return
    this.setData({ operatorSelected: field(e).index, 'view.form': { title: cmd.title,
      description: cmd.description || '', fields: cmd.fields || [], preview: cmd.preview || '', editable: !!cmd.build },
    error: '', hint: '', anchor: 'start' })
  },
  submitOperator(e) {
    const cmd = selected(this, e)
    if (!cmd || !cmd.build || this.data.operatorSelected !== field(e).index || this.data.operatorRetry) return
    try {
      const intent = cmd.build(e.detail.value)
      intent.summary = cmd.confirmation ? cmd.confirmation(intent.body) :
        this.data.view.heading + ' · ' + cmd.title + '\n影响平台共用配置。' +
        (intent.body.clear_key || intent.body.clear ? '将清除已有凭据。' : '')
      confirm(this, '确认本次操作？', intent.summary, () => submit(this, intent))
    } catch (err) { this.setData({ error: errorText(err) }) }
  },
  retryOperator() {
    const intent = this.operatorIntent
    if (!ready(this) || !validView(this) || !this.data.operatorRetry || !intent) return
    confirm(this, '按原依据重试？', intent.summary, () => submit(this, intent))
  }
}
module.exports = { emptyOperator, operatorHandlers, readOperator }
