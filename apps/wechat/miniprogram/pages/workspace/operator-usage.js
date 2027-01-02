// 待核对、历史、按编号取最新详情分开读。未知量不默认填零，单价和预留来自原单，
// 客户端只预览取整结果，不提交金额。只有回执与原意图逐项吻合才提示成功。
const { check, valid } = require('./op-guard')
const { field, count, select, version, command } = require('./operator-form')
const amount = (k, label) => count(k, label, '', 0, 1e12)
const choices = [{ id: 'settle', text: '按核实用量结算' }, { id: 'release', text: '确认零用量并释放' },
  { id: 'settle_capped', text: '按预留封顶，超额由平台承担' }]
const meters = { token: [amount('input_tokens', '核实输入 tokens'), amount('output_tokens', '核实输出 tokens')],
  audio_ms: [amount('audio_ms', '核实音频毫秒数')], request: [amount('request_count', '核实请求数')] }

async function usage(get, kind, id, page) {
  const task = kind === 'task'
  const root = task ? '/admin/task-usage' : '/admin/chat-usage'
  const receiptKey = task ? 'charge_id' : 'run_id'
  const key = task ? 'id' : 'run_id'
  if (!id) {
    const offset = (page - 1) * 20
    const query = '?offset=' + offset + '&limit=20'
    const pending = await get(root + query)
    const history = await get(root + '/resolutions' + query)
    for (const data of [pending, history]) check(data.offset === offset && data.limit === 20 &&
      Array.isArray(data.items) && data.items.length <= 20)
    const rows = pending.items.map(r => {
      check(valid(r[key]))
      return { ref: r[key], title: '待核对 · ' + r[key], description: r.quota_day + ' · 预留 ' + r.reserved_points + ' 帮豆' }
    })
    for (const r of history.items) {
      check(valid(r[receiptKey]))
      rows.push({ title: '已结案 · ' + r[receiptKey], description: '结算 ' + r.charged_points +
        ' · 释放 ' + r.released_points + ' · 平台承担 ' + r.waived_points })
    }
    return { rows, pages: page + Number([pending, history].some(s => s.items.length === 20)) }
  }
  const row = await get(root + '/' + id)
  const unit = task ? row.unit : 'token'
  const price = task ? row.units_per_point : row.tokens_per_point
  const held = version(row.reserved_points)
  check(row[key] === id && version(row.version) > 0 && row.state === 'review' && (task || row.status === 'unknown') &&
    version(price) > 0 && Array.isArray(meters[unit]), '记录已变化，请返回查看回执。')
  const fields = meters[unit]
  const cmd = command('核对结案', [select('action', '处理方式', 'settle', choices), ...fields,
    field('evidence_ref', '依据编号（不要填写账单正文）', '', 'text', 160),
    field('reason', '原因，至少 5 字', '', 'text', 300)], root + '/' + id + '/resolve', 'POST',
  b => {
    check(/^[A-Za-z0-9._:/-]{3,160}$/.test(b.evidence_ref) && b.reason.length >= 5, '请填写依据编号和原因。')
    return { ...b, version: row.version }
  }, (r, b) => {
    // 问答和任务均从原预留日结案，单次操作只推进一个版本。封顶时，客户扣减
    // 与释放金额相符仍不足以证明超额归属；原键重试也必须核对同一张完整回执。
    const { charge, excess } = calculate(b)
    return r[receiptKey] === id && r.action === b.action && r.version_before === row.version &&
      Number.isSafeInteger(r.version_after) && r.version_after === row.version + 1 &&
      r.quota_day === row.quota_day && (!task || r.unit === unit) && fields.every(f => r[f.name] === b[f.name]) &&
      r.charged_points === charge && r.released_points === held - charge && r.waived_points === excess &&
      r.state === (charge ? 'settled' : 'released')
  },
  row.quota_day + ' · 预留 ' + held + ' 帮豆 · 每 ' + price + ' ' + unit + ' 计 1 帮豆')
  function calculate(b) {
    const sum = fields.reduce((n, f) => n + b[f.name], 0)
    const actual = Math.ceil(sum / price)
    check(b.action === 'release' ? sum === 0 : b.action === 'settle' ? actual <= held : actual > held,
      '释放须核实为零，只有超额时才可选择封顶。')
    return { charge: Math.min(held, actual), excess: Math.max(0, actual - held) }
  }
  cmd.confirmation = b => {
    const { charge, excess } = calculate(b)
    return id + '\n依据 ' + b.evidence_ref + '\n' + fields.map(f => f.label + ' ' + b[f.name]).join('，') +
      '\n结算 ' + charge + '，释放 ' + (held - charge) + '，平台承担 ' + excess + ' 帮豆。'
  }
  return { rows: [cmd], heading: '计费记录 · ' + id }
}
module.exports = { usage }
