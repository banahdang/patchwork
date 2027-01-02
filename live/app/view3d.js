// 3D view of points (WebGL, no library) and the player that turns protocol messages into it.
// Decoding, matrices and colours follow the phone page live/net/web/app.js (MapView) of L-009.
(() => {
  'use strict';
  const dec = new TextDecoder();
  const unpack = (buf) => { const n = new DataView(buf).getUint32(0, true); return [window.LivePaint.plain(JSON.parse(dec.decode(new Uint8Array(buf, 4, n)))), buf.slice(4 + n)]; };
  const TINT = { prov: [1.0, 0.78, 0.25], ref: [0.2, 0.95, 0.5] };
  const START = { yaw: 0.35, pitch: 0.32, zoom: 1.1 };

  // points without the drawing: also used for the downloads
  class Cloud {
    constructor() { this.clear(); }
    clear() { this.n = this.alive = 0; this.cap = 4096; this.pos = new Float32Array(3 * this.cap); this.col = new Uint8Array(4 * this.cap); this.cams = new Map(); this.prov = new Map(); this.ref = new Map(); this.dirty = true; this.version = (this.version || 0) + 1; }
    decode(h, buf, n, o0 = 0, small = false) {
      const q = new Uint16Array(buf, o0, 3 * n), rgb = small ? new Uint8Array(3 * n) : new Uint8Array(buf, o0 + 6 * n, 3 * n), pos = new Float32Array(3 * n), col = new Uint8Array(4 * n);
      if (small) new Uint16Array(buf, o0 + 6 * n, n).forEach((c, i) => { const r = c >> 11, g = (c >> 5) & 63, b = c & 31; rgb[3 * i] = (r << 3) | (r >> 2); rgb[3 * i + 1] = (g << 2) | (g >> 4); rgb[3 * i + 2] = (b << 3) | (b >> 2); });
      for (let k = 0; k < n; k++) { for (let d = 0; d < 3; d++) { pos[3 * k + d] = h.origin[d] + q[3 * k + d] * h.step[d]; col[4 * k + d] = rgb[3 * k + d]; } col[4 * k + 3] = 255; }
      return { pos, col, n };
    }
    apply(buf) {
      const [h, body] = unpack(buf);
      if (h.type === 'preview') {
        const a = this.decode(h, body, h.n); this.prov = new Map(); let o = 0;
        for (const [f, n] of h.frames) { this.prov.set(f, { pos: a.pos.subarray(3 * o, 3 * (o + n)), col: a.col.subarray(4 * o, 4 * (o + n)), n }); o += n; }
        for (const c of h.cams || []) if (!this.cams.has(c[0])) this.cams.set(c[0], c.slice(1));
      } else if (h.type === 'refined') this.ref.set(h.segment, { ...this.decode(h, body, h.n), range: h.frame_range });
      else if (h.type === 'map') {
        if (h.reset) { this.n = this.alive = 0; this.col.fill(0); this.cams.clear(); }
        const removed = new Uint32Array(body, 0, h.n_removed), small = h.fmt === 'compact', nNew = small ? h.n_new : 0, o0 = 4 * (h.n_removed + h.n - nNew); let ids = new Uint32Array(body, 4 * h.n_removed, h.n - nNew);
        if (small) { const all = new Uint32Array(h.n); for (let i = 0; i < nNew; i++) all[i] = h.first_id + i; all.set(ids, nNew); ids = all; } // new points come first, without their numbers
        const a = this.decode(h, body, h.n, o0, small);
        let top = this.n; for (const i of ids) if (i >= top) top = i + 1;
        if (top > this.cap) { while (this.cap < top) this.cap *= 2; const p = new Float32Array(3 * this.cap), c = new Uint8Array(4 * this.cap); p.set(this.pos); c.set(this.col); this.pos = p; this.col = c; }
        this.n = top; for (const i of removed) { if (this.col[4 * i + 3]) this.alive--; this.col[4 * i + 3] = 0; }
        ids.forEach((i, k) => { for (let d = 0; d < 3; d++) { this.pos[3 * i + d] = a.pos[3 * k + d]; this.col[4 * i + d] = a.col[4 * k + d]; } if (!this.col[4 * i + 3]) this.alive++; this.col[4 * i + 3] = 255; });
        for (const c of h.cams) this.cams.set(c[0], c.slice(1));
        if (!h.more) for (const f of [...this.prov.keys()]) if (f <= h.tracking.newest_frame) this.prov.delete(f);
      }
      this.dirty = true; return h;
    }
    get provN() { let n = 0; for (const v of this.prov.values()) n += v.n; return n; }
    get refN() { let n = 0; for (const v of this.ref.values()) n += v.n; return n; }
  }

  class View { // opt.tint: colour by state from the start (the small map while filming); else the photo's own colour
    constructor(canvas, opt = {}) {
      this.c = canvas; this.cloud = new Cloud(); this.show = { map: true, prov: true, ref: true, solid: false, path: true }; this.linked = []; this.eye = null; this.tint = !!opt.tint; Object.assign(this, START, { center: null, radius: 1 });
      this.gl = canvas.getContext('webgl', { antialias: true, alpha: true, premultipliedAlpha: false });
      if (!this.gl) canvas.after(Object.assign(document.createElement('p'), { className: 'nogl', textContent: '이 브라우저에서는 3D를 그릴 수 없습니다. 수치는 그대로 볼 수 있습니다.' })); else this.init();
      canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); this.lost = true; });
      canvas.addEventListener('webglcontextrestored', () => { this.lost = false; this.pm = null; this.init(); this.cloud.dirty = true; this.request(); });
      if (window.ResizeObserver) new ResizeObserver(() => this.request()).observe(canvas);
      if (!opt.fixed) this.gestures();
    }
    init() {
      const gl = this.gl, p = gl.createProgram(), sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); gl.attachShader(p, o); };
      sh(gl.VERTEX_SHADER, 'attribute vec3 a; attribute vec4 c; uniform mat4 m; uniform float s; uniform float big; varying vec4 v; void main(){ gl_Position = m*vec4(a,1.0); gl_PointSize = clamp(s/gl_Position.w, 1.5, big); v = c; if (c.a < 0.01) gl_Position = vec4(2.0,2.0,2.0,1.0); }');
      sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec4 v; uniform float w; uniform vec3 t; uniform float round; void main(){ if (round > 0.5 && length(gl_PointCoord - 0.5) > 0.5) discard; gl_FragColor = vec4(mix(v.rgb, t, w), 1.0); }');
      gl.bindAttribLocation(p, 0, 'a'); gl.bindAttribLocation(p, 1, 'c'); gl.linkProgram(p); this.p = p;
      this.u = Object.fromEntries(['m', 's', 'w', 't', 'round', 'big'].map((k) => [k, gl.getUniformLocation(p, k)]));
      this.b = Object.fromEntries(['map', 'prov', 'ref', 'path'].map((k) => [k, { p: gl.createBuffer(), c: gl.createBuffer(), n: 0 }]));
    }
    // the 3D model: triangles with a texture or colours, looked at instead of the points while show.mesh is on. m: LiveMesh.readObj, up: 'y' | 'z'
    setMesh(m, img, up = 'y') { this.mesh = m && { m, img, up, dirty: true, center: m.lo.map((v, d) => (v + m.hi[d]) / 2), radius: Math.hypot(...m.lo.map((v, d) => m.hi[d] - v)) / 2 * 0.95 }; if (!m) this.show.mesh = false; this.request(); }
    drawMesh() {
      const gl = this.gl, M = this.mesh, m = M.m; if (!this.pm) {
        const p = gl.createProgram(), sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); gl.attachShader(p, o); };
        sh(gl.VERTEX_SHADER, 'attribute vec3 a; attribute vec3 n; attribute vec2 u; attribute vec4 c; uniform mat4 m; varying vec3 vn; varying vec2 vu; varying vec4 vc; void main(){ gl_Position = m*vec4(a,1.0); vn = n; vu = u; vc = c; }');
        sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec3 vn; varying vec2 vu; varying vec4 vc; uniform sampler2D t; uniform float k; uniform vec3 e; void main(){ vec3 q = k > 1.5 ? texture2D(t, vu).rgb : k > 0.5 ? vc.rgb : vec3(0.78,0.82,0.81); float l = abs(dot(normalize(vn), e)); gl_FragColor = vec4(q*(k > 1.5 ? 0.72 + 0.28*l : 0.35 + 0.65*l), 1.0); }');
        ['a', 'n', 'u', 'c'].forEach((k, i) => gl.bindAttribLocation(p, i, k)); gl.linkProgram(p); this.pm = p; this.um = Object.fromEntries(['m', 't', 'k', 'e'].map((k) => [k, gl.getUniformLocation(p, k)])); this.bm = [0, 1, 2, 3].map(() => gl.createBuffer()); this.tx = gl.createTexture(); M.dirty = true;
      }
      const parts = [[m.pos, 3, gl.FLOAT], [m.nor, 3, gl.FLOAT], [m.uv, 2, gl.FLOAT], [m.col, 4, gl.UNSIGNED_BYTE]];
      if (M.dirty) { M.dirty = false; parts.forEach(([d], i) => { gl.bindBuffer(gl.ARRAY_BUFFER, this.bm[i]); if (d) gl.bufferData(gl.ARRAY_BUFFER, d, gl.STATIC_DRAW); }); if (M.img) { const most = gl.getParameter(gl.MAX_TEXTURE_SIZE), s = Math.min(1, most / Math.max(M.img.width, M.img.height)); let im = M.img; if (s < 1) { im = document.createElement('canvas'); im.width = M.img.width * s; im.height = M.img.height * s; im.getContext('2d').drawImage(M.img, 0, 0, im.width, im.height); } gl.bindTexture(gl.TEXTURE_2D, this.tx); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, im); for (const [a, b] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, a, b); } }
      const keep = [this.center, this.radius, this.basis]; Object.assign(this, { center: M.center, radius: M.radius, basis: M.up === 'z' ? [[1, 0, 0], [0, 0, 1], [0, -1, 0]] : [[1, 0, 0], [0, 1, 0], [0, 0, 1]] }); const mat = this.matrix(), [r, u, b] = this.basis, L = [0.35, 0.55, 0.76]; [this.center, this.radius, this.basis] = keep;
      gl.useProgram(this.pm); gl.uniformMatrix4fv(this.um.m, false, mat); gl.uniform1f(this.um.k, M.img && m.textured ? 2 : m.col ? 1 : 0); gl.uniform3f(this.um.e, ...[0, 1, 2].map((d) => L[0] * r[d] + L[1] * u[d] + L[2] * b[d])); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.tx); gl.uniform1i(this.um.t, 0);
      parts.forEach(([d, n, t], i) => { if (d) { gl.enableVertexAttribArray(i); gl.bindBuffer(gl.ARRAY_BUFFER, this.bm[i]); gl.vertexAttribPointer(i, n, t, t !== gl.FLOAT, 0, 0); } else gl.disableVertexAttribArray(i); }); gl.drawArrays(gl.TRIANGLES, 0, m.n); gl.disableVertexAttribArray(2); gl.disableVertexAttribArray(3);
    }
    // centre and size of what is there; up = mean camera up (the map world is arbitrary), front = the middle camera
    fit(now) {
      const L = this.cloud, s = [[], [], []], add = (v) => { const st = Math.max(1, Math.floor(v.n / 2500)); for (let i = 0; i < v.n; i += st) if (v.col[4 * i + 3]) for (let d = 0; d < 3; d++) s[d].push(v.pos[3 * i + d]); };
      add(L); if (!L.n) for (const v of L.prov.values()) add(v);
      if (!s[0].length) return;
      const med = (a) => a.sort((x, y) => x - y)[a.length >> 1], r = s.map((a) => a.slice()), c = s.map(med), R = Math.max(1e-6, med(r[0].map((_, i) => Math.hypot(r[0][i] - c[0], r[1][i] - c[1], r[2][i] - c[2]))) * 1.9);
      this.goal = { c, R }; if (now || !this.center) { this.center = c.slice(); this.radius = R; }
      const cams = [...L.cams.entries()].sort((a, b) => a[0] - b[0]).map((e) => e[1]);
      const axis = (q, v) => { const [x, y, z, w] = q, t = [2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])]; return [v[0] + w * t[0] + y * t[2] - z * t[1], v[1] + w * t[1] + z * t[0] - x * t[2], v[2] + w * t[2] + x * t[1] - y * t[0]]; };
      const norm = (v) => { const l = Math.hypot(...v) || 1; return v.map((x) => x / l); }, cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
      if (cams.length && (now || !this.basis)) { const u = norm(cams.map((k) => axis(k.slice(3), [0, 1, 0])).reduce((a, b) => a.map((v, i) => v + b[i]), [0, 0, 0])), x = norm(cross(u, axis(cams[now ? Math.floor(cams.length * 0.4) : 0].slice(3), [0, 0, 1]))); this.basis = [x, u, cross(x, u)]; }
    }
    matrix() {
      const dot = (a, v) => a[0] * v[0] + a[1] * v[1] + a[2] * v[2], asp = this.c.width / this.c.height; let X, Y, Z, e, d, f = 1.9 * Math.min(1, asp);
      if (this.eye) { const [x, y, z, , qy, , qw] = this.eye, a = 2 * Math.atan2(qy, qw); X = [Math.cos(a), 0, -Math.sin(a)]; Y = [0, 1, 0]; Z = [Math.sin(a), 0, Math.cos(a)]; e = [x, y + 0.6, z]; d = 10; f = 1.5; } else {
        const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw), cp = Math.cos(this.pitch), sp = Math.sin(this.pitch), [r, u, b] = this.basis || [[1, 0, 0], [0, 1, 0], [0, 0, 1]], mix = (x, y, z) => [0, 1, 2].map((i) => x * r[i] + y * u[i] + z * b[i]);
        X = mix(cy, 0, -sy); Y = mix(-sy * sp, cp, -cy * sp); Z = mix(sy * cp, sp, cy * cp); d = 2.6 * this.radius / this.zoom; e = this.center.map((v, i) => v + Z[i] * d); }
      const n = d * 0.02, F = d * 60, P = [f / asp, f, (F + n) / (n - F), 2 * F * n / (n - F)], a = [...X, -dot(X, e)], c = [...Y, -dot(Y, e)], g = [...Z, -dot(Z, e)], m = new Float32Array(16);
      for (let k = 0; k < 4; k++) { m[4 * k] = P[0] * a[k]; m[4 * k + 1] = P[1] * c[k]; m[4 * k + 2] = P[2] * g[k] + (k === 3 ? P[3] : 0); m[4 * k + 3] = -g[k]; }
      return m;
    }
    request() { if (!this.queued) { this.queued = true; requestAnimationFrame(() => { this.queued = false; this.draw(); }); } }
    draw() {
      const r = Math.min(2, devicePixelRatio || 1), w = Math.round(this.c.clientWidth * r), h = Math.round(this.c.clientHeight * r), gl = this.gl, L = this.cloud;
      if (!gl || this.lost || !w || !h) return;
      if (this.goal && this.center) { const G = this.goal, k = 0.12, off = Math.hypot(...G.c.map((v, i) => v - this.center[i])) + Math.abs(G.R - this.radius); if (off > 0.004 * G.R) { this.center = this.center.map((v, i) => v + (G.c[i] - v) * k); this.radius += (G.R - this.radius) * k; this.request(); } }
      if (this.c.width !== w || this.c.height !== h) { this.c.width = w; this.c.height = h; }
      gl.viewport(0, 0, w, h); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.DEPTH_TEST);
      if (this.show.mesh && this.mesh) return this.drawMesh();
      if (!this.center && !this.eye) return;
      if (L.dirty) {
        const put = (b, pos, col, n) => { b.n = n; gl.bindBuffer(gl.ARRAY_BUFFER, b.p); gl.bufferData(gl.ARRAY_BUFFER, pos, gl.DYNAMIC_DRAW); gl.bindBuffer(gl.ARRAY_BUFFER, b.c); gl.bufferData(gl.ARRAY_BUFFER, col, gl.DYNAMIC_DRAW); };
        const join = (parts, n) => { const p = new Float32Array(3 * n), c = new Uint8Array(4 * n); let o = 0; for (const v of parts) { p.set(v.pos, 3 * o); c.set(v.col, 4 * o); o += v.n; } return [p, c, n]; };
        put(this.b.map, L.pos.subarray(0, 3 * L.n), L.col.subarray(0, 4 * L.n), L.n); put(this.b.prov, ...join(L.prov.values(), L.provN)); put(this.b.ref, ...join(L.ref.values(), L.refN));
        const path = [...L.cams.entries()].sort((a, b) => a[0] - b[0]).flatMap((e) => e[1].slice(0, 3)); put(this.b.path, new Float32Array(path), new Uint8Array(path.length / 3 * 4).fill(255), path.length / 3); L.dirty = false;
      }
      gl.useProgram(this.p); gl.uniformMatrix4fv(this.u.m, false, this.matrix()); gl.enableVertexAttribArray(0); gl.enableVertexAttribArray(1);
      const size = this.eye ? h * 0.085 : h * this.radius * 0.02;
      const layer = (b, tint, k, s, round, solid = 0.88) => { if (!b.n) return; gl.uniform1f(this.u.w, this.show.solid ? solid : k); gl.uniform3f(this.u.t, ...tint); gl.uniform1f(this.u.s, size * s); gl.uniform1f(this.u.big, this.eye ? 26 : 10); gl.uniform1f(this.u.round, round ? 1 : 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, b.p); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0); gl.bindBuffer(gl.ARRAY_BUFFER, b.c); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, 0, 0); gl.drawArrays(gl.POINTS, 0, b.n); };
      if (this.show.map) layer(this.b.map, [0.81, 0.85, 0.84], 0, 1, false, 0.7); if (this.show.ref) layer(this.b.ref, TINT.ref, this.tint ? 0.45 : 0, 1.2); if (this.show.prov) layer(this.b.prov, TINT.prov, this.tint ? 0.72 : 0.3, 1.5, true);
      if (this.show.path && this.b.path.n && !this.eye) { gl.disable(gl.DEPTH_TEST); gl.uniform1f(this.u.s, size * 1.6); gl.uniform1f(this.u.w, 1); gl.uniform3f(this.u.t, 0.55, 0.78, 0.95); gl.uniform1f(this.u.round, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, this.b.path.p); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0); gl.bindBuffer(gl.ARRAY_BUFFER, this.b.path.c); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, 0, 0); gl.drawArrays(gl.LINE_STRIP, 0, this.b.path.n); }
    }
    turn(dy, dp, z = 1) { this.yaw += dy; this.pitch = Math.max(-1.5, Math.min(1.5, this.pitch + dp)); this.zoom = Math.max(0.3, Math.min(12, this.zoom * z)); for (const v of [this, ...this.linked]) { v.yaw = this.yaw; v.pitch = this.pitch; v.zoom = this.zoom; v.request(); } }
    home() { Object.assign(this, START); this.turn(0, 0); }
    gestures() {
      const pts = new Map(), c = this.c, end = (e) => pts.delete(e.pointerId); c.tabIndex = 0;
      c.addEventListener('pointerdown', (e) => { c.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]); }); c.addEventListener('pointerup', end); c.addEventListener('pointercancel', end);
      c.addEventListener('pointermove', (e) => { const p = pts.get(e.pointerId); if (!p) return; const q = [e.clientX, e.clientY];
        if (pts.size === 1) this.turn(-(q[0] - p[0]) * 0.008, (q[1] - p[1]) * 0.008); else { const o = [...pts.entries()].find(([k]) => k !== e.pointerId)[1], d = (a) => Math.hypot(a[0] - o[0], a[1] - o[1]); this.turn(0, 0, d(q) / Math.max(1, d(p))); } pts.set(e.pointerId, q); });
      c.addEventListener('wheel', (e) => { e.preventDefault(); this.turn(0, 0, Math.exp(-e.deltaY * 0.0015)); }, { passive: false });
      c.addEventListener('keydown', (e) => { const k = { ArrowLeft: [0.12, 0], ArrowRight: [-0.12, 0], ArrowUp: [0, 0.1], ArrowDown: [0, -0.1], '+': [0, 0, 1.15], '=': [0, 0, 1.15], '-': [0, 0, 0.87] }[e.key]; if (k) { e.preventDefault(); this.turn(...k); } });
    }
  }

  // messages with their time -> what the screen shows at time t
  class Player {
    constructor(view) { this.view = view; this.load([]); }
    load(events) { this.events = events; this.i = 0; this.t = 0; this.mapped = false; this.view.cloud.clear(); this.view.center = null; this.view.goal = null; this.view.basis = null; this.view.request(); }
    seek(t, whole) { // whole: the finished result sets centre and size once, they do not move while scrubbing
      if (t < this.t) { this.i = 0; this.mapped = false; this.view.cloud.clear(); }
      let changed = t < this.t; this.t = t;
      while (this.i < this.events.length && this.events[this.i].t <= t + 1e-6) { const e = this.events[this.i++]; if (!e.buf) continue; const h = this.view.cloud.apply(e.buf); changed = true;
        if (h.type === 'map' && !this.mapped) { this.mapped = true; if (!whole) this.view.basis = this.view.center = null; } // a preview before the first map has its own directions: look again from the map's
      }
      if (changed) { if (!whole) this.view.fit(false); this.view.request(); }
    }
    frame() { this.seek(Infinity, true); this.view.fit(true); }
  }
  window.Live3D = { View, Player, Cloud, unpack };
})();
