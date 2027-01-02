// 同一服务、企业、成员只保留一组正在整理的长会议。路径由登录身份和本地序号生成，
// 不接受清单提供的路径，不保存令牌、联系方式或整份 API 返回值。每段不可变。
const { valid, check } = require('./op-guard')
const maxParts = 24
const journal = /^v([1-9]\d{0,8})\.json$/
const audio = /^s([1-9]|1\d|2[0-4])\.wav$/
const broken = '本机录音清单异常，请核对后删除本机草稿。'
const full = '本机录音保存失败，请检查剩余空间。已保存的分段仍可恢复。'
const changed = '本机草稿已变化，请刷新核对。'
const token = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const encode = value => Array.from(value, c => c.codePointAt(0).toString(36)).join('-')
const partPath = (store, index) => store.path + '/s' + (index + 1) + '.wav'

// 页面版本不能代表登录代次：回前台轮换凭据时可能保留原录音对象。
// 本机清单可以按本人目录恢复，导入、上传和建会的许可只属于确认时的会话。
function sessionGuard(page) {
  const { api } = page
  const generation = api.meetingGeneration()
  return () => !!generation && page.api === api && api.meetingGeneration() === generation
}

// 录音、回听共用有界头检查，拒绝平台降级或下载错误页。完整帧与时长由后端再校验。
function wavHeader(bytes, size, verifiedTask = false) {
  if (!(bytes instanceof ArrayBuffer) || bytes.byteLength !== 44) return false
  const v = new DataView(bytes)
  return v.getUint32(0) === 0x52494646 && v.getUint32(4, true) + 8 === size &&
    v.getUint32(8) === 0x57415645 && (verifiedTask || (v.getUint32(12) === 0x666d7420 &&
      v.getUint16(20, true) === 1 && v.getUint16(22, true) === 1 &&
      v.getUint32(24, true) === 16000 && v.getUint16(34, true) === 16))
}

function directory(api) {
  const scope = api.meetingScope()
  check(wx.env && wx.env.USER_DATA_PATH, '当前微信环境不支持本机分段，请改用单段录音。')
  const fs = wx.getFileSystemManager()
  // 每层仅含小写数字字母及分隔符，大小写不敏感的设备也不合并两个身份。
  const path = wx.env.USER_DATA_PATH + '/qxb-mtg-v1/' + scope.map(encode).join('/')
  let names
  try { names = fs.readdirSync(path) } catch (_) {
    fs.mkdirSync(path, true)
    names = fs.readdirSync(path)
  }
  const version = names.reduce((v, n) => journal.test(n) ? Math.max(v, Number(n.slice(1, -5))) : v, 0)
  return { fs, path, names, version, owner: JSON.stringify(scope) }
}

function validate(data, dir) {
  check(data && data.owner === dir.owner && data.version === dir.version && token(data.key) &&
    Array.isArray(data.parts) && data.parts.length > 0 && data.parts.length <= maxParts, broken)
  const ids = new Set()
  for (const p of data.parts) {
    check(p && Number.isSafeInteger(p.size) && p.size > 44 && p.size <= 10485760 &&
      Number.isSafeInteger(p.ms) && p.ms > 0 && p.ms <= 300000 && typeof p.done === 'boolean' &&
      (p.attempt === undefined || (Number.isSafeInteger(p.attempt) && p.attempt > 0)) &&
      (p.id === '' || valid(p.id)) && (!p.done || p.id) && !ids.has(p.id), broken)
    if (p.id) ids.add(p.id)
  }
  if (data.task) {
    const t = data.task
    check(data.parts.every(p => p.done) && typeof t.title === 'string' && t.title.trim() &&
      Array.from(t.title).length <= 100 && (t.id === '' || valid(t.id)), broken)
  }
}

function load(api) {
  const store = directory(api)
  const { fs, path, version, owner } = store
  const data = version ? JSON.parse(fs.readFileSync(path + '/v' + version + '.json', 'utf8')) :
    { owner, version, parts: [], key: '', task: null }
  if (version) validate(data, store)
  return { ...store, data }
}

function project(store) {
  const { data, fs } = store
  const parts = data.parts.map((p, index) => {
    let saved = false
    try { saved = fs.statSync(partPath(store, index)).size === p.size } catch (_) {}
    return { number: index + 1, seconds: Math.ceil(p.ms / 1000), done: p.done, saved, missing: !saved && !p.done }
  })
  return { parts, version: data.version, seconds: Math.ceil(data.parts.reduce((n, p) => n + p.ms, 0) / 1000),
    ready: parts.filter(p => p.done).length, missing: parts.some(p => p.missing),
    title: data.task ? data.task.title : '', created: !!(data.task && data.task.id) }
}

function restore(api) {
  if (!wx.env || !wx.env.USER_DATA_PATH) return null
  try {
    const s = load(api)
    if (s.version) return project(s)
    if (!s.names.some(n => audio.test(n) || n === 'next.tmp')) return null
  } catch (_) {}
  return { broken: true, parts: [] }
}

function assertCurrent(s) {
  const names = s.fs.readdirSync(s.path)
  const versions = names.filter(n => journal.test(n)).map(n => Number(n.slice(1, -5)))
  check(Math.max(0, ...versions) === s.version, changed)
  return names
}

// 先写临时文件，再改名提交递增版本。进程在任一写入中断，仍能读上一次完整版本。
// 上传占位、确认和任务每次只提交本地元数据；回执丢失时按同一段的固定操作号恢复。
function commit(s) {
  const names = assertCurrent(s)
  const { fs, path, data } = s
  const version = s.version + 1
  data.version = version
  validate(data, { owner: s.owner, version })
  try {
    fs.writeFileSync(path + '/next.tmp', JSON.stringify(data), 'utf8')
    fs.renameSync(path + '/next.tmp', path + '/v' + version + '.json')
  } catch (_) { check(false, full) }
  s.version = version
  for (const name of names.filter(n => journal.test(n))) {
    try { fs.unlinkSync(path + '/' + name) } catch (_) { /* 下次提交或删除时重试 */ }
  }
}

function append(s, source, size, ms) {
  assertCurrent(s)
  const index = s.data.parts.length
  check(!s.data.task && index < maxParts && Number.isInteger(ms) && ms > 0 && ms <= 300000, broken)
  const path = partPath(s, index)
  try {
    s.fs.copyFileSync(source, path)
    check(s.fs.statSync(path).size === size)
    s.data.parts.push({ ms, size, id: '', done: false })
    commit(s)
  } catch (_) {
    try { s.fs.unlinkSync(path) } catch (_) {}
    check(false, full)
  }
}

function erase(api, view) {
  const s = directory(api)
  const current = view && view.broken ? restore(api) : null
  check(view && (view.broken ? current && current.broken : view.version === s.version), changed)
  // 只清除当前作用域内由本模块生成的文件。先清音频，最后移除最新清单，失败可重试。
  const names = s.names.filter(n => audio.test(n) || n === 'next.tmp')
  names.push(...s.names.filter(n => journal.test(n)).sort((a, b) => Number(a.slice(1, -5)) - Number(b.slice(1, -5))))
  for (const n of names) s.fs.unlinkSync(s.path + '/' + n)
}

module.exports = { maxParts, load, partPath, restore, project, commit, append, erase, wavHeader, sessionGuard }
