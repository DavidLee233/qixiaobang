const { createApi, check, errorText, normalizedTarget } = require('../../api')
const { readView, profile, contacts, saveProfile } = require('../../workspace')
const { dashboardHandlers, emptyDashboard, loadDashboard, readIntelligence } = require('./dashboard')
const { reviewHandlers, reviewData, emptyReviewInput, loadReview } = require('./review')
const { metricHandlers, metricData, emptyMetricInput, isMetric, readMetrics } = require('./metrics')
const { enterpriseHandlers, enterpriseData, emptyEnterprise, emptyEnterpriseInput, isEnterprise,
  readEnterprise } = require('./enterprise')
const { matterActions, emptyMatters, emptyDecision, outcomes, isMatter, readMatters, backMatter } = require('./matters')
const { actionHandlers, filters, deadlines, emptyActions, emptyActionForm, isAction, readActions, backAction,
  refreshConflict } = require('./actions')
const { notesHandlers, emptyNotes, readNotes } = require('./release-notes')

const modes = [
  ['password', '密码登录'], ['code', '验证码登录'], ['legacy', '原用户名'],
  ['register', '注册'], ['reset', '忘记密码']
].map(([key, label]) => ({ key, label }))
const channels = [{ key: 'phone', label: '手机' }, { key: 'email', label: '邮箱' }]
const listTitles = ['历史对话', '会议任务', '报告任务', '我的记忆', '站内通知']
const purpose = action => action === 'code' ? 'login' : action
const addressKey = (channel, target) => channel + ':' + normalizedTarget(channel, target)
const dataset = event => event.currentTarget.dataset
const emptyView = () => ({
  ...emptyDashboard,
  ...emptyMetricInput, metricRisk: '', metricHome: 1,
  ...emptyEnterprise,
  ...emptyReviewInput, reviewRef: null, reviewBack: null,
  ...emptyActions,
  ...emptyNotes,
  ...emptyMatters,
  view: null, loading: false, problem: '', person: null, addresses: null, accountError: '',
  devices: null, gender: 0, itemId: '', number: 1, listNumber: 1, detail: '', title: ''
})
const initial = () => ({
  ...emptyView(), online: true, signedIn: false, covered: false, busy: false, configError: '', dashboardDenied: false,
  action: 'password', channel: 'phone', target: '', formKeys: [0], wait: 0, legal: '',
  hint: '', error: '', keyboard: 0, anchor: '', tab: 0
})

module.exports = {
  ...dashboardHandlers,
  ...metricHandlers,
  ...enterpriseHandlers,
  ...reviewHandlers,
  ...actionHandlers,
  ...matterActions,
  ...notesHandlers,
  data: {
    ...initial(), ...reviewData, ...enterpriseData, modes, channels, listTitles, outcomes, actionFilters: filters,
    ...metricData, deadlineFilters: deadlines,
    tabs: ['决策', '会议', '报告', '记忆', '我的'],
    icons: ['chat', 'mic', 'file', 'memory', 'user'],
    titles: ['企小帮 · 决策', '会议', '报告', '记忆管理', '我的企小帮'],
    genders: ['未设置', '男', '女']
  },

  start(base) {
    this.revision = 0
    this.hiddenPage = false
    this.cooldowns = new Map()
    try {
      this.api = createApi(base, reason => this.leave(reason))
    } catch (error) {
      this.setData({ configError: errorText(error) })
    }
  },
  onUnload() {
    this.revision++
    this.clearEnterprise()
    this.clearReviewInput()
    this.clearActionInput()
    this.clearMatterInput()
    this.clearCooldowns()
    if (this.api) this.api.clear()
    this.api = null
  },
  onHide() {
    this.hiddenPage = true
    this.enterprisePrompt = null
    this.reviewPrompt = null
    this.actionPrompt = null
    this.matterPrompt = null
    clearTimeout(this.timer)
    // 去后台时卸载敏感输入框，保留收码目标，方便从短信或邮箱切回。私有正文须等轮换完成再显示。
    this.setData({ covered: this.data.signedIn, keyboard: 0, anchor: '', formKeys: [this.data.formKeys[0] + 1] })
  },
  onShow() {
    if (!this.hiddenPage || !this.api) return
    this.hiddenPage = false
    this.tick()
    if (!this.data.signedIn) return
    if (this.data.busy) {
      this.resumePending = true
      return
    }
    return this.resume()
  },
  async resume() {
    // 写请求与刷新互斥。旧令牌的在途读取通过 revision 作废，防止覆盖新视图。
    const rev = ++this.revision
    this.setData({ busy: true, covered: true, loading: false })
    try {
      await this.api.refresh()
    } catch (_) {
      // refresh 已清理身份和所有业务区，不能继续请求。
      return
    }
    if (rev !== this.revision) return
    this.resumePending = false
    // 轮换已签发新身份，驾驶舱入口重新按新角色决定，不能沿用旧会话的拒绝结果。
    this.setData({ busy: false, dashboardDenied: false })
    if (!this.hiddenPage) return this.reload()
  },
  leave(error = '') {
    this.revision++
    this.clearEnterprise()
    this.clearReviewInput()
    this.clearActionInput()
    this.clearMatterInput()
    this.api.clear()
    this.resumePending = false
    this.clearCooldowns()
    this.setData({ ...initial(), formKeys: [this.data.formKeys[0] + 1], error })
  },
  clearCooldowns() {
    clearTimeout(this.timer)
    this.cooldowns.clear()
  },
  tick() {
    clearTimeout(this.timer)
    // 后端按渠道和规范化地址限频，同一地址跨用途共用冷却。只在页内保存截止时间，
    // 切换目标时重算，返回前台按实际经过的时间清理，过期或退出后不保留旧地址。
    const now = Date.now()
    this.cooldowns.forEach((until, key) => {
      if (until <= now) this.cooldowns.delete(key)
    })
    const { channel, target } = this.data
    const until = this.cooldowns.get(addressKey(channel, target))
    const wait = until ? Math.ceil((until - now) / 1000) : 0
    if (wait !== this.data.wait) this.setData({ wait })
    if (this.cooldowns.size && !this.hiddenPage) this.timer = setTimeout(() => this.tick(), 1000)
  },

  // 原生 form 在提交瞬间提供密码、验证码、邀请令牌，禁止将其写入页面数据或存储。
  // 全部变更操作都只提交一次。切号、会话失效和卸载后不再显示迟到的提示。
  async perform(work) {
    if (!this.api || this.data.busy || this.data.covered) return
    const rev = this.revision
    this.setData({ busy: true, error: '', hint: '' })
    try {
      const fields = await work()
      if (rev === this.revision && fields) this.setData(fields)
    } catch (error) {
      if (rev === this.revision) {
        const fields = { error: errorText(error) }
        // 重新挂载原生表单以清除已消费的验证码。目标地址和倒计时保持不变。
        if (error && error.codeConsumed) fields.formKeys = [this.data.formKeys[0] + 1]
        this.setData(fields)
      }
    } finally {
      if (rev === this.revision) {
        this.setData({ busy: false })
        if (this.resumePending && !this.hiddenPage) await this.resume()
      }
    }
  },
  chooseAuth(event) {
    if (this.data.busy || this.data.signedIn) return
    const { action, channel } = dataset(event)
    this.setData({ action: action || this.data.action, channel: channel || this.data.channel,
      target: '', formKeys: [this.data.formKeys[0] + 1], error: '', hint: '', legal: '' })
    this.tick()
  },
  targetInput(event) {
    this.setData({ target: event.detail.value, hint: '', error: '' })
    this.tick()
  },
  showLegal(event) {
    if (this.data.action !== 'register') return
    const kind = dataset(event).kind
    return this.perform(async () => ({ legal: await this.api.legal(kind),
      title: kind === 'terms' ? '用户协议' : '隐私说明', detail: 'legal', anchor: 'start' }))
  },
  sendCode() {
    this.tick()
    const { action, channel, target, wait, addresses } = this.data
    if (wait || (action === 'bind' && (!addresses || addresses[channel] !== null))) return
    return this.perform(async () => {
      const rev = this.revision
      const sent = await this.api.sendCode(channel, target, purpose(action))
      if (rev !== this.revision) return
      this.cooldowns.set(addressKey(channel, target), Date.now() + sent.wait * 1000)
      this.tick()
      if (addressKey(channel, target) !== addressKey(this.data.channel, this.data.target)) return
      return { hint: '验证码已发送，' + sent.expires + ' 秒内有效。' }
    })
  },
  submitAuth(event) {
    const { action, channel, addresses, signedIn } = this.data
    if (signedIn !== (action === 'bind') || (signedIn && (!addresses || addresses[channel] !== null))) return
    return this.perform(async () => {
      const rev = this.revision
      const result = await this.api.submit(action, channel, event.detail.value)
      if (rev !== this.revision) return
      if (action === 'reset') {
        this.leave()
        this.setData({ channel, hint: '密码已重置，请用新密码登录。' })
      } else if (action === 'bind') {
        const next = contacts(result)
        check(next[channel], '未确认绑定结果，请刷新核对。')
        this.setData({ action: 'password', target: '', detail: '', title: '', busy: false, number: this.data.listNumber })
        this.tick()
        if (this.hiddenPage) return
        if (this.resumePending) return this.resume()
        return this.reload('绑定成功。')
      } else {
        this.clearCooldowns()
        this.setData({ ...initial(), signedIn: true, covered: this.hiddenPage })
        if (!this.hiddenPage) await this.reload()
      }
    })
  },

  // 不让独立的通知、资料或联系方式故障相互遮蔽。每次切页或重新加载先丢弃旧内容，
  // 再按当前视图序号接收结果。任何一个本人接口返回 401 都会统一退出。
  async reload(notice, conflict = false) {
    if (!this.data.signedIn || this.data.busy || this.hiddenPage) return
    const rev = ++this.revision
    const { tab, itemId, number, detail, channel } = this.data
    const mine = tab === 4 && !itemId && !['devices', 'settings', 'releaseNotes'].includes(detail) && !isMatter(detail) && !isAction(detail)
    const binding = detail === 'bind'
    this.clearEnterprise()
    this.clearReviewInput()
    this.clearMatterInput()
    this.clearActionInput()
    this.setData({ ...emptyDecision, ...emptyActionForm, ...emptyReviewInput, ...emptyEnterpriseInput,
      ...emptyMetricInput, lessonAdmin: this.api.isAdmin(),
      view: null, devices: null, person: null, addresses: null,
      myMemberNumber: ['actions', 'lessons'].includes(detail) ? this.api.myMemberNumber() : '',
      error: conflict ? notice : '', hint: !conflict && typeof notice === 'string' ? notice : '',
      accountError: '', problem: '', loading: true, covered: false, anchor: 'start' })
    const read = async (work, errorKey) => {
      try {
        const result = await work()
        if (rev === this.revision) this.setData(result)
      } catch (error) {
        if (rev !== this.revision) return
        if (detail === 'dispatch' && error.status === 409) return refreshConflict(this, errorText(error))
        // 仅驾驶舱自身的 403 覆盖登录时的旧角色提示，离开页面也保留到本次会话结束。
        // 原件、审批或复盘的 403 只表示该条已不可访问，不改变驾驶舱与其他业务的授权。
        if (detail === 'dashboard' && error.status === 403) this.setData({ dashboardDenied: true })
        this.setData({ [errorKey]: errorText(error) })
      }
    }
    const reads = []
    if (detail === 'dashboard') {
      reads.push(read(() => loadDashboard(this.api, this.data), 'problem'))
    } else if (detail === 'intelligence') {
      reads.push(read(async () => ({ view: await readIntelligence(this.api, itemId, number) }), 'problem'))
    } else if (isMetric(detail)) {
      reads.push(read(async () => ({ view: await readMetrics(this.api, this.data) }), 'problem'))
    } else if (isEnterprise(detail)) {
      reads.push(read(async () => ({ view: await readEnterprise(this) }), 'problem'))
    } else if (detail === 'review') {
      reads.push(read(() => loadReview(this.api, this.data.reviewRef), 'problem'))
    } else if (isAction(detail)) {
      reads.push(read(async () => ({ view: await readActions(this) }), 'problem'))
    } else if (isMatter(detail)) {
      reads.push(read(async () => ({ view: await readMatters(this.api, this.data) }), 'problem'))
    } else if (detail === 'releaseNotes') {
      reads.push(read(() => readNotes(this.api), 'problem'))
    } else if (detail === 'settings') {
      // 设置入口不依赖资料读取，日志进入后单独加载。
    } else if (detail === 'devices') {
      reads.push(read(async () => ({ devices: await this.api.devices() }), 'problem'))
    } else if (!binding) {
      reads.push(read(async () => ({ view: await readView(this.api, tab, itemId, number) }), 'problem'))
    }
    if (mine) {
      if (!binding) reads.push(read(async () => {
        const person = profile(await this.api.get('/profile'))
        return { person, gender: person.gender }
      }, 'accountError'))
      reads.push(read(async () => {
        const addresses = contacts(await this.api.get('/auth/contacts'))
        if (binding) check(addresses[channel] === null, '此方式已绑定，请返回核对。')
        return { addresses }
      }, 'accountError'))
    }
    await Promise.all(reads)
    if (rev === this.revision) this.setData({ loading: false })
  },
  navigate(fields) {
    if (this.data.busy || !this.data.signedIn || this.data.covered) return
    // 从任一分类、详情或处理页返回时可能已降权。跳过不可访问的聚合层，
    // 回到进入驾驶舱之前的决策页，不带出先前的分类、业务编号或滚动位置。
    if (fields && fields.detail === 'dashboard' && (this.data.dashboardDenied || !this.api.isAdmin())) {
      fields = { number: fields.dashboardHome || 1 }
    }
    wx.hideKeyboard()
    this.setData({ ...emptyView(), action: 'password', keyboard: 0, anchor: '', target: '', ...fields })
    this.tick()
    return this.reload()
  },
  switchTab(event) { return this.navigate({ tab: Number(dataset(event).index) }) },
  openItem(event) {
    const { view, tab, number } = this.data
    const row = view && view.rows[dataset(event).index]
    if (!row || !row.id) return
    return this.navigate({ detail: 'item', itemId: row.id, title: listTitles[tab], listNumber: number })
  },
  changePage(event) {
    const { view, number } = this.data
    const step = Number(dataset(event).step)
    if (!view || !Number.isSafeInteger(view.pages) || ![-1, 1].includes(step) || this.data.loading) return
    const next = number + step
    if (this.data.busy || next < 1 || next > Math.max(view.pages, number)) return
    this.setData({ number: next, anchor: '' })
    return this.reload()
  },
  back() {
    if (this.data.busy) return
    if (this.data.detail === 'releaseNotes') return this.navigate({ detail: 'settings', title: '设置', listNumber: this.data.listNumber })
    if (['dashboard', 'intelligence'].includes(this.data.detail)) return this.backDashboard()
    if (isMetric(this.data.detail)) return this.backMetric()
    if (this.data.shareEditing) return this.reload()
    if (isEnterprise(this.data.detail)) return this.navigate(this.data.enterpriseBack)
    if (this.data.detail === 'review') return this.navigate(this.data.reviewBack)
    if (isAction(this.data.detail)) return backAction(this)
    if (isMatter(this.data.detail)) return backMatter(this)
    if (this.data.detail === 'legal') return this.setData({ legal: '', title: '', detail: '', anchor: '' })
    return this.navigate({ number: this.data.listNumber })
  },
  openBind(event) {
    const { channel } = dataset(event)
    if (!this.data.addresses || this.data.addresses[channel] !== null) return
    return this.navigate({ action: 'bind', detail: 'bind', title: channel === 'phone' ? '绑定手机' : '绑定邮箱',
      channel, listNumber: this.data.number })
  },
  changeGender(event) { this.setData({ gender: Number(event.detail.value) }) },
  submitProfile(event) {
    if (!this.data.person || this.data.loading) return
    return this.perform(async () => {
      const person = await saveProfile(this.api, this.data.person, event.detail.value)
      return { person, gender: person.gender, hint: '个人资料已保存。' }
    })
  },
  openDevices() {
    return this.navigate({ detail: 'devices', title: '登录设备', listNumber: this.data.number })
  },
  openSettings() {
    return this.navigate({ detail: 'settings', title: '设置', listNumber: this.data.number })
  },
  revokeDevice(event) {
    const { devices, busy } = this.data
    const device = devices && devices.items.find(item => item.id === dataset(event).id)
    if (!device || device.current || busy) return
    const rev = this.revision
    wx.showModal({
      title: '下线这台设备？', content: device.name + ' 将需要重新登录。', confirmText: '确认下线',
      success: answer => {
        if (!answer.confirm || rev !== this.revision) return
        return this.perform(async () => {
          await this.api.revoke(device)
          if (rev !== this.revision) return
          this.setData({ devices: null })
          const updated = await this.api.devices()
          const pending = updated.items.some(item => item.id === device.id)
          return pending ? { devices: updated, error: '该设备仍在列表中，请稍后刷新核对。' }
            : { devices: updated, hint: '该设备已下线。' }
        })
      }
    })
  },
  logout(event) {
    if (!this.data.signedIn || this.data.busy) return
    const all = dataset(event).scope === 'all'
    const rev = this.revision
    if (!all) return this.finishLogout(false)
    wx.showModal({
      title: '退出所有设备？', content: '此账号在其他设备上也将需要重新登录。', confirmText: '全部退出',
      success: answer => {
        if (answer.confirm && rev === this.revision && !this.data.busy) return this.finishLogout(true)
      }
    })
  },
  async finishLogout(all) {
    const pending = this.api.logout(all)
    this.leave()
    const rev = this.revision
    this.setData({ busy: true })
    try {
      await pending
      if (rev === this.revision) this.setData({ hint: all ? '已退出所有设备。' : '已退出本机。' })
    } catch (_) {
      if (rev === this.revision) this.setData({ error: '已清除本机登录，未能确认远端退出，请核对登录设备。' })
    } finally {
      if (rev === this.revision) this.setData({ busy: false })
    }
  }
}
