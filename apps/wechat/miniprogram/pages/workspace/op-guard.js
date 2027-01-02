// 确认框绑定当前页快照。异步返回时页面已切换、退后台或会话失效均不能消费旧授权。
const { check } = require('../../api')
const valid = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
const ready = p => p.api && p.data.signedIn && !p.hiddenPage && !p.data.covered &&
  !p.data.loading && !p.data.busy && !p.opsPrompt
const field = e => e.currentTarget.dataset
function rowOf(p, e) {
  const entry = p.data.view && p.data.view.rows[field(e).index]
  return entry && valid(entry.id) && entry.id === field(e).id ? entry : null
}
function confirm(p, title, content, run) {
  if (!ready(p)) return
  const rev = p.revision
  const prompt = {}
  p.opsPrompt = prompt
  wx.showModal({ title, content, confirmText: '确认',
    fail() { if (p.opsPrompt === prompt) p.opsPrompt = null },
    success(result) {
      if (p.opsPrompt !== prompt) return
      p.opsPrompt = null
      if (result.confirm && ready(p) && p.revision === rev) return run()
    }
  })
}
async function change(p, work, notice, next, verify) {
  if (!ready(p)) return
  const rev = p.revision
  let saved = false
  let stale = false
  await p.perform(async () => {
    try {
      await work(() => check(rev === p.revision && !p.hiddenPage && !p.resumePending && p.data.signedIn, '请回到原页重试。'))
      saved = true
    } catch (e) {
      stale = !e.capacity && [403, 404, 409, 410].includes(e.status)
      throw e
    }
  })
  if (rev !== p.revision || p.hiddenPage) return
  if (stale) return p.reload('操作受限或记录已变化，已重新读取，请核对后再操作。', true)
  if (!saved) return
  if (next) return next()
  if (!verify) return p.reload(notice)
  const reading = p.reload()
  const readingRev = p.revision
  await reading
  if (p.revision !== readingRev || p.hiddenPage) return
  if (!p.data.view || !verify(p.data.view)) {
    p.setData({ hint: '', error: '回读结果与提交内容不一致，请刷新核对。' })
  } else p.setData({ hint: notice })
}
module.exports = { ready, field, valid, rowOf, confirm, change, check }
