// 与 qxb/meeting_audio 共用方法和响应契约。没有网络、令牌、文件路径或转写入口。
// 仅在安全上下文开放采集。存储、开麦、播放独立检测，以便无麦克风时恢复草稿。
(() => {
  'use strict';
  const rate = 16000, block = rate * 5, segment = rate * 300;
  const ms = frames => Math.ceil(frames / 16);
  const encode = value => new TextEncoder().encode(value);
  const fail = code => { throw new Error(code); };
  const focused = () => !document.hidden && document.hasFocus();
  const canPlay = !!(window.Audio && URL.createObjectURL && new Audio().canPlayType('audio/wav'));
  let current, player, generation = 0;

  function canStore() {
    try {
      return !!(isSecureContext && crypto.subtle && crypto.randomUUID &&
        navigator.locks && window.indexedDB);
    } catch { return false; }
  }

  function canRecord() {
    return !!(canStore() && navigator.mediaDevices?.getUserMedia &&
      window.AudioContext && window.AudioWorkletNode);
  }

  function openStore() {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open('qxb-audio-v1', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('drafts');
      request.onerror = request.onblocked = () => reject(new Error('draft_unavailable'));
      request.onsuccess = () => resolve(request.result);
    });
  }

  // 以事务提交而非单条 put 成功为准。每次只提交当前五秒块及对应清单；
  // 刷新或崩溃最多恢复至已提交位置，不会把未写完的尾段发布给上传队列。
  function transaction(d, mode, action) {
    return new Promise((resolve, reject) => {
      const tx = d.db.transaction('drafts', mode);
      tx.onabort = () => reject(tx.error || new Error('draft_unavailable'));
      try {
        const request = action(tx.objectStore('drafts'));
        tx.oncomplete = () => resolve(request?.result);
      } catch (error) {
        tx.abort();
        reject(error);
      }
    });
  }

  // 非可导出密钥由浏览器结构化克隆保存；每块独立随机 IV，认证分区、会话和顺序。
  // 分区来自 Flutter 的服务、租户、用户、字段命名空间和用途，不使用易轮换的令牌。
  async function seal(d, label, bytes) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const data = await crypto.subtle.encrypt(
      {name:'AES-GCM', iv, additionalData:encode(d.id + label)}, d.key, bytes);
    return {iv, data};
  }

  async function unseal(d, label, row) {
    try {
      return await crypto.subtle.decrypt(
        {name:'AES-GCM', iv:row.iv, additionalData:encode(d.id + label)}, d.key, row.data);
    } catch { fail('draft_corrupt'); }
  }

  function reset(d) {
    Object.assign(d, {sessionId:'', frames:0, saved:0, updated:0, interrupted:false,
      paused:false, active:false, error:null, pending:0, tail:Promise.resolve(),
      buffer:new Int16Array(block), used:0, corrupt:false});
  }

  async function bind(args, long) {
    if (!canStore() || !args.scope) fail('draft_unavailable');
    const closing = clear();
    const epoch = generation;
    await closing;
    if (epoch !== generation) fail('audio_interrupted');
    const purpose = long ? 'long' : args.purpose;
    const hash = await crypto.subtle.digest('SHA-256', encode(JSON.stringify([args.scope, purpose])));
    const id = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
    const d = {id, long, limit:long ? 24 * segment : purpose === 'short_voice' ? rate * 60 : segment};
    reset(d);
    // 非阻塞独占该草稿，避免两个标签同时用相同会话编号覆盖、删除或上传。
    await new Promise((resolve, reject) => {
      navigator.locks.request('qxb-audio:' + id, {ifAvailable:true}, lock => {
        if (!lock) fail('busy');
        return new Promise(release => { d.release = release; resolve(); });
      }).catch(reject);
    });
    try {
      d.db = await openStore();
      if (epoch !== generation) fail('audio_interrupted');
      current = d;
      const row = await transaction(d, 'readonly', store => store.get(id));
      if (row) {
        d.key = row.key;
        const raw = await unseal(d, 'manifest', row.manifest);
        const info = JSON.parse(new TextDecoder().decode(raw));
        if (!Number.isSafeInteger(info.frames) || info.frames <= 0 || info.frames > d.limit ||
            !Number.isSafeInteger(info.updated) || info.updated <= 0 ||
            !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(info.sessionId)) {
          fail('draft_corrupt');
        }
        d.sessionId = info.sessionId;
        d.saved = d.frames = info.frames;
        d.updated = info.updated;
        d.interrupted = true;
      }
      if (current !== d) fail('audio_interrupted');
      return long ? status(d) : {available:!!d.saved, durationMs:ms(d.saved), updatedAtMs:d.updated};
    } catch (error) {
      if (current === d) d.corrupt = true; // 仅允许本人显式删除或重查。
      else { d.db?.close(); d.release(); }
      throw error;
    }
  }

  function storageError(error) {
    return error.name === 'QuotaExceededError' ? 'draft_quota' : 'draft_unavailable';
  }

  function checkpoint(d) {
    if (!d.used || d.error) return;
    const frames = d.frames, index = Math.floor((frames - 1) / block);
    const bytes = d.buffer.slice(0, d.used);
    const updated = Date.now(), sessionId = d.sessionId;
    if (d.used === block) d.used = 0;
    d.pending++;
    d.tail = d.tail.then(async () => {
      if (d.error) return;
      const chunk = await seal(d, sessionId + ':' + index, bytes);
      const manifest = await seal(d, 'manifest', encode(JSON.stringify({sessionId, frames, updated})));
      await transaction(d, 'readwrite', store => {
        store.put(chunk, [d.id, index]);
        store.put({key:d.key, manifest}, d.id);
      });
      d.saved = frames;
      d.updated = updated;
    }).catch(error => {
      d.error = storageError(error);
      stop(d, true);
    }).finally(() => d.pending--);
  }

  async function read(d, index, restore = false) {
    const start = index * segment;
    const count = Math.min(segment, d.saved - start);
    if (!Number.isInteger(index) || index < 0 || count <= 0 ||
        (d.active && count !== segment)) fail('not_recording');
    const bytes = new Uint8Array(44 + count * 2);
    const view = new DataView(bytes.buffer);
    bytes.set(encode('RIFF'), 0);
    bytes.set(encode('WAVEfmt '), 8);
    bytes.set(encode('data'), 36);
    for (const [offset, value] of [[4,bytes.length-8],[16,16],[24,rate],[28,rate*2],[40,count*2]]) {
      view.setUint32(offset, value, true);
    }
    for (const [offset, value] of [[20,1],[22,1],[32,2],[34,16]]) view.setUint16(offset, value, true);
    for (let at = 0; at < count; at += block) {
      if (current !== d) fail('audio_interrupted');
      const number = (start + at) / block;
      const row = await transaction(d, 'readonly', store => store.get([d.id, number]));
      const raw = await unseal(d, d.sessionId + ':' + number, row);
      if (raw.byteLength !== 2 * Math.min(block, count - at)) fail('draft_corrupt');
      bytes.set(new Uint8Array(raw), 44 + at * 2);
    }
    return {bytes, durationMs:ms(count), interrupted:restore || d.interrupted};
  }

  function stop(d, interrupted) {
    if (!d.active && !d.starting) return;
    d.active = d.paused = d.starting = false;
    d.attempt = null;
    d.interrupted = interrupted;
    d.cancelStart?.();
    clearInterval(d.watchdog);
    if (d.node) {
      d.node.port.close();
      d.node.disconnect();
      d.node = null;
    }
    d.source?.disconnect();
    d.stream?.getTracks().forEach(track => track.stop());
    d.context?.close().catch(() => {});
    d.source = d.stream = d.context = null;
    checkpoint(d);
  }

  function append(d, samples) {
    if (!d.active || d.paused) return;
    d.last = performance.now();
    if (!focused() || d.pending >= 3) { stop(d, true); return; }
    for (let at = 0; at < samples.length && d.frames < d.limit;) {
      const count = Math.min(block - d.used, samples.length - at, d.limit - d.frames);
      d.buffer.set(samples.subarray(at, at + count), d.used);
      at += count;
      d.frames += count;
      d.used += count;
      if (d.used === block) checkpoint(d);
    }
    if (d.frames === d.limit) stop(d, false);
  }

  async function start(d) {
    if (!canRecord() || !focused()) fail('audio_interrupted');
    if (d.active || d.starting || player) fail('busy');
    if (d.frames || d.corrupt) fail('draft_exists');
    d.starting = true;
    const attempt = d.attempt = Symbol();
    const check = () => {
      if (d.attempt !== attempt || current !== d || !focused()) fail('audio_interrupted');
    };
    // 取消不等待浏览器权限框。即使用户离页后才点允许，也只关闭迟到的轨道。
    const aborted = new Promise((_, reject) => {
      d.cancelStart = () => reject(new Error('audio_interrupted'));
    });
    const acquire = async () => {
      const context = d.context = new AudioContext({sampleRate:rate});
      if (context.sampleRate !== rate || !context.audioWorklet) fail('unsupported');
      await Promise.all([context.resume(), context.audioWorklet.addModule('audio_capture.js'),
        crypto.subtle.generateKey({name:'AES-GCM', length:256}, false, ['encrypt','decrypt'])
          .then(key => { d.key = key; })]);
      check();
      const stream = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1}, video:false});
      try { check(); } catch (error) {
        stream.getTracks().forEach(track => track.stop());
        throw error;
      }
      d.stream = stream;
      const track = stream.getAudioTracks()[0];
      if (!track || track.readyState !== 'live' || context.state !== 'running') fail('audio_interrupted');
      const interrupt = () => { if (d.context === context) stop(d, true); };
      track.onended = track.onmute = stream.oninactive = interrupt;
      context.onstatechange = () => { if (context.state !== 'running') interrupt(); };
      d.source = context.createMediaStreamSource(stream);
      const node = d.node = new AudioWorkletNode(context, 'qxb-pcm', {
        channelCount:1, channelCountMode:'explicit', outputChannelCount:[1]
      });
      node.onprocessorerror = interrupt;
      node.port.onmessage = event => { if (d.node === node) append(d, event.data); };
      d.source.connect(node).connect(context.destination);
      d.sessionId = crypto.randomUUID();
      d.active = true;
      d.starting = d.interrupted = false;
      d.last = performance.now();
      d.watchdog = setInterval(() => {
        if (!focused() || track.readyState !== 'live' || track.muted ||
            (!d.paused && performance.now() - d.last > 3000)) interrupt();
      }, 500);
    };
    try { await Promise.race([acquire(), aborted]); }
    catch (error) { stop(d, true); throw error; }
    finally { d.cancelStart = null; }
  }

  function status(d) {
    if (d.error) fail(d.error);
    const value = {recording:d.active && !d.paused, paused:d.paused,
      interrupted:d.interrupted, durationMs:ms(d.frames), available:!d.active && !!d.saved};
    if (d.long) {
      value.sessionId = d.sessionId;
      value.segments = [];
      // 采集中只发布已经完整提交的五分钟段；不足一段的尾部在停止后才可读。
      const end = d.active ? Math.floor(d.saved / segment) * segment : d.saved;
      for (let at = 0; at < end; at += segment) {
        value.segments.push({index:at / segment, durationMs:ms(Math.min(segment, end-at))});
      }
    }
    return value;
  }

  function unload() {
    if (!player) return;
    const {audio, url} = player;
    player = null;
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    URL.revokeObjectURL(url);
  }

  async function clear() {
    ++generation;
    unload();
    const d = current;
    current = null;
    if (!d) return;
    stop(d, true);
    await d.tail;
    d.db.close();
    d.release();
  }

  function suspend() {
    if (current) stop(current, true);
    player?.audio.pause();
  }
  window.addEventListener('blur', suspend);
  window.addEventListener('pagehide', suspend);
  document.addEventListener('visibilitychange', () => { if (document.hidden) suspend(); });

  async function invoke(method, args) {
    const d = current;
    switch (method) {
      case 'clear': return clear();
      case 'bindRecordingDraft': case 'bindLongMeeting':
        return bind(args, method === 'bindLongMeeting');
      case 'loadPlayback': {
        if (d?.active || d?.starting || !focused()) fail('audio_interrupted');
        unload();
        const audio = new Audio();
        const url = URL.createObjectURL(new Blob([args.bytes], {type:'audio/wav'}));
        player = {audio, url, durationMs:args.durationMs};
        audio.src = url;
        return {durationMs:args.durationMs};
      }
      case 'pause': player?.audio.pause(); return;
      case 'play': case 'seek': case 'playbackStatus': {
        if (!player) fail('not_loaded');
        const {audio, durationMs} = player;
        if (audio.error) { unload(); fail('unsupported'); }
        if (method === 'seek') { audio.currentTime = Math.min(args.positionMs, durationMs) / 1000; return; }
        if (method === 'play') {
          if (!focused()) fail('audio_interrupted');
          try { await audio.play(); }
          catch { if (player?.audio === audio) unload(); fail('audio_interrupted'); }
          return;
        }
        return {durationMs, positionMs:Math.min(durationMs, Math.round(audio.currentTime * 1000)),
          playing:!audio.paused, completed:audio.ended};
      }
    }
    if (!d) fail('draft_unavailable');
    if (method === 'deleteRecordingDraft' || method === 'deleteLongMeeting' || method === 'discardRecording') {
      stop(d, true);
      unload();
      await d.tail;
      if (current !== d) fail('audio_interrupted');
      await transaction(d, 'readwrite', store => {
        store.delete(d.id);
        store.delete(IDBKeyRange.bound([d.id, 0], [d.id, 1440]));
      });
      reset(d);
      d.key = null;
      return;
    }
    if (d.corrupt) fail('draft_corrupt');
    switch (method) {
      case 'startRecording': case 'startLongMeeting': return start(d);
      case 'pauseRecording': case 'pauseLongMeeting':
      case 'resumeRecording': case 'resumeLongMeeting':
        if (!d.active || !focused()) fail('audio_interrupted');
        d.paused = method.startsWith('pause');
        d.stream.getAudioTracks()[0].enabled = !d.paused;
        d.last = performance.now();
        if (d.paused) checkpoint(d);
        break;
      case 'stopRecording': case 'stopLongMeeting': stop(d, false); break;
      case 'recordingStatus': case 'longMeetingStatus': break;
      case 'readLongMeetingSegment': return read(d, args.index);
      case 'restoreRecordingDraft': return read(d, 0, true);
      default: fail('unsupported');
    }
    if (!d.active || d.paused) await d.tail;
    if (d.error) fail(d.error);
    if (method === 'stopRecording') return read(d, 0);
    return status(d);
  }

  window.qxbAudio = Object.freeze({
    get canStore() { return canStore(); },
    get canRecord() { return canRecord(); },
    canPlay,
    async invoke(method, args) {
      try { return (await invoke(method, args)) ?? null; }
      catch (error) {
        if (error.name === 'NotAllowedError') return {error:'permission_denied'};
        if (error.name === 'QuotaExceededError') return {error:'draft_quota'};
        return {error:/^[a-z_]+$/.test(error.message) ? error.message : 'audio_unavailable'};
      }
    }
  });
})();
