// 个人设置只处理当前会话。页面只接收显示字段，不保存密码、反馈联系方式或运营审核信息。
const { check } = require('../../api')

const emptyPrivacy = { consent: null, feedback: null }
const titles = { personalSettings: '设置', privacy: '协议与授权', deletion: '注销账号', feedback: '投诉与建议' }
const isPrivacy = detail => Object.prototype.hasOwnProperty.call(titles, detail)
const size = 8
const present = value => typeof value === 'string' && value.trim().length > 0

function consentState(row) {
  const { version, status, data } = row
  check(Number.isSafeInteger(version) && data &&
    (version === 0 ? status === 'not_recorded' : version > 0 && ['active', 'withdrawn'].includes(status)))
  return { version, status, accepted: present(data.legal_version) ? data.legal_version : '',
    time: present(data.accepted_at) ? data.accepted_at : '' }
}

async function readConsent(api) {
  // 公开正文不带令牌；授权版本只从本人记录读取。两篇正文必须是同一版，不能拼接跨版本授权。
  const [record, terms, privacy] = await Promise.all([
    api.get('/settings/consent'), api.legalDocument('terms'), api.legalDocument('privacy')
  ])
  check(terms.kind === 'terms' && privacy.kind === 'privacy' && present(terms.version) &&
    terms.version.length <= 100 && terms.version === privacy.version, '协议版本不一致，请刷新后重新阅读。')
  return { ...consentState(record), terms: terms.content, privacy: privacy.content, legalVersion: terms.version }
}

async function readFeedback(api, number) {
  check(Number.isSafeInteger(number) && number > 0)
  const page = await api.get('/settings/feedback?page=' + number + '&page_size=' + size)
  check(page.page === number && page.page_size === size && Number.isSafeInteger(page.total) && page.total >= 0 &&
    Array.isArray(page.items) && page.items.length <= size && page.items.length <= page.total)
  const rows = page.items.map(({ id, status, data }) => {
    check(present(id) && data && present(data.content))
    const resolved = status === 'resolved'
    return { id, content: data.content, status: resolved ? '已处理' : status === 'submitted' ? '已提交' : '状态待核对',
      reply: resolved && present(data.resolution) ? data.resolution : '' }
  })
  return { rows, total: page.total, pages: Math.ceil(page.total / size) }
}

async function readPrivacy(api, detail, number) {
  if (detail === 'privacy') return { consent: await readConsent(api) }
  if (detail === 'feedback') return { feedback: await readFeedback(api, number) }
  return {}
}

function ready(page, detail) {
  const d = page.data
  return page.api && d.signedIn && d.tab === 4 && d.detail === detail &&
    !page.hiddenPage && !d.covered && !d.busy && !d.loading && !page.privacyPrompt
}

// 弹窗只授权一次、只对打开时的视图有效。切后台、刷新、返回、换号均使旧回调作废。
function confirm(page, detail, title, content, confirmText, work) {
  if (!ready(page, detail)) return
  const ticket = { revision: page.revision }
  page.privacyPrompt = ticket
  const finish = answer => {
    if (page.privacyPrompt !== ticket) return
    page.privacyPrompt = null
    if (answer.confirm === true && ticket.revision === page.revision && ready(page, detail)) {
      return page.perform(() => work(ticket.revision))
    }
  }
  wx.showModal({ title, content, confirmText, success: finish, fail: () => finish({}) })
}

function signedOut(page, revision, hint) {
  // 撤回和注销已由服务端撤销会话，不再用旧令牌退出或读回。
  if (revision !== page.revision) return
  page.leave()
  page.setData({ hint })
}

const privacyHandlers = {
  openPersonalSetting(event) {
    const { detail } = event.currentTarget.dataset
    if (!ready(this, 'personalSettings') || !isPrivacy(detail) || detail === 'personalSettings') return
    return this.navigate({ detail, title: titles[detail], listNumber: this.data.listNumber })
  },
  withdrawConsent() {
    confirm(this, 'personalSettings', '撤回隐私同意？',
      '将退出所有设备，撤销分享、停止情报和相关处理，取消未开始的任务。再次登录后可在设置重新授权。',
      '确认撤回', async rev => {
        const row = await this.api.withdrawConsent()
        check(row.status === 'withdrawn', '未确认撤回结果，请核对授权状态。')
        signedOut(this, rev, '已撤回隐私同意并退出所有设备。重新登录后可在设置重新授权。')
      })
  },
  submitDeletion(event) {
    if (!ready(this, 'deletion')) return
    const password = event.detail.value.confirmation_password
    this.setData({ formKeys: [this.data.formKeys[0] + 1], error: '' })
    if (!present(password) || Array.from(password).length > 256) return this.setData({ error: '请输入当前账号密码。' })
    confirm(this, 'deletion', '确认申请注销账号？',
      '账号将立即停用并退出所有设备，撤销分享、停止情报。个人资料和文件将分阶段清理，申请受理不代表清理完成。',
      '申请注销', async rev => {
        const row = await this.api.requestDeletion(password)
        check(row.status === 'blocked' && row.data && row.data.access_revoked === true, '未确认注销结果，请核对账号状态。')
        signedOut(this, rev, '注销申请已受理，账号访问已停用，数据清理尚未完成。')
      })
  },
  acceptConsent() {
    const state = this.data.consent
    if (!state || (state.status === 'active' && state.accepted === state.legalVersion)) return
    confirm(this, 'privacy', '同意协议并授权？',
      '我已阅读并同意用户协议和隐私说明（' + state.legalVersion + '），允许恢复工作区处理。', '确认同意',
      async rev => {
        // 消费当前版本。冲突或回读失败后只提供刷新，不能拿旧版本重复授权。
        this.setData({ consent: null })
        const saved = consentState(await this.api.acceptConsent(state.version, state.legalVersion))
        if (rev !== this.revision || this.data.covered) return
        check(saved.status === 'active' && saved.version > state.version && saved.accepted === state.legalVersion,
          '未确认授权结果，请刷新核对。')
        const current = consentState(await this.api.get('/settings/consent'))
        check(current.status === 'active' && current.version === saved.version && current.accepted === saved.accepted,
          '授权状态已变更，请刷新核对。')
        return { consent: { ...state, ...current }, hint: '已确认当前版本的授权。' }
      })
  },
  changeFeedbackPage(event) {
    const { feedback, number } = this.data
    const step = Number(event.currentTarget.dataset.step)
    if (!ready(this, 'feedback') || !feedback || ![-1, 1].includes(step) ||
        number + step < 1 || number + step > feedback.pages) return
    this.setData({ number: number + step, anchor: '' })
    return this.reload()
  },
  submitFeedback(event) {
    const { feedback } = this.data
    if (!feedback || !ready(this, 'feedback')) return
    const form = event.detail.value
    const content = typeof form.content === 'string' ? form.content.trim() : ''
    const contact = typeof form.contact === 'string' ? form.contact.trim() : ''
    if (!content || Array.from(content).length > 4000 || Array.from(contact).length > 200) {
      return this.setData({ error: '请填写 1 至 4000 字的反馈，联系方式最多 200 字。', hint: '' })
    }
    confirm(this, 'feedback', '确认提交反馈？',
      contact ? '将提交反馈正文和填写的联系方式。' : '仅提交反馈正文，不附带运行日志。', '确认提交',
      async rev => {
        const row = await this.api.sendFeedback(content, contact)
        if (rev !== this.revision || this.data.covered) return
        check(present(row.id) && row.status === 'submitted' && row.data && row.data.content === content,
          '未确认提交结果，请先刷新核对反馈记录。')
        // 服务按创建时间升序分页；新记录可能另起一页。仅用 GET 核对编号与正文，不重放 POST。
        let number = Math.floor(feedback.total / size) + 1
        this.setData({ number, feedback: null, feedbackReference: '', formKeys: [this.data.formKeys[0] + 1], anchor: 'start' })
        try {
          const matches = item => item.id === row.id && item.content === content
          let updated = await readFeedback(this.api, number)
          // 同账号其他设备可能抢先写满原页。按新总量最多补查一次末页，切号后不再发请求。
          if (updated.pages > number && !updated.rows.some(matches)) {
            if (rev !== this.revision || this.data.covered) return
            number = updated.pages
            updated = await readFeedback(this.api, number)
          }
          if (updated.rows.some(matches)) {
            return { number, feedback: updated, hint: '反馈已提交，可在下方查看处理状态。' }
          }
          return { number, feedback: updated, error: '已收到提交回执，本页未找到该记录，请刷新或翻页核对，勿重复提交。' }
        } catch (_) {
          return { error: '已收到提交回执，反馈记录读取失败，请刷新核对，勿重复提交。' }
        }
      })
  }
}

module.exports = { privacyHandlers, emptyPrivacy, isPrivacy, readPrivacy }
