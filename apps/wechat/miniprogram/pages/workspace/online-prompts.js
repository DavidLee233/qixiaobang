// 小程序版本由微信宿主检查，版本日志不代表本机安装状态。只提示，不中断录音或重启页面。
const { ready, valid } = require('./op-guard')
const { pageOf, noticeAvailable } = require('../../workspace')
const unsupported = '当前微信不支持检查更新，请更新微信后重新打开小程序。'
const updateDefaults = { hostVersion: '微信未提供版本号', updateHint: unsupported, updateNotice: false }

// 宿主可能长期持有监听器。卸载时断开页面引用，迟到事件不能再写入旧页面。
function listen(manager, link) {
  const show = (updateHint, updateNotice) => {
    if (link.page) link.page.setData({ updateHint, updateNotice })
  }
  manager.onCheckForUpdate(result => {
    if (!link.page || link.page.data.updateNotice) return
    if (result && result.hasUpdate === true) show('发现新版，微信正在下载。', true)
    else if (result && result.hasUpdate === false) show('微信检查完成，暂无新版。', false)
    else show('暂时无法确认更新，请稍后重新打开小程序。', false)
  })
  manager.onUpdateReady(() => show('新版已就绪，请保存工作后关闭并重新打开小程序。', true))
  manager.onUpdateFailed(() => show('新版下载失败，请检查网络后重新打开小程序。', true))
}

function startUpdates(p) {
  try {
    const { version } = wx.getAccountInfoSync().miniProgram
    if (typeof version === 'string' && /^\d{1,6}(?:\.\d{1,6}){1,3}$/.test(version)) {
      p.setData({ hostVersion: '本机版本 ' + version })
    }
  } catch (_) {} // 体验版、旧宿主可能没有线上版本号，仍可单独监听更新。
  try {
    const manager = wx.getUpdateManager()
    if (!['onCheckForUpdate', 'onUpdateReady', 'onUpdateFailed'].every(k => typeof manager[k] === 'function')) return
    p.setData({ updateHint: '等待微信检查更新，如无结果请稍后重新打开小程序。' })
    p.updateLink = { page: p }
    listen(manager, p.updateLink)
  } catch (_) {
    if (p.updateLink) p.updateLink.page = null
    p.setData({ updateHint: unsupported, updateNotice: false })
  }
}

const mine = p => ready(p) && p.data.tab === 4 && !p.data.detail && !p.data.itemId
function guard(p, key) {
  const { api, revision } = p
  const generation = api.meetingGeneration()
  const token = p[key] = {}
  return () => p[key] === token && p.api === api && p.revision === revision && p.data.signedIn &&
    !p.hiddenPage && !p.data.covered && !p.resumePending && generation && api.meetingGeneration() === generation
}

// 只核对本人未读首页，不取详情、不标已读。失效通知也可能计入 total，不能据此推断有可读消息。
async function checkUnread(p) {
  if (!p.data.foregroundNotices || !p.data.signedIn || p.hiddenPage || p.data.detail || p.data.covered) return
  const current = guard(p, 'unreadCheck')
  let foregroundHint = ''
  try {
    const page = await pageOf(p.api, '/notifications', 1, row =>
      noticeAvailable(row) && valid(row.id) && row.data.read_at == null, '&unread=true')
    if (page.rows.some(Boolean)) foregroundHint = '有未读站内通知，请到「我的」查看。'
  } catch (_) {
    foregroundHint = '暂时无法核对未读通知，请到「我的」刷新。'
  }
  if (current() && p.data.foregroundNotices) p.setData({ foregroundHint })
}

// 微信没有提供取消这次查询的句柄。先作废回调凭据，再释放本次查询的计时器。
function cancelPermissionCheck(p) {
  const job = p.permissionCheck
  p.permissionCheck = null
  if (job && job.timer != null) clearTimeout(job.timer)
}

function systemPermission() {
  if (typeof wx.getAppAuthorizeSetting !== 'function') return '当前微信不支持读取系统通知权限'
  try {
    const status = wx.getAppAuthorizeSetting().notificationAuthorized
    if (status === 'authorized') return '系统通知已允许'
    if (status === 'denied') return '系统通知已拒绝'
    if (status === 'not determined') return '系统通知尚未授权'
  } catch (_) {}
  return '未能读取系统通知权限'
}

const promptHandlers = {
  toggleForegroundNotices(e) {
    if (!mine(this) || typeof e.detail.value !== 'boolean') return
    this.unreadCheck = null
    this.setData({ foregroundNotices: e.detail.value, foregroundHint: '' })
    if (e.detail.value) return checkUnread(this)
  },
  // 仅用户点击时读取两个开关，不请求模板授权，不保存模板列表，也不推断消息能否送达。
  checkNoticePermission() {
    if (!mine(this)) return
    cancelPermissionCheck(this)
    const current = guard(this, 'permissionCheck')
    const system = systemPermission()
    const finish = text => {
      if (!current()) return
      cancelPermissionCheck(this)
      this.setData({ noticePermission: system + ' · ' + text })
    }
    if (typeof wx.getSetting !== 'function') return finish('当前微信不支持读取订阅开关')
    const fail = () => finish('未能读取微信订阅开关')
    this.setData({ noticePermission: '正在读取通知设置…' })
    try {
      // 在调用宿主前启动，兼容同步回调或抛错。超时和正常响应只有先到者能更新页面。
      this.permissionCheck.timer = setTimeout(() => {
        finish('读取微信订阅开关超时，请查看下方站内通知或重试。')
      }, 5000)
      wx.getSetting({ withSubscriptions: true, fail, success(result) {
        const value = result && result.subscriptionsSetting && result.subscriptionsSetting.mainSwitch
        if (typeof value !== 'boolean') return fail()
        finish(value ? '微信订阅开关已开启' : '微信订阅开关已关闭')
      } })
    } catch (_) { fail() }
  }
}

module.exports = { updateDefaults, startUpdates, checkUnread, cancelPermissionCheck, promptHandlers }
