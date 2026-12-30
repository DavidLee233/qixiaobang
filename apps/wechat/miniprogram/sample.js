/** 所有示例来自同一虚构门店。每次重置创建独立数组，页面只能改动本轮副本。 */
function initialState() {
  const categories = ['用户画像', '用户偏好', '业务信息', '战略规划', '经验知识']
  const records = [
    [3, '新店投资回收目标', '首店以 18 个月内收回初始投入为目标。'],
    [2, '门店经营模式', '工作日以写字楼外带为主，周末提供社区轻食。'],
    [4, '试营业排班经验', '午间高峰前半小时增设一个取餐位，减少外带顾客等待。'],
    [1, '分析习惯', '先看结论，再核对假设和风险。'],
    [0, '日常职责', '负责新店选址与门店运营。']
  ].map(([category, name, content], id) => ({ id, category, name, content, active: true }))
  return {
    tabs: ['决策', '会议', '报告', '记忆', '我的'],
    icons: ['chat', 'mic', 'file', 'memory', 'user'],
    titles: ['企小帮 · 决策', '会议', '报告', '记忆管理', '我的企小帮'],
    tab: 0, detail: '', title: '', anchor: '', keyboard: 0,
    audioState: '', transcript: '',
    templates: ['帮我梳理企业目前的经营挑战', '如何找到适合产品的目标客户？', '帮我制定未来三个月的行动计划'],
    question: '', draft: '', messages: [], pending: false, mode: 0, refs: [],
    modes: ['通用决策', '定价评估', '现金流复盘'],
    topics: ['杭州首店选址分析', '春季新品定价策略', '一季度现金流安排', '会员复购提升计划'],
    referenceNames: ['本次参考知识库', '本次参考已发布企业档案', '本次参考已确认记忆'],
    statuses: ['全部', '待执行', '执行中', '已完成', '失败', '受限'],
    count: 0,
    taskTips: ['', '仅保留本地任务草稿，未提交。', '这是执行中样例，暂时没有可阅读的结果。', '', '请检查资料是否齐全，再选择来源。', '当前来源不可用，请改选可用音频。'],
    filters: [0, 0], selected: 0, segment: 0, taskName: '', source: -1, confirmed: false,
    sources: [['杭州首店讨论会.wav', '菜单复盘.wav'], ['杭州首店选址分析', '春季新品定价策略']],
    tasks: [
      [['杭州首店选址讨论会', 3, '12 月 27 日 · 32 分 18 秒'], ['冬季菜单复盘', 2, '正在整理会议纪要'], ['新店人员排班讨论', 5, '音频来源已失效']],
      [['杭州商圈调研报告', 3, '12 月 28 日 · 当前版 V2'], ['春季饮品定价报告', 2, '分章生成中 · 2 / 4'], ['会员复购分析', 4, '来源不完整，未生成报告']]
    ].map(group => group.map(([name, status, note], id) => ({ id, name, status, note }))),
    sections: [['会议纪要', '转写节选', '跟进事项'], ['当前版 V2', '归档版 V1']],
    categories, categoryNames: ['全部', ...categories], records, visible: records,
    activeCount: records.length, query: '', category: 0, candidate: true,
    editId: -1, nextId: records.length, name: '', content: '', kind: 0,
    stats: [['已消耗帮豆', '180'], ['剩余帮豆', '820'], ['总发放帮豆', '1,000'], ['企业资料完成度', '75%']]
      .map(([label, value]) => ({ label, value })),
    account: [
      ['帮豆与容量', '示例容量已使用 36 MB，共 200 MB。'],
      ['订阅套餐', '仅展示入口，不提供订阅与购买。'],
      ['订阅记录', '暂无示例订阅记录。'], ['账单', '暂无示例账单。'],
      ['帮豆明细', '已消耗 180 帮豆，剩余 820 帮豆。'], ['额度批次', '共发放 1,000 帮豆。'],
      ['推荐有礼', '预览中不生成邀请链接。'],
      ['商业主体资料', '山禾咖啡 · 餐饮服务 · 杭州。已发布示例资料完成度为 75%。'],
      ['文件与上传管理', '商圈租金对照表.xlsx、试营业复盘.pdf。未访问设备文件。'],
      ['情报哨兵', '示例关注方向为杭州商圈客流变化。未接入通知或扫描。'],
      ['我的分享', '暂无示例分享。'], ['设置', '未启用网络、麦克风或文件访问。重新加载后恢复初始示例。']
    ].map(([label, description]) => ({ label, description }))
  }
}

module.exports = { initialState }
