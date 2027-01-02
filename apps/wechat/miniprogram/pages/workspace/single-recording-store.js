// 每个服务、企业、成员只有一个前台单段草稿。只从受控目录与固定文件名
// 构造路径，不采信清单中的路径。用户清除或到期时也只移除本模块的文件。
const { valid, check } = require('./op-guard')
const { wavHeader } = require('./meeting-store')
const ttl = 24 * 3600000
const journal = /^v[1-9][0-9]{0,8}\.json$/
const changed = '本机单段草稿已变化或过期，请刷新核对。'

function directory(api, root) {
  const scope = api.meetingScope()
  check(root && scope.length === 3 && scope.every(v => typeof v === 'string' && v))
  const path = root + '/qxb-single-v1/' + scope.map(v =>
    Array.from(v, c => c.codePointAt(0).toString(36)).join('-')).join('/')
  const fs = wx.getFileSystemManager()
  let names
  try { names = fs.readdirSync(path) } catch (_) {
    fs.mkdirSync(path, true)
    names = fs.readdirSync(path)
  }
  const versions = names.filter(n => journal.test(n)).map(n => Number(n.slice(1, -5))).sort((a, b) => a - b)
  return { path, fs, names, owner: JSON.stringify(scope), audio: path + '/clip.wav',
    versions, version: versions[versions.length - 1] || 0 }
}

function erase(dir) {
  // 先清音频再按版本从旧到新清清单，中断后绝不能从旧清单再次提交。
  for (const name of ['clip.wav', 'next.tmp', ...dir.versions.map(v => 'v' + v + '.json')]) {
    if (dir.names.includes(name)) dir.fs.unlinkSync(dir.path + '/' + name)
  }
}

function verify(dir, size) {
  check(Number.isSafeInteger(size) && size > 44 && size <= 9600044 && size % 2 === 0 &&
    dir.fs.statSync(dir.audio).size === size)
  const header = dir.fs.readFileSync(dir.audio, undefined, 0, 44)
  check(wavHeader(header, size))
  const data = new DataView(header)
  check(data.getUint32(36) === 0x64617461 && data.getUint32(40, true) === size - 44)
}

function load(api, root) {
  const dir = directory(api, root)
  if (!dir.version && !dir.names.includes('clip.wav') && !dir.names.includes('next.tmp')) return { dir }
  try {
    const name = dir.path + '/v' + dir.version + '.json'
    check(dir.version && dir.fs.statSync(name).size <= 4096)
    const meta = JSON.parse(dir.fs.readFileSync(name, 'utf8'))
    check(meta.owner === dir.owner && meta.version === dir.version &&
      typeof meta.key === 'string' && /^[a-f0-9]{64}$/.test(meta.key) &&
      Number.isSafeInteger(meta.at) && meta.at > 0 && meta.at <= Date.now() &&
      Number.isSafeInteger(meta.attempt) && meta.attempt >= 0 && meta.attempt <= dir.version &&
      (meta.id === '' || valid(meta.id)))
    if (Date.now() - meta.at >= ttl) {
      erase(dir)
      return { dir: directory(api, root) }
    }
    verify(dir, meta.size)
    return { dir, meta }
  } catch (_) {
    return { dir, broken: true }
  }
}

// 先写临时清单并读回，再以新文件名发布。分片上传前必须已持久化占位 ID；
// 断电时最多重用上次幂等键，不能以不确定的结果推断需要重新申请。
function commit(dir, fields) {
  const version = dir.version + 1
  check(version <= 999999999)
  const meta = { ...fields, owner: dir.owner, version }
  const serialized = JSON.stringify(meta)
  const tmp = dir.path + '/next.tmp'
  dir.fs.writeFileSync(tmp, serialized, 'utf8')
  check(dir.fs.readFileSync(tmp, 'utf8') === serialized)
  dir.fs.renameSync(tmp, dir.path + '/v' + version + '.json')
  return meta
}

function save(dir, file, key) {
  check(!dir.version && !dir.names.includes('clip.wav') && !dir.names.includes('next.tmp') &&
    typeof key === 'string' && /^[a-f0-9]{64}$/.test(key), changed)
  try {
    dir.fs.copyFileSync(file.path, dir.audio)
    verify(dir, file.size)
    return commit(dir, { key, at: Date.now(), size: file.size, attempt: 0, id: '' })
  } catch (e) {
    for (const name of ['clip.wav', 'next.tmp']) {
      try { dir.fs.unlinkSync(dir.path + '/' + name) } catch (_) {}
    }
    check(false, '保存失败，请检查本机空间与录音文件。原录音仍可在本页上传。')
  }
}
module.exports = { load, erase, commit, save, changed }
