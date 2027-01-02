// 本地始终可选。外部任务的接收方由服务端绑定，不允许拿最新候选替换旧任务的授权。
// 候选凭据只在当前页面代次内有效，绝不写入 setData、存储或错误提示。
const { ready, check, valid, confirm, change } = require('./op-guard')
const root = '/document-ocr-jobs'
const shortParser = 'local-pdf-ocr-ppocr-v1'
const longParser = 'local-pdf-ocr-ppocr-async-v1'
const externalParser = 'external-pdf-ocr-async-v1'
const offers = new WeakMap()
function publicHost(s) {
  return typeof s === 'string' && s.length <= 253 && s.trim() === s &&
    /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(s) &&
    !/(^|\.)(local|internal|localhost|home\.arpa)$/.test(s)
}
function candidate(value) {
  return value && Object.keys(value).length === 2 && publicHost(value.host) &&
    typeof value.token === 'string' && /^[a-f0-9]{64}$/.test(value.token) &&
    value.token.length === 64 ? { host: value.host, token: value.token } : null
}
const labels = { queued: '排队中', running: '识别中', failed: '识别失败', ready: '识别完成',
  expired: '草稿已过期', cancelled: '已取消' }

function checkPages(blocks, total) {
  let page = 0, paragraph = 0
  for (const block of blocks) {
    if (block.locator === 'page:' + (page + 1) + ';paragraph:1') {
      page++
      paragraph = 0
    }
    check(page > 0 && block.locator === 'page:' + page + ';paragraph:' + (++paragraph),
      '识别页序不完整，请重新核对。')
  }
  check(total ? page === total : page <= 4, '识别页数不一致，请刷新核对。')
}

function state(job, file) {
  if (job === null) return { start: true, status: 'none', label: '尚未开始' }
  check(job && job.file_id === file && valid(job.job_id))
  const external = job.route === 'external'
  check(external ? publicHost(job.external_host) : job.route === 'local' && job.external_host === null,
    '无法核实识别服务，请刷新。')
  const { status, attempt, completed_pages: done, total_pages: total, can_resume: resume } = job
  check(Object.prototype.hasOwnProperty.call(labels, status) && Number.isInteger(attempt) && attempt >= 1 && attempt <= 3 &&
    Number.isInteger(done) && Number.isInteger(total) && done >= 0 && done <= total && total <= 32 &&
    typeof resume === 'boolean' && (!resume || (status === 'failed' && attempt < 3)) &&
    typeof job.expires_at === 'string' && Number.isFinite(Date.parse(job.expires_at)))
  check(status === 'ready' ? total > 0 && done === total && job.preview : job.preview === null,
    '识别结果不完整，请刷新核对。')
  const start = ['expired', 'cancelled'].includes(status) || (status === 'failed' && !resume)
  return { id: job.job_id, status, label: labels[status], attempt, done, total, start, resume,
    host: job.external_host, parser: external ? externalParser : longParser,
    cancel: !start, expiry: new Date(job.expires_at).toLocaleString() }
}

async function readOcr(page, source) {
  check(source.format === 'pdf' && valid(source.id))
  const { api, revision } = page
  offers.delete(page)
  const { job, external_offer: raw } = await api.get(root + '/' + source.id)
  check(page.revision === revision && page.api === api && !page.hiddenPage)
  const info = state(job, source.id)
  const offer = candidate(raw)
  if (info.start && offer) info.offerHost = offer.host
  if (info.resume && info.host && (!offer || offer.host !== info.host)) {
    info.resume = false
    info.changed = true
  }
  if (info.offerHost || (info.resume && info.host)) offers.set(page, { ...offer, revision, api, file: source.id })
  return { info, preview: info.status === 'ready' ? job.preview : null }
}

const ocrHandlers = {
  showOcr() {
    const { detail, importSource, importReceipt } = this.data
    if (!ready(this) || detail !== 'knowledgeImport' || importReceipt || importSource.format !== 'pdf') return
    this.setData({ ocrMode: !this.data.ocrMode })
    return this.reload()
  },
  changeOcr(e) {
    const { detail, view, importSource: source, ocrMode, importReceipt } = this.data
    if (!ready(this) || detail !== 'knowledgeImport' || !ocrMode || importReceipt || source.format !== 'pdf') return
    const job = view && view.ocr
    const { action, id, attempt, route } = e.currentTarget.dataset
    if (!job || !['start', 'resume', 'cancel'].includes(action) || !job[action] ||
        (id || '') !== (job.id || '') || Number(attempt || 0) !== (job.attempt || 0)) return
    const start = action === 'start'
    const cancel = action === 'cancel'
    if (route !== undefined && (!start || route !== 'external')) return
    const external = start ? route === 'external' : !cancel && !!job.host
    const offer = offers.get(this)
    if (external && (!offer || offer.revision !== this.revision || offer.api !== this.api ||
        offer.file !== source.id || offer.host !== (start ? job.offerHost : job.host))) return
    const body = start ? { file_id: source.id, route: 'local', confirmed: true,
      ...(job.id ? { previous_job_id: job.id } : {}) } : { attempt: job.attempt, confirmed: true }
    const path = start ? root : root + '/' + job.id + '/' + action
    if (external) {
      body.external_authorized = true
      if (start) Object.assign(body, { route: 'external', offer_token: offer.token })
    }
    const message = cancel ? '删除识别草稿和进度，不影响原文件和已入库知识。' : external ?
      '将待识别的页面图像发送至 ' + offer.host + '，可能包含敏感信息并产生费用。只授权本次识别，入库需另行确认。' :
      '仅在服务端本地识别，不发送给外部服务。识别完成后仍需你核对并确认入库。'
    return confirm(this, cancel ? '取消并清除草稿？' : external ? (start ? '授权外部识别？' : '再次授权外部续作？') :
      start ? '开始本地识别？' : '从上次进度恢复？',
      source.name + '：' + message, () => change(this, async guard => {
        check(this.data.view === view && this.data.importSource === source)
        if (external) {
          check(offers.get(this) === offer)
          // 弹窗期间同域名也可能换供应商、租户授权或凭据。旧确认不能转移给新候选。
          const fresh = await this.api.get(root + '/' + source.id)
          guard()
          const selected = candidate(fresh.external_offer)
          const current = state(fresh.job, source.id)
          if (!selected || selected.host !== offer.host || selected.token !== offer.token ||
              current.id !== job.id || current.attempt !== job.attempt || !current[action] ||
              current.host !== job.host) {
            throw Object.assign(new Error('识别服务或任务已变化，请刷新后重新确认。'), { status: 409 })
          }
        }
        const reply = await this.api.business(path, 'POST', body)
        guard()
        const next = state(reply.job, source.id)
        check(next.host === (start ? external ? offer.host : null : job.host), '识别服务与授权不符，请刷新核对。')
        check(next.id && (start ? next.id !== job.id : next.id === job.id &&
          next.attempt === job.attempt + (cancel ? 0 : 1)))
        if (cancel) check(['cancelled', 'expired'].includes(next.status))
      }, ''))
  }
}

module.exports = { shortParser, longParser, readOcr, checkPages, ocrHandlers }
