// “我的”只展示已发布档案和本人帮豆，不读取企业草稿、订单或支付接口。
// 批次 total 是发放量；过期与冻结的额度不能用余额加消费反推。任一页异常均放弃整项。
const { check, valid } = require('./op-guard')
const amount = value => Number.isSafeInteger(value) && value >= 0 ? value : null

async function issued(api, current) {
  const ids = new Set()
  let sum = 0
  for (let offset = 0; ; offset += 100) {
    check(current())
    const rows = await api.get('/commerce/batches?offset=' + offset + '&limit=100')
    check(current() && Array.isArray(rows) && rows.length <= 100)
    for (const row of rows) {
      check(row && valid(row.id) && !ids.has(row.id) && amount(row.total) !== null)
      // 兼容仅投影总额的批次；明确返回的可用和预留不得重叠超发。过期批次仍计入发放量。
      const { available = 0, reserved = 0 } = row
      check(amount(available) !== null && amount(reserved) !== null && available <= row.total - reserved)
      ids.add(row.id)
      sum += row.total
      check(Number.isSafeInteger(sum))
    }
    if (rows.length < 100) return sum
  }
}

async function readPersonalStats(api, current) {
  const stats = { spent: null, available: null, issued: null, completion: null }
  async function optional(read) {
    try { await read() } catch (_) { /* 保留不可用；401 由 api 统一撤销会话。 */ }
  }
  async function points() {
    await optional(async () => {
      const row = await api.get('/commerce/summary')
      stats.spent = amount(row.consumed_points)
      stats.available = amount(row.available_points)
    })
    // 余额读取会在服务端推进当期发放。等它结束后再读批次，避免漏算本次新入账的额度。
    // 单项失败仍可展示其余摘要；会话失效或离页则不再发起分页。
    if (current()) await optional(async () => { stats.issued = await issued(api, current) })
  }
  await Promise.all([
    optional(async () => {
      const row = await api.get('/company')
      const value = amount(row.data && row.data.completeness)
      if (amount(row.version) !== null && value !== null && value <= 100 && (row.version || !value)) {
        stats.completion = value
      }
    }),
    points()
  ])
  return current() ? { personalStats: stats } : {}
}
module.exports = { readPersonalStats }
