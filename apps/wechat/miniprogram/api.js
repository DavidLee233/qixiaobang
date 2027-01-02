// 微信端唯一的 HTTP 出口。只接受安装包内的服务地址，API 路径由本地用例组成。
// 登录、注册、找回、公开协议与刷新都不用 Bearer。身份只在这个页面实例的闭包中存活。
const { deviceId, randomHex } = require('./device')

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
  // 只有查询指定会议版本明确返回“尚无候选”时才允许页面展示创建入口。
  // 会议被删除、路由缺失等普通 404 不得解释为尚未授权，不透传任意服务端错误。
  if (status === 404 && code === 'candidate_not_found' &&
      /^\/meetings\/[a-zA-Z0-9_-]{1,36}\/memory-candidates\?version=[1-9]\d*$/.test(path)) {
    return Object.assign(new Failure('本次会议还没有记忆候选。'), { code })
  }
  if (path.startsWith('/company/capabilities/')) {
    if (status === 403) return new Failure('企业授权管理权限已变化，请返回成员目录。')
    if (status === 409) return new Failure('企业设置或版本已变化，请刷新后核对。')
    if (status === 422) return new Failure('请核对所选版本是否已发布或已批准。')
  }
  if (status === 405 && path.startsWith('/knowledge-documents/')) {
    return new Failure('当前服务尚不支持这项知识库操作，未保存，请联系管理员升级服务。')
  }
  if (path.startsWith('/document-ocr-jobs') || (path === '/document-previews' && body && body.mode === 'ocr')) {
    if (code === 'ocr_route_changed') return new Failure('接收方或配置已变更，请刷新并重新授权。无法续作时可取消旧草稿。')
    if (code === 'ocr_authorization_required') return new Failure('请核对接收方并重新确认识别方式。')
    if (status === 422) return new Failure('无法识别，请检查扫描件的页数、清晰度及格式。')
    if (status === 503) return new Failure('识别服务暂不可用，请稍后再试。')
    if (code === 'ocr_user_limit') return new Failure('识别草稿已达上限，请先清理已有任务。')
  }
  if (path === '/document-previews' || path === '/document-previews/import') {
    if (status === 422) return new Failure('无法完整解析或入库，请核对文档格式、编码、大小和标题。')
    if (status === 409 && code === 'document_already_imported') return new Failure('该范围已有入库记录，请到知识库核对原材料。')
    if (status === 409) return new Failure('文件或预览已变化，请重新预览并确认。')
  }
  if (path === '/commerce/expansions' && status === 409 && code === 'INSUFFICIENT_POINTS') {
    return Object.assign(new Failure('帮豆余额不足，请刷新余额后再兑换。'), { code })
  }
  if (path === '/files/uploads' && code === 'INSUFFICIENT_STORAGE') {
    const failure = new Failure('可用容量不足，请先清理文件或扩容，再重新上传。')
    failure.capacity = true
    return failure
  }
  if (path === '/settings/account-deletion' && status === 403) return new Failure('请确认账号密码。')
  if (path === '/settings/account-deletion' && status === 409) return new Failure('请先转交企业管理员身份。')
  if (path.startsWith('/settings/') && code === 'account_deleting') return new Failure('账号正在注销。')
  if (path === '/settings/consent' && status === 409) return new Failure('授权或协议已变更，请刷新并重新阅读。')
  if (path === '/settings/feedback' && status === 403) return new Failure('请核对权限，已撤回同意时请先到设置重新授权。')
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
  if (path === '/auth/invitations/accept') return '邀请注册未完成，请核对用户名、密码和邀请令牌。'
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

function request(url, method, body, access, key) {
  return new Promise((resolve, reject) => {
    const header = { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }
    if (access) header.Authorization = 'Bearer ' + access
    if (body instanceof ArrayBuffer) header['Content-Type'] = 'application/octet-stream'
    if (key) header['Idempotency-Key'] = key
    wx.request({
      url, method, header, timeout: 15000, enableCache: false,
      ...(body === undefined ? {} : { data: body }),
      success: resolve,
      fail: detail => {
        // 没有收到响应时才标注网络失败，便于行动页区分超时与已收到但无法核实的回执。
        const error = new Failure('未能连接服务，请检查网络。提交过的操作请先核对结果。')
        error.timeout = !!(detail && /timeout/i.test(detail.errMsg))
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
  // 邀请直注沿用用户名登录凭据；Accept 严禁附加渠道、验证码、角色或 consent。
  // 仅在本地确认协议后提交，手机/邮箱携邀请仍走原注册接口。
  const invited = action === 'invite'
  const legacy = action === 'legacy'
  const body = invited ? { username: (form.target || '').trim() } :
    legacy ? { username: form.target || '' } : contact(channel, form.target)
  if (invited) {
    const length = Array.from(body.username).length
    check(length >= 3 && length <= 100, '用户名应为 3 至 100 个字符。')
  }
  if (legacy) {
    const length = Array.from(body.username).length
    check(length >= 3 && length <= 100, '请输入原用户名。')
  }
  if (action !== 'code') {
    const chars = Array.from(form.password || '')
    check(chars.length >= 10 && chars.length <= 256, '密码长度应为 10 至 256 位。')
    if (invited || action === 'register' || action === 'reset') {
      // 只按去除首尾空白后的长度做最短检查，种类、纯数字判断与提交都使用原文。
      check(Array.from(form.password.trim()).length >= 10, '新密码去除首尾空白后至少需要 10 位。')
      check(!decimalOnly.test(form.password), '新密码不能全为数字。')
      check(new Set(chars).size >= 4, '新密码至少包含 4 种不同字符。')
    }
    body.password = form.password
  }
  if (!legacy && !invited && action !== 'password') {
    check(typeof form.code === 'string' && /^\d{6}$/.test(form.code), '请输入六位数字验证码。')
    body.code = form.code
  }
  if (invited || action === 'register') {
    check(Array.isArray(form.consent) && form.consent.includes('agree'), '请先阅读并同意用户协议和隐私说明。')
    if (!invited) body.consent = true
    const invite = (form.invite || '').trim()
    if (invited || invite) check(/^\S{20,200}$/.test(invite), '请填写 20 至 200 位企业邀请令牌。')
    if (invite) body.invite_token = invite
  }
  const paths = {
    legacy: 'login', invite: 'invitations/accept', password: 'contact-login', code: 'contact-login',
    register: 'register', reset: 'reset-password', bind: 'contacts'
  }
  check(Object.prototype.hasOwnProperty.call(paths, action))
  return { path: '/auth/' + paths[action], body }
}

// 成员联络时只需核对首尾片段。短测试编号保留原文，显示值不用于鉴权或拼装请求。
function shortId(id) {
  return id.length < 13 ? id : id.slice(0, 8) + '·' + id.slice(-4)
}

// 建会后只能按任务及原序号验源，任何失败都不能退回单个文件。建会前的文件下载
// 没有 HEAD，改读同一企业、本人名下的上传状态；两种探测都不取音频正文。
function meetingPath(fileId, taskId, index, probe) {
  const valid = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id)
  check((taskId === '' ? valid(fileId) : valid(taskId)) &&
    Number.isInteger(index) && index >= 0 && index < 24)
  if (taskId) return '/tasks/' + taskId + '/audio?segment_index=' + index
  return '/files/' + fileId + (probe ? '/upload' : '/download')
}

// 下载回执和释放播放器各自验证目录。即使旧实例保存了异常路径，也不触碰用户草稿。
function isMeetingTemp(path) {
  return typeof path === 'string' && /^(?:wxfile:\/\/tmp[\/_-]|https?:\/\/tmp\/)/.test(path) &&
    !path.includes('..') && !/[\\%?#]/.test(path)
}

function removeMeetingTemp(path) {
  if (!isMeetingTemp(path)) return
  try { removeEvidence(path) } catch (_) { /* 原生文件管理器退出时也要允许清空播放状态。 */ }
}

function createApi(base, expired) {
  const root = endpoint(base)
  check(root, '服务地址无效，请配置 HTTPS 基址。')
  let session = null
  let generation = 0
  // 仅在当前登录的内存中保留技术枚举和数字，不记录路径、请求体或原始报错。
  let events = []
  let ownReferral = null

  function clear() {
    generation++
    session = null
    events = []
    ownReferral = null
  }

  function audioFailure(status) {
    // 调用方先核对播放实例和登录代次，取消后的旧 401 无权清空当前会话。
    if (status === 401) {
      clear()
      expired('登录已失效，请重新登录。')
    }
    throw new Failure([403, 404, 409, 410].includes(status)
      ? '原音已失效或无权回听，请刷新核对。' : '无法确认原音访问权限，请检查网络后重试。')
  }

  // 只认当前一代会话。切号、退出或卸载后，即使旧请求成功也不能建立身份或回填正文。
  // 未携带本次 Bearer 的 400/401/429 只属于表单；不重复提交发码、写入或令牌轮换。
  async function call(path, method = 'GET', body, privateRequest = true, key) {
    const before = generation
    const owner = privateRequest ? session : null
    check(!privateRequest || owner, '请先登录。')
    const started = Date.now()
    const record = entry => {
      if (owner && owner === session && generation === before && !path.startsWith('/settings/diagnostics')) {
        events = events.slice(-19).concat({ ...entry, duration_ms: Math.min(3600000, Math.max(0, Date.now() - started)) })
      }
    }
    let response
    try {
      response = await request(root + path, method, body, owner && owner.access, key)
    } catch (error) {
      if (error.timeout) record({ event: 'network_timeout' })
      else if (path.startsWith('/files/uploads')) record({ event: 'upload_failed' })
      throw error
    }
    check(before === generation && (!owner || owner === session), '会话已切换。')
    const { statusCode, data } = response
    if (statusCode === 401 && owner) {
      clear()
      expired('登录已失效，请重新登录。')
    }
    if (!(statusCode >= 200 && statusCode < 300 && data && !data.error)) {
      // 页面据状态码区分版本冲突、撤权与结果未知，不向视图传递服务端原始错误。
      const failure = responseFailure(statusCode, path, data && data.error, body)
      if (Number.isInteger(statusCode) && statusCode >= 400 && statusCode <= 599) {
        record({ event: 'http_error', status_code: statusCode })
      }
      failure.status = statusCode
      throw failure
    }
    // 知识检索直接返回片段数组，文档分页仍返回对象。
    const search = method === 'POST' && path === '/knowledge-documents/search'
    // 提取和语义检索按阶段返回用量数组；候选分页、单次任务与问答主用量仍要求对象包络。
    const memoryUsage = method === 'GET' && (
      /^\/tasks\/[a-zA-Z0-9_-]{1,36}\/usage$/.test(path) ||
      /^\/memory-candidates\/[a-zA-Z0-9_-]{1,36}\/model-extraction\/usage$/.test(path) ||
      /^\/chat-runs\/[a-zA-Z0-9_-]{1,36}\/memory-usage$/.test(path))
    const catalog = method === 'GET' && (path === '/commerce/products' ||
      /^\/commerce\/entitlement-plans\?offset=(0|[1-9]\d*)&limit=9$/.test(path))
    const list = search || memoryUsage || catalog || /^\/(files|commerce\/(ledger|orders|subscriptions|batches))\?/.test(path)
    const routingList = method === 'GET' && path === '/admin/models/task-routing'
    check(data.data && typeof data.data === 'object' && Array.isArray(data.data) === (list || routingList))
    // 仅后台核账的固定路径允许跨企业回执。先丢弃用户、企业、正文等字段再交给页面；
    // 本人任务、企业业务及其他管理接口一律沿用原有权属校验。
    if ((method === 'GET' && /^\/admin\/(chat|task)-usage(\?offset=\d+&limit=20|\/resolutions\?offset=\d+&limit=20|\/[a-zA-Z0-9_-]{1,36})$/.test(path)) ||
        (method === 'POST' && key && /^\/admin\/(chat|task)-usage\/[a-zA-Z0-9_-]{1,36}\/resolve$/.test(path))) {
      const keys = ['id', 'run_id', 'charge_id', 'stage', 'version', 'version_before', 'version_after', 'unit',
        'state', 'status', 'quota_day', 'reserved_points', 'charged_points', 'released_points', 'waived_points',
        'units_per_point', 'tokens_per_point', 'action', 'audio_ms', 'request_count', 'input_tokens', 'output_tokens']
      const safe = row => {
        const dto = {}
        for (const k of keys) if (typeof row[k] === 'string' || Number.isSafeInteger(row[k])) dto[k] = row[k]
        return dto
      }
      const result = data.data
      return path.includes('?') ? { items: result.items.map(safe), offset: result.offset, limit: result.limit } : safe(result)
    }
    // 工作区有权属字段的记录必须与本次签发的本人一致。初始化资料和设备等响应不带权属，
    // 仍以服务端鉴权为准。只核验本端使用的本人资源，不向请求拼接租户或用户筛选条件。
    if (owner) {
      // 企业档案是单条记录，始终校验顶层权属，不能被额外的 items 空数组绕过。
      // 企业知识由服务端按租户筛选，owner_id 为空。成员可查阅，只有管理员能写；
      // 检索片段没有 scope，其他响应必须明确声明 company。私有材料仍仅限本人。
      const company = /^\/company(?:\/draft(?:\/steps\/[1-4])?|\/publish)?$/.test(path)
      const library = method === 'GET' && path.startsWith('/knowledge-documents?')
      const single = /^\/knowledge-documents\/[a-zA-Z0-9_-]{1,36}$/.test(path) &&
        path === '/knowledge-documents/' + data.data.id
      const sharedKnowledge = row => {
        if (row.owner_id !== '') return false
        if (search) return row.kind === 'knowledge' && row.scope === undefined
        if (row.scope !== 'company') return false
        if (library) return row !== data.data
        if (row !== data.data) return false
        if (single && method === 'GET') return true
        if (!owner.admin) return false
        if (single && method === 'PUT') return true
        if (method !== 'POST') return false
        if (path === '/knowledge-documents/' + row.id + '/deactivate') return true
        return body && body.scope === 'company' && row.author_id === owner.user &&
          (path === '/knowledge-documents' || path === '/document-previews/import' ||
            /^\/document-ocr-jobs\/[a-zA-Z0-9_-]{1,36}\/import$/.test(path))
      }
      const rows = list ? data.data : !company && Array.isArray(data.data.items) ? [data.data, ...data.data.items] : [data.data]
      check(rows.every(row => row &&
        (company ? (row.version === 0 && row.owner_id === undefined) ||
          (row.owner_id === '' && row.tenant_id === owner.tenant) :
          row.owner_id === undefined || row.owner_id === owner.user || sharedKnowledge(row)) &&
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
    if (!session) events = [{ event: 'app_start' }]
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
    operationKey: randomHex,
    // 本机会议草稿需要稳定的全量双身份，不能用页面显示的截短成员号或会轮换的凭据。
    meetingScope() {
      check(session)
      return [root, session.tenant, session.user]
    },
    // 页面只持有代次，连同 API 实例一起核对；同一用户重新登录也不能续用旧播放。
    meetingGeneration: () => session && generation,
    // 普通文件下载不借用原音或凭证权限。仅接受当前会话签发的临时路径；
    // 点击取消立即释放等待者，即使宿主稍后才返回文件也要回收，不能交给新会话。
    async downloadReady(id, job) {
      const owner = session
      check(owner && job.current() && /^[a-zA-Z0-9_-]{1,36}$/.test(id))
      const result = await new Promise(resolve => {
        let closed = false
        const settle = response => {
          if (closed) return removeMeetingTemp(response.tempFilePath)
          closed = true
          resolve(response)
        }
        const task = wx.downloadFile({ url: root + '/files/' + id + '/download', timeout: 60000,
          header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
          success: settle, fail: r => settle({ tempFilePath: r && r.tempFilePath }) })
        job.abort = () => {
          settle({})
          if (task && task.abort) task.abort()
        }
      })
      job.abort = null
      const { statusCode, tempFilePath } = result
      const active = session === owner && job.current()
      if (active && statusCode === 200 && isMeetingTemp(tempFilePath)) return tempFilePath
      removeMeetingTemp(tempFilePath)
      if (active && statusCode === 401) {
        clear()
        expired('登录已失效，请重新登录。')
      }
      check(false, [403, 404, 409, 410].includes(statusCode) ?
        '文件已失效或无权下载，请刷新核对。' : '文件下载未完成，请稍后再试。')
    },
    async authorizeMeetingAudio({ fileId, taskId, index, size }, pending) {
      const path = meetingPath(fileId, taskId, index, true)
      const owner = session
      check(owner && pending.current(), '回听已取消。')
      // HEAD 成功没有 JSON 包络，不能交给通用 call。取消时先结算等待者，
      // 即使宿主 abort 不回调，恢复操作也不会一直挂起或接收迟到的授权。
      const result = await new Promise(resolve => {
        const task = wx.request({
          url: root + path, method: taskId ? 'HEAD' : 'GET', timeout: 5000, enableCache: false,
          header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
          success: resolve, fail: () => resolve({})
        })
        pending.cancelCheck = () => {
          resolve({})
          if (task && task.abort) task.abort()
        }
      })
      pending.cancelCheck = null
      check(session === owner && pending.current(), '回听已取消。')
      if (result.statusCode !== 200) audioFailure(result.statusCode)
      if (taskId) return
      const body = result.data
      const file = body && !body.error && body.data
      check(file && file.id === fileId && file.state === 'ready' &&
        file.size_bytes === size && file.received_bytes === size &&
        (file.owner_id === undefined || file.owner_id === owner.user) &&
        (file.tenant_id === undefined || file.tenant_id === owner.tenant),
        '原音已变化或无权回听，请刷新核对。')
    },
    // 只接受已确认分段的编号。建会后按任务有序来源重新验权，拒绝时禁止降级为文件下载。
    // 登录凭据仅放请求头；客户端取消、后台或换号时，迟到的响应只能清理自己的临时文件。
    async meetingAudio(fileId, taskId, index, pending) {
      const path = meetingPath(fileId, taskId, index, false)
      check(session && pending.current(), '回听已取消。')
      const owner = session
      const result = await new Promise(resolve => {
        pending.download = wx.downloadFile({ url: root + path, timeout: 30000,
          header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
          success: resolve, fail: () => resolve({}) })
      })
      pending.download = null
      const { statusCode, tempFilePath } = result
      const active = session === owner && pending.current()
      if (active && statusCode === 200 && isMeetingTemp(tempFilePath)) return tempFilePath
      removeMeetingTemp(tempFilePath)
      check(active, '回听已取消。')
      audioFailure(statusCode)
    },
    diagnosticEntries: () => events.map(entry => ({ ...entry })),
    // 本人推荐码在同一次登录中不可改变，尤其不能把绑定后的异常回读当成另一个人的码。
    confirmReferral(code) {
      check(session && (!ownReferral || ownReferral === code), '推荐码与当前账号不一致，请重新登录核对。')
      ownReferral = code
    },
    shareAddress(path) {
      check(/^\/api\/v1\/public\/(?:meeting-|report-)?shares\/[A-Za-z0-9_-]{43}$/.test(path))
      return root.slice(0, -7) + path
    },
    business(path, method, body, key) {
      check(/^\/[a-z]/.test(path) && !path.includes('..') && !path.includes('\\'))
      return call(path, method, body, true, key)
    },
    // 关注方向只读授权状态，不改总开关、不触发扫描。删除版本位于查询串；
    // 候选仅提交本人确认的决定，不能把会话、关键词或身份拼回审核请求。
    watchRequest(action, id, version, text, enabled) {
      const path = '/intelligence/topics'
      if (action === 'add') return call(path, 'POST', { text, enabled: true })
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id) &&
        Number.isSafeInteger(version) && version > 0)
      if (action === 'delete') return call(path + '/' + id + '?version=' + version, 'DELETE')
      if (action === 'update') return call(path + '/' + id, 'PUT', { version, text, enabled })
      check(action === 'accept' || action === 'dismiss')
      return call('/intelligence/topic-candidates/' + id + '/review', 'POST',
        { version, decision: action, confirmed: true })
    },
    readyFiles(offset) {
      check(Number.isSafeInteger(offset) && offset >= 0)
      return call('/files?kind=ready&offset=' + offset + '&limit=20')
    },
    canDownloadMeetingPdf: () => typeof wx.downloadFile === 'function',
    // 会议 PDF 只下载本人确认过的投影。摘要、版本和逐字稿选择缺一不可；
    // 旧登录的失败回执不能注销新会话，连错误响应产生的临时文件也要清理。
    async downloadMeetingPdf({ id, version, digest, include }, job) {
      check(session && typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id) &&
        Number.isSafeInteger(version) && version > 0 && typeof digest === 'string' &&
        /^[a-f0-9]{64}$/.test(digest) && typeof include === 'boolean')
      const before = generation
      const owner = session
      let mime
      let oversized = false
      const readType = r => {
        const headers = r.header || {}
        const key = Object.keys(headers).find(k => k.toLowerCase() === 'content-type')
        if (key) mime = String(headers[key]).split(';')[0].trim().toLowerCase()
      }
      const result = await new Promise(resolve => {
        job.download = wx.downloadFile({
          url: root + '/meetings/' + id + '/export.pdf?version=' + version +
            '&digest=' + digest + '&include_transcript=' + include,
          header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
          timeout: 30000, success: resolve, fail: r => resolve({ tempFilePath: r && r.tempFilePath })
        })
        const task = job.download
        if (task && task.onHeadersReceived) task.onHeadersReceived(readType)
        if (task && task.onProgressUpdate) task.onProgressUpdate(progress => {
          if (job.download !== task || oversized || job.cancelled) return
          if (progress.totalBytesWritten > 4194304 || progress.totalBytesExpectedToWrite > 4194304) {
            oversized = true
            task.abort()
          }
        })
      })
      job.download = null
      readType(result)
      const { statusCode, tempFilePath } = result
      const active = !job.cancelled && before === generation && owner === session
      // 部分基础库不交付响应头；文件页还会独立检查长度、PDF 头和结束标志。
      if (active && !oversized && statusCode === 200 && typeof tempFilePath === 'string' && tempFilePath &&
          (mime === undefined || mime === 'application/pdf')) return tempFilePath
      removeEvidence(tempFilePath)
      check(active, '会议导出已取消。')
      check(!oversized, '会议 PDF 超出 4 MiB，请尝试不含逐字稿的版本。')
      if (statusCode === 401) {
        clear()
        expired('登录已失效，请重新登录。')
      }
      const error = new Failure(statusCode === 422 ? '会议内容无法排版，请尝试不含逐字稿的版本。' :
        '会议 PDF 下载失败，请重新预览后重试。')
      error.status = statusCode
      throw error
    },
    // 固定报告路径与预览快照，绝不因旧版本不可读而回退到当前版。只返回当前会话的临时路径。
    async downloadReport(id, version, digest, archived, format) {
      check(session && typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id) &&
        Number.isSafeInteger(version) && version > 0 && typeof digest === 'string' &&
        /^[a-f0-9]{64}$/.test(digest) && typeof archived === 'boolean' && ['pdf', 'txt'].includes(format))
      const before = generation
      const owner = session
      const { statusCode, tempFilePath } = await new Promise((resolve, reject) => wx.downloadFile({
        url: root + '/reports/' + id + '/export.' + format + '?version=' + version +
          '&digest=' + digest + '&archived=' + archived,
        header: { Authorization: 'Bearer ' + owner.access, 'Cache-Control': 'no-store' },
        timeout: 30000, success: resolve, fail: () => reject(new Failure('报告下载失败，请稍后重试。'))
      }))
      if (before === generation && owner === session && statusCode === 200 && tempFilePath) return tempFilePath
      removeEvidence(tempFilePath)
      check(before === generation && owner === session, '会话已切换。')
      if (statusCode === 401) {
        clear()
        expired('登录已失效，请重新登录。')
      }
      const error = new Failure('无法导出该版本，请刷新或尝试其他格式。')
      error.status = statusCode
      throw error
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
    // 作者只能保存、提交或撤回。操作路径由客户端固定，身份及当前权限由后端逐次校验。
    writeMatter(operation, id, body) {
      if (operation === 'create') return call('/matters', 'POST', body)
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]{1,36}$/.test(id))
      if (operation === 'edit') return call('/matters/' + id, 'PUT', body)
      check(operation === 'submit' || operation === 'withdraw')
      return call('/matters/' + id + '/' + operation, 'POST', body)
    },
    decideMatter(id, body) {
      check(typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id))
      return call('/matters/' + id + '/decide', 'POST', body)
    },
    async legalDocument(kind) {
      check(kind === 'terms' || kind === 'privacy')
      const data = await call('/settings/legal/' + kind, 'GET', undefined, false)
      check(typeof data.content === 'string' && data.content.trim())
      return data
    },
    async legal(kind) {
      return (await this.legalDocument(kind)).content
    },
    // 设置写入只允许本人会话和明确的业务字段，不透传表单中的身份、状态或审批字段。
    acceptConsent: (version, legalVersion) => call('/settings/consent', 'PUT', { version, legal_version: legalVersion }),
    withdrawConsent: () => call('/settings/consent/withdraw', 'POST'),
    requestDeletion: password => call('/settings/account-deletion', 'POST', { confirmation_password: password }),
    sendFeedback: (content, contact) => call('/settings/feedback', 'POST', contact ? { content, contact } : { content }),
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

module.exports = { createApi, check, errorText, normalizedTarget, shortId, removeEvidence, removeMeetingTemp,
  isPrivateTemp: isMeetingTemp }
