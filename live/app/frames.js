// Pictures for the engine out of what the person chose: a film (seek + canvas), a set of photos, or the camera.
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
    draw(src, w0, h0) { const [w, h] = fit(w0, h0, this.o.side); if (this.cv.width !== w || this.cv.height !== h) { this.cv.width = w; this.cv.height = h; } this.g.drawImage(src, 0, 0, w, h); return [w, h]; }
    black() { const { width: w, height: h } = this.cv, d = this.g.getImageData(0, 0, w, h).data; for (let i = 0; i < d.length; i += 4 * 97) if (d[i] + d[i + 1] + d[i + 2] > 12) return false; return true; }
    jpeg() { return new Promise((ok, no) => this.cv.toBlob((b) => (b ? ok(b) : no(fail('jpeg', 'no JPEG'))), 'image/jpeg', this.o.quality)); }
  }

  // The JPEGs of one film or photo set. They are made once and kept while the page is open, so "run again" sends the very same bytes.
  // list: [{ blob, w, h, ts }] with ts = seconds in the film; it grows while run() works. left(): seconds run() still needs (estimate).
  class Source {
    constructor(kind, files, o = {}) { this.kind = kind; this.files = files; this.o = { ...DEFAULTS, ...o }; this.list = []; this.total = 0; this.done = false; this.error = null; this.skipped = { size: 0, unread: 0, same: 0 }; this.how = ''; this.onstep = null; }
    get key() { return JSON.stringify(this.o); }
    get length() { return this.done ? (this.list.length ? this.list[this.list.length - 1].ts : 0) : this.total * (this.o.step || 1 / this.o.fps); }
    left() { return this.done ? 0 : this.list.length < 3 ? Infinity : (this.total - this.list.length) * (now() - this.t0) / this.list.length / 1000; }
    run() { // again after a stop: from the beginning; twice at the same time: the same work
      if (this.done || this.busy) return this.busy || Promise.resolve();
      Object.assign(this, { list: [], stopped: false, error: null, skipped: { size: 0, unread: 0, same: 0 }, t0: now() });
      this.busy = (this.kind === 'video' ? this.film() : this.photos()).then(() => { if (!this.stopped) { if (!this.list.length) throw fail('empty', '쓸 수 있는 사진이 없습니다'); this.done = true; this.total = this.list.length; this.took = (now() - this.t0) / 1000; } })
        .catch((e) => { this.error = e; }).finally(() => { this.busy = null; this.step(); });
      return this.busy;
    }
    stop() { if (!this.done) this.stopped = true; }
    step() { if (this.onstep) this.onstep(); }
    async add(p, w, h, ts) { this.list.push({ blob: await p.jpeg(), w, h, ts }); this.step(); }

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
        try { await this.bySeeking(v, p, len); } catch (e) { if (e.code !== 'time' && e.code !== 'black') throw e; if (this.stopped) return; this.list = []; this.skipped.same = 0; this.t0 = now(); await this.byPlaying(v, p, len); }
      } finally { v.pause(); v.removeAttribute('src'); v.load(); v.remove(); URL.revokeObjectURL(url); }
    }
    async bySeeking(v, p, len) {
      this.how = 'seek'; const n = this.total; let last = -1, black = 0;
      for (let k = 0; k < n && !this.stopped; k++) {
        const t = Math.min(k / this.o.fps + 0.002, len - 0.001), seen = event(v, 'seeked', 8000); let at = null, id = 0;
        const shown = v.requestVideoFrameCallback ? new Promise((ok) => { id = v.requestVideoFrameCallback((_, m) => { at = m.mediaTime; ok(); }); }) : null;
        v.currentTime = t; await seen;
        if (shown) { await Promise.race([shown, sleep(300)]); if (at == null) v.cancelVideoFrameCallback(id); } // Safari may say "seeked" before the new picture is there
        const ts = at != null && Math.abs(at - t) < 1 ? at : t; // the time of the picture itself, when the browser tells it
        if (at != null && ts <= last + 1e-4) { this.skipped.same++; this.total--; continue; } // a film with fewer pictures than asked for: the same one again
        last = ts; const [w, h] = p.draw(v, v.videoWidth, v.videoHeight); if (k < 3 && p.black() && ++black === 3) throw fail('black', 'black pictures');
        await this.add(p, w, h, ts);
      }
    }
    async byPlaying(v, p, len) { // takes as long as the film; for browsers where seeking hangs or paints nothing
      this.how = 'play'; let next = 0; v.currentTime = 0; await event(v, 'seeked', 3000).catch(() => {}); await v.play();
      while (!this.stopped && !v.ended && next < len) {
        const at = await new Promise((ok) => { const t = setTimeout(() => ok(v.currentTime), 1000); if (v.requestVideoFrameCallback) v.requestVideoFrameCallback((_, m) => { clearTimeout(t); ok(m.mediaTime); }); });
        if (at + 0.001 < next) continue; next = Math.max(next + 1 / this.o.fps, at + 0.5 / this.o.fps);
        if (this.list.length && at <= this.list[this.list.length - 1].ts) continue; const [w, h] = p.draw(v, v.videoWidth, v.videoHeight); await this.add(p, w, h, at);
      }
    }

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
  window.LiveFrames = { Source, openCamera, grab, fit, DEFAULTS };
})();
