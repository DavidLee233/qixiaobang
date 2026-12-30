// 版本日志为公开只读内容。版本与日期来自服务端，不将源码记录当作已发行版本。
const levels = ['系统级', '模块级', '功能级', '优化级']
const emptyNotes = {
  noteVersions: [], noteLabels: [], noteIndex: 0, noteDates: [], noteDateIndex: 0,
  noteGroups: [], noteQuery: '', noteHits: []
}

function groups(version, day) {
  return levels.map(level => {
    const entries = (version.entries || []).filter(e => e.date === day && e.level === level)
    const lines = side => entries.flatMap(e => (e[side] || []).map(line => e.title + '：' + line))
    return { level, front: lines('front'), back: lines('back'), empty: !entries.length }
  })
}
function select(version, index, day) {
  const dates = [...new Set((version.entries || []).map(e => e.date))].sort().reverse()
  const chosen = dates.includes(day) ? day : dates[0] || ''
  return { noteIndex: index, noteDates: dates, noteDateIndex: Math.max(0, dates.indexOf(chosen)),
    noteGroups: groups(version, chosen), noteQuery: '', noteHits: [] }
}
function search(versions, query) {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  const hits = []
  versions.forEach((v, index) => (v.entries || []).forEach(e => {
    const text = [v.version, e.date, e.level, e.title, ...(e.front || []), ...(e.back || [])].join(' ').toLowerCase()
    if (words.every(word => text.includes(word))) hits.push({ id: hits.length, index, date: e.date, level: e.level,
      title: e.title, label: 'v' + v.version + ' · ' + e.date + ' · ' + e.level })
  }))
  return hits.slice(0, 40)
}
async function readNotes(api) {
  const versions = await api.releaseNotes()
  return { noteVersions: versions, noteLabels: versions.map(v => 'v' + v.version + ' · ' + v.date),
    ...(versions.length ? select(versions[0], 0) : emptyNotes) }
}
const notesHandlers = {
  openReleaseNotes() {
    return this.navigate({ detail: 'releaseNotes', title: '版本与更新', listNumber: this.data.number })
  },
  changeNoteVersion(event) {
    const index = Number(event.detail.value), version = this.data.noteVersions[index]
    if (version) this.setData(select(version, index))
  },
  changeNoteDate(event) {
    const index = this.data.noteIndex, version = this.data.noteVersions[index]
    if (version) this.setData(select(version, index, this.data.noteDates[Number(event.detail.value)]))
  },
  searchNotes(event) {
    const query = event.detail.value
    this.setData({ noteQuery: query, noteHits: search(this.data.noteVersions, query) })
  },
  chooseNote(event) {
    const hit = this.data.noteHits[Number(event.currentTarget.dataset.index)]
    if (hit) this.setData(select(this.data.noteVersions[hit.index], hit.index, hit.date))
  }
}
module.exports = { emptyNotes, notesHandlers, readNotes, search, select }
