// 仅从已核对的归档预览发起。用户确认后才下载；不在页面数据中保存文件路径、凭据或下载地址。
const { removeEvidence } = require('../../api')
const { ready, valid, field, check, confirm, change } = require('./op-guard')

async function inspect(path, format, preview) {
  const fs = wx.getFileSystemManager()
  const { stats } = await new Promise((success, fail) => fs.stat({ path, success, fail }))
  const pdf = format === 'pdf'
  check(stats.size > 10 && stats.size <= (pdf ? 4096 : 270) * 1024, '报告文件大小异常。')
  const { data } = await new Promise((success, fail) => fs.readFile({
    filePath: path, ...(pdf ? {} : { encoding: 'utf8' }), success, fail
  }))
  // 不把登录页、网关错误或截断文件交给原生应用。正文版本的最终验权由导出接口承担。
  if (pdf) {
    const bytes = new Uint8Array(data)
    check(bytes.length === stats.size && String.fromCharCode(...bytes.slice(0, 5)) === '%PDF-' &&
      /%%EOF\s*$/.test(String.fromCharCode(...bytes.slice(-32))), 'PDF 不完整，请尝试导出 TXT。')
  } else {
    check(typeof data === 'string' && data.startsWith(['企小帮 · 报告', preview.title,
      '报告版本：' + preview.version, '生成时间：' + preview.generated, ''].join('\n')), '文本与所选报告不符。')
  }
}

function exportReport(e) {
  const { detail, itemId, view } = this.data
  const preview = view && view.preview
  const { version, format } = field(e)
  if (!ready(this) || detail !== 'archive' || !valid(itemId) || !preview ||
      Number(version) !== preview.version || !['txt', 'pdf'].includes(format)) return
  const pdf = format === 'pdf'
  const api = this.api
  if (typeof (pdf ? wx.openDocument : wx.shareFileMessage) !== 'function') {
    return this.setData({ error: '当前微信不支持此文件操作，请换用另一格式或复制预览文字。' })
  }
  return confirm(this, '导出版本 ' + preview.version,
    (pdf ? '打开 PDF 后可用右上角菜单另存或转发。' : '下一步由你选择 TXT 文件接收人。') +
    '导出副本无法随来源撤回，请确认可对外提供。', () => {
      if (this.data.view.preview !== preview || api !== this.api) return
      return change(this, async guard => {
        let path = await api.downloadReport(itemId, preview.version, preview.digest, preview.archived, format)
        try {
          guard()
          await inspect(path, format, preview)
          guard()
          check(this.data.view.preview === preview && api === this.api)
          await new Promise((success, fail) => {
            if (pdf) wx.openDocument({ filePath: path, fileType: 'pdf', showMenu: true, success, fail })
            else wx.shareFileMessage({ filePath: path, fileName: '企小帮报告-v' + preview.version + '.txt', success, fail })
          }).catch(() => check(false, '文件操作已取消或微信无法打开此文件。'))
          // 原生预览可能触发 onHide。沿用凭证临时文件槽，在回前台刷新、切页或退出时释放。
          if (pdf && api === this.api && this.data.view === view && this.data.signedIn) {
            removeEvidence(this.evidencePath)
            this.evidencePath = path
            path = null
          }
        } finally {
          removeEvidence(path)
        }
      }, '', () => {})
    })
}

module.exports = { exportReport }
