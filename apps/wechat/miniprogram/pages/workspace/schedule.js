// W15：两个独立表单，不把公开关键词、私有背景授权或其版本拼进另一个请求。
// 小程序只保存计划；到期判定、逐步验权、外部采集和费用均由服务端负责。
const { errorText } = require('../../api')
const { ready, field, check, confirm } = require('./op-guard')
const { automation, association, rules, labels, queriesOf, planOf, associationOf, readSchedule } = require('./schedule-data')
const emptySchedule = { scheduleEditor: null }

function editable(page, section) {
  const { tab, detail, number, view, scheduleEditor } = page.data
  return ready(page) && !page.resumePending && tab === 0 && detail === 'schedule' && view &&
    view.number === number && (section ? scheduleEditor?.section === section : !scheduleEditor)
}

function planBody(view, form) {
  check(form && typeof form.enabled === 'boolean' && typeof form.keywords === 'string', '请核对开关和关键词。')
  check(typeof form.hours === 'string' && /^\d{1,3}$/.test(form.hours.trim()) &&
    Number(form.hours) >= 1 && Number(form.hours) <= 168, '扫描周期须为 1～168 的整数小时。')
  const lines = form.keywords === '' ? [] : form.keywords.split(/\r?\n/)
  const queries = queriesOf(lines, form.enabled)
  return { version: view.plan.version, enabled: form.enabled, interval_hours: Number(form.hours),
    queries, confirmed: form.enabled }
}

function sameAssociation(a, b) {
  return a.version === b.version && a.company === b.company && a.memories === b.memories && a.rule === b.rule
}

function associationText({ company, memories, rule }) {
  return '公司档案：' + (company ? '使用' : '不使用') + '；本人确认记忆：' + (memories ? '使用' : '不使用') +
    '。规则：' + labels[rule] + '。'
}

// 授权版本只随本人保存递增。调度可在回读前推进下次运行时间，不应因时间变化误判保存失败。
function verify(value, body, isPlan) {
  check(value.version === body.version + 1)
  if (isPlan) {
    check(value.enabled === body.enabled && value.hours === body.interval_hours && value.keywords === body.queries.join('\n'))
  } else {
    check(value.company === body.use_company_profile && value.memories === body.use_memories &&
      rules[value.rule] === body.change_rule)
  }
}

function failure(status, stage) {
  if (status === 401) return '登录已失效，请重新登录。'
  if (status === 403) return '无权访问，请核对当前授权后重新打开。'
  if (stage === 'readback') return '已收到保存回执，但回读失败或内容不一致。请刷新核对，勿重复提交。'
  if (stage === 'preflight') return '授权暂时无法核对，未提交计划。请刷新后重新确认。'
  if (status === 409) return '配置或授权已变化。请刷新，核对情报总开关和启用的关注方向，未自动重试。'
  if ([400, 422].includes(status)) return '设置未被接受，请刷新后核对关键词、周期和关联选项。'
  return '保存结果未确认，未自动重试。请先刷新核对。'
}

function submit(page, body, isPlan, title, content) {
  const { api, revision } = page
  const { number, view, scheduleEditor } = page.data
  const generation = api.meetingGeneration()
  const current = () => generation && page.api === api && api.meetingGeneration() === generation &&
    revision === page.revision && page.data.signedIn && !page.hiddenPage && !page.resumePending &&
    !page.data.covered && page.data.tab === 0 && page.data.detail === 'schedule' && page.data.number === number
  const save = () => {
    if (!current() || page.data.view !== view || page.data.scheduleEditor !== scheduleEditor ||
        !editable(page, scheduleEditor.section)) return
    return page.perform(async () => {
      page.setData({ ...emptySchedule, view: null, anchor: 'start', keyboard: 0, problem: '' })
      let stage = 'preflight'
      try {
        // 关联与计划没有共同的 CAS。启用前再核对当前背景选择，防止弹窗期间另一端
        // 改变授权后仍按旧提示开启。关闭计划无需这次前置读取，也不要求有活动方向。
        if (isPlan && body.enabled) {
          const latest = associationOf(await api.get(association))
          if (!current()) return
          if (!sameAssociation(view.association, latest)) return { error: '关联授权已变化，未提交计划。请刷新后重新确认。' }
        }
        stage = 'write'
        const receipt = await api.business(isPlan ? automation : association, 'PUT', body)
        if (!current()) return
        verify(isPlan ? planOf(receipt) : associationOf(receipt), body, isPlan)
        stage = 'readback'
        const result = await readSchedule(api, { number })
        if (!current()) return
        verify(isPlan ? result.view.plan : result.view.association, body, isPlan)
        if (isPlan && body.enabled && !sameAssociation(view.association, result.view.association)) {
          return { error: '保存期间关联授权已变化，请刷新核对计划和授权。' }
        }
        const hint = isPlan ? '扫描计划已保存并读回。' : '关联规则已保存并读回。' +
          (result.view.plan.enabled ? '请重新审阅并确认定时扫描计划。' : '')
        return { ...result, hint }
      } catch (err) {
        // 版本冲突、提交超时、错回执或回读失败均不猜测新版本，不重放 PUT。
        if (current()) return { error: failure(err.status, stage) }
      }
    })
  }
  if (!body.confirmed) return save()
  return confirm(page, title, content, save)
}

const scheduleHandlers = {
  openSchedule() {
    const d = this.data
    if (!ready(this) || d.tab !== 0 || d.detail !== 'watch' || !d.view || d.watchEditor || d.watchConfirming) return
    return this.navigate({ tab: 0, detail: 'schedule', title: '定时扫描与关联', listNumber: d.number })
  },
  editSchedule(event) {
    const { section } = field(event)
    if (!editable(this) || !['plan', 'association'].includes(section)) return
    this.setData({ scheduleEditor: { section, rule: this.data.view.association.rule }, error: '', hint: '' })
  },
  cancelScheduleEdit() {
    if (editable(this, this.data.scheduleEditor?.section)) this.setData({ ...emptySchedule, error: '', keyboard: 0 })
  },
  pickScheduleRule(event) {
    const value = event.detail.value
    if (!editable(this, 'association') || ![0, 1, 2, '0', '1', '2'].includes(value)) return
    this.setData({ scheduleEditor: { section: 'association', rule: Number(value) } })
  },
  saveSchedule(event) {
    if (!editable(this, 'plan')) return
    const { view } = this.data
    let body
    try { body = planBody(view, event.detail.value) }
    catch (error) { return this.setData({ error: errorText(error), anchor: 'start' }) }
    return submit(this, body, true, '确认定时公开检索？',
      '以下关键词均可公开检索：\n' + body.queries.join('\n') + '\n每 ' + body.interval_hours +
      ' 小时按计划发送给搜索和情报模型服务，可能消耗帮豆。保存后首次立即到期。\n' +
      associationText(view.association) + '所选背景仅用于模型分析，不进入公开搜索。')
  },
  saveScheduleAssociation(event) {
    if (!editable(this, 'association')) return
    const { view, scheduleEditor: { rule } } = this.data
    const form = event.detail.value
    if (!form || typeof form.company !== 'boolean' || typeof form.memories !== 'boolean' ||
        !rules[rule] || ![undefined, rule, String(rule)].includes(form.rule)) {
      return this.setData({ error: '请核对关联开关和变化规则。' })
    }
    const body = { version: view.association.version, use_company_profile: form.company,
      use_memories: form.memories, change_rule: rules[rule], confirmed: form.company || form.memories || rule !== 0 }
    return submit(this, body, false, '确认情报关联与规则？',
      associationText({ company: form.company, memories: form.memories, rule }) +
      '所选背景仅供情报模型分析，不发送给公开搜索，不作为事实依据。已有计划需重新确认。')
  }
}

module.exports = { scheduleHandlers, emptySchedule, readSchedule }
