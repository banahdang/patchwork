// Phone page of live.net (L-006): camera frames up, point map back, with time stamps for every leg.
// No external code. Protocol: live/net/PROTOCOL.md. Clock: performance.now() everywhere (ms).
import { xrSupported, startXR } from './xr.js';

const VERSION = '0.1';
const MAX_OFFLINE = 12; // frames kept for sending again while the connection is down
const MAX_WAY_S = 1.5; // seconds of frames on the way before new ones are skipped: a slow link costs frames, not latency
const MAX_BUFFERED = 1500000; // bytes waiting in the socket
const $ = (id) => document.getElementById(id);
const now = () => performance.now();

// ---------------------------------------------------------------- messages
const enc = new TextEncoder();
const dec = new TextDecoder();
export function pack(header, payload) {
  const h = enc.encode(JSON.stringify(header));
  const out = new Uint8Array(4 + h.length + payload.length);
  new DataView(out.buffer).setUint32(0, h.length, true);
  out.set(h, 4);
  out.set(payload, 4 + h.length);
  return out;
}
export function unpack(buf) {
  const n = new DataView(buf).getUint32(0, true);
  return [JSON.parse(dec.decode(new Uint8Array(buf, 4, n))), buf.slice(4 + n)]; // slice: the arrays below need alignment
}

// ---------------------------------------------------------------- map (points + camera path), WebGL
class MapView {
  constructor(canvas) {
    this.c = canvas;
    this.gl = canvas.getContext('webgl', { antialias: true, alpha: true, premultipliedAlpha: false });
    this.yaw = 0.5; this.pitch = 0.45; this.zoom = 1;
    this.clear(); this.dropPreview(); this.dropRefined();
    if (this.gl) this.init();
    canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); this.lost = true; });
    canvas.addEventListener('webglcontextrestored', () => { this.lost = false; this.init(); this.dirty = true; requestDraw(); });
    this.gestures();
  }
  // refined segments (T2): the centres of their splats as green-tinted points; the page does not draw splats
  applyRefined(h, buf) {
    const q = new Uint16Array(buf, 0, 3 * h.n), rgb = new Uint8Array(buf, 6 * h.n, 3 * h.n), pos = new Float32Array(3 * h.n), col = new Uint8Array(4 * h.n);
    for (let k = 0; k < h.n; k++) { for (let d = 0; d < 3; d++) { pos[3 * k + d] = h.origin[d] + q[3 * k + d] * h.step[d]; col[4 * k + d] = rgb[3 * k + d]; } col[4 * k + 3] = 255; }
    this.ref.set(h.segment, { pos, col, n: h.n, frames: h.n_frames }); this.refDirty = true;
  }
  dropRefined() { this.ref = new Map(); this.refN = 0; this.refDirty = true; }
  dropPreview() { this.prov = new Map(); this.provN = 0; this.provDirty = true; }
  // provisional points (quick preview): frame -> positions and colours, all replaced by every preview message
  applyPreview(h, buf) {
    const q = new Uint16Array(buf, 0, 3 * h.n), rgb = new Uint8Array(buf, 6 * h.n, 3 * h.n);
    this.prov = new Map();
    let o = 0;
    for (const [f, n] of h.frames) {
      const pos = new Float32Array(3 * n), col = new Uint8Array(4 * n);
      for (let k = 0; k < n; k++) { for (let d = 0; d < 3; d++) { pos[3 * k + d] = h.origin[d] + q[3 * (o + k) + d] * h.step[d]; col[4 * k + d] = rgb[3 * (o + k) + d]; } col[4 * k + 3] = 255; }
      this.prov.set(f, { pos, col, n }); o += n;
    }
    this.countPreview();
    if (!this.n && this.provN) { // before the first map: this small world is all there is to look at
      const cams = new Map((h.cams || []).map((c) => [c[0], c.slice(1)]));
      this.fit([...this.prov.values()], cams);
    }
  }
  confirmed(frame) { // a window has taken every keyframe up to this one
    for (const f of [...this.prov.keys()]) if (f <= frame) this.prov.delete(f);
    this.countPreview();
  }
  countPreview() { this.provN = [...this.prov.values()].reduce((a, v) => a + v.n, 0); this.provDirty = true; }
  clear() {
    this.n = 0; this.cap = 4096;
    this.pos = new Float32Array(this.cap * 3);
    this.col = new Uint8Array(this.cap * 4); // alpha 0 = removed
    this.cams = new Map(); this.path = new Float32Array(0);
    this.center = [0, 0, 0]; this.radius = 1; this.basis = null; this.dirty = true;
  }
  init() {
    const gl = this.gl;
    const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
    const p = gl.createProgram();
    gl.attachShader(p, sh(gl.VERTEX_SHADER, `attribute vec3 a; attribute vec4 c; uniform mat4 m; uniform float s; varying vec4 v;
      void main(){ gl_Position = m*vec4(a,1.0); gl_PointSize = clamp(s/gl_Position.w, 1.5, 9.0); v = c; if (c.a < 0.01) gl_Position = vec4(2.0,2.0,2.0,1.0); }`));
    gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec4 v; uniform float w; uniform vec3 t; void main(){ gl_FragColor = vec4(mix(v.rgb, t, w), 1.0); }'));
    gl.bindAttribLocation(p, 0, 'a'); gl.bindAttribLocation(p, 1, 'c');
    gl.linkProgram(p);
    this.p = p; this.um = gl.getUniformLocation(p, 'm'); this.us = gl.getUniformLocation(p, 's'); this.uw = gl.getUniformLocation(p, 'w'); this.ut = gl.getUniformLocation(p, 't');
    this.vp = gl.createBuffer(); this.vc = gl.createBuffer(); this.provDirty = true; this.rp = gl.createBuffer(); this.rc = gl.createBuffer(); this.refDirty = true;
    this.bp = gl.createBuffer(); this.bc = gl.createBuffer(); this.bl = gl.createBuffer();
  }
  apply(h, buf) {
    if (h.reset) this.clear();
    let o = 0;
    const take = (T, n) => { const a = new T(buf, o, n); o += a.byteLength; return a; };
    const small = h.fmt === 'compact', nNew = small ? h.n_new : 0;
    const removed = take(Uint32Array, h.n_removed);
    let ids = take(Uint32Array, h.n - nNew);
    if (small) { const a = new Uint32Array(h.n); for (let i = 0; i < nNew; i++) a[i] = h.first_id + i; a.set(ids, nNew); ids = a; } // new points come first
    const q = take(Uint16Array, 3 * h.n);
    let rgb;
    if (small) { const c = take(Uint16Array, h.n); rgb = new Uint8Array(3 * h.n);
      for (let i = 0; i < h.n; i++) { const r = c[i] >> 11, g = (c[i] >> 5) & 63, b = c[i] & 31; rgb[3 * i] = (r << 3) | (r >> 2); rgb[3 * i + 1] = (g << 2) | (g >> 4); rgb[3 * i + 2] = (b << 3) | (b >> 2); }
    } else rgb = take(Uint8Array, 3 * h.n);
    const conf = take(Uint8Array, h.n);
    let top = this.n;
    for (let i = 0; i < ids.length; i++) if (ids[i] >= top) top = ids[i] + 1;
    if (top > this.cap) {
      while (this.cap < top) this.cap *= 2;
      const a = new Float32Array(this.cap * 3), b = new Uint8Array(this.cap * 4);
      a.set(this.pos); b.set(this.col); this.pos = a; this.col = b;
    }
    this.n = top;
    for (const i of removed) this.col[4 * i + 3] = 0;
    for (let k = 0; k < ids.length; k++) {
      const i = ids[k];
      for (let d = 0; d < 3; d++) { this.pos[3 * i + d] = h.origin[d] + q[3 * k + d] * h.step[d]; this.col[4 * i + d] = rgb[3 * k + d]; }
      this.col[4 * i + 3] = Math.max(1, conf[k]);
    }
    for (const c of h.cams) this.cams.set(c[0], c.slice(1));
    if (!h.more) this.confirmed(h.tracking.newest_frame);
    this.fit(); this.dirty = true;
  }
  fit(only, onlyCams) {
    const cams = [...(onlyCams || this.cams).entries()].sort((a, b) => a[0] - b[0]).map((e) => e[1]);
    this.path = new Float32Array(cams.flatMap((c) => c.slice(0, 3)));
    const med = (a) => { a.sort((x, y) => x - y); return a.length ? a[a.length >> 1] : 0; };
    const step = Math.max(1, Math.floor(this.n / 3000)), s = [[], [], []];
    if (only) for (const v of only) for (let i = 0; i < v.n; i += Math.max(1, Math.floor(v.n / 1500))) for (let d = 0; d < 3; d++) s[d].push(v.pos[3 * i + d]);
    for (let i = 0; i < this.n; i += step) if (this.col[4 * i + 3]) for (let d = 0; d < 3; d++) s[d].push(this.pos[3 * i + d]);
    if (!s[0].length) return;
    const r = s.map((a) => a.slice());
    this.center = s.map(med);
    this.radius = Math.max(1e-6, med(r[0].map((_, i) => Math.hypot(r[0][i] - this.center[0], r[1][i] - this.center[1], r[2][i] - this.center[2]))) * 1.9);
    // the map world is arbitrary: up = mean camera up, viewing direction = first camera's (cameras look along -z)
    const axis = (c, v) => { const [x, y, z, w] = c.slice(3); const t = [2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])];
      return [v[0] + w * t[0] + y * t[2] - z * t[1], v[1] + w * t[1] + z * t[0] - x * t[2], v[2] + w * t[2] + x * t[1] - y * t[0]]; };
    const norm = (v) => { const l = Math.hypot(...v) || 1; return v.map((x) => x / l); };
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    if (cams.length) {
      const up = norm(cams.map((c) => axis(c, [0, 1, 0])).reduce((a, b) => a.map((v, i) => v + b[i]), [0, 0, 0]));
      const right = norm(cross(up, axis(cams[0], [0, 0, 1])));
      this.basis = [right, up, cross(right, up)];
    }
  }
  matrix() {
    const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw), cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    const [r, u, b] = this.basis || [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    const mix = (x, y, z) => [0, 1, 2].map((i) => x * r[i] + y * u[i] + z * b[i]);
    const X = mix(cy, 0, -sy), Y = mix(-sy * sp, cp, -cy * sp), Z = mix(sy * cp, sp, cy * cp); // Z = centre -> eye, pitch > 0 = from above
    const d = (2.6 * this.radius) / this.zoom, e = this.center.map((v, i) => v + Z[i] * d);
    const dot = (a, v) => a[0] * v[0] + a[1] * v[1] + a[2] * v[2];
    const asp = this.c.width / this.c.height, f = 1.9 * Math.min(1, asp), n = d * 0.02, F = d * 60;
    const P = [f / asp, f, (F + n) / (n - F), (2 * F * n) / (n - F)];
    const row = (V, t) => [V[0], V[1], V[2], t];
    const a = row(X, -dot(X, e)), c = row(Y, -dot(Y, e)), g = row(Z, -dot(Z, e));
    const m = new Float32Array(16);
    for (let k = 0; k < 4; k++) { m[4 * k] = P[0] * a[k]; m[4 * k + 1] = P[1] * c[k]; m[4 * k + 2] = P[2] * g[k] + (k === 3 ? P[3] : 0); m[4 * k + 3] = -g[k]; }
    return m;
  }
  draw() {
    const r = Math.min(2, devicePixelRatio || 1), w = Math.round(this.c.clientWidth * r), h = Math.round(this.c.clientHeight * r);
    if (!this.gl || this.lost || !w || !h) return;
    const gl = this.gl;
    if (this.c.width !== w || this.c.height !== h) { this.c.width = w; this.c.height = h; }
    gl.viewport(0, 0, w, h); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.DEPTH_TEST);
    if (!this.n && !this.provN) return;
    gl.useProgram(this.p);
    if (this.dirty) {
      gl.bindBuffer(gl.ARRAY_BUFFER, this.bp); gl.bufferData(gl.ARRAY_BUFFER, this.pos.subarray(0, 3 * this.n), gl.DYNAMIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.bc); gl.bufferData(gl.ARRAY_BUFFER, this.col.subarray(0, 4 * this.n), gl.DYNAMIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.bl); gl.bufferData(gl.ARRAY_BUFFER, this.path, gl.DYNAMIC_DRAW);
      this.dirty = false;
    }
    gl.uniformMatrix4fv(this.um, false, this.matrix());
    gl.uniform1f(this.us, h * this.radius * 0.022);
    gl.enableVertexAttribArray(0); gl.enableVertexAttribArray(1);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.bp); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.bc); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, 0, 0);
    gl.uniform1f(this.uw, 0);
    if (this.n) gl.drawArrays(gl.POINTS, 0, this.n);
    const layer = (parts, n, bp, bc, dirty, tint, w, size) => { // extra points over the map
      if (dirty) {
        const pos = new Float32Array(3 * n), col = new Uint8Array(4 * n);
        let o = 0;
        for (const v of parts) { pos.set(v.pos, 3 * o); col.set(v.col, 4 * o); o += v.n; }
        gl.bindBuffer(gl.ARRAY_BUFFER, bp); gl.bufferData(gl.ARRAY_BUFFER, pos, gl.DYNAMIC_DRAW);
        gl.bindBuffer(gl.ARRAY_BUFFER, bc); gl.bufferData(gl.ARRAY_BUFFER, col, gl.DYNAMIC_DRAW);
      }
      gl.uniform1f(this.uw, w); gl.uniform3f(this.ut, ...tint); gl.uniform1f(this.us, h * this.radius * size);
      gl.bindBuffer(gl.ARRAY_BUFFER, bp); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, bc); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, 0, 0);
      gl.drawArrays(gl.POINTS, 0, n);
      gl.uniform1f(this.uw, 0);
    };
    if (this.n && this.ref.size) { // refined segments: green
      if (this.refDirty) this.refN = [...this.ref.values()].reduce((a, v) => a + v.n, 0);
      if (this.refN) layer(this.ref.values(), this.refN, this.rp, this.rc, this.refDirty, [0.25, 0.95, 0.55], 0.42, 0.027);
      this.refDirty = false;
    }
    if (this.provN) { // provisional: tinted yellow until a window confirms them
      layer(this.prov.values(), this.provN, this.vp, this.vc, this.provDirty, [1.0, 0.78, 0.35], 0.45, 0.022);
      this.provDirty = false;
    }
    gl.uniform1f(this.us, h * this.radius * 0.022);
    gl.disableVertexAttribArray(1); gl.vertexAttrib4f(1, 1, 0.7, 0.2, 1); gl.disable(gl.DEPTH_TEST);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.bl); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.LINE_STRIP, 0, this.path.length / 3); gl.drawArrays(gl.POINTS, 0, this.path.length / 3);
  }
  gestures() {
    const pts = new Map();
    const end = (e) => pts.delete(e.pointerId);
    this.c.addEventListener('pointerdown', (e) => { this.c.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]); });
    this.c.addEventListener('pointerup', end); this.c.addEventListener('pointercancel', end);
    this.c.addEventListener('pointermove', (e) => {
      const p = pts.get(e.pointerId);
      if (!p) return;
      const q = [e.clientX, e.clientY];
      if (pts.size === 1) { this.yaw -= (q[0] - p[0]) * 0.008; this.pitch = Math.max(-1.5, Math.min(1.5, this.pitch + (q[1] - p[1]) * 0.008)); }
      else { const o = [...pts.entries()].find(([k]) => k !== e.pointerId)[1]; const d = (a) => Math.hypot(a[0] - o[0], a[1] - o[1]); this.zoom = Math.max(0.2, Math.min(12, this.zoom * d(q) / Math.max(1, d(p)))); }
      pts.set(e.pointerId, q); requestDraw();
    });
  }
}

const view = new MapView($('map'));
let raf = (f) => requestAnimationFrame(f); // an immersive XR session has its own clock: startXR replaces this
let drawQueued = false;
function requestDraw() { if (!drawQueued) { drawQueued = true; raf(() => { drawQueued = false; view.draw(); }); } }
addEventListener('resize', requestDraw);

// ---------------------------------------------------------------- session
const S = { phase: 'idle' }; // idle | connecting | running | stopping
window.liveNet = S; // for the headless test and remote debugging
function reset() {
  Object.assign(S, { ws: null, pre: null, resume: null, seq: 0, sent: 0, dropped: 0, lost: 0, unacked: new Map(), capT: new Map(), rtt: [], offset: null, maps: 0, previews: 0, nTotal: 0, seen: -1, final: null,
    last: null, tries: 0, wantStop: false, encoding: false, capture: null, gps: null, gpsWatch: null, timers: [], cameraTimeSource: null,
    lasts: [], firsts: [], prov: new Set(), provPoints: 0, newest: null, tStart: null, maxS: null, hiddenAt: null, skips: 0, skipAt: null, offAt: null, why: '', tTap: null, tCam: null, refined: 0 });
}
reset();

function say(text, bad) { $('msg').textContent = text || ''; $('msg').className = bad ? 'bad' : ''; }
const show = (id, on) => $(id).classList.toggle('open', on);
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[s.length >> 1] : null; };
const key = () => { const p = new URLSearchParams(location.hash.slice(1)); return p.get('t') || p.get('k'); }; // k: the L-006 form
function state(text, cls) { $('state').textContent = text; $('dot').className = cls || ''; }
const sec = (ms) => (ms == null ? '–' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} 초`);

function hello() {
  const h = { type: 'hello', protocol: 'patchwork-live-net', v: VERSION, token: key() };
  if (S.resume) return { ...h, resume: S.resume };
  const ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  const m = /Android[^;]*; ([^;)]+)/.exec(ua);
  return { ...h, device: { id: ios ? 'iphone' : /SM-S911|S23/.test(ua) ? 's23' : 'android', model: ios ? 'iPhone' : (m && m[1]) || 'Android', platform: ios ? 'ios' : 'android', ua },
    clock: { t_ms: now(), utc_ms: Date.now() }, pose_convention: 'patchwork-gl-c2w-v1',
    capture: { mode: S.capture.mode, fps: S.capture.fps, long_side: S.capture.side, quality: S.capture.quality, reference_space: S.capture.refType || null } };
}
const text = (o) => { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); };
const ping = () => text({ type: 'ping', t0: now() });

const dial = () => { const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`); ws.binaryType = 'arraybuffer'; return ws; };
function connect() {
  // L-010: the line was opened together with the camera; without a hello the server closes it after 10 s (a slow answer to the camera question): then a new one
  const ws = S.pre && S.pre.readyState <= 1 ? S.pre : dial();
  S.pre = null;
  S.ws = ws;
  let refused = null;
  const greet = () => ws.send(JSON.stringify(hello()));
  if (ws.readyState === 1) greet(); else ws.onopen = greet;
  ws.onmessage = (e) => {
    const t = now();
    if (typeof e.data !== 'string') return onMap(e.data, t);
    const m = JSON.parse(e.data);
    if (m.type === 'pong') {
      const rtt = t - m.t0 - (m.t2 - m.t1);
      S.rtt.push([rtt, (m.t1 - m.t0 + (m.t2 - t)) / 2]); S.rtt = S.rtt.slice(-30);
      S.offset = S.rtt.reduce((a, b) => (b[0] < a[0] ? b : a))[1];
      text({ type: 'clock', samples: [[m.t0, m.t1, m.t2, t]] });
    } else if (m.type === 'welcome') {
      S.resume = m.resume; S.tries = 0; S.offAt = null; S.sessionId = m.session_id; S.maxS = m.max_session_s || null; S.standIn = /^SYN-/.test(m.method || ''); /* connection test: made-up 3D */ S.tStart = S.tStart || now();
      if (!m.resumed && S.tTap != null && S.tCam != null) text({ type: 'start', t_tap: S.tTap, t_camera: S.tCam, t_welcome: t });
      for (let i = 0; i < 8; i++) setTimeout(ping, 40 * i);
      for (const [, b] of [...S.unacked].sort((a, b) => a[0] - b[0])) ws.send(b);
      if (S.wantStop) text({ type: 'stop', last_seq: S.seq - 1 });
      else { S.phase = 'running'; state('촬영 중', 'ok'); say(m.resumed ? '다시 연결됐습니다' : '천천히 움직이며 찍으세요'); }
    } else if (m.type === 'ack') {
      S.unacked.delete(m.seq);
      if (m.result === 'closed' && S.phase === 'running') { /* the server ended the session (time limit): its result follows */ }
      if (m.result === 'size_changed') say('폰을 돌리면 이어 찍을 수 없습니다. 처음 방향으로 되돌리세요', true);
    } else if (m.type === 'status') { S.status = m; onStatus(m); }
    else if (m.type === 'final') { S.final = m; finish(m); }
    else if (m.type === 'error' && m.code !== 'message') refused = m;
  };
  ws.onclose = () => {
    if (S.ws !== ws || S.phase === 'idle') return;
    S.ws = null;
    if (refused && refused.retry_s == null) return abort(refused.message);
    if (S.offAt == null) S.offAt = now();
    if (S.wantStop && !S.resume) return abort('서버에 연결할 수 없습니다');
    S.tries++;
    if (refused) { state(refused.message, 'warn'); S.timers.push(setTimeout(connect, refused.retry_s * 1000)); S.offAt = null; return; }
    // never connected: give up after 12 s. Cut off in the middle: the server keeps the session for 30 s
    if (now() - S.offAt > (S.resume ? 40000 : 12000)) return offline();
    state('연결이 끊겨 다시 잇는 중', 'warn');
    S.timers.push(setTimeout(connect, Math.min(3000, 300 * S.tries)));
  };
}

async function health() {
  try {
    const c = new AbortController(), t = setTimeout(() => c.abort(), 6000);
    const r = await fetch('healthz', { cache: 'no-store', signal: c.signal });
    clearTimeout(t);
    return r.ok ? await r.json() : null;
  } catch { return null; }
}
async function offline() {
  const run = S.run, h = await health();
  if (S.run !== run || S.phase === 'idle') return;
  abort(h ? '서버는 켜져 있지만 실시간 연결이 되지 않습니다. 와이파이와 이동통신을 바꿔 보세요' : '서버에 닿지 않습니다. 인터넷 연결을 확인하세요. 서버가 꺼졌거나 주소가 바뀌었을 수 있으니 새 주소를 받으세요');
}

function skipping(m) { if (m.skipped_windows > S.skips) { S.skips = m.skipped_windows; S.skipAt = now(); } return S.skipAt != null && now() - S.skipAt < 5000; }
// frames that wait for their answer: the oldest one tells how long the transport has been standing still, also when no status arrives
function linkLate() { const k = S.unacked.size ? S.unacked.keys().next().value : null, c = k == null ? null : S.capT.get(k); return c == null ? 0 : now() - c; }
const LINK_LATE = '전송이 막혀 사진이 늦게 가고 있습니다. 그대로 찍어도 됩니다';
function onStatus(m) {
  S.lost = m.lost + m.late + Object.values(m.rejected).reduce((a, b) => a + b, 0);
  if (S.phase === 'stopping') return onAfter(m);
  if (S.phase !== 'running') return;
  if (m.tracking === 'failed') state('서버에서 3D 계산이 실패하고 있습니다', 'bad');
  else if (m.tracking === 'waiting') state('첫 지도를 만드는 중', 'warn');
  else if (m.tracking === 'degraded') state('정렬이 불안정합니다. 옆으로 조금 움직이세요', 'warn');
  else if (linkLate() > 2500) state(LINK_LATE, 'warn');
  else if (m.late_cause === 'link') state('늦게 도착한 사진을 따라잡는 중입니다', 'warn');
  else if (m.behind_s > 3) state(`서버가 약 ${Math.round(m.behind_s)}초 밀리고 있습니다`, 'warn');
  else if (skipping(m)) state(`서버가 밀려 최신 사진부터 계산합니다 (건너뜀 ${m.skipped_windows}번)`, 'warn');
  else state('촬영 중', 'ok');
  counters();
}

function onAfter(m) { // after the stop button: what the server is still doing
  if (m.after === 'accuracy') state('라이브 결과를 배치와 비교하는 중', 'warn');
  else if (m.segments && m.refined < m.segments) state(`3D를 정제하는 중 (${m.refined}/${m.segments} 구간)`, 'warn');
}

function mapTag() {
  const n = (v) => v.toLocaleString('ko-KR');
  $('maptag').textContent = `${S.standIn ? '연결 시험용 가짜 3D (찍은 장소가 아님)' : '3D 지도'} · 점 ${n(S.nTotal || 0)}개${view.provN ? ` · 노란 점은 잠정 ${n(view.provN)}개` : ''}${view.ref.size ? ` · 초록 점은 정제된 구간 ${view.ref.size}곳` : ''}`;
}

function onPreview(h, payload, tRecv) {
  view.applyPreview(h, payload);
  if (view.provN) $('empty').style.display = 'none';
  mapTag();
  raf(() => { view.draw(); raf(() => {
    const t = now(), f = h.frames.length ? h.frames[h.frames.length - 1][0] : null, c = S.capT.get(f);
    text({ type: 'preview_shown', preview_id: h.preview_id, t_recv: tRecv, t_shown: t });
    S.previews++;
    for (const [k, n] of h.frames) if (n && !S.prov.has(k)) { S.prov.add(k); S.provPoints += n; }
    if (c != null && f > S.seen && h.frames[h.frames.length - 1][1]) { S.last = t - c; S.seen = f; S.firsts.push(t - c); counters(); }
  }); });
}

function onMap(buf, tRecv) {
  const [h, payload] = unpack(buf);
  if (h.type === 'preview') return onPreview(h, payload, tRecv);
  if (h.type === 'refined') { view.applyRefined(h, payload); S.refined = view.ref.size; mapTag(); requestDraw(); return; }
  if (h.type !== 'map') return;
  view.apply(h, payload);
  $('empty').style.display = 'none';
  S.nTotal = h.n_total;
  mapTag();
  // draw now, stamp in the following animation frame: by then the picture has been handed to the screen
  raf(() => { view.draw(); raf(() => {
    const t = now();
    S.maps++;
    text({ type: 'shown', map_id: h.map_id, t_recv: tRecv, t_shown: t });
    const c = S.capT.get(h.tracking.newest_frame);
    if (c != null && h.covers === h.update) { const ms = t - c; if (h.tracking.newest_frame > S.seen) { S.last = ms; S.seen = h.tracking.newest_frame; S.firsts.push(ms); } /* else: already seen as a preview */ if (S.newest !== h.tracking.newest_frame) { S.newest = h.tracking.newest_frame; S.lasts.push(ms); } }
    for (const k of S.capT.keys()) if (k < h.tracking.newest_frame - 50) S.capT.delete(k);
    counters();
  }); });
}

function counters() {
  $('s-total').textContent = sec(S.last);
  $('s-link').textContent = S.rtt.length ? sec(Math.min(...S.rtt.slice(-5).map((r) => r[0]))) : '–';
  $('s-sent').textContent = S.sent;
  $('s-drop').textContent = S.dropped + S.lost;
  const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  $('camtag').textContent = S.tStart && S.phase === 'running' ? `카메라 · ${mmss((now() - S.tStart) / 1000)}${S.maxS ? ` / ${mmss(S.maxS)}` : ''}` : '카메라';
}

// One JPEG at a time, so sequence numbers and capture times increase together.
// Called by both capture modes: draw(canvas context, w, h) paints the upright picture.
function room() { return S.phase === 'running' && !document.hidden && !S.encoding && S.unacked.size < (S.ws && S.ws.readyState === 1 ? Math.max(3, Math.ceil(MAX_WAY_S * S.capture.fps)) : MAX_OFFLINE)
  && (!S.ws || S.ws.bufferedAmount < MAX_BUFFERED); }
function skip() { S.dropped++; counters(); }
function sendFrame(blobPromise, w, h, tCapture, src, extra) {
  S.encoding = true;
  blobPromise.then((b) => b.arrayBuffer()).then((a) => {
    if (S.phase !== 'running') return;
    const seq = S.seq++, head = { type: 'frame', seq, t_capture: tCapture, t_capture_src: src, t_send: now(), w, h, dropped: S.dropped, ...extra };
    if (S.gps) { head.gps = S.gps; S.gps = null; }
    const msg = pack(head, new Uint8Array(a));
    S.unacked.set(seq, msg); S.capT.set(seq, tCapture); S.cameraTimeSource = src; S.sent++;
    if (S.ws && S.ws.readyState === 1 && S.resume) S.ws.send(msg); // else: sent after the reconnect
    counters();
  }).catch(() => skip()).finally(() => { S.encoding = false; });
}

// ---------------------------------------------------------------- capture (a): getUserMedia
async function startCamera(o) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('이 주소에서는 카메라를 쓸 수 없습니다. https 주소로 여세요');
  const stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } } });
  const v = $('video'), cv = document.createElement('canvas'), g = cv.getContext('2d', { alpha: false });
  const off = () => { stream.getTracks().forEach((t) => { t.onended = null; t.stop(); }); v.srcObject = null; };
  try { v.srcObject = stream; await v.play(); } catch (e) { off(); throw e; } // never leave the camera on
  // another app or the system took the camera: keep what was sent
  stream.getVideoTracks()[0].onended = () => { if (S.phase === 'running') stop('카메라가 꺼져서 여기까지로 마쳤습니다'); };
  let next = 0, live = true;
  S.tCam = now();
  const grab = (t, meta) => {
    if (!live) return;
    if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(grab); else setTimeout(() => grab(now()), 1000 / 30);
    const n = now();
    if (S.phase !== 'running' || n < next) return;
    next = Math.max(next + 1000 / o.fps, n - 500 / o.fps);
    if (!room()) return skip();
    const k = Math.min(1, o.side / Math.max(v.videoWidth, v.videoHeight)), w = Math.round(v.videoWidth * k), h = Math.round(v.videoHeight * k);
    if (!w) return;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    g.drawImage(v, 0, 0, w, h);
    // captureTime = when the camera took it (not on every browser); otherwise the moment the page got the frame
    const ct = meta && meta.captureTime, good = ct > n - 2000 && ct <= n;
    sendFrame(new Promise((ok, no) => cv.toBlob((b) => (b ? ok(b) : no(new Error('jpeg'))), 'image/jpeg', o.quality)), w, h, good ? ct : n, good ? 'captureTime' : 'page', {});
  };
  grab(now());
  return () => { live = false; off(); };
}

// ---------------------------------------------------------------- start / stop
async function start() {
  if (S.phase !== 'idle') return;
  const run = (S.run || 0) + 1;
  const tap = now();
  reset(); S.run = run; S.tTap = tap; show('intro', false); show('done', false); show('set', false); view.clear(); view.dropPreview(); view.dropRefined(); requestDraw(); counters();
  $('empty').style.display = ''; $('maptag').textContent = '3D 지도';
  const o = { mode: $('mode').value, fps: +$('fps').value, side: +$('side').value, quality: +$('quality').value };
  S.capture = o; S.phase = 'connecting';
  if (!key() && ((await health()) || {}).needs_key) return abort('주소가 잘렸습니다. 받은 주소를 # 뒤까지 그대로 여세요');
  if (S.run !== run || S.phase !== 'connecting') return;
  $('go').textContent = '정지'; $('go').className = 'on'; $('opt').disabled = true;
  S.pre = dial(); // says nothing yet: no session starts before the camera is open
  state('카메라를 여는 중', 'warn'); say('');
  try {
    if (o.mode === 'webxr') {
      const xr = await startXR({ ...o, root: $('app'), room, skip, sendFrame, running: () => S.phase === 'running', onEnd: () => { if (S.phase === 'running') stop(); }, lost: (m) => say(m, true) });
      S.tCam = now(); o.refType = xr.refType; S.stopCapture = xr.stop; raf = xr.raf;
      document.body.classList.add('xr');
    } else {
      const off = await startCamera(o);
      if (S.run !== run || S.phase !== 'connecting') return off(); // cancelled while the camera was opening
      S.stopCapture = off;
    }
  } catch (e) {
    if (S.run !== run) return;
    const why = { NotAllowedError: '카메라 사용을 허용해 주세요', NotFoundError: '카메라를 찾지 못했습니다', NotReadableError: '다른 앱이 카메라를 쓰고 있습니다' }[e.name];
    return abort(why || e.message);
  }
  if (S.phase !== 'connecting') return closeCapture();
  keepAwake();
  if ($('gps').checked && navigator.geolocation) S.gpsWatch = navigator.geolocation.watchPosition((p) => { const c = p.coords;
    S.gps = { t_utc_ms: p.timestamp, lat: c.latitude, lon: c.longitude, alt: c.altitude, h_acc: c.accuracy, v_acc: c.altitudeAccuracy, speed: c.speed, heading: Number.isFinite(c.heading) ? c.heading : null }; }, () => {}, { enableHighAccuracy: true });
  S.pinger = setInterval(() => { ping(); if (S.phase === 'running' && S.ws && linkLate() > 2500) state(LINK_LATE, 'warn'); }, 2000);
  state('서버에 연결하는 중', 'warn');
  connect();
}
function closeCapture() {
  if (S.stopCapture) { const f = S.stopCapture; S.stopCapture = null; f(); }
  raf = (f) => requestAnimationFrame(f); drawQueued = false;
  document.body.classList.remove('xr');
  if (S.gpsWatch != null) navigator.geolocation.clearWatch(S.gpsWatch);
  if (S.lock) { S.lock.release().catch(() => {}); S.lock = null; }
}
async function keepAwake() { try { const l = await navigator.wakeLock.request('screen'); if (S.phase === 'idle' || S.phase === 'stopping') l.release(); else S.lock = l; } catch { S.lock = null; } }
// Background: the browser stops the camera and timers. Short: go on. Longer than the server waits: end with what was sent.
document.addEventListener('visibilitychange', () => {
  if (S.phase !== 'running') return;
  if (document.hidden) { S.hiddenAt = now(); return; }
  const away = S.hiddenAt == null ? 0 : now() - S.hiddenAt;
  S.hiddenAt = null;
  if (away > 20000) return stop('화면을 오래 벗어나서 여기까지로 마쳤습니다');
  $('video').play().catch(() => {});
  keepAwake(); ping();
  say('이어서 찍습니다. 조금 전 자리에서 계속하세요');
});
addEventListener('pagehide', () => { if (S.stopCapture) closeCapture(); });

function stop(why) {
  S.why = typeof why === 'string' ? why : '';
  if (S.phase === 'connecting') return abort('');
  if (S.phase !== 'running') return;
  S.phase = 'stopping'; S.wantStop = true;
  closeCapture();
  state('마지막 부분을 계산하는 중', 'warn'); say('사진은 다 보냈습니다. 정제와 비교까지 1분쯤 걸릴 수 있습니다'); $('go').disabled = true;
  text({ type: 'stop', last_seq: S.seq - 1 });
}
function idle() {
  S.phase = 'idle'; clearInterval(S.pinger); S.timers.forEach(clearTimeout);
  closeCapture();
  if (S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; }
  if (S.pre) { S.pre.close(); S.pre = null; }
  $('go').textContent = '시작'; $('go').className = ''; $('go').disabled = false; $('opt').disabled = false;
  requestDraw();
}
const ENDED = { limit_time: '한 번에 찍을 수 있는 시간이 지나 마쳤습니다', limit_frames: '한 번에 찍을 수 있는 장수를 채워 마쳤습니다', limit_bytes: '한 번에 보낼 수 있는 양을 채워 마쳤습니다',
  limit_disk: '서버 저장 공간이 부족해 마쳤습니다', no_frames: '사진이 1분 동안 오지 않아 마쳤습니다', resume_timeout: '연결이 오래 끊겨 그때까지 받은 것으로 마쳤습니다', server: '서버가 꺼지면서 마쳤습니다' };
function summary(m) {
  const med = (s) => (s ? sec(s.median) : '–');
  $('donehead').textContent = m.error ? '오류로 끝났습니다' : '끝났습니다';
  $('donemsg').textContent = m.error || S.why || ENDED[m.stopped_by] || (S.standIn && m.n_keyframes ? '연결 시험이 됐습니다. 화면의 3D는 찍은 장소가 아니라 시험용 가짜 건물입니다' : m.n_keyframes ? '다시 찍거나 3D를 둘러보세요' : '사진이 적어 3D를 만들지 못했습니다. 20초 넘게 찍어 보세요');
  $('donemsg').className = m.error ? 'bad' : '';
  $('d-sent').textContent = `${S.sent}장`; $('d-kept').textContent = `서버가 받은 것 ${m.n_frames}장, 건너뛴 것 ${S.dropped}장`;
  $('d-total').textContent = S.lasts.length ? sec(median(S.lasts)) : med(m.total_newest_frame_ms);
  $('d-all').textContent = med(m.total_ms);
  $('d-first').textContent = S.firsts.length ? sec(median(S.firsts)) : '–';
  $('d-prov').textContent = S.previews ? `노란 잠정 점 ${S.provPoints.toLocaleString('ko-KR')}개` : '중앙값, 미리보기 꺼짐';
  const ln = m.lane || {};
  $('d-load').textContent = ln.load == null ? '–' : ln.load.toFixed(2);
  $('d-skip').textContent = `건너뛴 계산 ${ln.skipped_windows || 0}번 (1 넘으면 밀림)`;
  const row = (id, on) => { $(id).hidden = !on; };
  row('r-late', ln.dropped_late_frames > 0); $('d-late').textContent = `${ln.dropped_late_frames || 0}장`;
  if (ln.dropped_late_frames) $('d-kept').textContent += ` (받은 것 중 ${ln.dropped_late_frames}장은 너무 늦어 쓰지 않음)`;
  const fp = (m.first_points || {}).session, p = (fp && fp.parts_ms) || {}, sum = (...k) => k.reduce((a, x) => a + (p[x] || 0), 0);
  $('d-start').textContent = fp ? sec(fp.total_ms) : '–';
  $('d-startparts').textContent = fp ? `카메라·연결 ${sec(sum('camera_open', 'connect', 'first_capture'))}, 사진 ${fp.n_keyframes}장 모으기 ${sec(sum('frames_wait', 'keyframe_wait'))}, 전송 ${sec(sum('capture_to_send', 'uplink', 'downlink'))}, 서버 ${sec(sum('server_wait', 'server_process', 'server_send_wait'))}` : '';
  const t2 = m.t2;
  row('r-t2', !!t2);
  if (t2) { $('d-t2').textContent = `${t2.ready} / ${t2.closed}곳`;
    $('d-t2note').textContent = `${t2.latency_median_s == null ? '' : `구간이 끝난 뒤 ${t2.latency_median_s.toFixed(1)}초 (중앙값). `}찍는 동안 ${t2.ready_in_stream}곳. 초록 점으로 표시${t2.left_out ? `, ${t2.switched_off ? '정제가 멈춰' : '시간이 모자라'} 뺀 것 ${t2.left_out}곳` : ''}`; }
  const ac = m.accuracy, tr = ac && ac.trajectory;
  row('r-acc', !!ac);
  if (ac) { $('d-acc').textContent = tr ? `${tr.ate_pct.toFixed(2)} %` : '–';
    $('d-accnote').textContent = tr ? `경로 길이 기준, 회전 ${tr.are_deg.toFixed(1)}°. 같은 모델끼리의 비교이며 실제 정확도가 아닙니다${ac.warning ? '. 거의 움직이지 않아 값이 부풀려졌습니다' : ''}` : '비교하지 못했습니다'; }
  $('d-link').textContent = S.rtt.length ? sec(median(S.rtt.map((r) => r[0]))) : '–';
  show('done', true);
}
function finish(m) {
  idle();
  summary(m);
  state(m.error ? '오류로 끝났습니다' : '끝났습니다', m.error ? 'bad' : 'ok');
  const t = m.total_newest_frame_ms && m.total_newest_frame_ms.median;
  say(m.error || `서버가 사진 ${m.n_frames}장을 받아 계산을 마쳤습니다${t ? ` · 촬영에서 화면까지 ${sec(t)} (가장 새 프레임, 중앙값)` : ''}`, !!m.error);
}
function abort(why) {
  const cut = S.sent > 0;
  idle();
  state(!why ? '준비' : cut ? '촬영이 끊겼습니다' : '시작하지 못했습니다', why ? 'bad' : ''); say(why, true);
  $('warn').textContent = why ? (cut ? `촬영이 끊겼습니다. ${why}` : why) : '';
  show('intro', true);
}

$('go').onclick = () => (S.phase === 'idle' ? start() : stop());
$('go0').onclick = $('again').onclick = start;
$('look').onclick = () => { show('done', false); requestDraw(); };
$('opt').onclick = $('opt0').onclick = () => $('set').classList.add('open');
$('setclose').onclick = () => $('set').classList.remove('open');
xrSupported().then((ok) => { const x = $('mode').options[1]; x.disabled = !ok; if (!ok) x.textContent = 'AR 자세 포함 (이 폰은 안 됨)'; });
if (!window.isSecureContext) $('warn').textContent = 'https 주소가 아니라서 카메라를 쓸 수 없습니다';
else health().then((h) => { if (S.phase === 'idle' && !$('warn').textContent && h && h.needs_key && !key()) $('warn').textContent = '주소가 잘렸습니다. 받은 주소를 # 뒤까지 그대로 여세요'; });
requestDraw();
