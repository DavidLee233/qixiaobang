// 企业共享、部门分配、综合评价及指标写入共用一次明确确认。请求标识和成员编号不交给视图；
// 弹窗、取随机数和等待回执三个异步阶段都可能发生退出、后台轮换或路由切换。
const { errorText, check } = require('../../api')
const { randomHex } = require('../../device')
const { earliestDate } = require('../../actions')
const { writeSummary } = require('../../summary')
const { writeMetric } = require('../../metrics')
const { writeLesson, departments } = require('../../lessons')
const { emptyReviewInput } = require('./review')

const emptyEnterpriseInput = { enterpriseError: '', enterpriseRetry: false, shareEditing: false,
  lessonOperation: '', departmentIndex: -1, departmentQuery: '', departmentHits: null }

function ready(page, detail) {
  const d = page.data
  return page.api && d.signedIn && d.detail === detail && !page.hiddenPage && !d.busy && !d.loading &&
    !d.covered && !page.enterprisePrompt && !page.reviewPrompt
}

async function commit(page, attempt, revision) {
  const { api, data } = page
  const { detail, itemId, lessonScope, reviewRef, reviewBack } = data
  const { body } = attempt
  if (detail === 'metrics' || detail === 'metric') {
    return writeMetric(api, data, attempt.metricOperation, body)
  }
  if (detail === 'departments') {
    // 部门接口仅使用成员分配版本，没有请求键。结果未知时必须重新取名单核对。
    const result = departments(api, await api.assignDepartment(body))
    const row = result.view.rows[result.ids.indexOf(body.id)]
    check(row && row.department === body.department && row.version >= body.version)
    if (revision === page.revision) page.departmentIds = result.ids
    return { view: result.view, hint: body.department ? '已分配部门。' : '已清空部门。' }
  }
  if (detail === 'summary') return writeSummary(api, itemId, body)
  const response = await writeLesson(api, itemId, lessonScope, body)
  if (detail !== 'review') return response
  // 申请成功后只展示共享版。返回时重新取复盘，不能在返回栈保存个人正文。
  return { ...response, detail: 'lesson', title: '共享申请', itemId: response.view.id, lessonScope: 'mine',
    reviewRef: null, reviewBack: null,
    enterpriseBack: { detail: 'review', title: '经营复盘', itemId, reviewRef, reviewBack } }
}

async function send(page, attempt, revision) {
  const { detail, enterpriseRetry } = page.data
  if (detail !== 'departments' && !enterpriseRetry) {
    try {
      attempt.body.request_key = await randomHex()
    } catch (_) {
      return { enterpriseError: '无法生成请求标识，尚未提交，请重试。' }
    }
    if (revision !== page.revision || page.hiddenPage || page.data.covered) return
  }
  const reset = { ...emptyEnterpriseInput, ...emptyReviewInput, anchor: 'start' }
  try {
    const fields = await commit(page, attempt, revision)
    if (revision !== page.revision) return
    page.enterpriseAttempt = null
    return { ...reset, ...attempt.clearInput, ...fields }
  } catch (error) {
    if (revision !== page.revision) return
    const message = errorText(error)
    if (!enterpriseRetry && detail !== 'departments' && (error.network || error.status === 408 || error.status >= 500)) {
      page.enterpriseAttempt = attempt
      return { enterpriseRetry: true, enterpriseError: '结果待核对，请刷新或按已确认的原内容重试一次。' }
    }
    page.enterpriseAttempt = null
    if (error.status === 409) {
      // 先卸载旧稿，再只读一次。指纹、审核状态、成员分配或复盘版本变化都不得自动重做。
      page.setData({ ...reset, busy: false, view: null })
      if (page.hiddenPage) return
      if (page.resumePending) return page.resume()
      return page.reload(message + ' 请核对最新状态。', true)
    }
    if ([400, 422, 429].includes(error.status)) {
      return { enterpriseRetry: false, enterpriseError: message, reviewToday: earliestDate() }
    }
    page.departmentIds = null
    return { ...reset, ...attempt.clearInput, view: null, problem: [403, 404].includes(error.status) ? message :
      '未能确认操作结果，请刷新核对。' }
  }
}

function prompt(page, attempt) {
  const { revision, data: { detail, view } } = page
  const token = {}
  page.enterprisePrompt = token
  page.setData({ enterpriseError: '', hint: '', error: '', anchor: '' })
  wx.hideKeyboard()
  wx.showModal({
    title: attempt.title, content: attempt.content, confirmText: '确认',
    success: answer => {
      if (page.enterprisePrompt !== token) return
      page.enterprisePrompt = null
      if (!answer.confirm || page.revision !== revision || !ready(page, detail) || page.data.view !== view) return
      if (attempt.expiry && attempt.expiry < earliestDate()) {
        return page.setData({ enterpriseError: '经验已过期，请刷新核对。' })
      }
      return page.perform(() => send(page, attempt, revision))
    },
    fail: () => {
      if (page.enterprisePrompt !== token) return
      page.enterprisePrompt = null
      page.setData({ enterpriseError: '未能打开确认窗口，请重试。' })
    }
  })
}

function confirmWrite(page, detail, prepare) {
  if (!ready(page, detail) || !page.data.view || page.data.enterpriseRetry) return
  try {
    prompt(page, prepare(page.data.view))
  } catch (error) {
    page.setData({ enterpriseError: errorText(error) })
  }
}

module.exports = { emptyEnterpriseInput, ready, prompt, confirmWrite }
