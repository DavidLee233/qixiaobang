const { initialState } = require('../../sample')
const indexOf = event => Number(event.currentTarget.dataset.index)
const tip = title => wx.showToast({ title, icon: 'none' })
const info = (title, content) => wx.showModal({ title, content: '离线演示 · ' + content, showCancel: false })
const confirm = (title, content, action) => wx.showModal({
  title, content, confirmColor: '#88642e',
  success(result) { if (result.confirm) action() }
})

module.exports = {
  data: initialState(),
  onHide() { this.setData({ keyboard: 0, anchor: '' }) },
  updateView(fields, done) {
    const { tab, tasks, filters } = { ...this.data, ...fields }
    const group = tab - 1
    if (tasks[group]) {
      fields.count = tasks[group].filter(row => !filters[group] || row.status === filters[group]).length
    }
    this.setData(fields, done)
  },
  navigate(fields, anchor = 'start') {
    wx.hideKeyboard()
    this.updateView({ detail: '', title: '', keyboard: 0, anchor: '', ...fields },
      () => this.setData({ anchor }))
  },
  back() { this.navigate({}) },
  switchTab(event) { this.navigate({ tab: indexOf(event) }) },
  readInput(event) {
    this.setData({ [event.currentTarget.dataset.field]: event.detail.value })
  },
  pick(event) {
    const field = event.currentTarget.dataset.field
    const change = { [field]: Number(event.detail.value) }
    if (field === 'source') change.confirmed = false
    this.setData(change)
  },
  fill(event) { this.setData({ question: this.data.templates[indexOf(event)], anchor: 'question' }) },
  shortcut(event) {
    const key = event.currentTarget.dataset.key
    if (key === 'history') return this.navigate({ detail: 'history', title: '历史对话' })
    if (key === 'new') return this.openChat('')
    if (key === 'files') return info('文件与上传管理', this.data.account[8].description)
    if (key === 'voice') return this.demoAudio()
    info('知识库', '杭州选址纪要、商圈租金对照表。可在对话中勾选本次参考知识库。')
  },
  enter() {
    const draft = this.data.question.trim()
    if (!draft) return tip('请先填写问题')
    this.openChat(draft)
  },
  openChat(draft) {
    this.navigate({ title: '对话', detail: 'chat', draft, messages: [], pending: false, refs: [], mode: 0 })
  },
  topic(event) { this.openChat(this.data.topics[indexOf(event)]) },
  references(event) { this.setData({ refs: event.detail.value }) },
  send() {
    const { pending, draft, messages, mode, modes, refs } = this.data
    if (pending) return
    if (!draft.trim()) return tip('请先填写问题')
    // 只演示一次选择。没有请求、日志或缓存，刷新只追加预先写好的示例。
    const message = { id: messages.length, label: '我 · ' + modes[mode] + ' · 参考 ' + refs.length + ' 项', body: draft.trim() }
    this.setData({ pending: true, messages: [...messages, message], draft: '', refs: [], anchor: 'result' })
  },
  refresh() {
    if (!this.data.pending) return tip('暂无新消息')
    const answer = { id: this.data.messages.length, label: '企小帮 · 固定示例', body: '先比较商圈租金和保本单量，再复测午间客流。示例中，滨江月租为 3.6 万元，预计约 14 个月回本。' }
    this.setData({ pending: false, messages: [...this.data.messages, answer], anchor: 'msg' + this.data.messages.length })
  },

  filter(event) {
    const filters = this.data.filters.slice()
    filters[this.data.tab - 1] = indexOf(event)
    this.updateView({ filters })
  },
  viewTask(event) {
    this.navigate({ detail: 'task', title: '任务详情', selected: indexOf(event), segment: 0 })
  },
  segment(event) { this.setData({ segment: indexOf(event) }) },
  showSource() {
    info('查看来源', this.data.segment ? '12 月 27 日 · 首店选址初访记录。报价待核。' : '12 月 28 日 · 商圈租金对照表、杭州首店选址讨论会 08:46。')
  },
  // 前台录音只走手动状态切换。没有权限申请、计时器、文件或后台进程。
  demoAudio() {
    const title = this.data.tab === 1 ? '录制会议音频' : '短语音输入'
    confirm(title, '模拟允许使用麦克风？不会请求设备权限或采集声音。', () => {
      this.navigate({ title, detail: 'audio', audioState: 'running', transcript: '杭州首店，优先选哪个商圈？' })
    })
  },
  longAudio() {
    confirm('长会议与后台分段录音', '长会议、后台连续录音与断点恢复请使用手机端。体验前台模拟录音？', () => this.demoAudio())
  },
  toggleAudio() {
    this.setData({ audioState: this.data.audioState === 'paused' ? 'running' : 'paused' })
  },
  stopAudio() { this.setData({ audioState: 'done' }) },
  useAudio() {
    if (this.data.tab === 1) return this.openTask(0)
    const addition = this.data.transcript.trim()
    if (!addition) return tip('请先填写转写文字')
    const question = [this.data.question.trim(), addition].filter(Boolean).join('\n')
    if (question.length > 20000) return tip('合并后文字超过两万字')
    this.navigate({ question }, 'question')
  },
  create() { this.openTask(-1) },
  openTask(source) {
    const title = this.data.tab === 1 ? '创建会议任务' : '创建报告任务'
    this.navigate({ detail: 'create', title, taskName: '', source, confirmed: false })
  },
  consent(event) { this.setData({ confirmed: event.detail.value.length > 0 }) },
  submitTask() {
    const { detail, tab, tasks, filters, sources, taskName, source, confirmed } = this.data
    if (detail !== 'create') return
    if (!taskName.trim()) return tip('请填写任务名称')
    if (source < 0 || !confirmed) return tip('请先选择并确认来源')
    const group = tab - 1
    const task = { id: tasks[group].length, name: taskName.trim(), status: 1, note: '本地草稿 · ' + sources[group][source] }
    this.navigate({
      tasks: tasks.map((rows, i) => i === group ? [task, ...rows] : rows),
      filters: filters.map((filter, i) => i === group ? 1 : filter)
    })
    tip('仅创建演示草稿')
  },

  // 搜索和分类共用同一次投影。编辑与删除按稳定 id 定位，避免筛选后误改邻行。
  showRecords(change) {
    const { records, category, query } = { ...this.data, ...change }
    const visible = records.filter(row => (!category || row.category + 1 === category)
      && (row.name + row.content).includes(query.trim()))
    this.setData({ ...change, visible, activeCount: visible.filter(row => row.active).length })
  },
  search(event) { this.showRecords({ query: event.detail.value }) },
  chooseCategory(event) { this.showRecords({ category: indexOf(event) }) },
  clear() { this.showRecords({ query: '', category: 0 }) },
  memoryAction(event) {
    const { records, categories } = this.data
    const id = indexOf(event)
    const row = records.find(item => item.id === id)
    switch (event.currentTarget.dataset.action) {
      case 'policy': return info('自动记忆记录方式', '先查看候选，再由本人确认加入。示例未开启自动采集。')
      case 'candidate':
        if (!this.data.candidate) return tip('暂无待确认的示例记忆')
        return confirm('自动记忆候选', '选址讨论会 · 工作日 11:30 至 13:30 分开记录路过人数与进店人数。确认加入记忆？', () => {
          if (this.data.candidate) this.saveRecord(-1, '午间复测时段', '工作日 11:30 至 13:30 分开记录路过人数与进店人数。', 2, true)
        })
      case 'edit':
        return this.navigate({ detail: 'edit', title: row ? '编辑记忆' : '新增记忆', editId: id,
          name: row ? row.name : '', content: row ? row.content : '', kind: row ? row.category : 2 })
      case 'toggle':
        return this.showRecords({ records: records.map(item => item.id === id ? { ...item, active: !item.active } : item) })
      case 'delete':
        return confirm('删除这条示例记忆？', row.name, () => this.showRecords({ records: records.filter(item => item.id !== id) }))
      default: info('记忆详情', categories[row.category] + ' · ' + (row.active ? '已激活' : '已停用') + '\n' + row.name + '\n' + row.content)
    }
  },
  saveMemory() {
    const { name, content, kind, editId, detail } = this.data
    if (detail !== 'edit') return
    if (!name.trim() || !content.trim()) return tip('请填写名称和内容')
    this.saveRecord(editId, name.trim(), content.trim(), kind, false)
    this.back()
  },
  saveRecord(id, name, content, category, candidate) {
    const { records, nextId } = this.data
    const fields = { name, content, category }
    this.showRecords({
      records: id < 0 ? [{ ...fields, id: nextId, active: true }, ...records]
        : records.map(item => item.id === id ? { ...item, ...fields } : item),
      nextId: id < 0 ? nextId + 1 : nextId, query: '', category: 0,
      candidate: candidate ? false : this.data.candidate
    })
    tip('记忆已在本页保存')
  },
  showAccount(event) {
    const item = this.data.account[indexOf(event)]
    if (item) return info(item.label, item.description)
    info('个人资料', '林知远 · 山禾咖啡 · 门店运营。仅展示虚构身份。')
  },
  reset() {
    confirm('重置演示', '清除本轮输入和改动，恢复全部示例？', () => this.navigate(initialState()))
  }
}
