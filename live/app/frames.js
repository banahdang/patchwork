// Pictures for the engine out of what the person chose: a film, a set of photos, or the camera.
// A film has three ways, the first that works is used: "codec" (WebCodecs: every picture decoded once, in order, as fast as the machine can), "play" (played
// fast, the wanted pictures caught by requestVideoFrameCallback), "seek" (one jump per picture: slow when the film has few key pictures, each jump then decodes from far back).
// Same picture size, JPEG quality and rate as the phone page (live/net/web/app.js): long side 640, quality 0.75, 2 per second.
(() => {
  'use strict';
  const now = () => performance.now(), sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const DEFAULTS = { fps: 2, side: 640, quality: 0.75, first_s: 300 };
  const fail = (code, message) => Object.assign(new Error(message), { code });
  const event = (el, name, ms, bad = 'error') => new Promise((ok, no) => {
    const end = (f, v) => { clearTimeout(t); el.removeEventListener(name, yes); if (bad) el.removeEventListener(bad, err); f(v); }, yes = () => end(ok), err = () => end(no, fail('unread', 'cannot read')), t = setTimeout(() => end(no, fail('time', `no ${name}`)), ms);
    el.addEventListener(name, yes); if (bad) el.addEventListener(bad, err);
  });
  const fit = (w, h, side) => { const k = Math.min(1, side / Math.max(w, h)); return [Math.round(w * k), Math.round(h * k)]; };

  class Painter { // one canvas, one JPEG at a time
    constructor(o) { this.o = o; this.cv = document.createElement('canvas'); this.g = this.cv.getContext('2d', { alpha: false }); }
    // w0, h0: the size as it should be seen; turn: quarter turns still to be made (a decoded picture lies as it was stored)
    draw(src, w0, h0, turn = 0) { const [w, h] = fit(w0, h0, this.o.side), g = this.g; if (this.cv.width !== w || this.cv.height !== h) { this.cv.width = w; this.cv.height = h; } if (!turn) g.drawImage(src, 0, 0, w, h); else { const [a, b] = turn % 2 ? [h, w] : [w, h]; g.setTransform(1, 0, 0, 1, w / 2, h / 2); g.rotate(turn * Math.PI / 2); g.drawImage(src, -a / 2, -b / 2, a, b); g.setTransform(1, 0, 0, 1, 0, 0); } return [w, h]; }
    small() { const c = document.createElement('canvas'); c.width = c.height = 24; const g = c.getContext('2d'); g.drawImage(this.cv, 0, 0, 24, 24); return g.getImageData(0, 0, 24, 24).data; } // to compare two pictures
    black() { const { width: w, height: h } = this.cv, d = this.g.getImageData(0, 0, w, h).data; for (let i = 0; i < d.length; i += 4 * 97) if (d[i] + d[i + 1] + d[i + 2] > 12) return false; return true; }
    jpeg() { return new Promise((ok, no) => this.cv.toBlob((b) => (b ? ok(b) : no(fail('jpeg', 'no JPEG'))), 'image/jpeg', this.o.quality)); }
  }

  // ---------------------------------------------------------------- MP4 / MOV: where every picture lies in the file. Only plain files with H.264 or HEVC; everything else -> null and another way is used
  async function readMp4(file) {
    const bytes = async (a, b) => new DataView(await file.slice(a, b).arrayBuffer()), name = (d, o) => String.fromCharCode(d.getUint8(o), d.getUint8(o + 1), d.getUint8(o + 2), d.getUint8(o + 3));
    const kids = (d, a, b) => { const out = []; while (a + 8 <= b) { let n = d.getUint32(a), h = 8; if (n === 1) { n = Number(d.getBigUint64(a + 8)); h = 16; } else if (n === 0) n = b - a; if (n < h || a + n > b) break; out.push({ t: name(d, a + 4), a: a + h, b: a + n }); a += n; } return out; };
    let d = null; for (let o = 0; o + 8 <= file.size;) { const h = await bytes(o, o + 16); let n = h.getUint32(0); if (n === 1 && h.byteLength === 16) n = Number(h.getBigUint64(8)); else if (n === 0) n = file.size - o; if (n < 8) return null; if (name(h, 4) === 'moov') { if (n > 6e7) return null; d = await bytes(o, o + n); break; } o += n; }
    if (!d) return null; const top = kids(d, 8, d.byteLength), one = (list, t) => list.find((x) => x.t === t); if (one(top, 'mvex')) return null; // in pieces: not read here
    const mv = one(top, 'mvhd'), mScale = d.getUint32(mv.a + (d.getUint8(mv.a) ? 20 : 12)); let best = null;
    for (const tr of top.filter((x) => x.t === 'trak')) {
      const k = kids(d, tr.a, tr.b), md = kids(d, one(k, 'mdia').a, one(k, 'mdia').b); if (name(d, one(md, 'hdlr').a + 8) !== 'vide') continue;
      const tk = one(k, 'tkhd'), mdhd = one(md, 'mdhd'), scale = d.getUint32(mdhd.a + (d.getUint8(mdhd.a) ? 20 : 12)), st = (() => { const mi = one(md, 'minf'), x = kids(d, mi.a, mi.b), y = one(x, 'stbl'); return kids(d, y.a, y.b); })(), sd = one(st, 'stsd'), en = kids(d, sd.a + 8, sd.b);
      if (en.length !== 1 || !/^(avc1|avc3|hvc1|hev1)$/.test(en[0].t)) continue; const cfg = one(kids(d, en[0].a + 78, en[0].b), /^avc/.test(en[0].t) ? 'avcC' : 'hvcC'); if (!cfg) continue;
      const hex = (v, n = 2) => v.toString(16).padStart(n, '0'), c = cfg.a; let codec;
      if (/^avc/.test(en[0].t)) codec = `${en[0].t}.${hex(d.getUint8(c + 1))}${hex(d.getUint8(c + 2))}${hex(d.getUint8(c + 3))}`;
      else { const p = d.getUint8(c + 1), f = d.getUint32(c + 2); let r = 0; for (let i = 0; i < 32; i++) if (f & (1 << i)) r |= 1 << (31 - i); const rest = []; for (let i = 6; i < 12; i++) rest.push(d.getUint8(c + i)); while (rest.length && !rest[rest.length - 1]) rest.pop(); codec = `${en[0].t}.${['', 'A', 'B', 'C'][p >> 6]}${p & 31}.${(r >>> 0).toString(16)}.${p & 32 ? 'H' : 'L'}${d.getUint8(c + 12)}${rest.map((x) => `.${x.toString(16).toUpperCase()}`).join('')}`; }
      const ma = tk.a + (d.getUint8(tk.a) ? 52 : 40), m = [0, 4, 12, 16].map((o) => d.getInt32(ma + o) / 65536), turn = [[1, 0, 0, 1], [0, 1, -1, 0], [-1, 0, 0, -1], [0, -1, 1, 0]].findIndex((q) => q.every((v, i) => Math.abs(v - m[i]) < 0.01)); if (turn < 0) continue;
      // the edit list: what of the track is shown, and from when
      let from = 0, wait = 0, len = Infinity; const ed = one(k, 'edts'), el = ed && one(kids(d, ed.a, ed.b), 'elst');
      if (el) { const v1 = d.getUint8(el.a), n = d.getUint32(el.a + 4); let real = 0; for (let i = 0; i < n; i++) { const o = el.a + 8 + i * (v1 ? 20 : 12), dur = v1 ? Number(d.getBigUint64(o)) : d.getUint32(o), at = v1 ? Number(d.getBigInt64(o + 8)) : d.getInt32(o + 4); if (d.getInt16(o + (v1 ? 16 : 8)) !== 1) real = 9; if (at < 0) wait += dur / mScale; else { real++; from = at; if (dur) len = dur / mScale; } } if (real > 1) continue; }
      const tab = (t) => { const x = one(st, t); return x && { o: x.a + 8, n: d.getUint32(x.a + 4), v: d.getUint8(x.a) }; }, sz = one(st, 'stsz'), same = sz && d.getUint32(sz.a + 4), n = sz && d.getUint32(sz.a + 8); if (!n) continue;
      const S = { n, pos: new Float64Array(n), size: new Uint32Array(n), ts: new Float64Array(n), key: new Uint8Array(n) }; for (let i = 0; i < n; i++) S.size[i] = same || d.getUint32(sz.a + 12 + 4 * i);
      { const t = tab('stts'); let i = 0, at = 0; for (let e = 0; e < t.n; e++) { const c1 = d.getUint32(t.o + 8 * e), dt = d.getUint32(t.o + 8 * e + 4); for (let q = 0; q < c1 && i < n; q++) { S.ts[i++] = at; at += dt; } } if (i < n) continue; }
      { const t = tab('ctts'); if (t) { let i = 0; for (let e = 0; e < t.n; e++) { const c1 = d.getUint32(t.o + 8 * e), o = d.getInt32(t.o + 8 * e + 4); for (let q = 0; q < c1 && i < n; q++) S.ts[i++] += o; } } }
      { const t = tab('stss'); if (t) for (let e = 0; e < t.n; e++) S.key[d.getUint32(t.o + 4 * e) - 1] = 1; else S.key.fill(1); }
      { const t = tab('stsc'), w = tab('co64'), q = w || tab('stco'); let i = 0; for (let ch = 0, e = 0; ch < q.n; ch++) { while (e + 1 < t.n && d.getUint32(t.o + 12 * (e + 1)) <= ch + 1) e++; let o = w ? Number(d.getBigUint64(q.o + 8 * ch)) : d.getUint32(q.o + 4 * ch); const per = d.getUint32(t.o + 12 * e + 4); for (let j = 0; j < per && i < n; j++) { S.pos[i] = o; o += S.size[i++]; } } if (i < n) continue; }
      for (let i = 0; i < n; i++) S.ts[i] = (S.ts[i] - from) / scale + wait;
      if (!best || n > best.n) best = Object.assign(S, { codec, turn, len: wait + len, keys: S.key.reduce((a, v) => a + v, 0), description: new Uint8Array(d.buffer.slice(cfg.a, cfg.b)) });
    }
    return best;
  }

  // The JPEGs of one film or photo set. They are made once and kept while the page is open, so "run again" sends the very same bytes.
  // list: [{ blob, w, h, ts }] with ts = seconds in the film; it grows while run() works. left(): seconds run() still needs (estimate).
  class Source {
    constructor(kind, files, o = {}) { this.kind = kind; this.files = files; this.o = { ...DEFAULTS, ...o }; this.list = []; this.total = 0; this.done = false; this.error = null; this.skipped = { size: 0, unread: 0, same: 0, passed: 0 }; this.how = ''; this.tried = []; this.at = []; this.onstep = null; }
    get key() { return JSON.stringify(this.o); }
    get length() { return this.done ? (this.list.length ? this.list[this.list.length - 1].ts : 0) : this.total * (this.o.step || 1 / this.o.fps); }
    // the cost of the last few pictures, not the mean: where every jump decodes from the start of the film, each picture costs more than the one before
    each() { const n = this.at.length, k = Math.min(n - 1, 8); return k < 1 ? null : (this.at[n - 1] - this.at[n - 1 - k]) / k / 1000; }
    left() { if (this.done) return 0; const n = this.list.length, each = this.each(); return n < 6 ? Infinity : (this.total - n) * each * (this.how === 'seek' ? 0.5 + 0.5 * this.total / n : 1); }
    get speed() { const each = this.each(); return each ? 1 / this.o.fps / each : null; } // seconds of film per second, lately
    run() { // again after a stop: from the beginning; twice at the same time: the same work
      if (this.done || this.busy) return this.busy || Promise.resolve();
      Object.assign(this, { list: [], at: [], tried: [], stopped: false, error: null, skipped: { size: 0, unread: 0, same: 0, passed: 0 }, t0: now() });
      this.busy = (this.kind === 'video' ? this.film() : this.photos()).then(() => { if (!this.stopped) { if (!this.list.length) throw fail('empty', '쓸 수 있는 사진이 없습니다'); this.done = true; this.total = this.list.length; this.took = (now() - this.t0) / 1000; } })
        .catch((e) => { this.error = e; }).finally(() => { this.busy = null; this.step(); });
      return this.busy;
    }
    stop() { if (!this.done) this.stopped = true; }
    step() { if (this.onstep) this.onstep(); }
    async add(p, w, h, ts, jpeg = p.jpeg()) { const blob = await jpeg; this.list.push({ blob, w, h, ts }); this.at.push(now()); this.step(); }

    async film() {
      const v = document.createElement('video'), url = URL.createObjectURL(this.files[0]), p = new Painter(this.o), { fps } = this.o;
      Object.assign(v, { muted: true, playsInline: true, preload: 'auto' }); v.setAttribute('muted', ''); v.setAttribute('playsinline', '');
      v.style.cssText = 'position:fixed;left:0;bottom:0;width:2px;height:2px;opacity:.01;pointer-events:none;z-index:-1'; document.body.append(v); // in the page: Safari may not decode a video that is nowhere
      try {
        const ready = event(v, 'loadeddata', 20000); v.src = url; v.load(); await ready;
        if (!v.videoWidth) throw fail('unread', 'no picture'); // only the sound could be read (HEVC without a decoder)
        if (v.duration === Infinity) { const w = event(v, 'durationchange', 3000).catch(() => {}); v.currentTime = 1e7; await w; } // recorded by a browser: the length is not in the file
        const len = Math.min(Number.isFinite(v.duration) ? v.duration : 0, this.o.first_s); if (!len) throw fail('unread', 'no length');
        this.total = Math.max(1, Math.ceil(len * fps - 0.02)); this.step();
        await Promise.race([v.play().then(() => v.pause()), sleep(1000)]).catch(() => {}); v.pause(); // Safari paints nothing before the first play
        const cb = !!v.requestVideoFrameCallback, ways = this.o.ways || ['codec', ...(cb ? ['play', 'seek'] : ['seek', 'play'])];
        for (let i = 0; i < ways.length; i++) {
          this.how = ways[i]; const t = now(), grid = this.total;
          try { await { codec: () => this.byDecoding(v, p, len), play: () => this.byPlaying(v, p, len), seek: () => this.bySeeking(v, p, len) }[ways[i]](); return; } catch (e) { if (this.stopped) return; this.tried.push({ how: ways[i], why: e.code || String(e.message || e).slice(0, 120), n: this.list.length, took_s: +((now() - t) / 1000).toFixed(2) }); if (i === ways.length - 1) throw e.code ? e : fail('unread', e.message); v.pause(); v.playbackRate = 1; this.total = grid; this.skipped.same = this.skipped.passed = 0; }
        } // the next way goes on after the last picture: what was sent already stays as it is
      } finally { v.pause(); v.removeAttribute('src'); v.load(); v.remove(); URL.revokeObjectURL(url); }
    }
    get last() { return this.list.length ? this.list[this.list.length - 1].ts : -1; }
    next(ts = this.last) { return ts < 0 ? 0 : Math.max(0, Math.floor((ts + 0.5 / this.o.fps) * this.o.fps) + 1); } // number of the next picture wanted after the one at ts
    async jump(v, t) { // -> the time of the picture that is on the screen now
      const seen = event(v, 'seeked', 8000); let at = null, id = 0; const shown = v.requestVideoFrameCallback ? new Promise((ok) => { id = v.requestVideoFrameCallback((_, m) => { at = m.mediaTime; ok(); }); }) : null;
      v.currentTime = t; await seen; if (shown) { await Promise.race([shown, sleep(300)]); if (at == null) v.cancelVideoFrameCallback(id); } // Safari may say "seeked" before the new picture is there
      return at != null && Math.abs(at - t) < 1 ? { ts: at, sure: true } : { ts: t, sure: false }; // the time of the picture itself, when the browser tells it
    }

    async byDecoding(v, p, len) {
      if (!window.VideoDecoder || !window.EncodedVideoChunk) throw fail('no_webcodecs', 'no WebCodecs'); const file = this.files[0]; let S = null; try { S = await readMp4(file); } catch { S = null; } if (!S) throw fail('container', 'not a plain MP4 / MOV');
      const cfg = { codec: S.codec, description: S.description }; if (!(await VideoDecoder.isConfigSupported(cfg).catch(() => ({}))).supported) throw fail('codec', S.codec);
      // the picture on the screen at each wanted moment = the last one that is not later
      const order = Array.from(S.ts.keys()).filter((i) => S.ts[i] > -1e-6 && S.ts[i] < Math.min(S.len, len + 1)).sort((a, b) => S.ts[a] - S.ts[b]), want = new Map(), n = this.total; let j = 0, start = Infinity, stop = 0, same = 0, before = -1;
      for (let k = this.next(); k < n; k++) { const t = Math.min(k / this.o.fps + 0.002, len - 0.001); while (j + 1 < order.length && S.ts[order[j + 1]] <= t) j++; const i = order[j]; if (i == null || i === before) { same++; continue; } before = i; want.set(Math.round(S.ts[i] * 1e6), S.ts[i]); start = Math.min(start, i); stop = Math.max(stop, i); }
      if (!want.size) throw fail('container', 'no picture times'); this.skipped.same += same; this.total -= same;
      await this.jump(v, Math.min(0.002 + [...want.values()][0], len - 0.001)); p.draw(v, v.videoWidth, v.videoHeight); const like = p.small(); // the browser's own picture of the same moment: turned or coloured differently -> another way
      let bad = null, moved = now(), chain = Promise.resolve(), waiting = 0, first = true; const W = v.videoWidth, H = v.videoHeight, was = this.list.length;
      const dec = new VideoDecoder({ error: (e) => { bad = bad || fail('decode', e.message); }, output: (f) => { moved = now(); const ts = want.get(f.timestamp); if (ts == null || bad || this.stopped) return f.close();
        try { want.delete(f.timestamp); const [w, h] = p.draw(f, W, H, S.turn); if (first) { first = false; const a = p.small(); let off = 0; for (let i = 0; i < a.length; i++) off += Math.abs(a[i] - like[i]); this.off = off / (a.length * 0.75); if (this.off > 12) throw fail('differs', 'not the same picture'); } waiting++; const jpeg = p.jpeg(); chain = chain.then(() => (bad ? null : this.add(p, w, h, ts, jpeg))).then(() => { waiting--; moved = now(); }).catch((e) => { bad = bad || e; }); } catch (e) { bad = bad || e; } finally { f.close(); } } });
      const calm = async (ok) => { while (!bad && !this.stopped && !ok()) { if (now() - moved > 10000) throw fail('time', 'decoder stands still'); await sleep(2); } if (bad) throw bad; };
      try {
        dec.configure(cfg); let buf = null, lo = 0, hi = 0, i = start; while (i > 0 && !S.key[i]) i--; // from the key picture before the first wanted one
        for (; i <= stop && !this.stopped; i++) {
          if (S.pos[i] < lo || S.pos[i] + S.size[i] > hi) { lo = S.pos[i]; hi = Math.min(file.size, lo + Math.max(S.size[i], 4e6)); buf = await file.slice(lo, hi).arrayBuffer(); moved = now(); }
          await calm(() => dec.decodeQueueSize < 12 && waiting < 4); if (this.stopped) break;
          dec.decode(new EncodedVideoChunk({ type: S.key[i] ? 'key' : 'delta', timestamp: Math.round(S.ts[i] * 1e6), data: new Uint8Array(buf, S.pos[i] - lo, S.size[i]) }));
        }
        if (this.stopped) return; let end = false; dec.flush().then(() => { end = true; }, (e) => { bad = bad || fail('decode', e.message); }); await calm(() => end && !waiting); await chain; if (bad) throw bad;
        if (want.size > 1 && want.size > 0.02 * (this.list.length - was)) throw fail('decode', 'pictures missing'); this.total = this.list.length;
      } finally { try { dec.close(); } catch { /* closed by its own error */ } await chain.catch(() => {}); }
    }
    async bySeeking(v, p, len) {
      const n = this.total; let black = 0;
      for (let k = this.next(); k < n && !this.stopped; k++) {
        const { ts, sure } = await this.jump(v, Math.min(k / this.o.fps + 0.002, len - 0.001));
        if (sure && ts <= this.last + 1e-4) { this.skipped.same++; this.total--; continue; } // a film with fewer pictures than asked for: the same one again
        const [w, h] = p.draw(v, v.videoWidth, v.videoHeight); if (k < 3 && p.black() && ++black === 3) { this.list = []; this.at = []; throw fail('black', 'black pictures'); }
        await this.add(p, w, h, ts);
      }
    }
    // Played as fast as this browser still shows a picture near every wanted moment. When one was passed over the next one is taken, and slower on.
    async byPlaying(v, p, len) {
      const { fps } = this.o, n = this.total, cb = !!v.requestVideoFrameCallback, slack = 0.3 / fps, top = Math.min(16, 12 / fps * 2); let k = this.next(), rate = cb ? Math.min(3, top) : 1, good = 0, black = 0, quiet = now(); const jobs = new Set();
      const take = (ts) => { const [w, h] = p.draw(v, v.videoWidth, v.videoHeight); if (this.list.length + jobs.size < 3 && p.black() && ++black === 3 && cb) throw fail('black', 'black pictures'); const jpeg = p.jpeg(), job = (this.tail = (this.tail || Promise.resolve()).then(() => this.add(p, w, h, ts, jpeg))); jobs.add(job); job.finally(() => jobs.delete(job)).catch(() => {}); k = Math.max(k + 1, this.next(ts)); };
      this.tail = null; const speed = (r) => { rate = Math.max(1, Math.min(top, r)); try { v.playbackRate = rate; } catch { rate = 1; v.playbackRate = 1; } }; let last = this.last;
      if (k || v.currentTime > 0.01) await this.jump(v, k / fps).catch(() => {}); let on = this.nextShown(v, cb); speed(rate); await v.play();
      while (!this.stopped && k < n) {
        const at = await on; if (at == null) { if (v.ended) break; if (document.hidden) quiet = now(); if (now() - quiet > 5000) throw fail('time', 'nothing is shown'); on = this.nextShown(v, cb); continue; } quiet = now(); const t = k / fps;
        if (at + 0.001 < t || at <= last + 1e-4) { if (v.ended) break; on = this.nextShown(v, cb); continue; }
        const over = Math.round((at - t) * fps); if (over > 0) { this.skipped.passed += over; this.total -= over; } // never back for it: a jump may cost more than the whole film. The time that is written down is the picture's own
        last = at; take(at); if (cb && at > t + slack) { speed(rate * 0.6); good = 0; } else if (++good >= 8 && rate < top) { speed(rate * 1.4); good = 0; } on = this.nextShown(v, cb); while (jobs.size > 3) await Promise.race(jobs);
      }
      v.pause(); await Promise.all(jobs); this.rate = +rate.toFixed(1); if (this.stopped) return;
      for (; cb && k < n && !this.stopped; k++) { const got = await this.jump(v, Math.min(k / fps + 0.002, len - 0.001)); if (got.ts > last + 1e-4) { last = got.ts; const k1 = k; take(got.ts); k = k1; await Promise.all(jobs); } } // the very end, when the film stopped before it
      this.total = this.list.length;
    }
    nextShown(v, cb) { return new Promise((ok) => { let id = 0; const t = setTimeout(() => { if (cb) v.cancelVideoFrameCallback(id); ok(cb ? null : v.currentTime); }, cb ? 1000 : 40); if (cb) id = v.requestVideoFrameCallback((_, m) => { clearTimeout(t); ok(m.mediaTime); }); }); }

    async photos() { // by name, a fixed step apart (o.step seconds, at most o.most photos). The server takes one size per session: the most frequent one after scaling
      const { fps, side } = this.o, step = this.o.step || 1 / fps, files = [...this.files].sort((a, b) => a.name.localeCompare(b.name, 'ko', { numeric: true })).slice(0, this.o.most || Math.floor(this.o.first_s * fps)), p = new Painter(this.o), sizes = new Map(), of = [];
      const load = async (f, use) => { const url = URL.createObjectURL(f), im = new Image(); try { const w = event(im, 'load', 15000); im.src = url; await w; return await use(im); } finally { URL.revokeObjectURL(url); } };
      this.total = files.length; this.step();
      for (const f of files) { if (this.stopped) return; let k = null; try { k = await load(f, (im) => fit(im.naturalWidth, im.naturalHeight, side).join('x')); sizes.set(k, (sizes.get(k) || 0) + 1); } catch { this.skipped.unread++; } of.push(k); }
      const top = [...sizes].sort((a, b) => b[1] - a[1])[0]; if (!top) throw fail('unread', 'no picture');
      const use = files.filter((_, i) => of[i] === top[0]); this.skipped.size = files.length - this.skipped.unread - use.length; this.total = use.length; this.t0 = now();
      for (const f of use) { if (this.stopped) return; await load(f, async (im) => { const [w, h] = p.draw(im, im.naturalWidth, im.naturalHeight); await this.add(p, w, h, this.list.length * step); }); }
    }
  }

  // Camera, as in the phone page: one picture every 1 / fps s, stamped with the camera's own time when the browser gives it.
  const WHY = { NotAllowedError: '카메라 사용을 허용해 주세요', NotFoundError: '카메라를 찾지 못했습니다', NotReadableError: '다른 앱이 카메라를 쓰고 있습니다' };
  async function openCamera(video) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('이 주소에서는 카메라를 쓸 수 없습니다. https 주소로 여세요');
    let s; try { s = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } } }); } catch (e) { throw new Error(WHY[e.name] || e.message); }
    const off = () => { s.getTracks().forEach((t) => { t.onended = null; t.stop(); }); if (video.srcObject === s) video.srcObject = null; };
    try { video.srcObject = s; await video.play(); } catch (e) { off(); throw e; } // never leave the camera on
    return { stream: s, off };
  }
  // room(): may a picture go now? skip(): one was left out. send(blob promise, w, h, time, source of the time)
  function grab(v, o, { active, room, skip, send }) {
    const p = new Painter(o); let next = 0, live = true;
    const step = (_, meta) => {
      if (!live) return; if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(step); else setTimeout(() => step(), 1000 / 30);
      const n = now(); if (!active() || n < next || !v.videoWidth) return; next = Math.max(next + 1000 / o.fps, n - 500 / o.fps); if (!room()) return skip();
      const [w, h] = p.draw(v, v.videoWidth, v.videoHeight), ct = meta && meta.captureTime, good = ct > n - 2000 && ct <= n; send(p.jpeg(), w, h, good ? ct : n, good ? 'captureTime' : 'page');
    };
    step(); return () => { live = false; };
  }
  window.LiveFrames = { Source, readMp4, openCamera, grab, fit, DEFAULTS };
})();
