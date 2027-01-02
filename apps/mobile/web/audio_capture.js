// 仅由前台页面在授权后接入。浏览器负责混为单声道并重采样至 16 kHz。
// 输出保持静音；每 64 ms 转移一块，不将整场音频留在渲染线程。
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Int16Array(1024);
    this.used = 0;
  }

  process(inputs) {
    const mono = inputs[0]?.[0];
    if (!mono) return true;
    for (const sample of mono) {
      this.buffer[this.used++] = Math.round(Math.max(-1, Math.min(1, sample)) * 32767);
      if (this.used === this.buffer.length) {
        this.port.postMessage(this.buffer, [this.buffer.buffer]);
        this.buffer = new Int16Array(1024);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor('qxb-pcm', PcmCapture);
