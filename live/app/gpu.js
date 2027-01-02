// S-001: the switch for the GPU server, as the entrance server tells it (GET / POST /api/gpu). No picture, no DOM here.
// Looking never switches anything on. Only power(true) does, and only the confirm button calls it.
(() => {
  'use strict';
  const now = () => performance.now(), REST_MS = 120000, FRESH_MS = 8000;
  class GpuSwitch {
    constructor({ base, key }) { this.base = base; this.key = key; this.subs = []; this.s = null; this.at = 0; this.lost = false; this.wait = 0; this.used = now(); this.timer = setInterval(() => this.tick(), 1000); this.use = () => { if (this.resting) this.wait = 0; this.used = now(); }; for (const k of ['pointerdown', 'keydown']) addEventListener(k, this.use, true); }
    close() { clearInterval(this.timer); for (const k of ['pointerdown', 'keydown']) removeEventListener(k, this.use, true); this.subs = []; }
    on(fn) { this.subs.push(fn); }
    get state() { return this.lost || !this.s ? 'unknown' : this.s.state; }
    get moving() { return ['asked', 'building', 'starting'].includes(this.state); }
    get resting() { return !this.moving && now() - this.used > REST_MS; }
    get billed_s() { return this.s && this.s.billed_s != null ? this.s.billed_s + (this.s.billed ? (now() - this.at) / 1000 : 0) : null; }
    async ask(body) {
      const c = new AbortController(), t = setTimeout(() => c.abort(), body ? 60000 : 25000);
      try { const r = await fetch(`${this.base}/api/gpu`, { cache: 'no-store', signal: c.signal, method: body ? 'POST' : 'GET', headers: { Authorization: `Bearer ${this.key}`, ...(body ? { 'Content-Type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) }); const o = window.LivePaint.plain(await r.json()); if (o.state) { this.s = o; this.at = now(); this.lost = o.known === false; } return { ok: r.ok, ...o }; } finally { clearTimeout(t); }
    }
    refresh() { return this.asking || (this.asking = this.ask().catch(() => { this.lost = true; }).finally(() => { this.asking = null; this.wait = this.moving ? 4 : 20; for (const f of this.subs) f(this); })); }
    tick() { if (!document.hidden && !this.resting && --this.wait <= 0 && !this.asking) this.refresh(); }
    // before anything of this page touches the GPU server's own address: it must be running NOW. A sleeping one would be woken by the touch, and cost money
    async gate() { if (!this.s || this.lost || this.s.state !== 'on' || now() - this.at > FRESH_MS) await this.refresh(); return this.state === 'on'; }
    async power(on) { try { return await this.ask(on ? { action: 'on', confirm: true } : { action: 'off' }); } catch { this.lost = true; return { ok: false, message: '입구 서버에 닿지 않습니다' }; } finally { this.wait = 2; for (const f of this.subs) f(this); } }
  }
  window.LiveGpu = { GpuSwitch };
})();
