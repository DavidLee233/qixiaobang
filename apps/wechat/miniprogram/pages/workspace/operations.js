const { serviceHandlers, readPersonalService } = require('./personal-services')
const { billHandlers, readBilling } = require('./billing')
const { archiveHandlers, readArchive } = require('./report-archive')
const { builderHandlers, readBuilder } = require('./report-builder')
const { ready, valid, change, confirm, check } = require('./op-guard')
const { fileHandlers, readFiles } = require('./file-ops')
const { readSingleDraft, singleHandlers } = require('./single-recording')
const { taskHandlers } = require('./task-tools')
const { taskFilters } = require('../../workspace')
const { shareHandlers, readShares } = require('./share-ops')
const modes = ['off', 'review', 'automatic']
const labels = ['关闭自动记录', '候选需我确认', '自动记录明确事实']
const emptyOps = { taskDraft: null, shareDraft: null, publicLink: '', fileChoice: null, modeLabels: labels,
  taskFilters, taskUsage: null, singleDraft: null }
const isOps = detail => ['watchSettings', 'shareManager', 'fileManager', 'diagnostics', 'referrals', 'billing', 'archive', 'reportBuilder'].includes(detail)

async function readOps(p, detail, number) {
  if (detail === 'reportBuilder') return readBuilder(p.api)
  if (detail === 'archive') return readArchive(p.api, p.data)
  if (detail === 'billing') {
    const { api, revision } = p
    const generation = api.meetingGeneration()
    return readBilling(api, p.data, () => check(api === p.api && p.revision === revision &&
      !p.hiddenPage && p.data.signedIn && generation === api.meetingGeneration()))
  }
  if (['diagnostics', 'referrals'].includes(detail)) return readPersonalService(p.api, detail)
  if (detail === 'fileManager') {
    const singleDraft = readSingleDraft(p)
    // 单段草稿与线上文件列表独立；断网不伪造空列表，也能清除本机副本。
    if (singleDraft) p.setData({ singleDraft })
    return readFiles(p, number)
  }
  if (detail === 'shareManager') return readShares(p.api, number)
  const { version, data } = await p.api.get('/intelligence/settings')
  check(Number.isInteger(version) && version >= 0 && typeof data.enabled === 'boolean' &&
    typeof data.auto_extract === 'boolean' && modes.includes(data.memory_mode))
  return { view: { version, enabled: data.enabled, extract: data.auto_extract, mode: modes.indexOf(data.memory_mode) } }
}

const opsHandlers = {
  ...builderHandlers,
  ...serviceHandlers, ...billHandlers, ...archiveHandlers,
  ...fileHandlers, ...singleHandlers, ...taskHandlers, ...shareHandlers,
  openFiles() {
    return this.navigate({ detail: 'fileManager', title: '文件与上传', listNumber: this.data.number })
  },
  openShares() {
    return this.navigate({ detail: 'shareManager', title: '我的分享', listNumber: this.data.number })
  },
  openWatchSettings() {
    if (ready(this)) return this.navigate({ detail: 'watchSettings', title: '情报与记忆授权', listNumber: this.data.number })
  },
  selectMemoryMode(e) {
    if (ready(this) && this.data.detail === 'watchSettings' && modes[Number(e.detail.value)]) {
      this.setData({ view: { ...this.data.view, mode: Number(e.detail.value) } })
    }
  },
  saveWatchSettings(e) {
    if (!ready(this) || this.data.detail !== 'watchSettings' || !this.data.view) return
    const form = e.detail.value
    const mode = form.mode === undefined ? this.data.view.mode : Number(form.mode)
    if (!modes[mode] || typeof form.enabled !== 'boolean' || typeof form.extract !== 'boolean') {
      return this.setData({ error: '请重新选择授权设置。' })
    }
    const body = { version: this.data.view.version, enabled: form.enabled,
      auto_extract: form.extract, memory_mode: modes[mode] }
    const summary = (form.enabled ? '开启情报' : '关闭情报并停止相关任务') +
      (form.extract ? '，允许从新对话提取关注候选' : '，关闭关注提取') + '；' + labels[mode] +
      ((!form.enabled || !form.extract) ? '。未处理的关注候选会清除。' : '。')
    return confirm(this, '确认授权设置', summary, () => change(this, async () => {
      const row = await this.api.business('/intelligence/settings', 'PUT', body)
      check(row.version === body.version + 1 && row.data.enabled === body.enabled &&
        row.data.auto_extract === body.auto_extract && row.data.memory_mode === body.memory_mode)
    }, '授权设置已保存。', null, v => v.version === body.version + 1 && v.mode === mode &&
      v.enabled === body.enabled && v.extract === body.auto_extract))
  },
  markNotice() {
    const { tab, itemId, view, detail } = this.data
    if (tab !== 4 || detail !== 'item' || !view || !view.item.unread ||
        !valid(itemId) || view.item.id !== itemId) return
    return change(this, async () => {
      const row = await this.api.business('/notifications/' + itemId + '/read', 'POST')
      check(row.id === itemId && row.data.read_at)
    }, '已标为已读。', null, v => v.item.id === itemId && !v.item.unread && v.item.meta === '已读')
  }
}
module.exports = { opsHandlers, emptyOps, readOps, isOps }
