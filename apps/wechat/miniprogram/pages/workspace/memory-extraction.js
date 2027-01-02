// 模型提取只操作服务端签发的候选。授权传候选版本，停止传执行版本，
// 查询和核账均只读，不借任意一种回执代替本人确认入库。
const { field, ready, confirm, check, valid } = require('./op-guard')
const { attempts, guard, modelRun, rememberRun, readMemoryCandidates, usageStates } = require('./memory-candidates')
const pathOf = id => '/memory-candidates/' + id + '/model-extraction'
const terminal = ['cancelled', 'unknown', 'failed', 'succeeded']

function selection(page, event) {
  const { tab, detail, view, number } = page.data
  if (!ready(page) || page.memoryPrompt || tab !== 3 || detail !== 'memoryCandidates' ||
      !view || view.number !== number) return
  const { id, version, run } = field(event)
  const row = view.rows.find(r => r.id === id)
  if (row && valid(id) && row.version === Number(version) &&
      Number(run) === (row.run ? row.run.version : 0)) return row
}

function replace(page, row, patch) {
  const view = page.data.view
  return { view: { ...view, rows: view.rows.map(r => r === row ? { ...row, ...patch } : r) } }
}

// 详情 GET 或 POST 返回的任务与同页列表交叉核对。允许工作线程已经推进到新版本，
// 但不允许终态倒退。候选因分页移动而找不到时也不能把旧行当成成功回读。
async function readBack(page, current, row, receipt) {
  // 即使列表滞后或本次回读断网，已核实的执行回执也应约束后续刷新。
  rememberRun(attempts(page.api).models, row.id, receipt)
  const view = await readMemoryCandidates(page.api, page.data.number)
  if (!current()) return
  const candidate = view.rows.find(item => item.id === row.id)
  const run = candidate && candidate.run
  check(run && candidate.version >= row.version && run.version >= receipt.version &&
    (run.version === receipt.version ? run.status === receipt.status && run.usageState === receipt.usageState :
      !terminal.includes(receipt.status) || run.status === receipt.status))
  return { view }
}

function uncertain(page, row) {
  const run = row.run && { ...row.run, canCancel: false }
  return { ...replace(page, row, { run, canExtract: false, uncertain: true, usage: null }),
    error: '提取结果未确认，请查询原任务，勿重复提交。' }
}

function write(page, event, cancel) {
  const row = selection(page, event)
  if (!row || row.uncertain || (cancel ? !row.run?.canCancel : !row.canExtract || row.run)) return
  const { api } = page
  const current = guard(page)
  const models = attempts(api).models
  if (!cancel && models.has(row.id)) return
  const title = cancel ? '停止模型提取？' : '授权模型提取？'
  const content = cancel ? '已许可执行的用量可能仍需平台核对。停止后不会自动重发。' :
    '仅将此候选对应的本人原文发送至记忆提取模型，可能消耗帮豆。结果仍需本人确认，失败或用量未知不会自动重发。'
  return confirm(page, title, content, () => {
    if (!current() || selection(page, event) !== row) return
    return page.perform(async () => {
      const path = cancel ? pathOf(row.id) + '/cancel' : '/memory-candidates/' + row.id + '/extract-model'
      const body = cancel ? { version: row.run.version } : { version: row.version, confirmed: true }
      // 一条候选至多有一次模型执行。请求发出后保留查询入口，即使先退后台后丢包，
      // 重新进入列表也不能根据尚未更新的 can_extract_model 弹出第二次授权。
      const previous = models.get(row.id)
      models.set(row.id, { version: cancel ? row.run.version : 0, cancelVersion: cancel ? row.run.version : 0 })
      let submitted = false
      try {
        const result = await api.business(path, 'POST', body)
        submitted = true
        if (!current()) return
        const receipt = modelRun(result, row.id)
        check(cancel ? receipt.version === body.version + 1 && ['cancelled', 'unknown'].includes(receipt.status) :
          receipt.version === 1 && receipt.status === 'queued')
        return await readBack(page, current, row, receipt)
      } catch (err) {
        // 明确拒绝时允许用户在新版本上重新核对。网络中断、回执错配或回读失败均保留锁。
        if (!submitted && [403, 404, 409, 422].includes(err.status)) {
          if (previous) models.set(row.id, previous)
          else models.delete(row.id)
        }
        if (!current()) return
        if ([403, 404, 409, 422].includes(err.status)) {
          return { view: null, error: '候选、授权或任务已变化，请刷新后核对。' }
        }
        return uncertain(page, row)
      }
    })
  })
}

function amount(value, missing) {
  if (value === null && missing) return missing
  check(Number.isSafeInteger(value) && value >= 0)
  return value
}

function usageRows(data, id) {
  check(Array.isArray(data) && new Set(data.map(r => r.id)).size === data.length)
  return data.map(r => {
    check(valid(r.id) && r.task_id === id && r.stage === 'memory_extraction' && r.unit === 'token' &&
      usageStates.has(r.state) && r.state !== 'not_sent' && typeof r.quota_day === 'string' &&
      /^\d{4}-\d{2}-\d{2}$/.test(r.quota_day))
    // 未提供的计量保持未知，真实的零值原样展示；不在客户端换算、合计或结算。
    return { id: r.id, day: r.quota_day, state: usageStates.get(r.state),
      reserved: amount(r.reserved_points), settled: amount(r.settled_points, '尚未结算'),
      input: amount(r.input_tokens, '未提供'), output: amount(r.output_tokens, '未提供') }
  })
}

const extractionHandlers = {
  extractMemoryModel(event) { return write(this, event, false) },
  cancelMemoryModel(event) { return write(this, event, true) },
  checkMemoryModel(event) {
    const row = selection(this, event)
    if (!row || (!row.run && !row.uncertain)) return
    const current = guard(this)
    return this.perform(async () => {
      try {
        const run = modelRun(await this.api.get(pathOf(row.id)), row.id)
        if (!current()) return
        check(!row.run || run.version >= row.run.version)
        return await readBack(this, current, row, run)
      } catch (err) {
        if (!current()) return
        if ([403, 404].includes(err.status)) return { view: null, error: '暂时无法确认原任务，请刷新核对，勿重复授权。' }
        return { view: null, error: '无法核对提取任务，请稍后刷新。' }
      }
    })
  },
  viewMemoryUsage(event) {
    const row = selection(this, event)
    if (!row || !row.run) return
    const current = guard(this)
    return this.perform(async () => {
      try {
        const usage = usageRows(await this.api.get(pathOf(row.id) + '/usage'), row.id)
        if (current()) return replace(this, row, { usage })
      } catch (err) {
        if (!current()) return
        if ([403, 404].includes(err.status)) return { view: null, error: '提取记录已不可用，请刷新核对。' }
        return { ...replace(this, row, { usage: null }), error: '用量暂时无法核对，请稍后再查。' }
      }
    })
  }
}

module.exports = { extractionHandlers }
