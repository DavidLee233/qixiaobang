// 导入只产生现有分段协议的 PCM16 WAV。源帧坐标跨段连续，避免逐段舍入丢样或重叠。
const { check } = require('./op-guard')
const invalid = '音频损坏、截断或含不支持的音轨，请更换文件。'
const limit = '原件限 100 MiB，音频最长 2 小时。'
const target = 16000
const perPart = target * 300

function format(rate, channels, frames) {
  check(Number.isInteger(rate) && rate >= 8000 && rate <= 192000 &&
    (channels === 1 || channels === 2) && Number.isSafeInteger(frames) && frames > 0, invalid)
  check(frames <= rate * 7200, limit)
}

// RIFF 块含偶数字节补齐。仅接受单个 fmt 和 data，分块读取，不把大文件交给整轨解码器。
function pcmSource(read, size) {
  const head = new DataView(read(0, 12))
  check(head.getUint32(0) === 0x52494646 && head.getUint32(4, true) === size - 8 &&
    head.getUint32(8) === 0x57415645, invalid)
  let rate, channels, start, frames
  for (let pos = 12, count = 0; pos < size; count++) {
    check(count < 256 && pos + 8 <= size, invalid)
    const chunk = new DataView(read(pos, 8))
    const tag = chunk.getUint32(0)
    const n = chunk.getUint32(4, true)
    pos += 8
    check(pos + n + (n % 2) <= size, invalid)
    if (tag === 0x666d7420) {
      check(!rate && (n === 16 || n === 18), invalid)
      const v = new DataView(read(pos, n))
      channels = v.getUint16(2, true)
      rate = v.getUint32(4, true)
      format(rate, channels, 1)
      check(v.getUint16(0, true) === 1 && v.getUint16(14, true) === 16 &&
        v.getUint16(12, true) === channels * 2 && v.getUint32(8, true) === rate * channels * 2 &&
        (n === 16 || v.getUint16(16, true) === 0), invalid)
    } else if (tag === 0x64617461) {
      check(rate && !start, invalid)
      start = pos
      frames = n / (2 * channels)
      format(rate, channels, frames)
    }
    pos += n + (n % 2)
  }
  check(start, invalid)
  return { rate, frames, window(from, end) {
    const v = new DataView(read(start + from * channels * 2, (end - from) * channels * 2))
    return i => {
      const offset = (i - from) * channels * 2
      const left = v.getInt16(offset, true)
      return channels === 1 ? left : (left + v.getInt16(offset + 2, true)) / 2
    }
  } }
}

function decodedSource(audio, seconds) {
  const { sampleRate: rate, numberOfChannels: channels, length: frames } = audio
  format(rate, channels, frames)
  // 宿主可能重采样、裁去编码器填充；明显短于容器声明的前缀解码不得入库。
  check(Math.abs(frames / rate - seconds) <= Math.min(0.15, seconds / 4), invalid)
  const left = audio.getChannelData(0)
  const right = channels === 2 ? audio.getChannelData(1) : left
  check(left.length === frames && right.length === frames, invalid)
  return { rate, frames, window() { return i => (left[i] + right[i]) * 16384 } }
}

function wav(count) {
  const v = new DataView(new ArrayBuffer(44 + 2 * count))
  v.setUint32(0, 0x52494646)
  v.setUint32(4, 36 + 2 * count, true)
  v.setUint32(8, 0x57415645)
  v.setUint32(12, 0x666d7420)
  v.setUint32(16, 16, true)
  v.setUint16(20, 1, true)
  v.setUint16(22, 1, true)
  v.setUint32(24, target, true)
  v.setUint32(28, target * 2, true)
  v.setUint16(32, 2, true)
  v.setUint16(34, 16, true)
  v.setUint32(36, 0x64617461)
  v.setUint32(40, 2 * count, true)
  return v
}

// 每秒最多读取一秒输入和一个插值帧；定期让出事件循环，响应取消及身份变化。
async function render(source, guard, stage) {
  const { rate, frames } = source
  const total = Math.ceil(frames * target / rate)
  for (let offset = 0; offset < total; offset += perPart) {
    const count = Math.min(total - offset, perPart)
    const out = wav(count)
    for (let i = 0; i < count; i += target) {
      if (i % (target * 10) === 0) await new Promise(resolve => setTimeout(resolve, 0))
      guard()
      const end = Math.min(count, i + target)
      const sample = source.window(Math.floor((offset + i) * rate / target),
        Math.min(frames, Math.ceil((offset + end) * rate / target) + 1))
      for (let j = i; j < end; j++) {
        const pos = (j + offset) * rate / target
        const k = Math.floor(pos)
        const a = sample(k)
        const value = a + (sample(Math.min(k + 1, frames - 1)) - a) * (pos - k)
        check(Number.isFinite(value), invalid)
        out.setInt16(44 + j * 2, Math.max(-32768, Math.min(32767, Math.round(value))), true)
      }
    }
    stage(out.buffer, Math.ceil(count * 1000 / target))
  }
}
module.exports = { format, invalid, limit, pcmSource, decodedSource, render }
