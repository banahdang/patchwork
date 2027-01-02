// Where and when: coordinates a person types, the place and the time written in a film (MP4 / MOV) or a photo (JPEG), the best one of many GPS fixes, distances.
// Everything is read on this device. WGS84 degrees, metres, UTC milliseconds. A broken file gives null, never an error and never a hang.
// A place is { lat, lon, alt, h_acc, v_acc, alt_ref: 'ellipsoid' | 'sea_level' | 'unknown', src: 'capture' | 'file' | 'here' | 'manual', t }, null where not known.
(() => {
  'use strict';
  const ok = (lat, lon) => Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
  const num = (v) => (Number.isFinite(v) ? v : null);
  const where = (lat, lon, o = {}) => (ok(lat, lon) ? { lat: +lat.toFixed(7), lon: +lon.toFixed(7), alt: num(o.alt), h_acc: num(o.h_acc), v_acc: num(o.v_acc), alt_ref: num(o.alt) == null ? null : o.alt_ref || 'unknown', src: o.src || 'file', t: num(o.t) } : null);
  function metres(a, b) { const r = Math.PI / 180, x = Math.sin((b.lat - a.lat) * r / 2), y = Math.sin((b.lon - a.lon) * r / 2), h = x * x + Math.cos(a.lat * r) * Math.cos(b.lat * r) * y * y; return 2 * 6371008.8 * Math.asin(Math.min(1, Math.sqrt(h))); }

  // ---------------------------------------------------------------- what a person types or pastes: "55.6050, 13.0038", "55,6050 13,0038", 55°36'18"N 13°0'14"E, 북위 55도 36분 ... -> { lat, lon } or { error }
  function parse(text) {
    let s = String(text || '').slice(0, 200).replace(/[−–]/g, '-').replace(/[′’ʹ`]/g, "'").replace(/[″“”]/g, '"').replace(/''/g, '"').replace(/북위/g, ' N ').replace(/남위/g, ' S ').replace(/동경/g, ' E ').replace(/서경/g, ' W ').replace(/도/g, '°').replace(/분/g, "'").replace(/초/g, '"').trim().toUpperCase();
    if (!s) return { error: '' };
    const BAD = { error: '읽을 수 없는 모양입니다. 예: 55.6050, 13.0038' }, comma = /^([+-]?\d{1,3}),(\d+)\s*[;,]?\s+([+-]?\d{1,3}),(\d+)$/.exec(s); if (comma) s = `${comma[1]}.${comma[2]} ${comma[3]}.${comma[4]}`;
    if (/^[+-]?\d+,\d+$/.test(s)) return { error: `“${s}”은 두 가지로 읽힙니다. 위도와 경도를 모두 넣고 쉼표 뒤를 띄우세요. 예: 55.6050, 13.0038` }; // 55 and 60, or 55.60 without the other number?
    if (/[^\d\s.,;+\-°'"NSEW]/.test(s)) return BAD;
    const body = `([+-]?\\d{1,3}(?:\\.\\d+)?)\\s*(?:°\\s*(?:(\\d{1,2}(?:\\.\\d+)?)\\s*'\\s*(?:(\\d{1,2}(?:\\.\\d+)?)\\s*"\\s*)?)?)?`, L = '\\s*([NSEW])\\s*', forms = [`${L}${body}()`, `()${body}${L}`]; // the letter before both numbers, or behind both, or none
    const m = forms.reduce((x, f) => x || new RegExp(`^${f}\\s*[,;]?\\s*${f}$`).exec(s), null) || new RegExp(`^()${body}()\\s*[,;\\s]\\s*()${body}()$`).exec(s); if (!m) return BAD;
    const half = (k) => { const [h0, d, mi, se, h1] = m.slice(k, k + 5); if (h0 && h1) return null; const h = h0 || h1 || '', v = Math.abs(+d) + (+mi || 0) / 60 + (+se || 0) / 3600; if (+mi >= 60 || +se >= 60 || ((mi || se) && /\./.test(d)) || (h && /^[+-]/.test(d))) return null; return { v: /^-/.test(d) || h === 'S' || h === 'W' ? -v : v, ew: /[EW]/.test(h), ns: /[NS]/.test(h) }; };
    let a = half(1), b = half(6); if (!a || !b || (a.ns && b.ns) || (a.ew && b.ew)) return BAD; if (a.ew || b.ns) [a, b] = [b, a];
    if (Math.abs(a.v) > 90) return { error: '위도는 −90에서 90 사이여야 합니다. 위도를 먼저, 경도를 나중에 넣으세요' }; if (Math.abs(b.v) > 180) return { error: '경도는 −180에서 180 사이여야 합니다' };
    return { lat: +a.v.toFixed(7), lon: +b.v.toFixed(7) };
  }
  const show = (w) => `${w.lat.toFixed(6)}, ${w.lon.toFixed(6)}`;

  // ---------------------------------------------------------------- many fixes while filming -> one place: the one with the smallest stated error, the first of equals. Fixes the phone had from before the start are left out
  function best(fixes, t0 = 0) {
    const good = fixes.filter((f) => ok(f.lat, f.lon) && !(f.lat === 0 && f.lon === 0) && !(f.t < t0 - 10000)); if (!good.length) return null; const acc = (f) => (f.h_acc > 0 ? f.h_acc : 1e9), b = good.reduce((x, f) => (acc(f) < acc(x) ? f : x));
    return { ...where(b.lat, b.lon, { ...b, alt_ref: 'ellipsoid', src: 'capture' }), n: good.length, spread: Math.round(Math.max(...good.map((f) => metres(b, f)))) };
  }
  const ofBrowser = (p, src) => where(p.coords.latitude, p.coords.longitude, { alt: p.coords.altitude, h_acc: p.coords.accuracy, v_acc: p.coords.altitudeAccuracy, alt_ref: 'ellipsoid', src, t: p.timestamp }); // the web's altitude is above the WGS84 ellipsoid, not above the sea
  const SAID = { 1: '위치 사용이 허용되지 않았습니다', 2: '지금은 위치를 알 수 없습니다', 3: '위치를 찾는 데 너무 오래 걸립니다' };
  const here = () => new Promise((yes, no) => { if (!navigator.geolocation || !window.isSecureContext) return no(new Error('이 주소에서는 위치를 쓸 수 없습니다')); navigator.geolocation.getCurrentPosition((p) => yes(ofBrowser(p, 'here')), (e) => no(new Error(SAID[e.code] || SAID[2])), { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }); });
  class Watch { // while filming. Nothing leaves this object but through best()
    constructor() { this.fixes = []; this.t0 = Date.now(); this.why = ''; this.id = null; if (!navigator.geolocation) { this.why = '이 주소에서는 위치를 쓸 수 없습니다'; return; } try { this.id = navigator.geolocation.watchPosition((p) => { const w = ofBrowser(p, 'capture'); if (w && this.fixes.length < 5000) this.fixes.push(w); }, (e) => { this.why = SAID[e.code] || SAID[2]; }, { enableHighAccuracy: true, maximumAge: 0 }); } catch { this.why = SAID[2]; } }
    stop() { if (this.id != null) navigator.geolocation.clearWatch(this.id); this.id = null; return best(this.fixes, this.t0); }
  }

  // ---------------------------------------------------------------- MP4 / MOV. Only the headers of the boxes and the few small boxes wanted are read: a film of some GB costs some KB
  const T = (d, o) => String.fromCharCode(d.getUint8(o), d.getUint8(o + 1), d.getUint8(o + 2), d.getUint8(o + 3)), utf = new TextDecoder();
  function iso6709(s) {
    const m = /^\s*([+-])(\d{2,6})(\.\d+)?([+-])(\d{3,7})(\.\d+)?(?:([+-]\d+(?:\.\d+)?))?/.exec(s); if (!m) return null;
    const deg = (i, f, w) => { const k = i.length - w, v = +(i + (f || '')); return k === 0 ? v : k === 2 ? Math.floor(v / 100) + (v % 100) / 60 : k === 4 ? Math.floor(v / 1e4) + Math.floor((v % 1e4) / 100) / 60 + (v % 100) / 3600 : NaN; }, lat = deg(m[2], m[3], 2), lon = deg(m[5], m[6], 3);
    return lat === 0 && lon === 0 ? null : where(m[1] === '-' ? -lat : lat, m[4] === '-' ? -lon : lon, { alt: m[7] == null ? null : +m[7] }); // 0, 0: a camera without a fix
  }
  const YEAR0 = Date.UTC(2000, 0, 1), sane = (t) => (Number.isFinite(t) && t >= YEAR0 && t < Date.now() + 2 * 864e5 ? t : null);
  const dated = (s) => { const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d:?\d\d)$/.exec(String(s).trim()); if (!m) return null; const z = m[7] === 'Z' ? '+00:00' : m[7].replace(/^(...):?/, '$1:'); return sane(Date.parse(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}${z}`)); };
  async function film(file) { // -> { where, shot } or null where nothing could be read
    let reads = 0; const end0 = file.size, bytes = async (a, b) => { if (++reads > 3000) throw new Error('too many boxes'); return new DataView(await file.slice(a, Math.min(b, end0)).arrayBuffer()); };
    async function* boxes(a, b) { while (a + 8 <= b) { const h = await bytes(a, Math.min(b, a + 16)); if (h.byteLength < 8) return; let n = h.getUint32(0), k = 8; if (n === 1) { if (h.byteLength < 16) return; n = Number(h.getBigUint64(8)); k = 16; } else if (n === 0) n = b - a; if (!(n >= k)) return; yield { t: T(h, 4), a: a + k, b: Math.min(b, a + n), whole: a + n <= b }; a += n; } }
    const small = (x) => x.b - x.a <= 1e6 && x.b > x.a, out = { where: null, shot: null }; let header = null, made = null, exact = null, loose = null, coarse = null, acc = null;
    async function tags(x) { // Apple's list of names and values. QuickTime's "meta" begins with its first box, MP4's has four bytes before it
      const h = await bytes(x.a, x.a + 8), from = h.byteLength >= 8 && T(h, 4) === 'hdlr' ? x.a : x.a + 4; let names = [];
      for await (const y of boxes(from, x.b)) {
        if (y.t === 'keys' && small(y)) { const d = await bytes(y.a, y.b); let o = 8; names = []; while (o + 8 <= d.byteLength && names.length < 500) { const n = d.getUint32(o); if (n < 8 || o + n > d.byteLength) break; names.push(utf.decode(new Uint8Array(d.buffer, o + 8, n - 8))); o += n; } }
        if (y.t === 'ilst') for await (const z of boxes(y.a, y.b)) {
          const code = [...z.t].reduce((n, c) => n * 256 + c.charCodeAt(0), 0), name = z.t === '\xa9xyz' ? 'xyz' : names[code - 1]; if (!name || !small(z) || !/^xyz$|location\.ISO6709$|location\.accuracy\.horizontal$|creationdate$/.test(name)) continue;
          for await (const v of boxes(z.a, z.b)) if (v.t === 'data' && small(v)) { const d = await bytes(v.a, v.b); if (d.byteLength < 9) continue; const s = utf.decode(new Uint8Array(d.buffer, 8)); if (/creationdate$/.test(name)) made = made || dated(s); else if (/horizontal$/.test(name)) acc = /^[\d.]+$/.test(s) ? +s : acc; else exact = exact || iso6709(s); }
        }
      }
    }
    try {
      for await (const x of boxes(0, end0)) {
        if (x.t !== 'moov') continue;
        for await (const y of boxes(x.a, x.b)) {
          if (y.t === 'mvhd' && small(y)) { const d = await bytes(y.a, Math.min(y.b, y.a + 12)), s = d.getUint8(0) === 1 ? Number(d.getBigUint64(4)) : d.getUint32(4); header = s ? sane((s - 2082844800) * 1000) : null; }
          if (y.t === 'meta') await tags(y);
          if (y.t === 'udta') for await (const z of boxes(y.a, y.b)) { if (z.t === '\xa9xyz' && small(z)) { const d = await bytes(z.a, z.b), n = d.byteLength >= 4 ? Math.min(d.getUint16(0), d.byteLength - 4) : 0; loose = loose || (n ? iso6709(utf.decode(new Uint8Array(d.buffer, 4, n))) : null); } if (z.t === 'meta') await tags(z);
            if (z.t === 'loci' && small(z)) { const d = await bytes(z.a, z.b); let o = 6; while (o < d.byteLength && d.getUint8(o)) o++; o += 2; if (o + 12 <= d.byteLength) { const q = (k) => d.getInt32(o + k) / 65536; if (q(0) || q(4)) coarse = coarse || where(q(4), q(0), { alt: q(8) || null }); } } } // 3GP's own, steps of about 2 m
        }
        break;
      }
    } catch { /* broken: what was read so far stays */ }
    const w = exact || loose || coarse; if (w) { out.where = { ...w, h_acc: acc > 0 && acc < 1e5 ? acc : null }; } const t = made || header; if (t) out.shot = { t, src: made ? 'file' : 'file_header' }; if (out.where) out.where.t = t || null; return out;
  }

  // ---------------------------------------------------------------- JPEG: the EXIF block at its beginning
  function exif(buf) {
    const d = new DataView(buf); if (d.byteLength < 4 || d.getUint16(0) !== 0xffd8) return null; let o = 2, at = -1, end = 0;
    while (o + 4 <= d.byteLength && d.getUint8(o) === 0xff) { const m = d.getUint8(o + 1), n = d.getUint16(o + 2); if (m === 0xff) { o++; continue; } if (m === 0xda || n < 2) break; if (m === 0xe1 && n >= 16 && o + 10 <= d.byteLength && T(d, o + 4) === 'Exif') { at = o + 10; end = Math.min(d.byteLength, o + 2 + n); break; } o += 2 + n; }
    if (at < 0) return { where: null, shot: null }; const e = new DataView(buf, at, end - at), le = e.getUint16(0) === 0x4949; if (!le && e.getUint16(0) !== 0x4d4d) return null;
    const SIZE = [0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8], ifd = (p) => { const out = {}; if (!p || p + 2 > e.byteLength) return out; const n = Math.min(300, e.getUint16(p, le)); for (let i = 0; i < n; i++) { const q = p + 2 + 12 * i; if (q + 12 > e.byteLength) break; const ty = e.getUint16(q + 2, le), c = e.getUint32(q + 4, le), s = (SIZE[ty] || 0) * c; if (!s || s > 4096) continue; const v = s > 4 ? e.getUint32(q + 8, le) : q + 8; if (v + s > e.byteLength) continue;
      out[e.getUint16(q, le)] = ty === 2 ? utf.decode(new Uint8Array(e.buffer, e.byteOffset + v, c)).split('\0')[0] : Array.from({ length: c }, (_, k) => (ty === 5 ? e.getUint32(v + 8 * k, le) / e.getUint32(v + 8 * k + 4, le) : ty === 3 ? e.getUint16(v + 2 * k, le) : ty === 4 ? e.getUint32(v + 4 * k, le) : e.getUint8(v + k))); } return out; };
    const top = ifd(e.getUint32(4, le)), x = top[0x8769] ? ifd(top[0x8769][0]) : {}, g = top[0x8825] ? ifd(top[0x8825][0]) : {}, out = { where: null, shot: null };
    const dms = (v, ref, minus) => { if (!Array.isArray(v) || !v.length) return NaN; const q = v[0] + (v[1] || 0) / 60 + (v[2] || 0) / 3600; return String(ref || '').toUpperCase() === minus ? -q : q; }, lat = dms(g[2], g[1], 'S'), lon = dms(g[4], g[3], 'W');
    if (ok(lat, lon) && !(lat === 0 && lon === 0)) { const alt = Array.isArray(g[6]) ? g[6][0] * ((g[5] || [0])[0] === 1 ? -1 : 1) : null; out.where = where(lat, lon, { alt, alt_ref: 'sea_level', h_acc: Array.isArray(g[31]) && g[31][0] > 0 ? g[31][0] : null }); }
    const s = /^(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)/.exec(x[0x9003] || top[0x132] || ''), z = /^[+-]\d\d:\d\d$/.exec(String(x[0x9011] || '').trim());
    if (s) { const iso = `${s[1]}-${s[2]}-${s[3]}T${s[4]}:${s[5]}:${s[6]}`, t = sane(z ? Date.parse(iso + z[0]) : new Date(+s[1], +s[2] - 1, +s[3], +s[4], +s[5], +s[6]).getTime()); if (t) out.shot = { t, src: z ? 'file' : 'file_local' }; } // without a zone: taken for this device's own
    if (out.where && out.shot) out.where.t = out.shot.t; return out;
  }
  const isHeic = (f) => /hei[cf]/i.test(f.type) || /\.hei[cf]$/i.test(f.name);
  async function photos(files) { // the best place of them all, and the earliest time. At most 200 are looked at, evenly spread
    const step = Math.max(1, files.length / 200), got = [], out = { where: null, shot: null, heic: 0 }; out.heic = files.filter(isHeic).length;
    for (let i = 0; i < files.length; i += step) { const f = files[Math.floor(i)]; if (isHeic(f)) continue; try { const r = exif(await f.slice(0, 262144).arrayBuffer()); if (r) got.push(r); } catch { /* not one of the kind */ } }
    const w = got.map((r) => r.where).filter(Boolean), t = got.map((r) => r.shot).filter(Boolean).sort((a, b) => a.t - b.t); if (t.length) out.shot = t[0];
    if (w.length) { const acc = (f) => (f.h_acc > 0 ? f.h_acc : 1e9), b = w.reduce((x, f) => (acc(f) < acc(x) ? f : x)); out.where = { ...b, n: w.length, spread: Math.round(Math.max(...w.map((f) => metres(b, f)))) }; } return out;
  }
  const read = (kind, files) => Promise.race([(kind === 'video' ? film(files[0]) : photos(files)).catch(() => null), new Promise((no) => setTimeout(() => no(null), 15000))]);
  window.LiveGeo = { parse, show, metres, best, here, Watch, film, exif, photos, read, iso6709, ok, where };
})();
