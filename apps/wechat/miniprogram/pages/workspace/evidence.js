// 凭证只按用户明确点击的历史版本下载，页面不缓存下载链接或路径。
// 微信原生预览可能令页面切后台，不能在刚打开时删除文件；返回重读、退出和卸载时清理。
const { check, errorText, removeEvidence } = require('../../api')
const { evidenceFiles, replacements } = require('../../actions')

const emptySelection = {
  candidates: [], fileRows: [], filePage: 0, fileMore: false, selectedFile: null, selectionError: ''
}

const current = (page, rev) => page.revision === rev && !page.hiddenPage && !page.data.covered &&
  !page.resumePending && page.data.signedIn

function release(page) {
  removeEvidence(page.evidencePath)
  page.evidencePath = null
  page.fileIds = null
  page.selectedFileId = null
}

function selectOptions(page, number) {
  const { revision, api, data: { operation, view } } = page
  const transfer = operation === 'reassign'
  return page.perform(async () => {
    try {
      const result = transfer ? await replacements(api, view, page.currentAssignee) : await evidenceFiles(api, number)
      if (!current(page, revision)) return
      if (transfer) {
        page.assigneeIds = result.ids
        return { candidates: result.items, selectionError: result.items.length ? '' : '暂无其他在职成员可选。' }
      }
      page.fileIds = result.ids
      return { fileRows: result.items, fileMore: result.more, filePage: number, selectionError: '' }
    } catch (error) {
      if (revision !== page.revision) return
      if (transfer && [403, 404, 409].includes(error.status)) {
        // 在选人前可能已经终结或撤权。先卸载旧记录，仅刷新当前行动，不查询原卡。
        page.clearActionInput()
        page.setData({ view: null, busy: false, operation: '' })
        if (page.hiddenPage) return
        if (page.resumePending) return page.resume()
        return page.reload(errorText(error), true)
      }
      return { selectionError: errorText(error) }
    }
  })
}

function preview(filePath, name) {
  const extension = name.split('.').pop().toLowerCase()
  return new Promise((resolve, reject) => {
    const result = { success: resolve, fail: () => reject(new Error()) }
    if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'].includes(extension)) {
      wx.previewImage({ urls: [filePath], current: filePath, showmenu: false, ...result })
    } else {
      wx.openDocument({ filePath, showMenu: false, fileType: extension, ...result })
    }
  })
}

async function download(page, event) {
  const { revision, api, data: { itemId } } = page
  let filePath
  try {
    filePath = await api.downloadEvidence(itemId, event.version)
    if (!current(page, revision)) return
    // 防止把不完整下载或网关返回的错误正文交给原生预览。文件名只用于选择预览类型。
    const { stats } = await new Promise((resolve, reject) => wx.getFileSystemManager().stat({
      path: filePath, success: resolve, fail: reject
    }))
    if (!current(page, revision)) return
    check(stats.size === event.attachment.size_bytes, '附件大小不符，请刷新核对。')
    removeEvidence(page.evidencePath)
    page.evidencePath = filePath
    filePath = null
    try {
      await preview(page.evidencePath, event.attachment.name)
    } catch (_) {
      if (page.revision !== revision) return
      removeEvidence(page.evidencePath)
      page.evidencePath = null
      return { error: '附件已下载，但微信无法打开该格式。请在支持的客户端查看。', anchor: 'start' }
    }
  } catch (error) {
    if (page.revision !== revision) return
    if ([403, 404].includes(error.status)) {
      page.clearActionInput()
      return { ...emptySelection, operation: '', view: null, problem: errorText(error) + ' 请刷新行动。', anchor: 'start' }
    }
    return { error: errorText(error), anchor: 'start' }
  } finally {
    removeEvidence(filePath)
  }
}

module.exports = { emptySelection, release, selectOptions, download }
