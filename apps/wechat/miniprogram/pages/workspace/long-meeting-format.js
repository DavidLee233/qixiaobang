// 压缩源必须先有可核对的单轨时间轴；宿主解码成功本身不能证明末尾完整。
const { check } = require('./op-guard')
const { format, invalid } = require('./long-meeting-audio')
const ok = value => check(value, invalid)

function stream(v, aac) {
  let p = 0
  let end = v.byteLength
  if (end >= 10 && v.getUint32(0) >>> 8 === 0x494433) {
    for (let i = 6; i < 10; i++) {
      const b = v.getUint8(i)
      ok(b < 128)
      p = p * 128 + b
    }
    p += 10
  }
  if (!aac && end >= 128 && v.getUint32(end - 128) >>> 8 === 0x544147) end -= 128
  let rate, channels, frames = 0
  while (p < end) {
    ok(p + 7 <= end)
    const h = v.getUint32(p)
    let hz, count, size
    if (aac) {
      // ADTS，不接受多 raw_data_block、隐式声道和变参拼接。
      ok((h >>> 16 & 0xfff6) === 0xfff0 && !(v.getUint8(p + 6) & 3))
      hz = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000][h >>> 10 & 15]
      count = h >>> 6 & 7
      size = v.getUint32(p + 2) >>> 5 & 8191
      ok(size > (h & 65536 ? 7 : 9))
      frames += 1024
    } else {
      const version = h >>> 19 & 3
      ok(h >>> 21 === 2047 && version !== 1 && (h >>> 17 & 3) === 1)
      const table = version === 3 ? [0,32,40,48,56,64,80,96,112,128,160,192,224,256,320] :
        [0,8,16,24,32,40,48,56,64,80,96,112,128,144,160]
      const bitrate = table[h >>> 12 & 15]
      hz = [44100,48000,32000][h >>> 10 & 3] / (version === 3 ? 1 : version === 2 ? 2 : 4)
      count = (h >>> 6 & 3) === 3 ? 1 : 2
      size = Math.floor((version === 3 ? 144000 : 72000) * bitrate / hz) + (h >>> 9 & 1)
      ok(size > 4)
      frames += version === 3 ? 1152 : 576
    }
    ok(p + size <= end && (!rate || (rate === hz && channels === count)))
    rate = hz
    channels = count
    format(rate, channels, frames)
    p += size
  }
  ok(frames)
  return { rate, channels, seconds: frames / rate }
}

// 非分片 M4A：每级边界受父盒约束。拒绝多轨、视频、加密样本描述和不完整的媒体数据。
function m4a(v) {
  function boxes(from, end) {
    const result = {}
    for (let p = from, n = 0; p < end; n++) {
      ok(n < 1024 && p + 8 <= end)
      const size = v.getUint32(p)
      const tag = String.fromCharCode(...new Uint8Array(v.buffer, p + 4, 4))
      ok(size >= 8 && p + size <= end && !['moof','mvex','sinf','pssh','senc'].includes(tag))
      if (tag !== 'free' && tag !== 'skip') {
        ok(!result[tag])
        result[tag] = { start: p + 8, end: p + size }
      }
      p += size
    }
    return result
  }
  function child(box, skip = 0) {
    ok(box && box.start + skip <= box.end)
    return boxes(box.start + skip, box.end)
  }
  const root = boxes(0, v.byteLength)
  ok(root.ftyp && root.ftyp.start === 8 && root.mdat && root.mdat.start < root.mdat.end)
  const media = child(child(child(root.moov).trak).mdia)
  const { mdhd, hdlr } = media
  ok(hdlr && hdlr.start + 12 <= hdlr.end && v.getUint32(hdlr.start + 8) === 0x736f756e)
  ok(mdhd && mdhd.start + 20 <= mdhd.end && !v.getUint8(mdhd.start))
  const scale = v.getUint32(mdhd.start + 12)
  const duration = v.getUint32(mdhd.start + 16)
  const table = child(child(media.minf).stbl)
  const desc = table.stsd
  const track = child(desc, 8).mp4a
  ok(v.getUint32(desc.start + 4) === 1 && track && track.start + 28 <= track.end)
  ok(track.start === desc.start + 16 && track.end === desc.end && child(track, 28).esds)
  const channels = v.getUint16(track.start + 16)
  const rate = v.getUint16(track.start + 24)
  ok(scale === rate)
  format(rate, channels, duration)
  const sz = table.stsz
  ok(sz && sz.start + 12 <= sz.end)
  const fixed = v.getUint32(sz.start + 4)
  const count = v.getUint32(sz.start + 8)
  ok(count && count <= 1500000 && sz.start + 12 + (fixed ? 0 : count * 4) === sz.end)
  let total = count * fixed
  if (!fixed) for (let i = 0; i < count; i++) {
    const bytes = v.getUint32(sz.start + 12 + i * 4)
    ok(bytes)
    total += bytes
  }
  ok(total === root.mdat.end - root.mdat.start)
  // stsz 约束包字节，stts 约束包个数和实际播放时长；只看 mdhd 会放过截短时间表。
  const time = table.stts
  ok(time && time.start + 8 <= time.end && !table.ctts)
  const entries = v.getUint32(time.start + 4)
  ok(entries && entries <= count && time.start + 8 + entries * 8 === time.end)
  let samples = 0, ticks = 0
  for (let p = time.start + 8; p < time.end; p += 8) {
    const n = v.getUint32(p)
    const delta = v.getUint32(p + 4)
    ok(n && delta && n <= count - samples)
    samples += n
    ticks += n * delta
  }
  ok(samples === count && ticks === duration)
  return { rate, channels, seconds: duration / rate }
}

function preflight(bytes, ext) {
  const v = new DataView(bytes)
  return ext === 'm4a' ? m4a(v) : stream(v, ext === 'aac')
}
module.exports = { preflight }
