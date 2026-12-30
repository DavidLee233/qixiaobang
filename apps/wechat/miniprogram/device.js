// 设备标识只用来让服务端识别同一安装实例，不具备认证能力。离线入口不加载此模块。
// 唯一可持久化的值是 32 字节随机数的十六进制表示，不包含用户、令牌或设备硬件信息。
const storageKey = 'qxb.wechat.device.v1'

// 每次调用都取新随机数。业务请求键只复用随机生成方式，不能使用或保存设备标识作为请求键。
async function randomHex() {
  const buffer = await new Promise((resolve, reject) => {
    wx.getRandomValues({ length: 32, success: result => resolve(result && result.randomValues), fail: reject })
  })
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength !== 32) throw new Error()
  return Array.from(new Uint8Array(buffer), byte => ('0' + byte.toString(16)).slice(-2)).join('')
}

async function deviceId() {
  const stored = wx.getStorageSync(storageKey)
  if (typeof stored === 'string' && /^[0-9a-f]{64}$/.test(stored)) return stored
  const id = await randomHex()
  wx.setStorageSync(storageKey, id)
  if (wx.getStorageSync(storageKey) !== id) throw new Error()
  return id
}

module.exports = { deviceId, randomHex }
