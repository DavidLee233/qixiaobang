// PDF 与公开链接分别确认。只展示交付投影，绝不从详情分页拼接或在预览失败时借用旧摘要。
const { check, valid, ready, field, confirm, change } = require('./op-guard')
const { removeEvidence } = require('../../api')
const optional = v => v == null || typeof v === 'string'
const text = v => typeof v === 'string' && v.trim().length > 0

function meeting(page, event) {
  const { tab, detail, view, itemId, shareDraft, publicLink } = page.data
  const item = view && view.item
  return tab === 1 && detail === 'item' && !shareDraft && !publicLink && !page.data.meetingText && item &&
    valid(itemId) && item.id === itemId && item.state === 'succeeded' &&
    Number.isSafeInteger(item.version) && item.version > 0 && view.sourceVersion === item.version &&
    field(event).id === itemId && Number(field(event).version) === item.version && item
}

function previewText(row, item, include) {
  check(row && row.version === item.version && typeof row.digest === 'string' &&
    /^[a-f0-9]{64}$/.test(row.digest) && row.document && row.document.title === item.title,
  '会议版本或标题已变化，请刷新后重新预览。')
  return formatMeeting(row.document, include)
}

function formatMeeting(document, include, limit = 262144) {
  const { title, generated_at: generated, sections, action_items: actions, transcript } = document
  check(text(title) && optional(generated) && Array.isArray(sections) && sections.length && sections.length <= 16 &&
    Array.isArray(actions) && actions.length <= 64 && Array.isArray(transcript) && transcript.length <= 512 &&
    (include || !transcript.length), '预览与所选内容不符，请重新预览。')
  const raw = JSON.stringify(document)
  check(raw.length <= limit && encodeURIComponent(raw).replace(/%[\da-f]{2}/gi, '_').length <= limit,
    '会议内容过大，请尝试不含逐字稿的版本。')
  const lines = [title]
  if (generated) lines.push('生成时间：' + generated)
  const sources = ids => {
    check(Array.isArray(ids) && ids.every(id => typeof id === 'string' && /^t[1-9]\d{0,4}$/.test(id)))
    if (ids.length) lines.push('依据片段：' + ids.join('、'))
  }
  for (const s of sections) {
    check(s && text(s.heading) && text(s.body))
    lines.push('', s.heading, s.body)
    sources(s.source_ids)
  }
  lines.push('', '行动项')
  if (!actions.length) lines.push('暂无行动项。')
  actions.forEach((a, index) => {
    check(a && text(a.action) && optional(a.owner) && optional(a.due_at))
    lines.push((index + 1) + '. ' + a.action, '负责人：' + (a.owner || '待确认') + '；截止日期：' + (a.due_at || '待确认'))
    sources(a.source_ids)
  })
  if (include) lines.push('', transcript.length ? '逐字稿' : '本次会议没有逐字稿片段。')
  const seconds = ms => (ms / 1000).toFixed(3) + 's'
  for (const s of transcript) {
    check(s && text(s.segment_id) && text(s.content) && optional(s.speaker_label) &&
      Number.isSafeInteger(s.start_ms) && Number.isSafeInteger(s.end_ms) && s.start_ms >= 0 && s.end_ms >= s.start_ms)
    lines.push('[' + seconds(s.start_ms) + ' - ' + seconds(s.end_ms) + '] ' +
      (s.speaker_label || '说话人未标注') + ' · ' + s.segment_id, s.content)
  }
  return lines.join('\n')
}

function release(job) {
  const path = job.path
  job.path = null
  if (path) removeEvidence(path)
}

// 原生阅读器本身也可能触发 onHide。已交给阅读器的文件等返回刷新再释放；
// 下载、文件检查中的副本立即作废。切页、卸载或退出一律释放，原路径不进 setData。
function clearMeetingExport(page, hiding = false) {
  const job = page.pdfJob
  page.pdfSnapshot = null
  if (page.data.meetingPdf) page.setData({ meetingPdf: null })
  if (!job || (hiding && job.opening)) return
  page.pdfJob = null
  job.cancelled = true
  try { if (job.download) job.download.abort() } catch (_) {}
  release(job)
}

function preview(page, event, include) {
  const item = meeting(page, event)
  if (!ready(page) || !item || typeof include !== 'boolean') return
  clearMeetingExport(page)
  const api = page.api
  page.setData({ meetingPdf: { include, content: '' } })
  const selection = page.data.meetingPdf
  return change(page, async guard => {
    const row = await api.business('/meetings/' + item.id + '/delivery-preview', 'POST', { include_transcript: include })
    guard()
    check(page.api === api && page.data.meetingPdf === selection && meeting(page, event) === item)
    const content = previewText(row, item, include)
    page.setData({ meetingPdf: { include, content } })
    page.pdfSnapshot = { id: item.id, version: item.version, digest: row.digest, include, content, api }
  }, '', () => {})
}

function exportMeetingPdf(e) {
  const item = meeting(this, e)
  const selection = this.data.meetingPdf
  const snapshot = this.pdfSnapshot
  if (!ready(this) || !item || !selection || !snapshot) return
  const same = () => this.pdfSnapshot === snapshot && this.api === snapshot.api &&
    this.data.meetingPdf === selection && snapshot.id === item.id && snapshot.version === item.version &&
    snapshot.include === selection.include && snapshot.content === selection.content && meeting(this, e) === item
  if (!same()) return
  if (typeof wx.openDocument !== 'function' || !this.api.canDownloadMeetingPdf()) {
    return this.setData({ error: '当前微信无法打开 PDF，请在手机 App 导出。' })
  }
  return confirm(this, '导出会议 PDF', '确认导出「' + item.title + '」版本 ' + item.version +
    (snapshot.include ? '，包含所选逐字稿。' : '，不含逐字稿。') +
    '可在文件菜单另存或转发，已导出的副本无法收回。', () => {
    if (!same()) return
    return change(this, async guard => {
      if (this.pdfJob) release(this.pdfJob)
      const job = this.pdfJob = {}
      const verify = () => {
        guard()
        check(!job.cancelled && this.pdfJob === job && same(), '预览已失效，请重新核对。')
      }
      let opened = false
      try {
        job.path = await this.api.downloadMeetingPdf(snapshot, job)
        verify()
        const fs = wx.getFileSystemManager()
        const { stats } = await new Promise((success, fail) => fs.stat({ path: job.path, success, fail }))
        verify()
        check(Number.isSafeInteger(stats.size) && stats.size > 10 && stats.size <= 4194304, 'PDF 大小异常。')
        const { data } = await new Promise((success, fail) => fs.readFile({ filePath: job.path, success, fail }))
        verify()
        const bytes = new Uint8Array(data)
        check(bytes.length === stats.size && String.fromCharCode(...bytes.slice(0, 5)) === '%PDF-' &&
          /%%EOF\s*$/.test(String.fromCharCode(...bytes.slice(-32))), 'PDF 不完整，请重新下载。')
        job.opening = true
        await new Promise((success, fail) => wx.openDocument({
          filePath: job.path, fileType: 'pdf', showMenu: true, success, fail
        })).catch(() => check(false, '无法打开会议 PDF，请重试。'))
        opened = true
      } finally {
        if (!opened) {
          release(job)
          if (this.pdfJob === job) this.pdfJob = null
        }
      }
    }, '', () => {})
  })
}

const exportHandlers = {
  previewMeetingPdf(e) { return preview(this, e, !!(this.data.meetingPdf && this.data.meetingPdf.include)) },
  selectPdfTranscript(e) {
    if (this.data.meetingPdf) return preview(this, e, e.detail.value)
  },
  closeMeetingPdf() { if (ready(this)) clearMeetingExport(this) },
  exportMeetingPdf
}
module.exports = { exportHandlers, clearMeetingExport, previewText, formatMeeting }
