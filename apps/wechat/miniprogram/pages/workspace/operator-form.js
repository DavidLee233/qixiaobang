// 运营表单：固定字段表是读写的双向白名单。密码字段不绑定 value，不读取服务端同名值，
// 只有用户按下提交后才从原生 form 取出，校验后仅存于当前确认回调。
const { check } = require('../../api')
const field = (name, label, value = '', type = 'text', max = 500) =>
  ({ name, label, value: value == null ? '' : String(value), type, max })
const note = (name, label, value, max) => field(name, label, value, 'note', max)
const secret = (name, label, max = 4096) => field(name, label, '', 'secret', max)
const flag = (name, label, checked) => ({ name, label, type: 'flag', checked: checked === true })
const count = (name, label, value, min, max, optional = false) =>
  ({ ...field(name, label, value, 'number', 16), min, max, optional })
function select(name, label, current, options) {
  const choices = options.map(entry => typeof entry === 'string' ? { id: entry, text: entry } : entry)
  check(choices.some(c => c.id === current), '当前选择已失效，不能自动替换，请刷新核对。')
  return { name, label, type: 'choice', value: current, choices }
}
function parse(fields, values) {
  const body = {}
  for (const f of fields) {
    const v = values[f.name]
    if (f.type === 'flag') {
      check(typeof v === 'boolean', '开关状态未确认，请重试。')
      body[f.name] = v
      continue
    }
    check(typeof v === 'string', '请核对' + f.label)
    const text = v.trim()
    if (f.type === 'number') {
      if (f.optional && !text) body[f.name] = null
      else {
        check(/^\d+$/.test(text) && Number(text) >= f.min && Number(text) <= f.max,
          f.label + '应为 ' + f.min + ' 至 ' + f.max + ' 的整数。')
        body[f.name] = Number(text)
      }
    } else if (f.type === 'choice') {
      check(f.choices.some(c => c.id === v), '选项已变更，请重新选择。')
      body[f.name] = v
    } else {
      check(v.length <= f.max, f.label + '超长。')
      if (f.type !== 'secret' || v) body[f.name] = f.type === 'secret' ? v : text
    }
  }
  check(!(body.clear_key && (body.api_key || body.enabled)), '清除前请停用并留空密钥。')
  return body
}
function version(n) {
  check(Number.isSafeInteger(n) && n >= 0)
  return n
}
function command(title, fields, path, method, prepare, verify, description = '') {
  // 不向 WXML 暴露请求地址或未筛选的响应。请求地址不取自输入框或事件。
  return { title, description, fields, build(values) {
    const input = parse(fields, values)
    const body = prepare(input)
    return { path, method, body, verify: result => verify(result, body) }
  } }
}
const keyFields = has => [secret('api_key', has ? '更换密钥（留空保留）' : '新密钥（可留空）'),
  ...(has ? [flag('clear_key', '显式清除已存密钥')] : [])]
module.exports = { field, note, secret, flag, count, select, version, command, keyFields }
