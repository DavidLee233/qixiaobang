// 私有回答只属于已验权的运行，不能塞进消息、草稿或分享。页面仍在前台时也会发生
// 删除原件、撤回同意或来源到期，这些变化不一定增加运行版本，必须按编号重新读。
const { projectRun, runSummary, cancelChatReads } = require('../../chat')
const { usageLine } = require('../../chat-results')
const { check, field, ready, valid } = require('./op-guard')

function context(p) {
  const { api, revision, data: { itemId, number } } = p
  return () => api === p.api && revision === p.revision && !p.hiddenPage && !p.resumePending &&
    p.data.signedIn && !p.data.covered && p.data.detail === 'item' && p.data.tab === 0 &&
    p.data.itemId === itemId && p.data.number === number && p.data.view && p.data.view.item.id === itemId
}

function replace(p, run) {
  const view = p.data.view
  // 只更新运行，保留当前会话对象。重试、弹窗与按次预检均依赖该对象判定页面归属。
  const fields = { 'view.runs': view.runs.map(r => r.id === run.id ? run : r) }
  if (view.latestRun && view.latestRun.id === run.id) fields['view.latestRun'] = runSummary(run)
  p.setData(fields)
}

async function detail(api, conversation, run) {
  const fresh = projectRun(await api.get('/chat-runs/' + run.id), conversation)
  check(fresh.id === run.id && fresh.messageId === run.messageId && fresh.version >= run.version &&
    (run.status !== 'completed' || fresh.status === 'completed'))
  return fresh
}

function stopReview(p) {
  if (p.chatReview) clearTimeout(p.chatReview.timer)
  p.chatReview = null
}

function clearChatReads(p) {
  cancelChatReads(p.api)
  stopReview(p)
  const { view, tab, detail } = p.data
  if (tab !== 0 || detail !== 'item' || !view || !Array.isArray(view.runs)) return
  // 遮罩只防止渲染，旧的私有快照也必须从页面数据撤下。回前台由重载重新验权。
  if (view.runs.some(r => r.sourcedAnswer) || p.data.chatUsage) {
    p.setData({ 'view.runs': view.runs.map(runSummary), chatUsage: null })
  }
}

function reviewAnswers(p) {
  stopReview(p)
  const current = context(p)
  if (!current() || !p.data.view.runs.some(r => r.sourcedAnswer)) return
  const token = {}
  p.chatReview = token
  const active = () => p.chatReview === token && current()
  token.timer = setTimeout(async () => {
    if (!active()) return
    const pending = p.data.view.runs.filter(r => r.sourcedAnswer)
    // 过期快照先撤下再读；失败时不保留正文与标题，也不无限重试。
    const ids = new Set(pending.map(r => r.id))
    const view = p.data.view
    const runs = view.runs.map(r => ids.has(r.id) ? { ...runSummary(r), label: '正在核对来源…' } : r)
    p.setData({ 'view.runs': runs })
    for (const old of pending) {
      if (!active()) return
      try {
        const fresh = await detail(p.api, p.data.itemId, old)
        if (!active()) return
        replace(p, fresh.sourcedAnswer ? fresh : { ...runSummary(fresh), label: '资料已变化，回答不可查看' })
      } catch (_) {
        if (!active()) return
        replace(p, { ...runSummary(old), label: '无法核对来源，请刷新后查看' })
      }
    }
    if (active()) reviewAnswers(p)
  }, 30000)
}

const resultHandlers = {
  showChatUsage(e) {
    const { id, message } = field(e)
    const { view, itemId } = this.data
    if (!ready(this) || !valid(id) || !context(this)() || this.shortVoice || this.chatPrompt) return
    const run = view.runs.find(r => r.id === id && r.messageId === message)
    if (!run || !view.rows.some(m => m.id === message && m.role === 'user')) return
    const current = context(this)
    const api = this.api
    this.setData({ chatUsage: null })
    return this.perform(async () => {
      // 用量是独立的本人只读记录。查询时再次验源，同意失效后仍允许核对原计量。
      if (run.sourcedAnswer) {
        // 只撤下本条。整页的到期复核仍须按时执行，否则反复查一条用量就能
        // 推迟其他回答的撤权检查。定时器只复核仍有正文的行，不会重复读取本条。
        replace(this, { ...runSummary(run), label: '正在核对来源…' })
        try {
          const fresh = await detail(api, itemId, run)
          if (!current()) return
          replace(this, fresh)
        } catch (error) {
          if (current()) replace(this, { ...runSummary(run), label: '无法核对来源，请刷新后查看' })
          throw error
        } finally {
          // 若定时器在等待期间已到期且当时没有可见回答，为新回读的正文重新计时。
          if (current() && !this.chatReview) reviewAnswers(this)
        }
      }
      if (!current()) return
      const path = '/chat-runs/' + id
      const lines = []
      for (const memory of [false, true]) {
        try {
          const data = await api.get(path + (memory ? '/memory-usage' : '/usage'))
          if (!current()) return
          if (memory) {
            check(Array.isArray(data))
            if (!data.length) lines.push('暂无记忆检索计量记录')
            lines.push(...data.map(row => usageLine(row, true)))
          } else lines.push(usageLine(data))
        } catch (error) {
          if (!current()) return
          if ([401, 403, 404, 410].includes(error.status)) {
            stopReview(this)
            this.pauseChatStream()
            return { view: null, problem: '无法访问这条任务，请刷新后核对。' }
          }
          lines.push((memory ? '记忆检索' : '决策模型') + '用量暂不可查')
        }
      }
      if (current()) return { chatUsage: { id, lines } }
    })
  },
  closeChatUsage() {
    if (ready(this)) this.setData({ chatUsage: null })
  }
}
module.exports = { reviewAnswers, clearChatReads, resultHandlers }
