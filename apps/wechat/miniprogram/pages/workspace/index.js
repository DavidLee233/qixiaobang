const { apiBase } = require('../../config')
// 只注册一种页面行为。配置错误由在线页阻断，不能把服务异常显示成示例业务。
const mode = apiBase === '' ? require('./preview') : require('./online')

Page({
  ...mode,
  onLoad() {
    this.measure()
    if (mode.start) this.start(apiBase)
  },
  onResize() { this.measure() },
  measure() {
    const screen = wx.getWindowInfo()
    const width = screen.windowWidth
    const status = screen.statusBarHeight || 20
    const menu = wx.getMenuButtonBoundingClientRect()
    // 模拟器偶尔返回全零矩形。预留右侧空间，绝不在系统胶囊上复制按钮。
    const valid = menu && menu.height > 0 && menu.top >= status && menu.left > 0 && menu.left < width
    const top = valid ? menu.top : status + 6
    const height = valid ? menu.height : 32
    this.setData({
      top, height, right: valid ? width - menu.left + 8 : 108,
      safe: screen.safeArea ? Math.max(0, screen.screenHeight - screen.safeArea.bottom) : 0
    })
  },
  // 禁用系统自动上推。键盘只压缩正文，焦点锚点把当前字段滚进可见区域。
  keyboardChange(event) {
    const keyboard = Math.max(0, event.detail.height || 0)
    this.setData({ keyboard, anchor: keyboard ? event.currentTarget.id : '' })
  },
  blur() { this.setData({ keyboard: 0, anchor: '' }) }
})
