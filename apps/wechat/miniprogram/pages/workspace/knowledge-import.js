// 仅从本人就绪文档进入。后缀只用于显示入口，服务端重新鉴权、解析并校验原件指纹。
const { ready, rowOf, valid, check, confirm, change } = require('./op-guard')
const { shortParser, readOcr, checkPages, ocrHandlers } = require('./knowledge-ocr')
const parsers = {
  txt: 'local-document-v1', md: 'local-document-v1', docx: 'local-document-v1',
  pdf: 'local-pdf-pypdf-7.4.2-v1', csv: 'local-table-v1', tsv: 'local-table-v1', xlsx: 'local-xlsx-v1'
}
const digest = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)
const pageSize = 20

function importFormat(f) {
  if (f.state !== 'ready' || f.purpose !== 'document') return ''
  const match = /^.+\.(txt|md|docx|pdf|csv|tsv|xlsx)$/i.exec(f.name)
  if (!match) return ''
  const ext = match[1].toLowerCase()
  const limit = ['csv', 'tsv', 'xlsx'].includes(ext) ? 1 : 10
  return f.size_bytes <= limit * 1048576 ? ext : ''
}

function validatePreview(row, source, parser = parsers[source.format]) {
  check(row.file_id === source.id && row.source_version === 1 && row.persisted === false &&
    row.parser_version === parser && digest(row.preview_fingerprint))
  check(Array.isArray(row.blocks) && row.blocks.length && row.blocks.length <= 2048,
    '没有可入库文字或超过 2048 段，请转换或拆分后再上传。')
  // 与后端一致：段间插入单个换行，按 UTF-8 计量，不截取或改写入库内容。
  let bytes = row.blocks.length - 1
  for (const block of row.blocks) {
    check(block && typeof block.locator === 'string' && block.locator.trim() && block.locator.length <= 200 &&
      typeof block.content === 'string' && block.content.trim() && !block.content.includes('\0'))
    for (const ch of block.content) {
      const cp = ch.codePointAt(0)
      check(cp < 0xd800 || cp > 0xdfff)
      bytes += cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4
    }
    check(bytes <= 204800, '解析正文超过 200 KiB，请拆分文件后重试。')
  }
}

function verifyDocument(api, row, expected) {
  check(valid(row.id) && row.status === 'active' && row.version === 1 && row.kind === 'txt' &&
    row.title === expected.title && row.scope === expected.scope && api.isSelf(row.author_id) &&
    (row.scope === 'private' ? api.isSelf(row.owner_id) : api.isAdmin() && row.owner_id === '') &&
    digest(row.fingerprint) && typeof row.content === 'string' && row.content.trim(),
  '无法确认入库内容和可见范围，请核对知识库。')
}

// 刷新与回前台只读回执或任务状态，不重放任何授权。异步正文不能跨页面代次写回。
async function readKnowledgeImport(p) {
  const receipt = p.data.importReceipt
  if (!receipt && p.data.ocrMode) {
    const rev = p.revision
    const source = p.data.importSource
    const { info, preview } = await readOcr(p, source)
    if (!preview) return { view: { stage: 'ocr', ocr: info } }
    validatePreview(preview, source, info.parser)
    checkPages(preview.blocks, info.total)
    if (p.revision === rev && !p.hiddenPage) p.knowledgePreview = preview
    return { view: { ...previewPage(preview, 1), ocr: info } }
  }
  if (!receipt) return { view: { stage: 'source' } }
  const doc = await p.api.get('/knowledge-documents/' + receipt.id)
  verifyDocument(p.api, doc, receipt)
  check(doc.id === receipt.id && doc.fingerprint === receipt.fingerprint && doc.content === receipt.content,
    '回读内容与入库回执不一致，请刷新核对。')
  return { view: { stage: 'saved' }, hint: '已入库并核对正文和可见范围。' }
}

function previewPage(row, page) {
  return { stage: 'preview', page, count: row.blocks.length, last: Math.ceil(row.blocks.length / pageSize),
    blocks: row.blocks.slice((page - 1) * pageSize, page * pageSize).map(({ locator, content }) => ({ locator, content })) }
}

const knowledgeHandlers = {
  ...ocrHandlers,
  openKnowledgeImport(e) {
    if (!ready(this) || this.data.detail !== 'fileManager' || this.pendingFile ||
        this.data.recording || this.data.taskDraft) return
    const row = rowOf(this, e)
    if (!row || !row.format) return
    return this.navigate({ detail: 'knowledgeImport', title: '导入知识库', itemId: row.id,
      importSource: { id: row.id, name: row.name, format: row.format, page: this.data.number,
        title: Array.from(row.name.replace(/\.[^.]+$/, '')).slice(0, 120).join('') },
      listNumber: this.data.listNumber })
  },
  previewKnowledge(e) {
    const { detail, view, importSource: source } = this.data
    if (detail !== 'knowledgeImport' || !view || view.stage !== 'source' || this.data.ocrMode) return
    const ocr = e && e.currentTarget && e.currentTarget.dataset.mode === 'ocr'
    if (ocr && source.format !== 'pdf') return
    return confirm(this, ocr ? '本地识别扫描件？' : '解析文档？', '服务端本地处理「' + source.name + '」，仅预览，不会自动入库。', () =>
      this.perform(async () => {
        const rev = this.revision
        const row = await this.api.business('/document-previews', 'POST',
          { file_id: source.id, confirmed: true, mode: ocr ? 'ocr' : 'text' })
        if (rev !== this.revision || this.hiddenPage || this.resumePending) return
        validatePreview(row, source, ocr ? shortParser : parsers[source.format])
        if (ocr) checkPages(row.blocks)
        this.knowledgePreview = row
        return { view: previewPage(row, 1) }
      }))
  },
  turnKnowledge(e) {
    const { view, detail } = this.data
    const step = Number(e.currentTarget.dataset.step)
    if (!ready(this) || detail !== 'knowledgeImport' || !this.knowledgePreview || !view ||
        view.stage !== 'preview' || ![-1, 1].includes(step)) return
    const page = view.page + step
    if (page >= 1 && page <= view.last) this.setData({ view: { ...view, ...previewPage(this.knowledgePreview, page) } })
  },
  importKnowledge(e) {
    const { detail, view, itemId } = this.data
    const row = this.knowledgePreview
    if (!ready(this) || detail !== 'knowledgeImport' || !row || row.file_id !== itemId ||
        !view || view.stage !== 'preview' || this.data.importReceipt) return
    const { title: raw, scope } = e.detail.value
    const title = typeof raw === 'string' ? raw.trim() : ''
    if (!title || title.includes('\0') || Array.from(title).length > 120 ||
        !(scope === 'private' || (scope === 'company' && this.api.isAdmin()))) {
      return this.setData({ error: '请填写 1 至 120 字标题并核对入库范围。' })
    }
    const body = { file_id: itemId, source_version: row.source_version, parser_version: row.parser_version,
      preview_fingerprint: row.preview_fingerprint, confirmed: true, scope, title }
    const job = view.ocr
    if (this.data.ocrMode && (!job || job.status !== 'ready' || !valid(job.id) || row.parser_version !== job.parser)) return
    const path = this.data.ocrMode ? '/document-ocr-jobs/' + job.id + '/import' : '/document-previews/import'
    const audience = scope === 'private' ? '仅本人可见' : '企业成员可见'
    return confirm(this, '确认入库？', '「' + title + '」共 ' + row.blocks.length + ' 段，' + audience +
      '。删除原文件会影响已入库材料。', () => change(this, async guard => {
      // 不回传正文、文件路径或身份。超时不自动重试；同源同范围由后端校验一致请求。
      const doc = await this.api.business(path, 'POST', body)
      guard()
      verifyDocument(this.api, doc, body)
      check(doc.content === row.blocks.map(b => b.content).join('\n'), '入库回执与预览不一致，请核对知识库。')
      this.setData({ importReceipt: { id: doc.id, title, scope, fingerprint: doc.fingerprint, content: doc.content } })
    }, ''))
  }
}

module.exports = { knowledgeHandlers, readKnowledgeImport, importFormat }
