// 微信端唯一的 HTTP 出口。只接受安装包内的服务地址，API 路径由本地用例组成。
// 登录、注册、找回、公开协议与刷新都不用 Bearer。身份只在这个页面实例的闭包中存活。
const { deviceId } = require('./device')

function endpoint(base) {
  if (typeof base !== 'string') return ''
  const match = /^https:\/\/([a-z0-9.-]+)(?::([1-9]\d{0,4}))?(?:\/api\/v1)?\/?$/i.exec(base)
  if (!match || Number(match[2]) > 65535 ||
      !match[1].split('.').every(part => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(part))) return ''
  return 'https://' + match[1] + (match[2] ? ':' + match[2] : '') + '/api/v1'
}

class Failure extends Error {}

function check(test, message = '服务返回的内容不完整，请刷新核对。') {
  if (!test) throw new Failure(message)
}

function errorText(error) {
  return error instanceof Failure ? error.message : '请求未完成，请稍后重试。'
}

// 仅展示后端公开的固定业务提示。错误包络中的其他文字可能含原始输入或内部诊断，
// 不输出到视图、日志或存储。未识别的响应保留按 HTTP 状态和接口区分的提示。
const publicMessages = new Set([
  '账号或密码错误', '登录信息无效，请检查账号或注册', '账号状态已变更，请重新登录',
  '验证码错误或已失效，请重新获取', '验证码已过期，请重新获取', '验证信息无效或账号不可用',
  '操作过于频繁，请稍后再试', '验证码服务尚未开放，请联系平台管理员', '该验证码通道尚未启用',
  '验证码暂未送达，请稍后重新获取', '账号验证服务尚未配置，请联系管理员',
  '请设置至少 10 位、非纯数字且含至少 4 种不同字符的密码', '请阅读并同意用户协议和隐私政策',
  '该登录方式已绑定，请直接登录或使用找回密码', '当前仅开放邀请注册，请填写邀请令牌',
  '邀请无效或已使用', '账号状态已更新，请重新验证', '请使用退出本机',
  '资料已更新，请刷新后重试', '资源不存在或不可访问', '记忆已删除', '会话已删除'
])

function responseFailure(status, path, problem, body) {
  const { code, message } = problem || {}
  // 事项和行动接口用 error.message 解释校验、权限和版本错误。只接收短文本业务提示，
  // 不转发服务器异常、结构化诊断或登录接口可能回显的表单内容。
  if (['/matters', '/actions', '/lessons', '/metrics', '/intelligence/tasks', '/dashboard'].some(root => path.startsWith(root)) &&
      [400, 403, 404, 409, 422].includes(status) &&
      typeof message === 'string' && message.trim() && message.length <= 500) {
    return new Failure(message.trim())
  }
  if (status === 409 && code === 'DEVICE_LIMIT') {
    const safe = typeof message === 'string' && /^已达到 \d+ 台登录设备上限，请先在已登录设备中退出一台，再重新登录。$/.test(message)
    const error = new Failure(safe ? message : '已达登录设备上限，请先在旧设备退出，再登录。')
    // 验证码在设备准入检查之前已被独立事务消费。只清除这次验证码登录的输入，
    // 不自动发码或下线设备，密码登录及原用户名登录不需要重新收码。
    if (path === '/auth/contact-login' && body && body.code) {
      error.codeConsumed = true
      error.message += '本次验证码已使用，请在旧设备退出后重新获取验证码。'
    }
    return error
  }
  if (publicMessages.has(message)) return new Failure(message)
  return new Failure(fallbackMessage(status, path))
}

function fallbackMessage(status, path) {
  if (status === 429) return '操作过于频繁，请稍后再试。'
  if (status === 503 && path === '/auth/codes') return '验证码通道未开放或发送失败，请稍后再试。'
  if (status >= 500) return '服务暂不可用，请稍后核对结果。'
  if (status === 404) return '内容不存在、已失效或服务尚未开放。'
  if (status === 409 && path === '/profile') return '资料已变更，请重新读取后编辑。'
  if (path === '/auth/register' && status === 403) return '当前仅开放邀请注册，请填写企业邀请令牌。'
  if (path === '/auth/register') return '注册未完成，请检查验证码、密码和邀请是否有效。'
  if (path === '/auth/contacts' && [400, 403, 409].includes(status)) return '请核对当前密码、验证码和绑定状态。'
  if (status === 403) return '当前账号没有操作权限，请检查授权。'
  if ([400, 401, 422].includes(status)) {
    if (path === '/auth/login' || path === '/auth/contact-login') return '登录失败，请核对账号、密码或验证码。'
    if (path === '/auth/reset-password') return '重置未完成，请核对验证码和新密码。'
    if (path === '/profile') return '请检查资料格式，昵称最多 20 个可见字符。'
    return '请求未完成，请核对填写内容。'
  }
  return '请求未完成，请刷新核对。'
}

function request(url, method, body, access) {
  return new Promise((resolve, reject) => {
    const header = { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }
    if (access) header.Authorization = 'Bearer ' + access
    wx.request({
      url, method, header, timeout: 15000, enableCache: false,
      ...(body === undefined ? {} : { data: body }),
      success: resolve,
      fail: () => {
        // 没有收到响应时才标注网络失败，便于行动页区分超时与已收到但无法核实的回执。
        const error = new Failure('未能连接服务，请检查网络。提交过的操作请先核对结果。')
        error.network = true
        reject(error)
      }
    })
  })
}

// 与发码频控共用同一份地址规范化。编辑中允许空字符串，完整格式只在发送前校验。
function normalizedTarget(channel, raw) {
  const value = (raw || '').trim()
  return channel === 'phone' ? value.replace(/^\+86\s*/, '') : value.toLowerCase()
}

function contact(channel, raw) {
  check(channel === 'phone' || channel === 'email', '请选择手机号或邮箱。')
  const target = normalizedTarget(channel, raw)
  if (channel === 'phone') {
    check(/^1[3-9]\d{9}$/.test(target), '请输入 11 位手机号，可带 +86。')
  } else {
    check(/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(target), '请输入有效邮箱。')
  }
  return { channel, target }
}

// 对齐后端 isdecimal() 的 Unicode 十进制数字语义。旧引擎缺少属性转义时仍可加载登录页，
// 先拦截 ASCII 与全角纯数字，其余由服务端最终校验。
let decimalOnly
try {
  decimalOnly = new RegExp('^\\p{Decimal_Number}+$', 'u')
} catch (_) {
  decimalOnly = /^[0-9０-９]+$/
}

function accountRequest(action, channel, form) {
  const legacy = action === 'legacy'
  const body = legacy ? { username: form.target || '' } : contact(channel, form.target)
  if (legacy) check(body.username.length >= 3 && body.username.length <= 100, '请输入原用户名。')
  if (action !== 'code') {
    const chars = Array.from(form.password || '')
    check(chars.length >= 10 && chars.length <= 256, '密码长度应为 10 至 256 位。')
    if (action === 'register' || action === 'reset') {
      // 只按去除首尾空白后的长度做最短检查，种类、纯数字判断与提交都使用原文。
      check(Array.from(form.password.trim()).length >= 10, '新密码去除首尾空白后至少需要 10 位。')
      check(!decimalOnly.test(form.password), '新密码不能全为数字。')
      check(new Set(chars).size >= 4, '新密码至少包含 4 种不同字符。')
    }
    body.password = form.password
  }
  if (!legacy && action !== 'password') {
    check(typeof form.code === 'string' && /^\d{6}$/.test(form.code), '请输入六位数字验证码。')
    body.code = form.code
  }
  if (action === 'register') {
    check(Array.isArray(form.consent) && form.consent.includes('agree'), '请先阅读并同意用户协议和隐私说明。')
    body.consent = true
    const invite = (form.invite || '').trim()
    if (invite) body.invite_token = invite
  }
  const paths = {
    legacy: 'login', password: 'contact-login', code: 'contact-login',
    register: 'register', reset: 'reset-password', bind: 'contacts'
  }
  check(Object.prototype.hasOwnProperty.call(paths, action))
  return { path: '/auth/' + paths[action], body }
}

// 成员联络时只需核对首尾片段。短测试编号保留原文，显示值不用于鉴权或拼装请求。
function shortId(id) {
  return id.length < 13 ? id : id.slice(0, 8) + '·' + id.slice(-4)
}

function createApi(base, expired) {
  const root = endpoint(base)
  check(root, '服务地址无效，请配置 HTTPS 基址。')
  let session = null
  let generation = 0

  function clear() {
    generation++
    session = null
  }

  // 只认当前一代会话。切号、退出或卸载后，即使旧请求成功也不能建立身份或回填正文。
  // 未携带本次 Bearer 的 400/401/429 只属于表单；不重复提交发码、写入或令牌轮换。
  async function call(path, method = 'GET', body, privateRequest = true) {
    const before = generation
    const owner = privateRequest ? session : null
    check(!privateRequest || owner, '请先登录。')
    const response = await request(root + path, method, body, owner && owner.access)
    check(before === generation && (!owner || owner === session), '会话已切换。')
    const { statusCode, data } = response
    if (statusCode === 401 && owner) {
      clear()
      expired('登录已失效，请重新登录。')
    }
    if (!(statusCode >= 200 && statusCode < 300 && data && !data.error)) {
      // 页面据状态码区分版本冲突、撤权与结果未知，不向视图传递服务端原始错误。
      const failure = responseFailure(statusCode, path, data && data.error, body)
      failure.status = statusCode
      throw failure
    }
    // 文件历史的 data 是数组，其他工作区接口仍须是对象；不能为兼容一个接口放松所有响应。
    const files = path.startsWith('/files?')
    check(data.data && typeof data.data === 'object' && Array.isArray(data.data) === files)
    // 工作区有权属字段的记录必须与本次签发的本人一致。初始化资料和设备等响应不带权属，
    // 仍以服务端鉴权为准。只核验本端使用的本人资源，不向请求拼接租户或用户筛选条件。
    if (owner) {
      const rows = files ? data.data : Array.isArray(data.data.items) ? data.data.items : [data.data]
      check(rows.every(row => row &&
        (row.owner_id === undefined || row.owner_id === owner.user) &&
        (row.tenant_id === undefined || row.tenant_id === owner.tenant)), '无法确认记录归属，请刷新核对。')
    }
    return data.data
  }

  function accept(data, before) {
    check(generation === before)
    const { access_token: access, refresh_token: refresh, user_id: user, tenant_id: tenant } = data
    check([access, refresh, user, tenant].every(value => typeof value === 'string' && /^\S+$/.test(value)),
      '登录响应缺少有效身份，请重新登录。')
    check(refresh.length >= 20 && refresh.length <= 200, '刷新令牌格式无效，请重新登录。')
    check(!session || (session.user === user && session.tenant === tenant), '刷新身份不一致，请重新登录。')
    session = { access, refresh, user, tenant, admin: data.role === 'admin' }
    generation++
  }

  return {
    async releaseNotes() {
      // 日志是公开内容，不依赖登录会话；直接读取服务端当前版本。
      const { statusCode, data } = await request(root + '/releases/notes/wechat', 'GET', undefined, null)
      check(statusCode === 200 && Array.isArray(data), '更新日志暂不可用，请稍后重试。')
      return data
    },
    clear,
    get: path => call(path),
    readyFiles(offset) {
      check(Number.isSafeInteger(offset) && offset >= 0)
      return call('/files?kind=ready&offset=' + offset + '&limit=20')
    },
    // 二进制不走 JSON 解包。只允许本服务已验权的行动版本路径；Bearer 不进入地址、
    // 页面或存储。下载结果即使是 404 也可能带有临时文件，所有失败与旧会话均要释放。
    async downloadEvidence(id, version) {
      check(session && typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id) &&
        Number.isSafeInteger(version) && version > 0)
      const before = generation
      const owner = session
      const result = await new Promise((resolve, reject) => wx.downloadFile({
        url: root + '/actions/' + id + '/evidence/' + version,
        header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
        timeout: 30000, success: resolve, fail: () => reject(new Failure('附件下载失败，请稍后重试。'))
      }))
      const { statusCode, tempFilePath } = result
      if (before === generation && session === owner && statusCode === 200 && tempFilePath) return tempFilePath
      removeEvidence(tempFilePath)
      check(before === generation && owner === session, '会话已切换。')
      if (statusCode === 401) {
        clear()
        expired('登录已失效，请重新登录。')
      }
      const error = new Failure([403, 404].includes(statusCode)
        ? '附件不可用、已删除或没有查看权限。' : '附件下载失败，请稍后重试。')
      error.status = statusCode
      throw error
    },
    // 是否可处理仍以服务端的当前授权为准。仅在会话内比对指定人员，不把登录凭据交给视图。
    isSelf: id => !!session && session.user === id,
    // 角色只用于隐藏不适用的入口。部门名单、审核和综合复盘均由服务端逐次核权。
    isAdmin: () => !!session && session.admin,
    // 从本次签发的 user_id 即时生成，不额外查资料，不向页面公开完整身份或令牌。
    myMemberNumber: () => session ? shortId(session.user) : '',
    // 派发与推进分开构造路径。写入只发一次，网络失败由页面保留原请求键供本人核对。
    createAction: body => call('/actions', 'POST', body),
    actionEvent(id, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      return call('/actions/' + id + '/events', 'POST', body)
    },
    // 复盘只允许读取、保存和两种独立的终结操作。调用方不能传入任意路径或指定记忆归属。
    actionReview(id, operation, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      check(['read', 'save', 'confirm', 'dismiss'].includes(operation))
      const path = '/actions/' + id + '/review'
      if (operation === 'read') return call(path)
      return call(operation === 'save' ? path : path + '/' + operation, 'POST', body)
    },
    // 企业指标只使用当前会话，不允许传入租户、操作者或任意后缀。分析只读，
    // 与保存、生成事项的确认和幂等键分开处理；管理员资格以服务端每次核验为准。
    metricRequest(id, operation, body) {
      check(session && session.admin, '仅企业管理员可管理指标。')
      if (operation === 'create') return call('/metrics', 'POST', body)
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      check(['update', 'analysis', 'matter'].includes(operation))
      return call('/metrics/' + id + (operation === 'update' ? '' : '/' + operation), 'POST', body)
    },
    evaluateMatter(id, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      return call('/matters/' + id + '/summary', 'POST', body)
    },
    submitLesson: body => call('/lessons', 'POST', body),
    processLesson(id, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id) && id !== 'departments')
      return call('/lessons/' + id, 'POST', body)
    },
    assignDepartment: body => call('/lessons/departments', 'POST', body),
    decideMatter(id, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      return call('/matters/' + id + '/decide', 'POST', body)
    },
    async legal(kind) {
      check(kind === 'terms' || kind === 'privacy')
      const data = await call('/settings/legal/' + kind, 'GET', undefined, false)
      check(typeof data.content === 'string' && data.content.trim())
      return data.content
    },
    async sendCode(channel, target, purpose) {
      check(['register', 'login', 'reset', 'bind'].includes(purpose))
      const body = { ...contact(channel, target), purpose }
      const data = await call('/auth/codes', 'POST', body, purpose === 'bind')
      check(data.sent === true && Number.isInteger(data.retry_after) && data.retry_after > 0 &&
        Number.isInteger(data.expires_in) && data.expires_in > 0, '未确认验证码已发出，请稍后核对。')
      return { wait: data.retry_after, expires: data.expires_in }
    },
    async submit(action, channel, form) {
      const before = generation
      const { path, body } = accountRequest(action, channel, form)
      if (action !== 'bind' && action !== 'reset') {
        try {
          body.device_id = await deviceId()
          body.device_name = '微信小程序'
        } catch (_) {
          throw new Failure('无法安全生成或保存设备标识，请更新微信并检查本机存储后重试。')
        }
        check(before === generation && !session)
      }
      const data = await call(path, 'POST', body, action === 'bind')
      if (action === 'bind') return data
      if (action === 'reset') {
        check(data.reset === true, '未确认重置结果，请核对后再登录。')
        clear()
        return
      }
      accept(data, before)
    },
    async saveProfile(body) {
      return call('/profile', 'PUT', body)
    },
    async devices() {
      const data = await call('/auth/devices')
      check(Number.isInteger(data.limit) && data.limit >= 0 && Array.isArray(data.items))
      const items = data.items.map(item => {
        check(item && typeof item.id === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(item.id) &&
          typeof item.current === 'boolean' && typeof item.device_name === 'string' &&
          typeof item.last_active === 'string' && Number.isFinite(Date.parse(item.last_active)))
        return { id: item.id, name: item.device_name || '未命名设备', current: item.current, last: item.last_active }
      })
      return { items, limit: data.limit }
    },
    async revoke(device) {
      // 仅允许撤销刚从本人设备清单选择的非当前会话；本机退出走单独的授权入口。
      check(device && device.current === false && /^[a-zA-Z0-9_-]{1,128}$/.test(device.id))
      const result = await call('/auth/devices/' + device.id + '/revoke', 'POST')
      check(result.logged_out === true, '未能确认设备退出，请刷新核对。')
    },
    // 前台恢复时由页面串行发起一次轮换。失败后销毁本地凭据，不能重用可能已作废的旧令牌。
    async refresh() {
      // 已发送的读取可能在轮换提交后、刷新响应抵达前收到旧令牌的 401，提前隔离这一批响应。
      const before = ++generation
      try {
        check(session)
        const data = await call('/auth/refresh', 'POST', { refresh_token: session.refresh }, false)
        accept(data, before)
      } catch (error) {
        if (generation === before) {
          clear()
          expired('无法确认当前登录，请重新登录。')
        }
        throw error
      }
    },
    async logout(all) {
      // 先断开本地身份，远端撤销只使用退出瞬间的凭据。失败也不恢复身份或改调全设备退出。
      check(session)
      const pending = request(root + (all ? '/auth/logout' : '/auth/logout-current'), 'POST', undefined, session.access)
      clear()
      const { statusCode, data } = await pending
      check(statusCode >= 200 && statusCode < 300 && data && !data.error && data.data && data.data.logged_out === true)
    }
  }
}

// 只传入 downloadFile 返回的临时路径，从不以服务端文件名拼接本机路径。
// 微信可能已回收临时文件，删除失败不应阻止退出或切换账号。
function removeEvidence(filePath) {
  if (filePath) wx.getFileSystemManager().unlink({ filePath, fail() {} })
}

module.exports = { createApi, check, errorText, normalizedTarget, shortId, removeEvidence }
