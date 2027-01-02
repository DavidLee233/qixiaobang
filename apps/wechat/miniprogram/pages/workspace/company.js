// ORG-01/02。企业共享档案按步骤整组替换；个人岗位只从顶层投影读取，绝不进入发布预览。
// 不缓存企业内容，离页、切号或重新授权后必须重新读取。所有写入只使用已读取的版本。
const { check, errorText } = require('../../api')
const { companyVoiceHandlers, emptyCompanyVoice } = require('./company-voice')

const groups = [
  ['基础信息', { full_name: '企业全称', short_name: '企业简称', position: '我的岗位', industry: '所属行业' }],
  ['产品服务', { products: '核心产品与服务', customer_value: '客户价值', pricing: '定价',
    delivery: '交付方式', advantages: '核心优势' }],
  ['市场客群', { target_customers: '目标客群', regions: '市场区域', channels: '渠道',
    competitors: '竞争对手', challenges: '经营挑战' }],
  ['品牌公信', { brand: '品牌介绍', founded_year: '成立年份', website: '网站',
    credentials: '资质与公信力', cases: '案例' }]
]
const emptyCompany = { companyMode: 'profile', companyStep: 1, companyDirty: false, companyConfirming: false,
  companyFields: [], ...emptyCompanyVoice }
const validStep = n => Number.isInteger(n) && n >= 1 && n <= 4
const version = n => Number.isSafeInteger(n) && n >= 0
const object = value => value && typeof value === 'object' && !Array.isArray(value)
const required = key => key === 'full_name' || key === 'industry'
const validText = value => typeof value === 'string' && !value.includes('\0') && Array.from(value).length <= 4000

// 所有可发布内容都必须可预览。拒绝未知步骤、混入共享资料的个人字段及缺失版本，
// 防止客户端未能展示的值随整份草稿发布，或把损坏的回执当成空白档案。
function project(row, draft) {
  check(object(row) && version(row.version) && object(row.data))
  const { steps, current_step: step, draft_version: origin, completeness } = row.data
  check(object(steps) && Object.keys(steps).every(key => /^[1-4]$/.test(key)))
  check(row.version || !Object.keys(steps).length)
  if (draft) check(validStep(step))
  else if (row.version) check(version(origin) && origin > 0)
  let filled = 0
  const sections = groups.map(([title, specs], index) => {
    const number = index + 1
    const source = steps[number] === undefined ? {} : steps[number]
    check(object(source) && Object.keys(source).every(key => key !== 'position' &&
      Object.prototype.hasOwnProperty.call(specs, key) && validText(source[key])))
    const fields = Object.keys(specs).filter(key => key !== 'position').map(key => {
      const value = source[key] || ''
      if (value) filled++
      return { key, label: specs[key], value, required: required(key) }
    })
    return { number, title, fields }
  })
  const percent = Math.floor(filled * 100 / 18)
  check(completeness === percent || (!row.version && draft && completeness === undefined))
  const complete = sections[0].fields.every(field => !field.required || field.value.trim())
  check(draft || !row.version || complete)
  return { version: row.version, percent, sections, complete, step: step || 1, origin: origin || 0 }
}

async function readCompany(api) {
  // 同时发起读取，不在等待期间沿用旧账号的管理员身份发起后续请求。
  const [published, draft] = await Promise.all([
    api.get('/company'), api.isAdmin() ? api.get('/company/draft') : null
  ])
  const profile = project(published, false)
  const source = draft || published
  check(validText(source.position))
  if (!draft) return { profile, position: source.position, draft: null }
  const saved = project(draft, true)
  check(saved.version > profile.origin || (saved.version === profile.origin && same(saved, profile)),
    '企业资料已变化，请刷新核对。')
  return { profile, position: source.position, draft: saved }
}

function editor(view, step) {
  const fields = view.draft.sections[step - 1].fields.slice()
  if (step === 1) fields.push({ key: 'position', label: '我的岗位（仅本人，最多 100 字）', value: view.position })
  return { ...emptyCompany, companyMode: 'edit', companyStep: step, companyFields: fields, anchor: 'start' }
}

function valuesFor(page, input) {
  const values = {}
  // PUT 会覆盖本步，因此缺字段的表单不可提交，避免输入框未挂载时清空已有内容。
  for (const { key, label } of page.data.companyFields) {
    check(object(input) && validText(input[key]), label + '须为不超过 4000 字的文本。')
    const text = input[key].trim()
    if (key === 'position' && text === page.data.view.position) continue
    // 此字段最终写入个人资料，沿用个人资料页的限制，避免下次编辑昵称时无法保存。
    if (key === 'position') check(Array.from(text).length <= 100, '我的岗位不能超过 100 字。')
    if (key === 'website' && text) check(/^https?:\/\/[^\s/]+(?:[/?#]\S*)?$/.test(text),
      '请填写以 http:// 或 https:// 开头的完整网址。')
    if (key === 'founded_year' && text) check(/^\d{4}$/.test(text) && Number(text) >= 1800 &&
      Number(text) <= new Date().getUTCFullYear(), '请填写 1800 至今年之间的四位年份。')
    values[key] = text
  }
  return values
}

function active(page) {
  const d = page.data
  return page.api && d.signedIn && !page.hiddenPage && !d.covered && !d.busy && !d.loading &&
    !d.companyConfirming && !page.companyVoiceSession && d.tab === 4 && d.detail === 'company'
}
const canManage = page => active(page) && page.api.isAdmin() && page.data.view && page.data.view.draft
const current = (page, rev) => page.revision === rev && !page.hiddenPage && !page.data.covered
const clear = { ...emptyCompany, anchor: 'start', error: '', hint: '' }

function prompt(page, title, content, action) {
  const { revision, data: { view } } = page
  page.setData({ companyConfirming: true })
  wx.hideKeyboard()
  const finish = result => {
    if (revision !== page.revision || page.data.view !== view || !page.data.companyConfirming) return
    page.setData({ companyConfirming: false })
    if (result && result.confirm === true && canManage(page)) return action()
  }
  wx.showModal({ title, content, confirmText: '确认', success: finish, fail: () => finish() })
}

function move(page, next) {
  const apply = () => page.setData({ ...clear, ...next })
  if (!page.data.companyDirty) return apply()
  return prompt(page, '放弃本步修改？', '本步还未保存，离开会丢失刚才填写的内容。', apply)
}

const same = (a, b) => JSON.stringify(a.sections) === JSON.stringify(b.sections)

async function save(page, values) {
  const { revision, api, data: { view, companyStep: step } } = page
  const publishing = !values
  const previous = publishing ? view.profile : view.draft
  const body = publishing ? { draft_version: view.draft.version, profile_version: view.profile.version } :
    { version: view.draft.version, values }
  let conflict = false
  let receipt
  try {
    const result = await api.business(publishing ? '/company/publish' : '/company/draft/steps/' + step,
      publishing ? 'POST' : 'PUT', body)
    if (!current(page, revision)) return
    receipt = project(result, !publishing)
    check(receipt.version === previous.version + 1)
    if (publishing) {
      check(receipt.origin === view.draft.version && same(receipt, view.draft))
    } else {
      check(receipt.step === step && receipt.sections.every((section, i) =>
        section.fields.every((field, j) => field.value === (i === step - 1 ? values[field.key] :
          previous.sections[i].fields[j].value))))
    }
  } catch (error) {
    if (!current(page, revision)) return
    if (error.status === 422) return { error: '请核对企业全称、行业、字段长度、年份和网址。', anchor: 'start' }
    if (error.status !== 409) return { ...clear, view: null, problem:
      [403, 404].includes(error.status) ? '当前无法管理企业档案，请刷新核对权限。' :
        '操作结果尚未确认，请刷新核对版本和内容，避免重复提交。' }
    conflict = true
  }
  // 后端只接受版本，不重放写入。冲突、保存及发布后均读新快照，绝不把旧输入套在新版本上。
  try {
    const latest = await readCompany(api)
    if (!current(page, revision)) return
    const saved = publishing ? latest.profile : latest.draft
    if (conflict || !saved || saved.version !== receipt.version || !same(saved, receipt) ||
        (publishing && saved.origin !== receipt.origin) ||
        (!publishing && values.position !== undefined && latest.position !== values.position)) {
      return { ...clear, view: latest, error: '企业资料已变化，请核对最新发布版和草稿后再操作。' }
    }
    const next = publishing ? {} : step === 4 ? { companyMode: 'review' } : editor(latest, step + 1)
    return { ...clear, ...next, view: latest, hint: publishing ? '企业档案已发布并回读。' :
      '第 ' + step + ' 步已保存至企业草稿，尚未发布。' }
  } catch (_) {
    return { ...clear, view: null, problem: '未能读取最新企业档案，请刷新核对后再操作。' }
  }
}

const companyHandlers = {
  ...companyVoiceHandlers,
  openCompany() {
    const d = this.data
    if (d.tab !== 4 || d.detail || this.hiddenPage || d.loading) return
    return this.navigate({ detail: 'company', title: '企业档案', listNumber: d.number })
  },
  backCompany() {
    if (this.companyVoiceSession) return this.discardCompanyVoice()
    if (!active(this)) return
    if (this.data.companyMode !== 'profile') return move(this, {})
    return this.navigate({ number: this.data.listNumber })
  },
  editCompany(event) {
    if (!canManage(this)) return
    const { view, companyMode, companyStep } = this.data
    const step = Number(event.currentTarget.dataset.step)
    if (!validStep(step) || (companyMode === 'edit' && step === companyStep)) return
    return move(this, editor(view, step))
  },
  companyChanged(event) {
    if (!canManage(this) || this.data.companyMode !== 'edit') return
    const fields = { companyDirty: true, hint: '', error: '' }
    // 编辑副本保留同一步的手输内容。不能改 view.draft，否则核对页会展示尚未保存的文本。
    if (event) {
      const { step, key } = event.currentTarget.dataset
      const value = event.detail.value
      if (Number(step) !== this.data.companyStep || typeof value !== 'string' ||
          !this.data.companyFields.some(f => f.key === key)) return
      fields.companyFields = this.data.companyFields.map(f => f.key === key ? { ...f, value } : f)
    }
    this.setData(fields)
  },
  saveCompany(event) {
    if (!canManage(this) || this.data.companyMode !== 'edit') return
    let values
    try {
      values = valuesFor(this, event.detail.value)
    } catch (error) {
      return this.setData({ error: errorText(error), anchor: 'start' })
    }
    const step = this.data.companyStep
    const personal = values.position !== undefined ? '\n同时更新我的个人岗位，不对企业成员发布。' : ''
    return prompt(this, '保存第 ' + step + ' 步？', '更新企业管理员共享的草稿 V' +
      this.data.view.draft.version + '，不会直接发布。' + personal, () => this.perform(() => save(this, values)))
  },
  reviewCompany() {
    if (!canManage(this) || this.data.companyDirty) return
    return move(this, { companyMode: 'review' })
  },
  publishCompany() {
    if (!canManage(this) || this.data.companyMode !== 'review' || this.data.companyDirty) return
    const { draft, profile } = this.data.view
    if (!draft.complete || draft.version <= profile.origin) return
    return prompt(this, '确认发布企业档案？', '将已核对的草稿 V' + draft.version +
      (profile.version ? ' 替换当前发布版 V' + profile.version : ' 首次发布') +
      '。本企业成员可见，个人岗位不发布。', () => this.perform(() => save(this)))
  }
}

module.exports = { companyHandlers, emptyCompany, readCompany }
