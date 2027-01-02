const { check } = require('../../api')
const { projectRun } = require('../../chat')
const { reviewAnswers, clearChatReads } = require('./chat-results')

const emptyStream = { chatPartial: '', chatStreamNotice: '' }

// 一个页面只跟随一个本人任务。计时器与游标不进入 setData、不落盘；
// 切页、轮换会话、停止或退后台时，即使旧请求稍后成功也不能恢复正文。
function current(page, watch) {
  const d = page.data
  return page.chatWatch === watch && watch.rev === page.revision && watch.api === page.api &&
    !page.hiddenPage && !d.covered && d.signedIn && d.tab === 0 && d.detail === 'item' &&
    d.itemId === watch.conversation && d.view && d.view.activeRun && d.view.activeRun.id === watch.run.id
}

function schedule(page, watch, delay = 1000) {
  if (current(page, watch)) watch.timer = setTimeout(() => poll(page, watch), delay)
}

// sequence 对应任务版本。事件仅是变化提示，正文是本人快照的累计值；
// 一次快照可覆盖多个事件或跨过分页，重复事件绝不能造成正文再次拼接。
function cursor(batch, after) {
  check(batch && Array.isArray(batch.items) && batch.items.length <= 100)
  let next = after
  for (const event of batch.items) {
    check(event && Number.isSafeInteger(event.sequence) && event.sequence > 0)
    next = Math.max(next, event.sequence)
  }
  check(batch.next_after === next)
  return next
}

async function poll(page, watch) {
  if (!current(page, watch)) return
  const d = page.data
  if (d.busy || d.loading) return schedule(page, watch)
  const path = '/chat-runs/' + watch.run.id
  try {
    const after = watch.run.version
    const batch = await watch.api.get(path + '/events?after=' + after + '&limit=100')
    if (!current(page, watch)) return
    const next = cursor(batch, after)
    // 停止或终态事件已到，不能在等待详情请求期间继续露出旧片段。
    if (d.chatPartial && batch.items.some(e => e.sequence > after && e.status !== 'running')) {
      page.setData({ chatPartial: '' })
    }
    // 撤回同意不一定产生新事件。即使游标不动，运行态也必须复核可见性。
    const row = await watch.api.get(path)
    if (!current(page, watch)) return
    const run = projectRun(row, watch.conversation)
    check(run.id === watch.run.id && run.messageId === watch.run.messageId && run.version >= next &&
      (run.version !== after || run.status === watch.run.status))
    if (row.error_code === 'source_or_consent_unavailable' || row.available === false) {
      page.pauseChatStream()
      page.setData({ chatStreamNotice: run.label })
      return
    }
    if (!run.active) {
      page.pauseChatStream()
      // 普通最终答复以提交后的消息为准；末条问题刚好占满一页时跟到下一页。
      if (d.busy || d.shareEditing || d.chatEditing || d.chatConfirming) {
        page.setData({ chatStreamNotice: run.label + '，请刷新状态。' })
        return
      }
      const last = d.number === d.view.pages
      const rev = page.revision
      await page.reload(run.label)
      if (last && run.status === 'completed' && rev + 1 === page.revision &&
          d.view && d.number < d.view.pages) return page.lastChatPage()
      return
    }
    const partial = run.status === 'running' && !row.error_code && typeof row.answer === 'string'
      ? row.answer : ''
    const fields = {}
    if (d.chatPartial !== partial || d.chatStreamNotice) {
      Object.assign(fields, { chatPartial: partial, chatStreamNotice: '' })
    }
    if (run.status !== watch.run.status || run.label !== watch.run.label ||
        JSON.stringify(run.sourceLabels) !== JSON.stringify(watch.run.sourceLabels)) {
      const replace = r => r && r.id === run.id ? run : r
      fields.view = { ...d.view, activeRun: run, latestRun: replace(d.view.latestRun), runs: d.view.runs.map(replace) }
    }
    watch.run = run
    watch.failures = 0
    if (Object.keys(fields).length) page.setData(fields)
    schedule(page, watch)
  } catch (error) {
    if (!current(page, watch)) return
    if ([401, 403, 404, 410].includes(error.status)) {
      page.pauseChatStream()
      page.setData({ view: null, problem: '对话已不可访问，请返回历史列表核对。' })
      return
    }
    // 不确定时先隐藏临时内容，仅重试读取，绝不重发提问或停止操作。
    if (++watch.failures >= 3) {
      page.pauseChatStream()
      page.setData({ chatStreamNotice: '更新中断，请刷新状态核对结果。' })
      return
    }
    page.setData({ chatPartial: '', chatStreamNotice: '暂时无法更新，正在重试。' })
    schedule(page, watch, 1000 * (2 ** watch.failures))
  }
}

const streamHandlers = {
  pauseChatStream(clearReads = false) {
    if (this.hiddenPage || clearReads === true) clearChatReads(this)
    if (this.chatWatch) clearTimeout(this.chatWatch.timer)
    this.chatWatch = null
    if (this.data.chatPartial || this.data.chatStreamNotice) this.setData({ ...emptyStream })
  },
  followChat() {
    this.pauseChatStream()
    reviewAnswers(this)
    const { view, itemId } = this.data
    if (!view || !view.activeRun || this.hiddenPage || this.data.covered) return
    const watch = { api: this.api, rev: this.revision, conversation: itemId, run: view.activeRun, failures: 0 }
    this.chatWatch = watch
    schedule(this, watch)
  }
}

module.exports = { streamHandlers, emptyStream }
