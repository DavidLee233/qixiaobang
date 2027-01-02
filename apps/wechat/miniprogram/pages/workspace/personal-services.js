const { ready, check, valid, confirm, change } = require('./op-guard')
const names = { app_start: '本次登录启动', network_timeout: '网络超时', upload_failed: '上传失败', http_error: '请求异常' }
const count = n => Number.isSafeInteger(n) && n >= 0
const intents = new WeakMap()

// 只校验本地已展示的字段，禁止服务返回的额外文本被带入正式提交。
function samePreview(data, entries) {
  check(data.policy === 'technical_fields_only.v1' && Array.isArray(data.entries) &&
    data.entries.length === entries.length && data.entries.every((row, i) =>
      Object.keys(row).length === Object.keys(entries[i]).length &&
      Object.keys(entries[i]).every(key => row[key] === entries[i][key])), '诊断内容有变化，请重新预览。')
}

async function readPersonalService(api, detail) {
  if (detail === 'diagnostics') {
    const entries = api.diagnosticEntries()
    return { view: { entries, rows: entries.map(e => ({ label: names[e.event],
      code: e.status_code || '', time: e.duration_ms === undefined ? '' : e.duration_ms + ' 毫秒' })) } }
  }
  const r = await api.get('/commerce/referrals')
  check(valid(r.code) && typeof r.bound === 'boolean' && count(r.total_count) &&
    count(r.total_reward_points) && Array.isArray(r.recent_30_days))
  const rows = r.recent_30_days.map(row => {
    check(valid(row.id) && count(row.reward) && typeof row.created_at === 'string' &&
      Object.keys(row).every(k => ['id', 'created_at', 'reward'].includes(k)))
    return { id: row.id, reward: row.reward, date: row.created_at.slice(0, 10) }
  })
  check(rows.length <= r.total_count && new Set(rows.map(row => row.id)).size === rows.length &&
    rows.reduce((sum, row) => sum + row.reward, 0) <= r.total_reward_points)
  api.confirmReferral(r.code)
  return { view: { code: r.code, bound: r.bound, count: r.total_count, reward: r.total_reward_points, rows } }
}

const serviceHandlers = {
  describeDiagnostic() {
    const { detail, view, listNumber } = this.data
    if (!ready(this) || detail !== 'diagnostics' || !view || !valid(view.receipt)) return
    return this.navigate({ detail: 'feedback', title: '投诉与建议', listNumber,
      feedbackReference: '诊断回执：' + view.receipt + '\n问题描述：' })
  },
  openDiagnostics() {
    if (ready(this)) return this.navigate({ detail: 'diagnostics', title: '运行诊断', listNumber: this.data.listNumber })
  },
  submitDiagnostics() {
    const { detail, view } = this.data
    if (detail !== 'diagnostics' || !view || !view.entries || !view.entries.length) return
    return confirm(this, '提交本次诊断？', '将发送预览中的技术事件至企小帮，供排查问题。取消不会发送。', () =>
      this.perform(async () => {
        const { entries } = view
        const path = '/settings/diagnostics'
        samePreview(await this.api.business(path + '/preview', 'POST', { entries }), entries)
        check(!this.hiddenPage && !this.resumePending && this.data.view === view, '请重新预览。')
        const receipt = await this.api.business(path, 'POST', { entries, confirmed: true })
        check(valid(receipt.id) && receipt.status === 'received')
        samePreview(receipt.data, entries)
        return { view: { receipt: receipt.id }, hint: '诊断已提交。' }
      }))
  },
  openReferrals() {
    if (ready(this)) return this.navigate({ detail: 'referrals', title: '推荐管理', listNumber: this.data.number })
  },
  bindReferral(e) {
    const { detail, view } = this.data
    if (!ready(this) || detail !== 'referrals' || !view || view.bound) return
    const code = (e.detail.value.code || '').trim()
    if (!valid(code) || code === view.code) return this.setData({ error: '请填写他人的有效推荐码。' })
    return confirm(this, '绑定推荐人？', '推荐码：' + code + '。仅能绑定一次，确认后无法自行更换。', () =>
      change(this, async guard => {
        // 同一页面内重试复用操作号。重新打开时必须先读取服务端绑定状态。
        let intent = intents.get(view)
        if (!intent || intent.code !== code) {
          intent = { code, key: await this.api.operationKey() }
          intents.set(view, intent)
        }
        guard()
        const row = await this.api.business('/commerce/referrals/bind', 'POST', { code }, intent.key)
        check(valid(row.id) && row.bound === true)
      }, '推荐人已绑定。', null, result => result.bound))
  }
}
module.exports = { serviceHandlers, readPersonalService }
