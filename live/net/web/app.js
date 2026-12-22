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
    this.clear();
    if (this.gl) this.init();
    this.gestures();
  }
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
    gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec4 v; void main(){ gl_FragColor = vec4(v.rgb, 1.0); }'));
    gl.bindAttribLocation(p, 0, 'a'); gl.bindAttribLocation(p, 1, 'c');
    gl.linkProgram(p);
    this.p = p; this.um = gl.getUniformLocation(p, 'm'); this.us = gl.getUniformLocation(p, 's');
    this.bp = gl.createBuffer(); this.bc = gl.createBuffer(); this.bl = gl.createBuffer();
  }
  apply(h, buf) {
    if (h.reset) this.clear();
    let o = 0;
    const take = (T, n) => { const a = new T(buf, o, n); o += a.byteLength; return a; };
    const removed = take(Uint32Array, h.n_removed), ids = take(Uint32Array, h.n), q = take(Uint16Array, 3 * h.n), rgb = take(Uint8Array, 3 * h.n), conf = take(Uint8Array, h.n);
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
    this.fit(); this.dirty = true;
  }
  fit() {
    const cams = [...this.cams.entries()].sort((a, b) => a[0] - b[0]).map((e) => e[1]);
    this.path = new Float32Array(cams.flatMap((c) => c.slice(0, 3)));
    const med = (a) => { a.sort((x, y) => x - y); return a.length ? a[a.length >> 1] : 0; };
    const step = Math.max(1, Math.floor(this.n / 3000)), s = [[], [], []];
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
    if (!this.gl || !w || !h) return;
    const gl = this.gl;
    if (this.c.width !== w || this.c.height !== h) { this.c.width = w; this.c.height = h; }
    gl.viewport(0, 0, w, h); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.DEPTH_TEST);
    if (!this.n) return;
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
    gl.drawArrays(gl.POINTS, 0, this.n);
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
  Object.assign(S, { ws: null, resume: null, seq: 0, sent: 0, dropped: 0, lost: 0, unacked: new Map(), capT: new Map(), rtt: [], offset: null, maps: 0, final: null,
    last: null, tries: 0, wantStop: false, encoding: false, capture: null, gps: null, gpsWatch: null, timers: [], cameraTimeSource: null });
}
reset();

function say(text, bad) { $('msg').textContent = text || ''; $('msg').className = bad ? 'bad' : ''; }
function state(text, cls) { $('state').textContent = text; $('dot').className = cls || ''; }
const sec = (ms) => (ms == null ? '–' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} 초`);

function hello() {
  const h = { type: 'hello', protocol: 'patchwork-live-net', v: VERSION, token: new URLSearchParams(location.hash.slice(1)).get('k') };
  if (S.resume) return { ...h, resume: S.resume };
  const ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  const m = /Android[^;]*; ([^;)]+)/.exec(ua);
  return { ...h, device: { id: ios ? 'iphone' : /SM-S911|S23/.test(ua) ? 's23' : 'android', model: ios ? 'iPhone' : (m && m[1]) || 'Android', platform: ios ? 'ios' : 'android', ua },
    clock: { t_ms: now(), utc_ms: Date.now() }, pose_convention: 'patchwork-gl-c2w-v1',
    capture: { mode: S.capture.mode, fps: S.capture.fps, long_side: S.capture.side, quality: S.capture.quality, reference_space: S.capture.refType || null } };
}
const text = (o) => { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); };
const ping = () => text({ type: 'ping', t0: now() });

function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.binaryType = 'arraybuffer';
  S.ws = ws;
  let refused = null;
  ws.onopen = () => ws.send(JSON.stringify(hello()));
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
      S.resume = m.resume; S.tries = 0; S.sessionId = m.session_id;
      for (let i = 0; i < 8; i++) setTimeout(ping, 40 * i);
      for (const [, b] of [...S.unacked].sort((a, b) => a[0] - b[0])) ws.send(b);
      if (S.wantStop) text({ type: 'stop', last_seq: S.seq - 1 });
      else { S.phase = 'running'; state('촬영 중', 'ok'); say(m.resumed ? '다시 연결됐습니다' : '천천히 움직이며 찍으세요'); }
    } else if (m.type === 'ack') {
      S.unacked.delete(m.seq);
      if (m.result === 'size_changed') say('폰을 돌리면 이어 찍을 수 없습니다. 처음 방향으로 되돌리세요', true);
    } else if (m.type === 'status') { S.status = m; onStatus(m); }
    else if (m.type === 'final') { S.final = m; finish(m); }
    else if (m.type === 'refined') { /* reserved for the refined segments of T2 (L-005) */ }
    else if (m.type === 'error' && m.code !== 'message') refused = m;
  };
  ws.onclose = () => {
    if (S.ws !== ws || S.phase === 'idle') return;
    S.ws = null;
    if (refused && refused.retry_s == null) return abort(refused.message);
    if (++S.tries > 40 || (S.wantStop && !S.resume)) return abort('서버에 연결할 수 없습니다');
    state(refused ? refused.message : '연결이 끊겨 다시 잇는 중', 'warn');
    S.timers.push(setTimeout(connect, refused ? refused.retry_s * 1000 : Math.min(3000, 300 * S.tries)));
  };
}

function onStatus(m) {
  S.lost = m.lost + m.late + Object.values(m.rejected).reduce((a, b) => a + b, 0);
  if (S.phase !== 'running') return;
  if (m.tracking === 'failed') state('서버에서 3D 계산이 실패하고 있습니다', 'bad');
  else if (m.tracking === 'waiting') state('첫 지도를 만드는 중', 'warn');
  else if (m.backlog > 20) state('서버가 밀리고 있습니다', 'warn');
  else if (m.tracking === 'degraded') state('정렬이 불안정합니다. 옆으로 조금 움직이세요', 'warn');
  else state('촬영 중', 'ok');
  counters();
}

function onMap(buf, tRecv) {
  const [h, payload] = unpack(buf);
  if (h.type !== 'map') return;
  view.apply(h, payload);
  $('empty').style.display = 'none';
  $('maptag').textContent = `3D 지도 · 점 ${h.n_total.toLocaleString('ko-KR')}개`;
  // draw now, stamp in the following animation frame: by then the picture has been handed to the screen
  raf(() => { view.draw(); raf(() => {
    const t = now();
    S.maps++;
    text({ type: 'shown', map_id: h.map_id, t_recv: tRecv, t_shown: t });
    const c = S.capT.get(h.tracking.newest_frame);
    if (c != null && h.covers === h.update) S.last = t - c;
    for (const k of S.capT.keys()) if (k < h.tracking.newest_frame - 50) S.capT.delete(k);
    counters();
  }); });
}

function counters() {
  $('s-total').textContent = sec(S.last);
  $('s-link').textContent = S.rtt.length ? sec(Math.min(...S.rtt.slice(-5).map((r) => r[0]))) : '–';
  $('s-sent').textContent = S.sent;
  $('s-drop').textContent = S.dropped + S.lost;
}

// One JPEG at a time, so sequence numbers and capture times increase together.
// Called by both capture modes: draw(canvas context, w, h) paints the upright picture.
function room() { return S.phase === 'running' && !S.encoding && S.unacked.size < (S.ws && S.ws.readyState === 1 ? Math.max(3, Math.ceil(MAX_WAY_S * S.capture.fps)) : MAX_OFFLINE)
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
  v.srcObject = stream;
  await v.play();
  let next = 0, live = true;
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
  return () => { live = false; stream.getTracks().forEach((t) => t.stop()); v.srcObject = null; };
}

// ---------------------------------------------------------------- start / stop
async function start() {
  reset(); view.clear(); requestDraw(); counters();
  $('empty').style.display = ''; $('maptag').textContent = '3D 지도';
  const o = { mode: $('mode').value, fps: +$('fps').value, side: +$('side').value, quality: +$('quality').value };
  S.capture = o; S.phase = 'connecting';
  $('go').textContent = '정지'; $('go').className = 'on'; $('opt').disabled = true;
  state('카메라를 여는 중', 'warn'); say('');
  try {
    if (o.mode === 'webxr') {
      const xr = await startXR({ ...o, root: $('app'), room, skip, sendFrame, running: () => S.phase === 'running', onEnd: () => { if (S.phase === 'running') stop(); }, lost: (m) => say(m, true) });
      o.refType = xr.refType; S.stopCapture = xr.stop; raf = xr.raf;
      document.body.classList.add('xr');
    } else S.stopCapture = await startCamera(o);
  } catch (e) {
    const why = { NotAllowedError: '카메라 사용을 허용해 주세요', NotFoundError: '카메라를 찾지 못했습니다', NotReadableError: '다른 앱이 카메라를 쓰고 있습니다' }[e.name];
    return abort(why || e.message);
  }
  if (S.phase !== 'connecting') return S.stopCapture && S.stopCapture();
  try { S.lock = await navigator.wakeLock.request('screen'); } catch { S.lock = null; }
  if ($('gps').checked && navigator.geolocation) S.gpsWatch = navigator.geolocation.watchPosition((p) => { const c = p.coords;
    S.gps = { t_utc_ms: p.timestamp, lat: c.latitude, lon: c.longitude, alt: c.altitude, h_acc: c.accuracy, v_acc: c.altitudeAccuracy, speed: c.speed, heading: Number.isFinite(c.heading) ? c.heading : null }; }, () => {}, { enableHighAccuracy: true });
  S.pinger = setInterval(ping, 2000);
  state('서버에 연결하는 중', 'warn');
  connect();
}
function closeCapture() {
  if (S.stopCapture) { const f = S.stopCapture; S.stopCapture = null; f(); }
  raf = (f) => requestAnimationFrame(f); drawQueued = false;
  document.body.classList.remove('xr');
  if (S.gpsWatch != null) navigator.geolocation.clearWatch(S.gpsWatch);
  if (S.lock) S.lock.release().catch(() => {});
}
function stop() {
  if (S.phase === 'connecting') return abort('');
  if (S.phase !== 'running') return;
  S.phase = 'stopping'; S.wantStop = true;
  closeCapture();
  state('마지막 부분을 계산하는 중', 'warn'); $('go').disabled = true;
  text({ type: 'stop', last_seq: S.seq - 1 });
}
function idle() {
  S.phase = 'idle'; clearInterval(S.pinger); S.timers.forEach(clearTimeout);
  closeCapture();
  if (S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; }
  $('go').textContent = '시작'; $('go').className = ''; $('go').disabled = false; $('opt').disabled = false;
  requestDraw();
}
function finish(m) {
  idle();
  state(m.error ? '오류로 끝났습니다' : '끝났습니다', m.error ? 'bad' : 'ok');
  const t = m.total_ms && m.total_ms.median;
  say(m.error || `사진 ${m.n_frames}장을 서버에 저장했습니다${t ? ` · 촬영에서 화면까지 보통 ${sec(t)}` : ''}`, !!m.error);
}
function abort(why) { idle(); state(why ? '시작하지 못했습니다' : '준비', why ? 'bad' : ''); say(why, true); }

$('go').onclick = () => (S.phase === 'idle' ? start() : stop());
$('opt').onclick = () => $('set').classList.add('open');
$('setclose').onclick = () => $('set').classList.remove('open');
xrSupported().then((ok) => { const x = $('mode').options[1]; x.disabled = !ok; if (!ok) x.textContent = 'AR 자세 포함 (이 폰은 안 됨)'; });
if (!window.isSecureContext) say('https 주소가 아니라서 카메라를 쓸 수 없습니다', true);
requestDraw();
