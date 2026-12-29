// The real engine behind the same interface as fake-engine.js: on(), start(), stop(), cancel(), server, job.
// Speaks live/net/PROTOCOL.md 0.1 exactly as the phone page (live/net/web/app.js) does; the transport rules are ported from there.
// Events: server, tick, phase, progress, conn, cancelled, message {t, buf | msg}. Times t: seconds since the first picture was taken.
(() => {
  'use strict';
  const VERSION = '0.1', MAX_OFFLINE = 12, MAX_WAY_S = 1.5, MAX_BUFFERED = 1500000; // as in the phone page
  const IDLE_MS = 120000; // nobody touches the page: stop asking, or an open tab would keep a sleeping kind of server awake (and paid for)
  const now = () => performance.now(), sleep = (ms) => new Promise((ok) => setTimeout(ok, ms)), enc = new TextEncoder(), { Source, grab, DEFAULTS } = window.LiveFrames;
  const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[s.length >> 1] : null; };
  function pack(head, payload) { const h = enc.encode(JSON.stringify(head)), out = new Uint8Array(4 + h.length + payload.length); new DataView(out.buffer).setUint32(0, h.length, true); out.set(h, 4); out.set(payload, 4 + h.length); return out; }
  function device() {
    const ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1), m = /Android[^;]*; ([^;)]+)/.exec(ua);
    if (ios) return { id: 'iphone', model: 'iPhone', platform: 'ios', ua }; if (m) return { id: /SM-S911|S23/.test(ua) ? 's23' : 'android', model: m[1], platform: 'android', ua };
    return { id: 'desktop', model: /Macintosh/.test(ua) ? 'Mac' : 'Desktop', platform: null, ua };
  }
  // what the person pasted -> { base, key } or { error }. The key stays behind '#', it never goes into a request line
  function parseAddress(text) {
    let u; try { u = new URL(/^[a-z]+:\/\//i.test(text.trim()) ? text.trim() : `https://${text.trim()}`); } catch { return { error: '주소 모양이 아닙니다' }; }
    const home = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(u.hostname), p = new URLSearchParams(u.hash.slice(1));
    if (u.protocol !== 'https:' && !(u.protocol === 'http:' && home)) return { error: 'https로 시작하는 주소만 쓸 수 있습니다' };
    if (location.protocol === 'https:' && u.protocol === 'http:') return { error: 'https 화면에서는 http 주소에 연결할 수 없습니다' };
    return { base: u.origin, key: p.get('t') || p.get('k') || '' };
  }

  class RealEngine {
    constructor({ base, key }) {
      this.real = true; this.base = base; this.key = key; this.same = base === location.origin; this.subs = []; this.job = null; this.price = null; this.sources = new Map();
      // left, spent, price: the protocol does not carry them yet (engine card L-010). null = not known, never guessed
      this.server = { state: 'checking', left: null, spent: null, since: null, needsKey: null, instance: null, info: null };
      this.isDrawn = () => true; this.timer = setInterval(() => this.tick(), 1000); this.wait = 0; this.used = now(); this.use = () => { if (now() - this.used > IDLE_MS) this.wait = 0; this.used = now(); }; for (const k of ['pointerdown', 'keydown']) addEventListener(k, this.use, true); this.vis = () => this.visible(); document.addEventListener('visibilitychange', this.vis); this.check();
    }
    close() { clearInterval(this.timer); document.removeEventListener('visibilitychange', this.vis); for (const k of ['pointerdown', 'keydown']) removeEventListener(k, this.use, true); if (this.job) this.cancel('user'); this.subs = []; }
    on(fn) { this.subs.push(fn); }
    emit(type, data) { for (const f of this.subs) f(type, data); }
    get host() { return new URL(this.base).host; }

    // ---------------------------------------------------------------- the server
    async health() { // -> its answer; {} = something answers but another address may not read it; null = nothing there
      const ask = async (opt) => { const c = new AbortController(), t = setTimeout(() => c.abort(), 6000); try { return await fetch(`${this.base}/healthz`, { cache: 'no-store', signal: c.signal, ...opt }); } finally { clearTimeout(t); } };
      if (this.same) { try { const r = await ask(); return r.ok ? await r.json() : null; } catch { return null; } }
      try { await ask({ mode: 'no-cors' }); return {}; } catch { return null; }
    }
    async check() {
      this.wait = this.server.state === 'preparing' ? 3 : 10; const h = await this.health(), s = this.server, was = JSON.stringify([s.state, s.info]);
      if (!h) s.state = 'off'; else if (h.instance == null) s.state = 'reachable'; else { s.needsKey = h.needs_key; s.instance = h.instance; s.state = h.error ? 'failed' : h.closing ? 'closing' : !h.ready ? 'preparing' : h.busy ? 'busy' : 'on'; }
      if (JSON.stringify([s.state, s.info]) !== was) this.emit('server', s); return s.state;
    }
    tick() { if (document.hidden) return; if (!this.job && now() - this.used < IDLE_MS && --this.wait <= 0) this.check(); if (this.job) this.job.slow(); this.emit('tick', this.server); }
    visible() { if (!document.hidden && !this.job) this.check(); if (this.job) this.job.visible(); }

    // ---------------------------------------------------------------- one run
    // o: { id, kind: video | photos | camera, files | source, capture: { fps, side, quality, gps }, video, tap, cam }
    start(o) { this.job = new Job(this, o); this.job.begin(); return this.job; }
    stop(why) { if (this.job) this.job.stop(why); } // end here, wait for the result
    cancel(why) { if (this.job) this.job.leave(why === 'user' ? 'user' : why); } // end here, do not wait
    ended(j) { if (this.job === j) this.job = null; this.wait = 1; }
  }

  class Job {
    constructor(engine, o) {
      Object.assign(this, { e: engine, o, cap: { ...DEFAULTS, ...o.capture }, ws: null, resume: null, seq: 0, sent: 0, dropped: 0, unacked: new Map(), taken: [], shown: [], first: [], rtt: [], tries: 0, offAt: null, t0: null, phase: '', stopped: false, over: false, welcome: null, encoding: false, gps: null, bytes: 0, rejected: {} });
      if (o.kind !== 'camera') this.src = o.source || new Source(o.kind, o.files, { fps: this.cap.fps, side: this.cap.side, quality: this.cap.quality });
    }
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
      while (!this.over && !this.src.error && !(this.src.done || (this.src.list.length >= Math.min(this.src.total, 3 * this.cap.fps) && this.src.left() < 0.6 * this.src.length))) await sleep(40);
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
      ws.onmessage = (ev) => { if (this.over || this.ws !== ws) return; const t = now(); if (typeof ev.data !== 'string') return this.on3d(ev.data, t); const m = JSON.parse(ev.data); if (m.type === 'error' && m.code !== 'message') refused = m; else this.onText(m, t); };
      ws.onclose = () => {
        if (this.ws !== ws || this.over) return; this.ws = null;
        if (refused && refused.retry_s == null) return this.leave('refused', refused.message);
        if (refused) { this.offAt = null; this.e.emit('conn', { state: 'waiting', code: refused.code, message: refused.message }); this.again = setTimeout(() => this.connect(), refused.retry_s * 1000); return; } // loading, busy, preparing
        if (this.offAt == null) this.offAt = now(); this.tries++;
        if (now() - this.offAt > (this.resume ? 40000 : 12000)) return this.offline(); // the server keeps a session for 30 s
        this.e.emit('conn', { state: this.resume ? 'lost' : 'connecting' }); this.again = setTimeout(() => this.connect(), Math.min(3000, 300 * this.tries));
      };
    }
    async offline() { const h = await this.e.health(); if (this.over) return; this.leave('gone', h ? '서버는 켜져 있지만 실시간 연결이 되지 않습니다. 와이파이와 이동통신을 바꿔 보세요' : '서버에 닿지 않습니다. 서버가 꺼졌거나 주소가 바뀌었을 수 있습니다'); }
    hello() {
      const h = { type: 'hello', protocol: 'patchwork-live-net', v: VERSION, token: this.e.key }; if (this.resume) return { ...h, resume: this.resume };
      return { ...h, device: device(), clock: { t_ms: now(), utc_ms: Date.now() }, pose_convention: 'patchwork-gl-c2w-v1', capture: { mode: this.src ? 'synthetic' : 'gum', fps: this.cap.fps, long_side: this.cap.side, quality: this.cap.quality, reference_space: null } }; // 0.1 has no mode for a film: "synthetic" keeps it apart from what phones measured
    }
    onText(m, t) {
      if (m.type === 'pong') { this.rtt.push([t - m.t0 - (m.t2 - m.t1), (m.t1 - m.t0 + (m.t2 - t)) / 2]); this.text({ type: 'clock', samples: [[m.t0, m.t1, m.t2, t]] }); }
      else if (m.type === 'welcome') {
        this.resume = m.resume; this.tries = 0; this.offAt = null; this.welcome = this.welcome || { session_id: m.session_id, method: m.method, preset: m.preset, window: m.window, stride: m.stride, max_session_s: m.max_session_s, stand_in: /^SYN-/.test(m.method || '') };
        if (!m.resumed && this.o.tap != null) this.text({ type: 'start', t_tap: this.o.tap, t_camera: this.o.cam, t_welcome: t });
        for (let i = 0; i < 8; i++) setTimeout(() => this.ping(), 40 * i);
        for (const [, b] of [...this.unacked].sort((a, b) => a[0] - b[0])) this.ws.send(b.msg);
        this.e.emit('conn', { state: m.resumed ? 'back' : 'ok', welcome: this.welcome });
        if (this.stopped) this.text({ type: 'stop', last_seq: this.seq - 1 }); else if (!this.running) { this.running = true; this.setPhase('map'); if (this.src) this.play(); else this.film(); }
      } else if (m.type === 'ack') { this.unacked.delete(m.seq); if (m.result !== 'ok' && m.result !== 'duplicate') this.rejected[m.result] = (this.rejected[m.result] || 0) + 1; }
      else if (m.type === 'status') { if (this.stopped) this.setPhase(m.after === 'accuracy' ? 'accuracy' : m.after === 'save' ? 'save' : 'refine'); m.page = this.page(); this.send({ t: this.t, msg: m }); }
      else if (m.type === 'final') { m.page = this.page(); this.setPhase('done'); this.send({ t: this.t, msg: m }); this.end(); }
    }
    page() { return { sent: this.sent, dropped: this.dropped, bytes: this.bytes, rejected: this.rejected, rtt_ms: this.rtt.length ? Math.min(...this.rtt.slice(-5).map((r) => r[0])) : null, rtt_median_ms: median(this.rtt.map((r) => r[0])), shown_ms: median(this.shown), first_ms: median(this.first) }; }
    send(e) { this.e.emit('message', e); }
    on3d(buf, tRecv) {
      const h = window.Live3D.unpack(buf)[0], ev = { t: (tRecv - (this.t0 || tRecv)) / 1000, buf, head: h }; this.send(ev); // the page queues its drawing here, so it runs before the frame below
      if (h.type !== 'map' && h.type !== 'preview') return;
      requestAnimationFrame(() => { if (this.over || !this.e.isDrawn(ev)) return; requestAnimationFrame(() => { // stamped one frame after drawing, and only when it really was on the screen
        const t = now(), f = h.type === 'map' ? h.tracking.newest_frame : h.frames.length ? h.frames[h.frames.length - 1][0] : null, c = f == null ? null : this.taken[f]; ev.s = this.t;
        this.text(h.type === 'map' ? { type: 'shown', map_id: h.map_id, t_recv: tRecv, t_shown: t } : { type: 'preview_shown', preview_id: h.preview_id, t_recv: tRecv, t_shown: t });
        if (c == null || (h.type === 'map' && h.covers !== h.update) || (h.type === 'preview' && !h.frames[h.frames.length - 1][1])) return;
        if (f > (this.seen == null ? -1 : this.seen)) { this.seen = f; this.first.push(t - c); } if (h.type === 'map' && f !== this.newest) { this.newest = f; this.shown.push(t - c); }
      }); });
    }

    // ---------------------------------------------------------------- pictures up
    room() { return !this.encoding && this.unacked.size < (this.ws && this.ws.readyState === 1 ? Math.max(3, Math.ceil(MAX_WAY_S * this.cap.fps)) : MAX_OFFLINE) && (!this.ws || this.ws.bufferedAmount < MAX_BUFFERED); }
    async put(blob, w, h, tCapture, src) {
      this.encoding = true;
      try {
        const a = new Uint8Array(await (await blob).arrayBuffer()); if (this.stopped || this.over) return; const seq = this.seq++, head = { type: 'frame', seq, t_capture: tCapture, t_capture_src: src, t_send: now(), w, h, dropped: this.dropped };
        if (this.t0 == null) this.t0 = tCapture; if (this.gps) { head.gps = this.gps; this.gps = null; }
        const msg = pack(head, a); this.unacked.set(seq, { msg, t: tCapture }); this.taken[seq] = tCapture; this.sent++; this.bytes += a.length; this.source = src; if (this.ws && this.ws.readyState === 1 && this.resume) this.ws.send(msg); // else: after the reconnect
      } catch { this.dropped++; } finally { this.encoding = false; }
    }
    film() { this.offGrab = grab(this.o.video, this.cap, { active: () => !this.stopped && !document.hidden, room: () => this.room(), skip: () => { this.dropped++; }, send: (b, w, h, t, s) => this.put(b, w, h, t, s) }); }
    async play() { // the film at its real speed: a picture goes out at the moment it would have been taken
      const start = now() + 200, max = (this.welcome.max_session_s || 1e9) - 2; let i = 0; this.t0 = start + (this.src.list[0] ? this.src.list[0].ts * 1000 : 0);
      while (!this.stopped && !this.over) {
        const f = this.src.list[i]; if (!f) { if (this.src.done) break; if (this.src.error) { this.srcError = this.src.error; break; } await sleep(20); continue; }
        const due = start + f.ts * 1000; if (f.ts > max) { this.short = true; break; } if (now() < due) { await sleep(Math.min(50, due - now())); continue; }
        if (this.room()) await this.put(f.blob, f.w, f.h, due, 'synthetic'); else this.dropped++; i++; this.at = i;
        this.e.emit('progress', { phase: 'map', done: i / this.src.total, n: i, of: this.src.total });
      }
      this.stop();
    }
    late() { const u = this.unacked.values().next().value; return u ? now() - u.t : 0; }
    slow() { this.linkLate = this.phase === 'map' && this.late() > 2500; }
    stop(why) {
      if (this.stopped || this.over) return; if (!this.running) return this.leave('user'); this.stopped = true; this.why = why || ''; this.tEnd = this.t; if (this.src) this.src.stop(); this.shut(); this.setPhase('refine'); this.text({ type: 'stop', last_seq: this.seq - 1 });
    }
    shut() { if (this.offGrab) this.offGrab(); this.offGrab = null; if (this.gpsId != null) navigator.geolocation.clearWatch(this.gpsId); this.gpsId = null; if (this.lock) this.lock.release().catch(() => {}); this.lock = null; }
    leave(why, message) { // without the result; the server finishes what it has and gets free
      if (this.over) return; if (this.resume && !this.stopped) this.text({ type: 'stop', last_seq: this.seq - 1 }); this.stopped = true; if (this.src) this.src.stop(); this.end(); this.e.emit('cancelled', { why, message: message || '' });
    }
    end() { this.over = true; this.shut(); clearInterval(this.pinger); clearTimeout(this.again); if (this.src) this.src.onstep = null; if (this.ws) { this.ws.onclose = null; this.ws.close(); this.ws = null; } this.e.ended(this); }
    gpsOn() { if (!this.cap.gps || !navigator.geolocation) return; this.gpsId = navigator.geolocation.watchPosition((p) => { const c = p.coords; this.gps = { t_utc_ms: p.timestamp, lat: c.latitude, lon: c.longitude, alt: c.altitude, h_acc: c.accuracy, v_acc: c.altitudeAccuracy, speed: c.speed, heading: Number.isFinite(c.heading) ? c.heading : null }; }, () => {}, { enableHighAccuracy: true }); }
    async awake() { try { const l = await navigator.wakeLock.request('screen'); if (this.over || (this.stopped && !this.src)) l.release(); else this.lock = l; } catch { this.lock = null; } }
    visible() { // the browser stops timers and camera in the background; longer than the server waits: end with what was sent
      if (this.over || !this.running) return; if (document.hidden) { this.hiddenAt = now(); return; } const away = this.hiddenAt == null ? 0 : now() - this.hiddenAt; this.hiddenAt = null;
      if (!this.src && !this.stopped && away > 20000) return this.stop('화면을 오래 벗어나서 여기까지로 마쳤습니다'); if (!this.src && !this.stopped) this.o.video.play().catch(() => {}); this.awake(); this.ping();
    }
  }
  window.LiveReal = { RealEngine, parseAddress };
})();
