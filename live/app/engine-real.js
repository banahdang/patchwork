// The real engine behind the same interface as fake-engine.js: on(), start(), stop(), cancel(), server, job.
// Speaks live/net/PROTOCOL.md 0.2; a server that only knows 0.1 is served as before (the rest is hidden). The transport rules are those of the phone page (live/net/web/app.js).
// Events: server, tick, phase, progress, conn, cancelled, bundle, message {t, buf | msg}. Times t: seconds since the first picture was taken.
(() => {
  'use strict';
  const MAX_OFFLINE = 12, MAX_WAY_S = 1.5, MAX_BUFFERED = 1500000; // as in the phone page
  const IDLE_MS = 120000, POLL_S = 10; // nobody touches the page for two minutes: stop asking, or an open tab would keep a sleeping kind of server awake (and paid for)
  const LATE_MS = 40; // a picture this much later than its moment in the film: the film waits for it, and that wait is kept apart from the delay
  const PHOTO_STEP_S = 2.5; // 0.2: photos this far apart in the film's time are all used
  const now = () => performance.now(), sleep = (ms) => new Promise((ok) => setTimeout(ok, ms)), enc = new TextEncoder(), { Source, grab, DEFAULTS } = window.LiveFrames, { plain } = window.LivePaint;
  const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[s.length >> 1] : null; };
  function pack(head, payload) { const h = enc.encode(JSON.stringify(head)), out = new Uint8Array(4 + h.length + payload.length); new DataView(out.buffer).setUint32(0, h.length, true); out.set(h, 4); out.set(payload, 4 + h.length); return out; }
  function device() {
    const ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1), m = /Android[^;]*; ([^;)]+)/.exec(ua);
    if (ios) return { id: 'iphone', model: 'iPhone', platform: 'ios', ua }; if (m) return { id: /SM-S911|S23/.test(ua) ? 's23' : 'android', model: m[1], platform: 'android', ua };
    return { id: 'desktop', model: /Macintosh/.test(ua) ? 'Mac' : 'Desktop', platform: 'desktop', ua };
  }
  // what the person pasted -> { base, key } or { error }. The key stays behind '#', it never goes into a request line
  function parseAddress(text) {
    const found = String(text).match(/https?:\/\/[^\s"'<>]+/g); text = found ? found.find((x) => /#(t|k)=/.test(x)) || found[0] : String(text); // also a whole line of the log: APP_URL=https://...
    let u; try { u = new URL(/^[a-z]+:\/\//i.test(text.trim()) ? text.trim() : `https://${text.trim()}`); } catch { return { error: '주소 모양이 아닙니다' }; }
    const home = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(u.hostname), p = new URLSearchParams(u.hash.slice(1));
    if (u.protocol !== 'https:' && !(u.protocol === 'http:' && home)) return { error: 'https로 시작하는 주소만 쓸 수 있습니다' };
    if (location.protocol === 'https:' && u.protocol === 'http:') return { error: 'https 화면에서는 http 주소에 연결할 수 없습니다' };
    return { base: u.origin, key: p.get('t') || p.get('k') || '' };
  }

  const STATE = { preparing: 'preparing', ready: 'on', busy: 'busy', closing: 'closing', error: 'failed' };
  const newer = (v) => { const [a, b] = String(v || '0.1').split('.').map(Number); return a > 0 || b >= 2; };
  const hex = (buf) => [...new Uint8Array(buf)].map((x) => x.toString(16).padStart(2, '0')).join('');

  const knock = (base) => new Promise((ok) => { let ws; const end = (v) => { clearTimeout(t); if (ws) { ws.onopen = ws.onerror = ws.onclose = null; ws.close(); } ok(v); }, t = setTimeout(() => end(null), 6000); try { ws = new WebSocket(`${base.replace(/^http/, 'ws')}/ws`); } catch { return end(null); } ws.onopen = () => end({}); ws.onerror = ws.onclose = () => end(null); });

  class RealEngine {
    // linked: a server that lets this page read its answers although it has another address (the GPU server behind the entrance). gate: may it be touched now?
    constructor({ base, key, linked = false, gate = null, open = false }) {
      this.real = true; this.base = base; this.key = key; this.same = base === location.origin; this.linked = linked; this.gate = gate; this.open = open; /* F-005: that server allows this page by its LIVE_ORIGINS */ this.readable = this.same || linked || open; this.subs = []; this.job = null;
      // v: null = the server has not said it yet. info: its last answer to GET /api/server (only a page from the server itself may read it). standIn: null = not known
      this.server = { state: 'checking', v: null, needsKey: null, badKey: false, instance: null, info: null, at: null, standIn: null, maxAhead: 30 };
      this.isDrawn = () => true; this.timer = setInterval(() => this.tick(), 1000); this.wait = 0; this.used = now(); this.use = () => { if (this.resting) this.wait = 0; this.used = now(); }; for (const k of ['pointerdown', 'keydown']) addEventListener(k, this.use, true); this.vis = () => this.visible(); document.addEventListener('visibilitychange', this.vis); this.check();
    }
    close() { clearInterval(this.timer); document.removeEventListener('visibilitychange', this.vis); for (const k of ['pointerdown', 'keydown']) removeEventListener(k, this.use, true); if (this.job) this.cancel('user'); this.subs = []; this.closed = true; }
    on(fn) { this.subs.push(fn); }
    emit(type, data) { for (const f of this.subs) f(type, data); }
    get host() { return new URL(this.base).host; }
    get resting() { return now() - this.used >= IDLE_MS; }
    get modern() { return newer(this.server.v); } // 0.2: films, options, cancel
    get choices() { return this.server.info && this.server.info.choices; }
    get limits() { return (this.server.info && this.server.info.limits) || null; }
    // seconds until the end / dollars so far, carried on from the last answer. null = the server does not say
    get left() { const s = this.server; return s.info && s.info.left_s != null ? Math.max(0, s.info.left_s - this.age) : null; }
    get spent() { const i = this.server.info; return i && i.spent_usd != null ? i.spent_usd + (i.price_per_h || 0) * this.age / 3600 : null; }
    get age() { return this.server.at == null ? 0 : (now() - this.server.at) / 1000; }

    // ---------------------------------------------------------------- the server
    async ask(path, opt = {}) { const c = new AbortController(), t = setTimeout(() => c.abort(), opt.ms || 6000); try { return await fetch(this.base + path, { cache: 'no-store', signal: c.signal, ...(this.key && path !== '/healthz' ? { headers: { Authorization: `Bearer ${this.key}` } } : {}) }); } finally { clearTimeout(t); } }
    // another address: its answers may not be read from here, and the page's own rules (CSP) forbid even asking. A WebSocket is allowed: does it open?
    knock() { return knock(this.base); }
    async health() { // -> its answer; {} = something answers but it may not be read from here; null = nothing there
      if (!this.readable) return this.knock();
      try { const r = await this.ask('/healthz'); return r.ok ? plain(await r.json()) : null; } catch { return null; }
    }
    check() { return this.checking || (this.checking = this.look().finally(() => { this.checking = null; })); }
    async look() {
      const s = this.server, was = JSON.stringify([s.state, s.info, s.badKey]); let h = null; const open = !this.gate || !!this.job || await this.gate(); if (!open) s.info = null;
      if (!s.info && open) h = await this.health(); // the first time, and whenever the detailed answer failed
      if (h) { if (h.instance != null) Object.assign(s, { space: h.space || null, v: h.v || '0.1', needsKey: h.needs_key, instance: h.instance, state: h.error ? 'failed' : h.closing ? 'closing' : !h.ready ? 'preparing' : h.busy ? 'busy' : 'on' }); else s.state = 'reachable'; } else if (!s.info) s.state = 'off';
      if (open && this.readable && this.modern && s.state !== 'off' && !s.badKey && (this.key || s.needsKey === false)) { // a wrong key is never tried twice: the server counts them
        try {
          const r = await this.ask('/api/server');
          if (r.status === 401) { s.badKey = true; s.info = null; } else if (r.ok) { const i = plain(await r.json()); Object.assign(s, { info: i, at: now(), v: i.v, instance: i.instance, standIn: !!i.stand_in, state: STATE[i.state] || 'on' }); } else s.info = null;
        } catch { s.info = null; const again = await this.health(); s.state = again ? s.state : 'off'; }
      }
      this.wait = s.state === 'preparing' || (this.linked && s.state === 'off') ? 3 : this.readable ? POLL_S : 30;
      if (JSON.stringify([s.state, s.info, s.badKey]) !== was) this.emit('server', s); return s.state;
    }
    tick() { if (!document.hidden && !this.resting && (!this.job || this.server.info) && --this.wait <= 0 && !this.checking) this.check(); if (document.hidden) return; if (this.job) this.job.slow(); this.emit('tick', this.server); }
    visible() { if (!document.hidden && !this.job) this.check(); if (this.job) this.job.visible(); }

    // ---------------------------------------------------------------- one run
    // o: { id, kind: video | photos | camera, files | source, pace, options, capture: { fps, side, quality, gps }, video, tap, cam }
    start(o) { this.job = new Job(this, o); this.job.begin(); return this.job; }
    stop(why) { if (this.job) this.job.stop(why); } // end here, wait for the result
    cancel(why) { if (this.job) this.job.leave(why === 'user' ? 'user' : why); } // no result wanted: the server gets free at once
    ended(j) { if (this.job === j) this.job = null; this.wait = 1; }
    // how a chosen set becomes pictures: the same for the first run and for "again"
    plan(kind, pace, cap) { const m = this.modern, l = this.limits || { session_s: 300, frames: 1500 }; return kind === 'photos' ? { ...cap, step: m ? PHOTO_STEP_S : 1 / cap.fps, most: m ? l.frames : Math.floor(l.session_s * cap.fps) } : { ...cap, first_s: this.longest(kind, pace, cap.fps) }; }
    longest(kind, pace, fps) { const l = this.limits || { session_s: 300, frames: 1500 }; return pace === 'max' ? Math.min(600, Math.floor(l.frames / fps)) : l.session_s; } // seconds of film

    // the files the server made of a finished run, in parts: { 'map.ply': ArrayBuffer, 'numbers.json': ..., 'refined.ply'? }
    async take(res, step) {
      if (!res.id) throw new Error(res.why || '서버가 결과 파일을 만들지 못했습니다'); if (!this.readable || !/^\/api\/results\/[\w-]+\/$/.test(res.path)) throw new Error('다른 주소의 화면에서는 받을 수 없습니다');
      const out = {}, all = res.files.reduce((a, f) => a + f.parts, 0); let n = 0;
      for (const f of res.files) {
        const buf = new Uint8Array(f.bytes); let o = 0;
        for (let k = 0; k < f.parts; k++) {
          let a = null; for (let tries = 0; !a; tries++) { try { const r = await this.ask(`${res.path}${encodeURIComponent(f.name)}?part=${k}`, { ms: 60000 }); if (r.status === 404 || r.status === 401) throw Object.assign(new Error('시간이 지나 서버에서 지워졌습니다'), { gone: true }); if (!r.ok) throw new Error(`${r.status}`); a = new Uint8Array(await r.arrayBuffer()); } catch (e) { if (e.gone || this.closed || tries >= 3) throw e.gone ? e : new Error('연결이 끊겨 다 받지 못했습니다'); await sleep(700 * (tries + 1)); } }
          if (o + a.length > f.bytes) throw new Error('받은 파일의 크기가 다릅니다'); buf.set(a, o); o += a.length; if (step) step(++n / all);
        }
        if (o !== f.bytes || (f.sha256 && window.crypto && crypto.subtle && hex(await crypto.subtle.digest('SHA-256', buf)) !== f.sha256)) throw new Error('받은 파일이 서버의 것과 다릅니다'); out[f.name] = buf.buffer;
      }
      return out;
    }
  }

  class Job {
    constructor(engine, o) {
      Object.assign(this, { e: engine, o, cap: { ...DEFAULTS, ...o.capture }, ws: null, resume: null, seq: 0, sent: 0, dropped: 0, unacked: new Map(), taken: [], shown: [], first: [], rtt: [], tries: 0, offAt: null, t0: null, phase: '', stopped: false, over: false, welcome: null, encoding: false, gps: null, bytes: 0, rejected: {}, backlog: 0, done: 0, slip: 0, slips: [], stalls: 0, queued: 0, tBegin: now(), tMap: null, max: o.kind !== 'camera' && o.pace === 'max', v: engine.server.v ? (engine.modern ? '0.2' : '0.1') : '0.2' });
      this.reused = !!(o.source && o.source.done); if (o.kind !== 'camera') this.src = o.source || new Source(o.kind, o.files, engine.plan(o.kind, o.pace, { fps: this.cap.fps, side: this.cap.side, quality: this.cap.quality }));
    }
    get modern() { return this.v !== '0.1'; }
    get t() { return this.t0 == null ? 0 : (now() - this.t0) / 1000; }
    get total() { return this.src ? this.src.total : null; }
    get made() { return this.src ? this.src.list.length : null; }
    text(o) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(o)); }
    ping() { this.text({ type: 'ping', t0: now() }); }
    setPhase(p) { if (this.phase !== p && !this.over) { this.phase = p; this.e.emit('phase', { phase: p }); } }

    async begin() {
      await null; // the caller gets the job before anything can go wrong
      this.pinger = setInterval(() => this.ping(), 2000); this.awake();
      if (this.o.kind === 'camera') { this.gpsOn(); this.setPhase('connect'); return this.connect(); }
      this.setPhase('extract'); this.src.onstep = () => { if (!this.over) this.e.emit('progress', { phase: 'extract', done: this.src.total ? this.src.list.length / this.src.total : 0, n: this.src.list.length, of: this.src.total }); };
      this.src.run();
      // start sending as soon as the rest of the pictures will surely be ready in time: the film then runs at its real speed
      // as fast as possible: all pictures first, or the speed of this browser would be taken for the speed of the server
      while (!this.over && !this.src.error && !(this.src.done || (!this.max && this.src.list.length >= Math.min(this.src.total, 3 * this.cap.fps) && this.src.left() < 0.7 * this.src.length))) await sleep(40); // the rest is made while the first ones are on their way
      if (this.over) return; if (this.src.error) return this.fail(this.src.error);
      this.setPhase('connect'); this.connect();
    }
    fail(err) {
      const M = { unread: this.o.kind === 'video' ? '이 브라우저가 영상을 읽지 못했습니다. 아이폰 고효율(HEVC) 영상이면 사파리에서 열거나, 아이폰 설정의 카메라 포맷을 "높은 호환성"으로 바꿔 찍어 보세요' : '이 브라우저가 사진을 읽지 못했습니다. JPG나 PNG로 바꿔 넣어 보세요', time: '영상을 여는 데 너무 오래 걸려 멈췄습니다. 더 짧은 영상으로 해 보세요' };
      this.leave('failed', M[err.code] || err.message);
    }

    // ---------------------------------------------------------------- connection
    connect() {
      if (this.over) return; let ws; try { ws = new WebSocket(`${this.e.base.replace(/^http/, 'ws')}/ws`); } catch { return this.leave('refused', '이 화면에서는 서버에 연결할 수 없습니다. 받은 주소를 직접 여세요'); }
      ws.binaryType = 'arraybuffer'; this.ws = ws; let refused = null;
      ws.onopen = () => ws.send(JSON.stringify(this.hello()));
      ws.onmessage = (ev) => { if (this.over || this.ws !== ws) return; const t = now(); if (typeof ev.data !== 'string') return this.on3d(ev.data, t); const m = plain(JSON.parse(ev.data)); if (m.type === 'error' && m.code !== 'message') refused = m; else this.onText(m, t); };
      ws.onclose = () => {
        if (this.ws !== ws || this.over) return; this.ws = null;
        if (refused && refused.code === 'bad_hello' && this.modern && !this.welcome && this.e.server.v == null) { this.v = this.e.server.v = '0.1'; if (this.max) { this.max = false; if (this.o.kind === 'photos') this.src.list.forEach((f, i) => { f.ts = i / this.cap.fps; }); } return this.connect(); } // an old server at another address: speak its language
        if (refused && refused.code === 'token') this.e.server.badKey = true;
        if (refused && refused.retry_s == null) return this.leave('refused', refused.code === 'bad_options' ? this.unoffered(refused) : refused.message);
        if (refused) { this.offAt = null; if (this.tQueue == null) this.tQueue = now(); this.e.emit('conn', { state: 'waiting', code: refused.code, message: now() - (this.e.freed || -1e9) < 20000 && refused.code !== 'loading' ? '방금 그만둔 시험을 서버가 정리하는 중입니다' : refused.message }); this.again = setTimeout(() => this.connect(), (now() - (this.e.freed || -1e9) < 20000 ? Math.min(1, refused.retry_s) : refused.retry_s) * 1000); return; } // loading, busy, preparing
        if (this.offAt == null) this.offAt = now(); this.tries++;
        if (now() - this.offAt > (this.resume ? 40000 : 12000)) return this.offline(); // the server keeps a session for 30 s
        this.e.emit('conn', { state: this.resume ? 'lost' : 'connecting' }); this.again = setTimeout(() => this.connect(), Math.min(3000, 300 * this.tries));
      };
    }
    async offline() { const h = await this.e.health(); if (this.over) return; this.leave('gone', h ? '서버는 켜져 있지만 실시간 연결이 되지 않습니다. 와이파이와 이동통신을 바꿔 보세요' : '서버에 닿지 않습니다. 서버가 꺼졌거나 주소가 바뀌었을 수 있습니다'); }
    unoffered(m) { // bad_options: the server's words are English
      const N = { preset: '계산 방식', refine: '다듬기', compare: '한꺼번에 계산과 비교', mesh: '3D 모델 만들기', 'capture.pace': '처리 속도', 'capture.source': '자료 종류' }, V = { preview: '빠른 미리보기', balanced: '균형', precise: '정밀', real: '실제 속도', max: '최대 속도', off: '만들지 않음', surface: '보이는 겉면만', print: '프린트용', false: '끔', true: '켬' };
      this.e.server.info = null; return `이 서버에서는 고른 ${N[m.field] || '설정'}을(를) 쓸 수 없습니다${(m.allowed || []).length ? ` (쓸 수 있는 것: ${m.allowed.map((v) => V[v] || v).join(', ')})` : ''}. 설정을 바꿔 다시 시작하세요`;
    }
    hello() {
      const h = { type: 'hello', protocol: 'patchwork-live-net', v: this.v, token: this.e.key }; if (this.resume) return { ...h, resume: this.resume };
      const cam = !this.src, d = device(), capture = { mode: cam ? 'gum' : 'synthetic', fps: this.cap.fps, long_side: this.cap.side, quality: this.cap.quality, reference_space: null }; // 0.1 has no mode for a film: "synthetic" keeps it apart from what phones measured
      if (!this.modern) return { ...h, device: { ...d, platform: d.platform === 'desktop' ? null : d.platform }, clock: { t_ms: now(), utc_ms: Date.now() }, pose_convention: 'patchwork-gl-c2w-v1', capture };
      Object.assign(capture, { mode: cam ? 'gum' : 'upload', source: cam ? 'camera' : this.o.kind === 'photos' ? 'images' : 'video', pace: this.max ? 'max' : 'real' });
      return { ...h, device: d, clock: { t_ms: now(), utc_ms: Date.now() }, pose_convention: 'patchwork-gl-c2w-v1', capture, options: { ...this.o.options, result: this.e.readable } }; // the files can only be fetched by a page that may read this server's answers
    }
    onText(m, t) {
      if (m.type === 'pong') { this.rtt.push([t - m.t0 - (m.t2 - m.t1), (m.t1 - m.t0 + (m.t2 - t)) / 2]); this.text({ type: 'clock', samples: [[m.t0, m.t1, m.t2, t]] }); }
      else if (m.type === 'welcome') {
        this.resume = m.resume; this.tries = 0; if (this.tQueue != null) { this.queued += now() - this.tQueue; this.tQueue = null; } this.offAt = null; this.welcome = this.welcome || { session_id: m.session_id, method: m.method, preset: m.preset, window: m.window, stride: m.stride, max_session_s: m.max_session_s, stand_in: /^SYN-/.test(m.method || ''), v: m.v || '0.1', settings: m.settings || null, options: m.options || null, source: m.source || null, pace: m.pace || 'real' }; Object.assign(this.e.server, { standIn: this.welcome.stand_in, v: this.welcome.v }); if (m.max_ahead) this.ahead = m.max_ahead;
        if (!m.resumed && this.o.tap != null) this.text({ type: 'start', t_tap: this.o.tap, t_camera: this.o.cam, t_welcome: t });
        for (let i = 0; i < 8; i++) setTimeout(() => this.ping(), 40 * i);
        for (const [, b] of [...this.unacked].sort((a, b) => a[0] - b[0])) this.ws.send(b.msg);
        this.e.emit('conn', { state: m.resumed ? 'back' : 'ok', welcome: this.welcome });
        if (this.stopped) this.text({ type: 'stop', last_seq: this.seq - 1 }); else if (!this.running) { this.running = true; this.setPhase('map'); if (this.src) this.play(); else this.film(); }
      } else if (m.type === 'ack') { this.unacked.delete(m.seq); if (m.backlog != null) this.backlog = m.backlog; if (m.result !== 'ok' && m.result !== 'duplicate') this.rejected[m.result] = (this.rejected[m.result] || 0) + 1; }
      else if (m.type === 'status') { if (m.backlog != null) this.backlog = m.backlog; if (m.taken != null) this.done = m.taken; if (this.max) this.e.emit('progress', { phase: 'map', done: this.done / this.total, n: this.done, of: this.total });
        if (this.stopped) this.setPhase(this.max && !this.why && m.after === 'map' && m.backlog > 0 ? 'map' : m.after === 'accuracy' ? 'accuracy' : m.after === 'mesh' ? 'mesh' : m.after === 'save' ? 'save' : 'refine'); m.page = this.page(); this.send({ t: this.t, msg: m }); }
      else if (m.type === 'final') { m.page = this.page(); this.setPhase('done'); this.send({ t: this.t, msg: m }); this.end(); }
    }
    page() { return { sent: this.sent, dropped: this.dropped, bytes: this.bytes, rejected: this.rejected, rtt_ms: this.rtt.length ? Math.min(...this.rtt.slice(-5).map((r) => r[0])) : null, rtt_median_ms: median(this.rtt.map((r) => r[0])), shown_ms: median(this.shown), first_ms: median(this.first) }; }
    send(e) { this.e.emit('message', e); }
    on3d(buf, tRecv) {
      const h = window.Live3D.unpack(buf)[0], ev = { t: (tRecv - (this.t0 || tRecv)) / 1000, buf, head: h, ...(this.max ? { film: this.done } : {}) }; this.send(ev); // the page queues its drawing here, so it runs before the frame below
      if (h.type === 'map') this.tMap = tRecv; if (h.type !== 'map' && h.type !== 'preview') return;
      requestAnimationFrame(() => { if (this.over || !this.e.isDrawn(ev)) return; requestAnimationFrame(() => { // stamped one frame after drawing, and only when it really was on the screen
        const t = now(), f = h.type === 'map' ? h.tracking.newest_frame : h.frames.length ? h.frames[h.frames.length - 1][0] : null, c = f == null ? null : this.taken[f]; if (!this.max) ev.s = this.t;
        this.text(h.type === 'map' ? { type: 'shown', map_id: h.map_id, t_recv: tRecv, t_shown: t } : { type: 'preview_shown', preview_id: h.preview_id, t_recv: tRecv, t_shown: t });
        if (this.max || c == null || (h.type === 'map' && h.covers !== h.update) || (h.type === 'preview' && !h.frames[h.frames.length - 1][1])) return;
        if (f > (this.seen == null ? -1 : this.seen)) { this.seen = f; this.first.push(t - c); } if (h.type === 'map' && f !== this.newest) { this.newest = f; this.shown.push(t - c); }
      }); });
    }

    // ---------------------------------------------------------------- pictures up
    room() { return !this.encoding && this.unacked.size < (this.ws && this.ws.readyState === 1 ? Math.max(3, Math.ceil(MAX_WAY_S * this.cap.fps)) : MAX_OFFLINE) && (!this.ws || this.ws.bufferedAmount < MAX_BUFFERED); }
    async put(blob, w, h, tCapture, src, tMedia, slip = 0) {
      this.encoding = true;
      try {
        const a = new Uint8Array(await (await blob).arrayBuffer()); if (this.stopped || this.over) return; const seq = this.seq++, head = { type: 'frame', seq, t_capture: tCapture, t_capture_src: src, t_send: now(), w, h, dropped: this.dropped, ...(tMedia == null || !this.modern ? {} : { t_media: tMedia }) };
        if (this.t0 == null) this.t0 = tCapture; if (this.gps) { head.gps = this.gps; this.gps = null; }
        const msg = pack(head, a); this.unacked.set(seq, { msg, t: tCapture }); this.taken[seq] = tCapture; this.slips[seq] = slip; this.sent++; this.bytes += a.length; this.source = src; if (this.ws && this.ws.readyState === 1 && this.resume) this.ws.send(msg); // else: after the reconnect
      } catch { this.dropped++; } finally { this.encoding = false; }
    }
    film() { this.offGrab = grab(this.o.video, this.cap, { active: () => !this.stopped && !document.hidden, room: () => this.room(), skip: () => { this.dropped++; }, send: (b, w, h, t, s) => this.put(b, w, h, t, s) }); }
    async rush() { // as fast as the server takes them. No picture is ever left out: wait instead
      let i = 0; const room = () => this.ws && this.ws.readyState === 1 && this.resume && this.backlog + this.unacked.size < (this.ahead || 30) && this.ws.bufferedAmount < MAX_BUFFERED;
      while (!this.stopped && !this.over && i < this.src.list.length && !this.rejected.closed) { if (!room()) { await sleep(15); continue; } const f = this.src.list[i++]; await this.put(f.blob, f.w, f.h, now(), 'replay', Math.round(f.ts * 1e6) / 1e3); this.at = i; }
      this.stop();
    }
    async play() { // the film at its real speed: a picture goes out at the moment it would have been taken
      if (this.max) return this.rush();
      const first = this.src.list[0] ? this.src.list[0].ts * 1000 : 0, start = now() + 200, max = (this.welcome.max_session_s || 1e9) - 2; let i = 0, due = start + first; this.t0 = due; // slip: how long the film has stood still so far, because the next picture was not ready
      while (!this.stopped && !this.over) {
        const f = this.src.list[i]; if (!f) { if (this.src.done) break; if (this.src.error) { this.srcError = this.src.error; break; } this.starved = now() > due + 1000 / this.cap.fps + LATE_MS; await sleep(20); continue; }
        due = start + this.slip + f.ts * 1000; const late = this.src.at[i] - due; if (late > LATE_MS) { this.slip += late; this.stalls++; due += late; } this.starved = false;
        if (f.ts + this.slip / 1000 > max) { this.short = true; break; } if (now() < due) { await sleep(Math.min(50, due - now())); continue; }
        if (this.room()) await this.put(f.blob, f.w, f.h, due, this.modern ? 'replay' : 'synthetic', Math.round(f.ts * 1e6) / 1e3, this.slip); else this.dropped++; i++; this.at = i;
        if (!this.over) this.e.emit('progress', { phase: 'map', done: i / this.src.total, n: i, of: this.src.total });
      }
      this.stop();
    }
    // what the person waited for, in seconds: from the start button to the last 3D of the stream. Waiting for somebody else's run is not counted. extract: until the pictures were ready
    get waited() { const s = this.src, q = this.queued / 1000, extract = !s || this.reused ? 0 : s.took != null ? s.took : (now() - this.tBegin) / 1000; return { total_s: ((this.tMap || now()) - this.tBegin) / 1000 - q, extract_s: extract, queue_s: q, reused: this.reused, slip_s: this.slip / 1000, stalls: this.stalls }; }
    late() { const u = this.unacked.values().next().value; return u ? now() - u.t : 0; }
    slow() { this.linkLate = !this.max && this.phase === 'map' && this.late() > 2500; }
    stop(why) {
      if (this.stopped || this.over) return; if (!this.running) return this.leave('user'); this.stopped = true; this.why = why || ''; this.tEnd = this.t; if (this.src) this.src.stop(); this.shut(); if (!this.max || why) this.setPhase('refine'); this.text({ type: 'stop', last_seq: this.seq - 1 });
    }
    shut() { if (this.offGrab) this.offGrab(); this.offGrab = null; if (this.gpsId != null) navigator.geolocation.clearWatch(this.gpsId); this.gpsId = null; if (this.lock) this.lock.release().catch(() => {}); this.lock = null; }
    leave(why, message) { // without the result. 0.2: "cancel", the server drops what waits and is free at once; 0.1 only knows "stop" and finishes what it has
      if (this.over) return; if (this.resume && this.modern) { this.text({ type: 'cancel' }); this.e.freed = now(); } else if (this.resume && !this.stopped) this.text({ type: 'stop', last_seq: this.seq - 1 }); this.stopped = true; if (this.src) this.src.stop(); this.end(); this.e.emit('cancelled', { why, message: message || '' });
    }
    end() { this.over = true; this.shut(); clearInterval(this.pinger); clearTimeout(this.again); if (this.src) this.src.onstep = null; if (this.ws) { this.ws.onclose = null; this.ws.close(); this.ws = null; } this.e.ended(this); }
    gpsOn() { if (!this.cap.gps || !navigator.geolocation) return; this.gpsId = navigator.geolocation.watchPosition((p) => { const c = p.coords; this.gps = { t_utc_ms: p.timestamp, lat: c.latitude, lon: c.longitude, alt: c.altitude, h_acc: c.accuracy, v_acc: c.altitudeAccuracy, speed: c.speed, heading: Number.isFinite(c.heading) ? c.heading : null }; }, () => {}, { enableHighAccuracy: true }); }
    async awake() { try { const l = await navigator.wakeLock.request('screen'); if (this.over || (this.stopped && !this.src)) l.release(); else this.lock = l; } catch { this.lock = null; } }
    visible() { // the browser stops timers and camera in the background; longer than the server waits: end with what was sent
      if (this.over || !this.running) return; if (document.hidden) { this.hiddenAt = now(); return; } const away = this.hiddenAt == null ? 0 : now() - this.hiddenAt; this.hiddenAt = null;
      if (!this.src && !this.stopped && away > 20000) return this.stop('화면을 오래 벗어나서 여기까지로 마쳤습니다'); if (!this.src && !this.stopped) this.o.video.play().catch(() => {}); this.awake(); this.ping();
    }
  }
  window.LiveReal = { RealEngine, parseAddress, knock };
})();
