// 就绪文件选择与本机录音清单互不覆盖。只在确认后保存一个已锁定意图；
// 操作键、身份及原始文件响应不进 setData。跨进程重试也不能重排、换标题或换键。
const local = require('./meeting-store')
const { ready, field, valid, confirm, check } = require('./op-guard')
const { errorText } = require('../../api')
const changed = '文件或建会记录已变化，请重新打开核对。'
const fits = size => Number.isSafeInteger(size) && size > 44 && size <= 10485760
const titleOk = v => typeof v === 'string' && !!v.trim() && Array.from(v).length <= 100 && !v.includes('\0')
const wav = v => typeof v === 'string' && v.length <= 255 && /\.wav$/i.test(v) && !/[\x00-\x1f/\\]/.test(v)
const available = p => ready(p) && p.data.detail === 'fileManager' && !p.pendingFile &&
  !p.data.taskDraft && !p.voiceSession && !p.longImportJob && !p.longUpload
const sheet = p => available(p) && p.data.longOrder
const intentName = '/order.json'
const receiptName = '/ordered.json'

async function submitMeeting(api, key, title, parts) {
  const sources = parts.map(part => ({ kind: 'audio', id: part.id, version: 1 }))
  check(sources.length && sources.length <= local.maxParts && sources.every(r => valid(r.id)) &&
    new Set(sources.map(r => r.id)).size === sources.length && titleOk(title))
  const row = await api.business('/meetings', 'POST', { title, request_key: key, confirmed: true, sources })
  check(row && valid(row.id) && row.kind === 'meeting' && row.data && row.data.title === title &&
    row.data.audio_segment_count === sources.length && row.request_key === key,
  '创建结果与录音不一致，请核对会议列表。')
  return row.id
}

function orderOf(api) {
  const store = local.load(api)
  const { path, fs, names, owner } = store
  if (!names.includes(intentName.slice(1))) {
    check(!names.includes(receiptName.slice(1)), changed)
    return { store }
  }
  const intent = JSON.parse(fs.readFileSync(path + intentName, 'utf8'))
  check(intent && intent.owner === owner && typeof intent.key === 'string' && /^[a-f0-9]{64}$/.test(intent.key) &&
    titleOk(intent.title) && Array.isArray(intent.parts) && intent.parts.length &&
    intent.parts.length <= local.maxParts && intent.parts.every(f => f && valid(f.id) && fits(f.size) && wav(f.name)) &&
    new Set(intent.parts.map(f => f.id)).size === intent.parts.length, changed)
  let created = ''
  if (names.includes(receiptName.slice(1))) {
    const row = JSON.parse(fs.readFileSync(path + receiptName, 'utf8'))
    check(row && row.key === intent.key && row.owner === owner && valid(row.id), changed)
    created = row.id
  }
  return { store, intent, created }
}

function save(store, name, data) {
  const { fs, path } = store
  check(!fs.readdirSync(path).includes(name.slice(1)), changed)
  fs.writeFileSync(path + '/order.tmp', JSON.stringify(data), 'utf8')
  fs.renameSync(path + '/order.tmp', path + name)
}

function locked(intent, created) {
  return { title: intent.title, created: !!created, selected: intent.parts.map(({ id, name, size }) => ({ id, name, size })) }
}

function guard(p) {
  const { revision, data: { longOrder } } = p
  const sameSession = local.sessionGuard(p)
  return () => check(sameSession() && revision === p.revision && p.data.longOrder === longOrder &&
    p.data.signedIn && p.data.detail === 'fileManager' && !p.hiddenPage && !p.data.covered && !p.resumePending, changed)
}

async function choices(api, offset, selected) {
  const files = await api.readyFiles(offset)
  check(Array.isArray(files) && files.length <= 20)
  const rows = files.filter(f => f && valid(f.id) && f.purpose === 'audio' && f.state === 'ready' &&
    wav(f.name) && fits(f.size_bytes) && f.received_bytes === f.size_bytes)
    .map(f => ({ id: f.id, name: f.name, size: f.size_bytes }))
  check(new Set(rows.map(f => f.id)).size === rows.length, changed)
  return { rows, selected, offset, more: files.length === 20, title: '' }
}

const orderHandlers = {
  openLongOrder() {
    if (!available(this) || this.data.longOrder) return
    const current = guard(this)
    return this.perform(async () => {
      const { intent, created } = orderOf(this.api)
      const longOrder = intent ? locked(intent, created) : await choices(this.api, 0, [])
      current()
      return { longOrder, anchor: 'start' }
    })
  },
  closeLongOrder() {
    if (sheet(this)) this.setData({ longOrder: null, error: '' })
  },
  pageLongAudio(e) {
    const order = sheet(this)
    const { delta } = field(e)
    if (!order || order.title || ![1, -1].includes(delta) || (delta === 1 ? !order.more : !order.offset)) return
    const current = guard(this)
    return this.perform(async () => {
      const longOrder = await choices(this.api, order.offset + delta * 20, order.selected)
      current()
      return { longOrder }
    })
  },
  pickLongAudio(e) {
    const order = sheet(this)
    if (!order || order.title) return
    const { action, id } = field(e)
    const selected = order.selected.slice()
    const i = selected.findIndex(f => f.id === id)
    if (action === 'add') {
      const row = order.rows.find(f => f.id === id)
      if (!row || i >= 0) return
      if (selected.length >= local.maxParts) return this.setData({ error: '最多选择 24 段。' })
      selected.push(row)
    } else if (action === 'remove' && i >= 0) selected.splice(i, 1)
    else if (action === 'up' && i > 0) selected.splice(i - 1, 0, selected.splice(i, 1)[0])
    else return
    this.setData({ longOrder: { ...order, selected }, error: '' })
  },
  createOrderedMeeting(e) {
    const order = sheet(this)
    if (!order || order.created || !order.selected.length) return
    const title = order.title || (e.detail.value.title || '').trim()
    if (!titleOk(title)) return this.setData({ error: '请填写 1 至 100 字的会议标题。' })
    const sameSession = local.sessionGuard(this)
    confirm(this, '按所列顺序创建会议？', '使用所选 ' + order.selected.length + ' 段原音生成「' + title +
      '」的转写和纪要。请确认已获授权，启用外部服务时将处理录音，可能消耗帮豆。', async () => {
      if (!sameSession() || sheet(this) !== order) return
      const api = this.api
      let id
      await this.perform(async () => {
        let current = guard(this)
        const { store, intent, created } = orderOf(api)
        check(!created && (intent ? JSON.stringify(locked(intent)) === JSON.stringify(order) : !order.title), changed)
        const parts = intent ? intent.parts : order.selected
        // 按编号复核而不依赖会漂移的分页；不下载原音，服务端再次验权及检查音频格式。
        for (const f of parts) {
          const state = await api.get('/files/' + f.id + '/upload')
          current()
          check(state && state.id === f.id && state.state === 'ready' && state.size_bytes === f.size &&
            state.received_bytes === f.size && (state.purpose === undefined || state.purpose === 'audio') &&
            (state.name === undefined || state.name === f.name), changed)
        }
        const key = intent ? intent.key : await api.operationKey()
        current()
        if (!intent) {
          const snapshot = { owner: store.owner, key, title, parts }
          save(store, intentName, snapshot)
          this.setData({ longOrder: locked(snapshot) })
          current = guard(this)
        }
        try {
          const task = await submitMeeting(api, key, title, parts)
          current()
          save(store, receiptName, { owner: store.owner, key, id: task })
          id = task
        } catch (error) {
          current()
          return { error: errorText(error) + ' 请先核对会议列表，仍需重试时将沿用原请求。' }
        }
      })
      if (id && sameSession() && sheet(this)) return this.navigate({ tab: 1, detail: 'item', itemId: id, title: '会议任务' })
    })
  },
  viewOrderedMeeting() {
    const order = sheet(this)
    if (!order || !order.created) return
    try {
      const { created, intent } = orderOf(this.api)
      check(created && JSON.stringify(locked(intent, created)) === JSON.stringify(order))
      return this.navigate({ tab: 1, detail: 'item', itemId: created, title: '会议任务' })
    } catch (_) { this.setData({ error: changed }) }
  },
  clearLongOrder() {
    const order = sheet(this)
    if (!order || !order.title) return
    const sameSession = local.sessionGuard(this)
    confirm(this, '清除本机建会记录？', '请先核对会议列表。清除后再次创建会使用新请求，可能重复建会。线上文件和任务不受影响。', () => {
      if (!sameSession() || sheet(this) !== order) return
      return this.perform(async () => {
        const { store, intent, created } = orderOf(this.api)
        check(intent && JSON.stringify(locked(intent, created)) === JSON.stringify(order), changed)
        if (created) store.fs.unlinkSync(store.path + receiptName)
        store.fs.unlinkSync(store.path + intentName)
        return { longOrder: null, hint: '本机建会记录已清除。' }
      })
    })
  }
}
module.exports = { orderHandlers, submitMeeting }
