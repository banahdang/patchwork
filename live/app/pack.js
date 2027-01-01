// ZIP without a library, for files of some hundred MB: written part by part into a Blob (the browser may keep that on the disk), read by slices out of a File.
// Written: stored as it is. Read: stored or deflate (a ZIP that a computer has packed again). Nothing in a ZIP is believed: names, sizes and sums are checked.
(() => {
  'use strict';
  const enc = new TextEncoder(), dec = new TextDecoder('utf-8', { fatal: true }), MOST = 3.9e9, MANY = 60000;
  const TABLE = Uint32Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c; });
  function crc(a) { let c = -1; for (let i = 0; i < a.length; i++) c = TABLE[(c ^ a[i]) & 255] ^ (c >>> 8); return (c ^ -1) >>> 0; }
  const bad = (why) => Object.assign(new Error(why), { broken: true });

  class Writer {
    constructor() { this.parts = []; this.dir = []; this.size = 0; this.names = new Set(); const d = new Date(); this.time = [(d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1), ((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate()]; }
    head(sig, sum, n, name, at) { const far = at != null, h = new DataView(new ArrayBuffer(far ? 46 : 30)); let k = 0; const u2 = (x) => { h.setUint16(k, x, true); k += 2; }, u4 = (x) => { h.setUint32(k, x, true); k += 4; }; u4(sig); if (far) u2(20); u2(20); u2(0x800); u2(0); u2(this.time[0]); u2(this.time[1]); u4(sum); u4(n); u4(n); u2(name.length); u2(0); if (far) { u2(0); u2(0); u2(0); u4(0); u4(at); } return new Uint8Array(h.buffer); }
    add(name, data) { // data: ArrayBuffer | Uint8Array | string. It may be let go of afterwards
      if (this.names.has(name)) throw new Error(`twice: ${name}`); this.names.add(name); const a = typeof data === 'string' ? enc.encode(data) : new Uint8Array(data), nm = enc.encode(name), sum = crc(a), at = this.size, h = this.head(0x04034b50, sum, a.length, nm);
      if (at + a.length > MOST || this.names.size > MANY) throw Object.assign(new Error('한 파일로 만들기에는 너무 큽니다 (최대 약 3.9 GB)'), { big: true });
      this.parts.push(new Blob([h, nm, a])); this.dir.push(this.head(0x02014b50, sum, a.length, nm, at), nm); this.size += h.length + nm.length + a.length;
    }
    blob() { const n = this.dir.reduce((a, x) => a + x.length, 0), e = new DataView(new ArrayBuffer(22)); e.setUint32(0, 0x06054b50, true); e.setUint16(8, this.names.size, true); e.setUint16(10, this.names.size, true); e.setUint32(12, n, true); e.setUint32(16, this.size, true); return new Blob([...this.parts, ...this.dir, e.buffer], { type: 'application/zip' }); }
  }

  class Reader { // new Reader(file); await r.open(); r.list: [{ name, size }]; await r.get(name)
    constructor(file) { this.file = file; this.map = new Map(); }
    async bytes(a, b) { if (!(a >= 0 && b >= a && b <= this.file.size)) throw bad('파일이 잘렸습니다'); return new Uint8Array(await this.file.slice(a, b).arrayBuffer()); }
    async open() {
      const size = this.file.size, from = Math.max(0, size - 65557), tail = await this.bytes(from, size), t = new DataView(tail.buffer); let e = tail.length - 22; while (e >= 0 && t.getUint32(e, true) !== 0x06054b50) e--; if (e < 0) throw bad('ZIP 파일이 아니거나 끝이 잘렸습니다');
      const n = t.getUint16(e + 10, true), len = t.getUint32(e + 12, true), at = t.getUint32(e + 16, true); if (n > MANY || at === 0xffffffff || at + len > from + e) throw bad('ZIP의 목차가 맞지 않습니다'); if (len > 2e7) throw bad('ZIP의 목차가 너무 큽니다');
      const a = await this.bytes(at, at + len), d = new DataView(a.buffer); let o = 0;
      for (let i = 0; i < n; i++) {
        if (o + 46 > a.length || d.getUint32(o, true) !== 0x02014b50) throw bad('ZIP의 목차가 깨졌습니다'); const l = d.getUint16(o + 28, true), x = { flags: d.getUint16(o + 8, true), how: d.getUint16(o + 10, true), sum: d.getUint32(o + 16, true), packed: d.getUint32(o + 20, true), size: d.getUint32(o + 24, true), at: d.getUint32(o + 42, true) };
        if (o + 46 + l > a.length) throw bad('ZIP의 목차가 깨졌습니다'); try { x.name = dec.decode(a.subarray(o + 46, o + 46 + l)); } catch { x.name = ''; } o += 46 + l + d.getUint16(o + 30, true) + d.getUint16(o + 32, true);
        if (x.name && !x.name.endsWith('/') && !this.map.has(x.name)) this.map.set(x.name, x); // the first of two with the same name
      }
      return this;
    }
    get list() { return [...this.map.values()]; }
    has(name) { return this.map.has(name); }
    async get(name, most = 2e8) {
      const x = this.map.get(name); if (!x) return null; if (x.flags & 1) throw bad('암호가 걸린 ZIP입니다'); if (x.size > most || x.packed > most + 1e6) throw bad('ZIP 안에 너무 큰 파일이 있습니다'); const h = await this.bytes(x.at, x.at + 30), d = new DataView(h.buffer); if (d.getUint32(0, true) !== 0x04034b50) throw bad('ZIP이 깨졌습니다');
      const o = x.at + 30 + d.getUint16(26, true) + d.getUint16(28, true); let a;
      if (x.how === 0) { if (x.packed !== x.size) throw bad('ZIP이 깨졌습니다'); a = await this.bytes(o, o + x.size); }
      else if (x.how === 8 && window.DecompressionStream) { // never more than it says: a small file could unpack to many GB
        if (o + x.packed > this.file.size) throw bad('파일이 잘렸습니다'); a = new Uint8Array(x.size); let n = 0; const r = this.file.slice(o, o + x.packed).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
        try { for (;;) { const { done, value } = await r.read(); if (done) break; if (n + value.length > x.size) { r.cancel().catch(() => {}); throw bad('ZIP이 깨졌습니다'); } a.set(value, n); n += value.length; } } catch (err) { throw err.broken ? err : bad('ZIP이 깨졌습니다'); } if (n !== x.size) throw bad('ZIP이 깨졌습니다');
      } else throw bad('이 방식으로 압축한 ZIP은 읽지 못합니다');
      if (crc(a) !== x.sum) throw bad('ZIP 안의 파일이 깨졌습니다'); return a.buffer;
    }
  }
  window.LivePack = { Writer, Reader, crc };
})();
