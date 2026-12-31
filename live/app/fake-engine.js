// F-001 stand-in for the engine: runs in the browser, makes up a building and plausible numbers. Nothing leaves the page.
// The 3D messages (map, preview, refined) are packed byte for byte as in live/net/PROTOCOL.md, so the page decodes them as it
// will decode the real ones (tests/test_app.py feeds them to live.net.protocol). Server state, upload and progress are NOT in
// the protocol yet: they carry `proposed: true`.
(() => {
  'use strict';
  const FPS = 2, MAX_SECONDS = 40; // the made-up walk is 40 s long
  // preview: the medians of the phone run of 12-24. balanced, precise: made up, never measured on a phone.
  const PRESETS = {
    preview: { window: 10, stride: 2, kf: 0.5, delay: 0.95, load: 0.56, noise: 0.045 },
    balanced: { window: 15, stride: 7, kf: 1, delay: 1.9, load: 0.45, noise: 0.03 },
    precise: { window: 20, stride: 9, kf: 1, delay: 2.6, load: 0.6, noise: 0.02 },
  };
  const hash = (a, b = 0) => { let h = (a * 374761393 + b * 668265263) | 0; h = Math.imul(h ^ (h >>> 13), 1274126177); return ((h ^ (h >>> 16)) >>> 0) / 4294967296; };
  const enc = new TextEncoder();
  function pack(head, payload) {
    const h = enc.encode(JSON.stringify(head)), out = new Uint8Array(4 + h.length + payload.length);
    new DataView(out.buffer).setUint32(0, h.length, true); out.set(h, 4); out.set(payload, 4 + h.length);
    return out.buffer;
  }

  // ---------------------------------------------------------------- the made-up house: position, normal, colour
  let scene = null;
  function building() {
    if (scene) return scene;
    let seed = 7; const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
    const P = [], N = [], C = [];
    const put = (p, n, c, j = 14) => { P.push(...p); N.push(...n); const k = (rnd() - 0.5) * j; C.push(...c.map((v) => Math.max(0, Math.min(255, Math.round(v + k))))); };
    const stone = (u, v) => { const row = Math.floor(v / 0.42), s = u + (row % 2) * 0.35, col = Math.floor(s / 0.7);
      if (v - row * 0.42 < 0.05 || s - col * 0.7 < 0.05) return [142, 126, 104];
      const t = hash(col + 40, row + 9) * 34; return [214 - t, 194 - t, 156 - t]; };
    const opening = (u, v, list) => { for (const [x, y, w, h, door] of list) {
      const a = Math.abs(u - x), b = v - y;
      if (a < w / 2 && b > 0 && b < h) return a > w / 2 - 0.09 || b < 0.09 || b > h - 0.09 || (!door && a < 0.04) ? [238, 232, 220] : door ? [112, 70, 42] : [54, 78, 96];
      if (!door && a < w / 2 + 0.42 && b > 0 && b < h) return Math.floor(b / 0.12) % 2 ? [58, 104, 82] : [74, 126, 100];
    } return null; };
    const wall = (n, w, at, normal, open, gable) => { for (let i = 0; i < n; i++) { const u = (rnd() - 0.5) * w, top = 5.2 + (gable ? 2 * (1 - Math.abs(u) / (w / 2)) : 0), v = rnd() * top; put(at(u, v), normal, opening(u, v, open) || stone(u + 20, v), 18); } };
    const two = [[-3.2, 1, 1.1, 1.4], [3.2, 1, 1.1, 1.4], [-3.2, 3.3, 1.1, 1.3], [0, 3.3, 1.1, 1.3], [3.2, 3.3, 1.1, 1.3], [0, 0, 1.3, 2.3, true]];
    wall(8500, 10, (u, v) => [u, v, 3.5], [0, 0, 1], two);
    wall(3000, 10, (u, v) => [-u, v, -3.5], [0, 0, -1], two.slice(0, 5));
    wall(6200, 7, (u, v) => [5, v, -u], [1, 0, 0], [[-1.6, 1, 1, 1.3], [1.6, 1, 1, 1.3], [0, 3.4, 1, 1.2]], true);
    wall(5200, 7, (u, v) => [-5, v, u], [-1, 0, 0], [[0, 1.2, 1, 1.3], [0, 3.4, 1, 1.2]], true);
    for (let i = 0; i < 7000; i++) { const s = i % 3 ? 1 : -1, x = (rnd() - 0.5) * 11, d = rnd() * 4.1, tile = Math.abs(((x * 3.2) % 1 + 1) % 1 - 0.5); put([x, 7.25 - d * 0.52 + 0.08 * tile, s * d], [0, 0.6, s * 0.8], [196 - 70 * tile, 98 - 36 * tile, 62 - 20 * tile], 26); }
    for (let i = 0; i < 8000; i++) { const r = 4 + 7.5 * Math.sqrt(rnd()), a = rnd() * 6.2832, x = r * Math.sin(a) * 1.05, z = r * Math.cos(a); if (Math.abs(x) < 5 && Math.abs(z) < 3.5) continue;
      const path = Math.abs(x) < 1.2 && z > 0, pave = r < 7.4; put([x, 0.04 * rnd(), z], [0, 1, 0], path ? [186, 176, 160] : pave ? [150, 142, 128] : [92, 118, 66], 30); }
    const crown = (cx, cy, cz, rx, ry, n, c) => { for (let i = 0; i < n; i++) { const a = rnd() * 6.2832, h = rnd() * 2 - 1, q = Math.sqrt(1 - h * h), r = 0.8 + 0.2 * rnd(), d = [q * Math.sin(a), h, q * Math.cos(a)]; put([cx + d[0] * rx * r, cy + d[1] * ry * r, cz + d[2] * rx * r], d, c, 46); } };
    crown(-7.4, 3.3, 5.2, 1.7, 1.6, 2400, [96, 122, 74]); crown(7.6, 2.6, 4.4, 0.75, 2.6, 1800, [48, 86, 58]); crown(3.2, 0.55, 4.4, 0.7, 0.5, 600, [176, 92, 128]); crown(-3.2, 0.55, 4.4, 0.7, 0.5, 600, [92, 128, 70]);
    for (let i = 0; i < 400; i++) { const a = rnd() * 6.2832; put([-7.4 + 0.16 * Math.sin(a), rnd() * 2, 5.2 + 0.16 * Math.cos(a)], [Math.sin(a), 0, Math.cos(a)], [104, 84, 62]); }
    scene = { n: P.length / 3, pos: new Float32Array(P), nor: new Float32Array(N), col: new Uint8Array(C) };
    return scene;
  }
  function camera(s) { // seconds of the walk -> pose [x, y, z, qx, qy, qz, qw], camera looks along -z
    const m = s % (2 * MAX_SECONDS), u = (m > MAX_SECONDS ? 2 * MAX_SECONDS - m : m) / MAX_SECONDS, a = (-62 + 172 * u) * Math.PI / 180;
    const p = [12 * Math.sin(a), 1.65 + 0.05 * Math.sin(s * 5), 11.5 * Math.cos(a)], psi = Math.atan2(p[0] - 4 * Math.sin(a), p[2] - 2 * Math.cos(a));
    return [...p, 0, Math.sin(psi / 2), 0, Math.cos(psi / 2)];
  }
  let seen = null;
  function firstSeen() { // every point: the first half second of the walk that sees it, -1 = never
    if (seen) return seen;
    const S = building(), steps = MAX_SECONDS * 2 + 1; seen = new Int16Array(S.n).fill(-1);
    const cams = Array.from({ length: steps }, (_, k) => { const c = camera(k / 2), psi = 2 * Math.atan2(c[4], c[6]); return [...c.slice(0, 3), -Math.sin(psi), -Math.cos(psi)]; });
    for (let i = 0; i < S.n; i++) for (let k = 0; k < steps; k++) {
      const c = cams[k], x = c[0] - S.pos[3 * i], y = c[1] - S.pos[3 * i + 1], z = c[2] - S.pos[3 * i + 2];
      if (x * S.nor[3 * i] + y * S.nor[3 * i + 1] + z * S.nor[3 * i + 2] <= 0) continue;
      const f = -(x * c[3] + z * c[4]), side = Math.abs(-x * c[4] + z * c[3]);
      if (f > 1 && side < 0.42 * f) { seen[i] = k + Math.floor(hash(i, 3) * 3); break; } // not every point on the first look
    }
    return seen;
  }

  // ---------------------------------------------------------------- binary messages
  function points(ids, sigma, salt) {
    const S = building(), n = ids.length, p = new Float64Array(3 * n), rgb = new Uint8Array(3 * n), lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
    for (let k = 0; k < n; k++) for (let d = 0; d < 3; d++) {
      const i = ids[k], g = hash(i, salt + d) + hash(i, salt + d + 7) + hash(i, salt + d + 13) - 1.5, far = hash(i, salt + 23) > 0.985 ? 5 : 1, v = S.pos[3 * i + d] + g * 2 * sigma * far;
      p[3 * k + d] = v; rgb[3 * k + d] = S.col[3 * i + d]; if (v < lo[d]) lo[d] = v; if (v > hi[d]) hi[d] = v;
    }
    if (!n) { lo.fill(0); hi.fill(0); }
    const step = hi.map((v, d) => Math.max(1e-9, (v - lo[d]) / 65535)), q = new Uint16Array(3 * n);
    for (let k = 0; k < 3 * n; k++) q[k] = Math.max(0, Math.min(65535, Math.round((p[k] - lo[k % 3]) / step[k % 3])));
    return { n, origin: lo, step, q: new Uint8Array(q.buffer), rgb };
  }
  const cat = (...a) => { const o = new Uint8Array(a.reduce((s, x) => s + x.length, 0)); let k = 0; for (const x of a) { o.set(x, k); k += x.length; } return o; };
  const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[s.length >> 1] : null; };
  const stat = (a) => (a.length ? { median: median(a), min: Math.min(...a), max: Math.max(...a), n: a.length } : null);

  // ---------------------------------------------------------------- one whole session, worked out at once: [{t, buf} | {t, msg}]
  function simulate(o) {
    const pr = PRESETS[o.preset], T = Math.max(3, o.seconds), walk = o.kind === 'camera' ? T : Math.min(MAX_SECONDS, T), max = o.pace === 'max' && o.kind !== 'camera';
    const rate = max ? 0.9 / pr.load : 1, slow = o.slow ? 1.35 / pr.load : 1; // rate: seconds of film per second of work
    const span = Math.min(T, o.kind === 'camera' ? T : MAX_SECONDS), first = firstSeen(), N = Math.floor(span / pr.kf) + 1, S = building();
    const warp = MAX_SECONDS / Math.max(8, Math.min(MAX_SECONDS, walk < MAX_SECONDS && o.kind !== 'camera' ? walk : MAX_SECONDS)); // a short film still walks around the house
    const byKf = Array.from({ length: N }, () => []);
    for (let i = 0; i < S.n; i++) { if (first[i] < 0) continue; const k = Math.max(0, Math.ceil(first[i] / 2 / warp / pr.kf)); if (k < N) byKf[k].push(i); }
    const wall = (ct) => ct / rate, frame = (k) => Math.round(k * pr.kf * FPS), cam = (k) => [frame(k), ...camera(k * pr.kf * warp).map((v) => +v.toFixed(4))];
    const out = [], delays = [], all = [], conf = [], prov = [], refined = [], seg = [];
    let last = -1, id = 0, up = 0, lag = 0, skipped = 0;
    const load = (ct) => +(pr.load * slow * (max ? 1.6 : 1) * (0.93 + 0.14 * hash(Math.round(ct * 2), 5))).toFixed(3);
    for (let j = 0; j < N; j++) {
      const ct = j * pr.kf, window = j === N - 1 || (j >= 2 && (j - 2) % pr.stride === 0);
      if (o.slow) lag = Math.min(6, Math.max(0, ct - 4) * 0.28);
      if (window && j >= 2) {
        const lat = pr.delay * (0.88 + 0.26 * hash(j, 11)) * (j === 2 ? 1.5 : 1) + lag, t = wall(ct) + lat, ids = [];
        if (lag > 5 && j % 3 === 0) skipped++;
        for (let k = last + 1; k <= j; k++) ids.push(...byKf[k]);
        const p = points(ids, pr.noise, 31), idArr = new Uint32Array(p.n).map((_, k) => id + k), c8 = new Uint8Array(p.n).map((_, k) => 120 + Math.floor(hash(k, 77) * 130));
        const cams = []; for (let k = last + 1; k <= j; k++) cams.push(cam(k));
        out.push({ t, buf: pack({ type: 'map', map_id: up, update: up, covers: up, reset: up === 0, more: false, voxel: 0.05, n: p.n, n_removed: 0, n_total: id + p.n, origin: p.origin, step: p.step, cams,
          tracking: { status: 'ok', newest_frame: frame(j) }, t_ready: Math.round(1000 * t) - 80, t_send: Math.round(1000 * t) - 60 }, cat(new Uint8Array(idArr.buffer), p.q, p.rgb, c8)) });
        for (let k = last + 1; k <= j; k++) all.push(1000 * (t - wall(k * pr.kf)));
        delays.push({ t, ms: 1000 * lat }); conf.push([j, t]); seg.push(...Array.from({ length: j - last }, (_, k) => last + 1 + k)); id += p.n; up++; last = j;
      } else if (j >= 1) {
        const t = wall(ct) + 0.62 * (0.9 + 0.25 * hash(j, 12)) + lag, frames = [], ids = [];
        for (let k = Math.max(last + 1, j - 5); k <= j; k++) { const a = byKf[k].filter((_, n) => n % 2 === 0).slice(0, 2000); frames.push([frame(k), a.length]); ids.push(...a); }
        const p = points(ids, pr.noise * 1.8, 51);
        out.push({ t, buf: pack({ type: 'preview', preview_id: j, state: 'provisional', frames, n: p.n, origin: p.origin, step: p.step, cams: [cam(j)], t_send: Math.round(1000 * t) - 60 }, cat(p.q, p.rgb, new Uint8Array(p.n).fill(110))) });
        prov.push([j, t]);
      }
    }
    const endMap = Math.max(wall(span), conf.length ? conf[conf.length - 1][1] : 0);
    let ready = endMap, lane = 0;
    if (o.refine && conf.length) {
      const size = Math.max(4, Math.round(8 / pr.kf));
      for (let a = 0, s = 0; a < N; a += size, s++) {
        const b = Math.min(N, a + size) - 1, closed = (conf.find((c) => c[0] >= b) || conf[conf.length - 1])[1], took = 2.8 + 2.4 * hash(s, 21), t = Math.max(closed, lane) + took; lane = t; ready = Math.max(ready, t);
        const ids = []; for (let k = a; k <= b; k++) ids.push(...byKf[k].filter((_, n) => n % 2 === 0)); const thin = ids.filter((_, n) => n % Math.ceil(ids.length / 8000 || 1) === 0), p = points(thin, 0.012, 71);
        const h = { type: 'refined', segment: s, frame_range: [frame(a), frame(b)], n_frames: b - a + 1, n_splats: p.n * 4, steps: 400, t2_latency_s: +(t - closed).toFixed(2), format: 'points', n: p.n, origin: p.origin, step: p.step };
        out.push({ t, buf: pack(h, cat(p.q, p.rgb)) }); refined.push({ t, ...h });
      }
    }
    const nSeg = refined.length, total = ready + 1.5;
    for (let s = 1; s <= Math.floor(total); s++) {
      const ct = Math.min(span, s * rate), got = Math.min(Math.floor(span * FPS) + 1, Math.floor(ct * FPS) + 1), stopped = s > wall(span), done = refined.filter((r) => r.t <= s).length, closed = Math.min(nSeg, Math.floor(ct / 8));
      out.push({ t: s, msg: { type: 'status', received: got, released: got, lost: 0, late: 0, rejected: {}, backlog: Math.round(lag), busy_ms: 0, last_call_ms: Math.round(480 * pr.load / 0.56), failed_calls: 0, tracking: conf.length && s < conf[0][1] ? 'waiting' : 'ok',
        load: stopped ? 0 : load(ct), taken: got, skipped_windows: skipped && s > span * 0.6 ? skipped : 0, behind_s: o.slow ? +Math.min(6, Math.max(0, ct - 4) * 0.28).toFixed(1) : 0, late_policy: 'wait', late_cause: o.slow && s > 8 ? 'server' : '', refined: done, segments: stopped ? nSeg : closed,
        after: !stopped ? null : done < nSeg ? 'map' : 'accuracy', rtt_ms: Math.round(230 * (0.85 + 0.4 * hash(s, 8))) } }); // rtt: the page itself measures it (ping), here for the fake only
    }
    out.sort((a, b) => a.t - b.t);
    const ms = delays.map((d) => d.ms), t2 = nSeg ? { closed: nSeg, ready: nSeg, ready_in_stream: refined.filter((r) => r.t <= wall(span)).length, latency_median_s: median(refined.map((r) => r.t2_latency_s)), left_out: 0 } : null;
    const final = { type: 'final', session_id: `fake-${o.preset}`, n_frames: Math.floor(span * FPS) + 1, n_keyframes: N, digest: 'fake', stopped_by: 'phone', error: null, total_ms: stat(all), total_newest_frame_ms: stat(ms),
      server_ms: Math.round((stat(ms) || { median: 0 }).median - 340), rtt_ms: 235, legs_ms: null, input: o.kind === 'camera' ? null : { source: o.kind === 'photos' ? 'images' : 'video', pace: max ? 'max' : 'real', media_s: span, wall_s: endMap, speed_x: span / endMap }, lane: { load: load(3), lane_load: load(3), skipped_windows: skipped, dropped_keyframes: 0, dropped_late_frames: 0, late_policy: 'wait' }, t2,
      accuracy: o.compare === false ? null : { status: 'OK', trajectory: { ate_pct: +({ preview: 1.42, balanced: 0.97, precise: 0.71 }[o.preset] * (0.9 + 0.2 * hash(N, 3))).toFixed(2), are_deg: 0.6 } } };
    out.push({ t: total, msg: final });
    return { events: out, total, span: wall(span), rate, final };
  }

  // ---------------------------------------------------------------- the server that is not there
  class FakeEngine {
    constructor() { this.speed = 1; this.price = 1.8; this.subs = []; this.job = null; this.failNextStart = false; this.server = { state: 'off', step: 0, spent: 0, since: 0, left: 0, prep: 0 }; this.modern = true; this.settings = { preset: 'preview', t2: true, accuracy: true }; this.choices = { mesh: ['off', 'surface', 'print'], preset: PRESETS, refine: [false, true], compare: [false, true] }; this.lastTick = performance.now(); this.timer = setInterval(() => this.tick(), 60); }
    close() { clearInterval(this.timer); this.job = null; this.subs = []; }
    on(fn) { this.subs.push(fn); }
    emit(type, data) { for (const f of this.subs) f(type, data); }
    power(on, minutes = 10) {
      const s = this.server;
      if (!on) { if (this.job) this.cancel('server'); Object.assign(s, { state: 'off', step: 0, left: 0 }); }
      else if (s.state === 'off' || s.state === 'failed') Object.assign(s, { state: 'preparing', step: 0, prep: 0, since: 0, spent: 0, minutes, left: minutes * 60 });
      this.emit('server', s);
    }
    extend(min) { this.server.left += 60 * min; this.emit('server', this.server); }
    start(o) { // o: kind video | photos | camera, preset, refine, pace, seconds
      const pre = o.kind === 'camera' ? 0 : 6; // upload 4 s, frames 2 s
      this.job = { o, t: -pre, pre, i: 0, sim: simulate({ ...o, seconds: o.kind === 'camera' ? 300 : o.seconds }), hold: 0, conn: 'ok', stopped: o.kind !== 'camera' };
      this.phase(pre ? 'upload' : 'map'); return this.job;
    }
    async take(res) { return window.LiveMesh.example(res.mesh, res.fail); } // the example house of mesh.js, made up like the rest
    phase(p) { if (this.job.phase !== p) { this.job.phase = p; this.emit('phase', { proposed: true, phase: p }); } }
    longest(kind, pace, fps) { return pace === 'max' ? Math.min(600, Math.floor(1500 / fps)) : 300; }
    stop() { const j = this.job; if (!j || j.ended) return; if (j.t < 0) return this.cancel('user'); if (j.o.kind !== 'camera' && j.t >= j.sim.span) return; j.ended = j.stopped = true; j.o.seconds = Math.max(3, j.t * j.sim.rate); j.sim = simulate(j.o); j.i = 0; while (j.i < j.sim.events.length && j.sim.events[j.i].t <= j.t) j.i++; }
    cancel(why) { if (!this.job) return; this.job = null; this.emit('cancelled', { why }); }
    fault(kind) {
      const j = this.job; if (!j) return false;
      if (kind === 'cut') { j.hold = 5; j.conn = 'lost'; this.emit('conn', { state: 'lost' }); }
      if (kind === 'gone') { j.hold = 1e9; j.conn = 'lost'; this.emit('conn', { state: 'lost' }); j.gone = 6; }
      if (kind === 'slow') { j.o.slow = true; const t = j.t; j.sim = simulate({ ...j.o, seconds: j.o.kind === 'camera' && !j.stopped ? 300 : j.o.seconds }); j.i = 0; while (j.i < j.sim.events.length && j.sim.events[j.i].t <= t) j.i++; }
      if (kind === 'error') this.send({ t: j.t, msg: { ...j.sim.final, type: 'final', error: '3D 계산이 멈췄습니다 (시안에서 일부러 낸 오류)', stopped_by: 'server' } });
      return true;
    }
    send(e) { const o = this.job && this.job.o; if (e.msg && e.msg.type === 'final' && !e.msg.error && o.mesh && o.mesh !== 'off') { e.msg = { ...e.msg, result: { id: 'fake', mesh: o.mesh, fail: this.failMesh, files: [], expires_s: 600 } }; this.failMesh = false; } this.emit('message', e); if (e.msg && e.msg.type === 'final') { const j = this.job; j.phase = 'done'; this.job = null; this.emit('phase', { proposed: true, phase: 'done' }); } }
    tick() {
      const n = performance.now(), dt = Math.min(1, (n - this.lastTick) / 1000) * this.speed; this.lastTick = n;
      const s = this.server;
      if (s.state === 'preparing') {
        s.prep += dt; s.since += dt; s.spent = s.since / 3600 * this.price; const step = Math.min(2, Math.floor(s.prep / 2.5));
        if (this.failNextStart && s.prep > 3) { this.failNextStart = false; s.state = 'failed'; this.emit('server', s); } else if (s.prep > 7.5) { s.state = 'on'; s.step = 3; this.emit('server', s); } else if (step !== s.step) { s.step = step; this.emit('server', s); }
      } else if (s.state === 'on') {
        s.since += dt; s.left -= dt; s.spent = s.since / 3600 * this.price;
        if (s.left <= 0 && !this.job) { this.power(false); this.emit('autooff'); }
      }
      this.emit('tick', s);
      const j = this.job; if (!j) return;
      if (j.hold > 0) { if (j.gone != null && (j.gone -= dt) <= 0) { this.job = null; return this.emit('conn', { state: 'gone' }); } j.hold -= dt; if (j.hold <= 0) { j.conn = 'ok'; this.emit('conn', { state: 'back' }); } if (j.t < 0 || j.gone != null) return; j.t += dt; return; }
      j.t += dt;
      if (j.t < 0) { this.phase(j.t < -2 ? 'upload' : 'extract'); return this.emit('progress', { proposed: true, phase: j.phase, done: j.phase === 'upload' ? (j.t + j.pre) / 4 : (j.t + 2) / 2 }); }
      if (j.stopped) this.phase(j.t < j.sim.span ? 'map' : j.o.refine && j.t < j.sim.total - 1.5 ? 'refine' : 'save'); else this.phase('map');
      while (this.job && j.i < j.sim.events.length && j.sim.events[j.i].t <= j.t) this.send(j.sim.events[j.i++]);
    }
  }
  window.LiveFake = { FakeEngine, simulate, building, camera, PRESETS, FPS, MAX_SECONDS };
})();
