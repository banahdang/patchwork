// The 3D model (triangles) for printing: reading OBJ for the preview, a small ZIP writer, and the stand-in's example model.
(() => {
  'use strict';
  const enc = new TextEncoder(), dec = new TextDecoder();
  // OBJ text -> triangles laid out one after another: { n, pos, nor, uv, col, lo, hi }. null = nothing to draw. most: more triangles than this are thinned evenly (the view only, never the file)
  function readObj(buf, most = 400000) {
    const text = dec.decode(buf), v = [], t = [], c = [], F = []; let at = 0; const idx = (s, n) => { const k = parseInt(s, 10); return k < 0 ? n + k : k - 1; };
    while (at < text.length) { let e = text.indexOf('\n', at); if (e < 0) e = text.length; const a = text.charCodeAt(at), b = text.charCodeAt(at + 1);
      if (a === 118 && b === 32) { const p = text.slice(at + 2, e).trim().split(/\s+/); v.push(+p[0], +p[1], +p[2]); if (p.length >= 6) c.push(+p[3], +p[4], +p[5]); } else if (a === 118 && b === 116) { const p = text.slice(at + 3, e).trim().split(/\s+/); t.push(+p[0], +p[1]); }
      else if (a === 102 && b === 32) { const p = text.slice(at + 2, e).trim().split(/\s+/).map((q) => { const s = q.split('/'); return [idx(s[0], v.length / 3), s[1] ? idx(s[1], t.length / 2) : -1]; }); for (let k = 2; k < p.length; k++) F.push(p[0], p[k - 1], p[k]); } at = e + 1; }
    const all = F.length / 3; if (!all) return null; const step = Math.max(1, all / most), n = Math.floor(all / step), pos = new Float32Array(9 * n), nor = new Float32Array(9 * n), uv = new Float32Array(6 * n), col = c.length === v.length ? new Uint8Array(12 * n) : null, lo = [1e30, 1e30, 1e30], hi = [-1e30, -1e30, -1e30];
    for (let k = 0; k < n; k++) { const f = 3 * Math.floor(k * step); for (let j = 0; j < 3; j++) { const [i, w] = F[f + j]; for (let d = 0; d < 3; d++) { const x = v[3 * i + d]; pos[9 * k + 3 * j + d] = x; if (x < lo[d]) lo[d] = x; if (x > hi[d]) hi[d] = x; if (col) col[12 * k + 4 * j + d] = 255 * c[3 * i + d]; } if (col) col[12 * k + 4 * j + 3] = 255; if (w >= 0) { uv[6 * k + 2 * j] = t[2 * w]; uv[6 * k + 2 * j + 1] = t[2 * w + 1]; } }
      const o = 9 * k, a = [0, 1, 2].map((d) => pos[o + 3 + d] - pos[o + d]), b = [0, 1, 2].map((d) => pos[o + 6 + d] - pos[o + d]), x = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]], l = Math.hypot(...x) || 1; for (let j = 0; j < 9; j++) nor[o + j] = x[j % 3] / l; }
    return { n: 3 * n, all, pos, nor, uv, col, lo, hi, textured: t.length > 0 };
  }
  // ---------------------------------------------------------------- ZIP, stored as it is
  let table = null; function crc(a) { if (!table) table = Uint32Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c; }); let c = -1; for (let i = 0; i < a.length; i++) c = table[(c ^ a[i]) & 255] ^ (c >>> 8); return (c ^ -1) >>> 0; }
  function zip(files) { // { name: ArrayBuffer | Uint8Array }
    const out = [], dir = []; let o = 0; const put = (a, list) => { list.push(a); return a.length; };
    for (const [name, data] of Object.entries(files)) { const a = new Uint8Array(data), nm = enc.encode(name), sum = crc(a), head = (sig, extra) => { const h = new Uint8Array(extra ? 46 : 30), d = new DataView(h.buffer); let k = 0; const u2 = (x) => { d.setUint16(k, x, true); k += 2; }, u4 = (x) => { d.setUint32(k, x, true); k += 4; }; u4(sig); if (extra) u2(20); u2(20); u2(0x800); u2(0); u2(0); u2(0x5b9f); u4(sum); u4(a.length); u4(a.length); u2(nm.length); u2(0); if (extra) { u2(0); u2(0); u2(0); u4(0); u4(o); } return h; };
      put(head(0x02014b50, true), dir); put(nm, dir); o += put(head(0x04034b50), out) + put(nm, out) + put(a, out); }
    const size = dir.reduce((a, x) => a + x.length, 0), n = Object.keys(files).length, e = new DataView(new ArrayBuffer(22)); e.setUint32(0, 0x06054b50, true); e.setUint16(8, n, true); e.setUint16(10, n, true); e.setUint32(12, size, true); e.setUint32(16, o, true);
    const all = [...out, ...dir, new Uint8Array(e.buffer)], r = new Uint8Array(all.reduce((a, x) => a + x.length, 0)); let k = 0; for (const x of all) { r.set(x, k); k += x.length; } return r.buffer;
  }
  async function unzip(buf, want) { // one file out of a ZIP, or null
    const a = new Uint8Array(buf), d = new DataView(buf); let e = a.length - 22; while (e >= 0 && d.getUint32(e, true) !== 0x06054b50) e--; if (e < 0) return null; let o = d.getUint32(e + 16, true);
    for (let n = d.getUint16(e + 10, true); n > 0; n--) { const how = d.getUint16(o + 10, true), size = d.getUint32(o + 20, true), l = d.getUint16(o + 28, true), at = d.getUint32(o + 42, true), name = dec.decode(a.subarray(o + 46, o + 46 + l));
      if (want(name)) { const p = at + 30 + d.getUint16(at + 26, true) + d.getUint16(at + 28, true), part = a.slice(p, p + size); return how === 0 ? part.buffer : how === 8 && window.DecompressionStream ? new Response(new Blob([part]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).arrayBuffer() : null; }
      o += 46 + l + d.getUint16(o + 30, true) + d.getUint16(o + 32, true); }
    return null;
  }
  // ---------------------------------------------------------------- the example: a small house, MADE UP (no server, nobody's room), in the files of live/mesh_files.py: model* = the open surface, model_print* = the closed one
  function example(mode, fail) {
    const out = house(false), info = { schema: 'live-mesh/0.1', fake: true, mode, unit: 'mm', size_mm: 100, up: { axis: '+z' }, surface: { status: 'OK', triangles: out.n, watertight: false }, print: null, left_out: [] }; delete out.n;
    if (mode === 'print') { if (fail) info.print = { status: 'FAILED', why: 'the solid is not a closed manifold' }; else { const p = house(true); info.print = { status: 'OK', triangles: p.n, watertight: true, wall_mm: 2 }; out['model_print.stl'] = p['model.stl']; out['model_print_obj.zip'] = p['model_obj.zip']; } }
    return { 'mesh.json': enc.encode(JSON.stringify(info)).buffer, ...out };
  }
  function house(closed) {
    const k = 100 / 10, base = closed ? 'model_print' : 'model', V = [[-5, 0, 3.5], [5, 0, 3.5], [5, 5.2, 3.5], [-5, 5.2, 3.5], [-5, 0, -3.5], [5, 0, -3.5], [5, 5.2, -3.5], [-5, 5.2, -3.5], [-5, 7.25, 0], [5, 7.25, 0]].map(([x, y, z]) => [x * k, -z * k, y * k]); // z up
    const wall = [[0.02, 0.02], [0.48, 0.02], [0.48, 0.48], [0.02, 0.48], [0.25, 0.48]], roof = [[0.52, 0.02], [0.98, 0.02], [0.98, 0.48], [0.52, 0.48]], floor = [[0.52, 0.52], [0.98, 0.52], [0.98, 0.98], [0.52, 0.98]], gable = [[0.02, 0.52], [0.48, 0.52], [0.48, 0.88], [0.02, 0.88], [0.25, 0.98]];
    const faces = [[[0, 1, 2, 3], wall], [[5, 4, 7, 6], wall], [[1, 5, 6, 9, 2], [gable[0], gable[1], gable[2], gable[4], gable[3]]], [[4, 0, 3, 8, 7], [gable[0], gable[1], gable[2], gable[4], gable[3]]], [[3, 2, 9, 8], roof], [[6, 7, 8, 9], roof], ...(closed ? [[[4, 5, 1, 0], floor]] : [])];
    const cv = document.createElement('canvas'); cv.width = cv.height = 256; const g = cv.getContext('2d'), box = (x, y, c) => { g.fillStyle = c; g.fillRect(x, y, 128, 128); };
    box(0, 128, '#d2be98'); box(128, 128, '#b4603c'); box(0, 0, '#cbb68f'); box(128, 0, '#8e8676'); g.fillStyle = 'rgba(80,60,40,.35)'; for (let y = 0; y < 256; y += 14) { g.fillRect(0, y, 128, 2); g.fillRect(128, 128 + y / 2, 128, 2); } g.fillStyle = '#36506a'; for (const x of [22, 86]) { g.fillRect(x, 150, 22, 28); g.fillRect(x, 204, 22, 24); } g.fillStyle = '#70462a'; g.fillRect(53, 206, 22, 44); g.fillStyle = '#fff'; g.font = 'bold 22px sans-serif'; g.fillText('가짜', 42, 80);
    const png = Uint8Array.from(atob(cv.toDataURL('image/png').split(',')[1]), (x) => x.charCodeAt(0)), uv = [], F = []; for (const [f, t] of faces) for (let i = 2; i < f.length; i++) { F.push([[f[0], t[0]], [f[i - 1], t[i - 1]], [f[i], t[i]]].map(([a, w]) => { uv.push(w); return [a, uv.length]; })); }
    const note = '# FAKE: a made-up example house of the draft page, not a scan (가짜: 시안의 예시 모델)\n', buf = (s) => enc.encode(s).buffer, three = {
      [`${base}.obj`]: buf(`${note}# unit = mm, z up, longest edge 100 mm\nmtllib ${base}.mtl\nusemtl scan\n${V.map((p) => `v ${p.map((x) => x.toFixed(4)).join(' ')}\n`).join('')}${uv.map((w) => `vt ${w.join(' ')}\n`).join('')}${F.map((t) => `f ${t.map(([a, w]) => `${a + 1}/${w}`).join(' ')}\n`).join('')}`),
      [`${base}.mtl`]: buf(`${note}newmtl scan\nKa 1 1 1\nKd 1 1 1\nmap_Kd ${base}_texture.png\n`), [`${base}_texture.png`]: png.buffer };
    const d = new DataView(new ArrayBuffer(84 + 50 * F.length)); enc.encode('FAKE example house, not a scan').forEach((x, i) => d.setUint8(i, x)); d.setUint32(80, F.length, true); F.forEach((t, i) => t.forEach(([a], j) => V[a].forEach((q, m) => d.setFloat32(84 + 50 * i + 12 + 12 * j + 4 * m, q, true))));
    return { n: F.length, ...three, 'model.stl': d.buffer, 'model_obj.zip': zip(three) };
  }
  window.LiveMesh = { readObj, zip, unzip, example };
})();
