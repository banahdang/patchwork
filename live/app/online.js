// F-006: the online gallery, a private storage bucket of Hugging Face, and a stand-in for the draft. No page parts in here: gallery.js shows it.
//
// Nothing online is ever written over. Every file has a name of its own (a "rev"), so two devices cannot undo each other's work:
//   patchwork-online-1/list/places/<place>/<rev>.json    name, place, notes: small
//   patchwork-online-1/list/scans/<scan>/<rev>.json      what the scan is, its picture, and which big files belong to it, with their sizes and sums
//   patchwork-online-1/data/<scan>/<rev>/<file>          the big files
// A correction is a new file that says which ones it replaces. The big files go first and the entry of the list last: what was broken off is never listed.
//   patchwork-online-1/pending/<scan>/<rev>.json         "this upload has begun": goes away when it has ended. Only left-overs with such a note are ever cleared away
// The format: PLACE_FORMAT.md. Nothing that comes from there is believed: names, sizes, sums and every value are checked.
(() => {
  'use strict';
  const FORMAT = 'patchwork-online/1', ROOT = 'patchwork-online-1', HUB = 'https://huggingface.co', REV = '[0-9a-z]{9}-[0-9a-f]{12}', ID = '[\\w-]{1,64}';
  const RE = { entry: new RegExp(`^${ROOT}/list/(places|scans)/(${ID})/(${REV})\\.json$`), data: new RegExp(`^${ROOT}/data/(${ID})/(${REV})/([^/]{1,200})$`), pending: new RegExp(`^${ROOT}/pending/(${ID})/(${REV})\\.json$`), rev: new RegExp(`^${REV}$`), id: new RegExp(`^${ID}$`) };
  const MOST = { entry: 2e5, file: 3e8, scan: 6e8, entries: 5000 }, DAY = 864e5, KEY = 'live-online-token', enc = new TextEncoder(), dec = new TextDecoder('utf-8', { fatal: true });
  const hex = (a) => [...new Uint8Array(a)].map((x) => x.toString(16).padStart(2, '0')).join(''), newRev = () => `${Date.now().toString(36).padStart(9, '0')}-${hex(crypto.getRandomValues(new Uint8Array(6)))}`, revTime = (r) => parseInt(r.slice(0, 9), 36);
  const sha = async (b) => hex(await crypto.subtle.digest('SHA-256', b)), pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

  // Files of a scan are a plain list: name, size, sum, kind. New ones need no change here: a name of this shape, no ending that a browser or a computer would run, and what is not known is called 'other'.
  // source: what a mesh can be made of again (depths, poses, small pictures). It shows the room, so the page says so and lets it stay behind; 'other' is treated the same
  const KINDS = ['points', 'model', 'numbers', 'source', 'other'], OWN = new Set(['record.json', 'stream.bin']);
  const okFile = (n) => typeof n === 'string' && /^[A-Za-z0-9][\w-]{0,60}(\.[a-z0-9]{1,8}){1,2}$/.test(n) && !/\.(x?html?|shtml|svg|xml|xsl|css|m?js|exe|bat|cmd|com|scr|msi|apk|app|dmg|pkg|sh|ps1|vbs|jar|lnk|url)$/.test(n) && !OWN.has(n);
  const kindOf = (n, given) => (KINDS.includes(given) ? given : /^((mesh|model)[_-]?)?(source|material|input)s?(?![a-z])/.test(n) ? 'source' : /^(numbers|mesh)\.json$/.test(n) ? 'numbers' : /\.ply$/.test(n) ? 'points' : /^model/.test(n) || /\.(glb|stl|obj|mtl)$/.test(n) ? 'model' : 'other');
  // A JSON file of a server as it goes up: without the number of its session (the name of the device's kind is in it), the keys to go on with it, and the address of its results
  const LEFT = new Set(['session_id', 'resume', 'resume_key', 'token', 'key', 'user_agent', 'device', 'device_name', 'host', 'hostname', 'ip', 'client', 'url', 'address', 'path', 'instance']), strip = (k, v) => (LEFT.has(k) ? undefined : k === 'result' && v && typeof v === 'object' ? { ...v, id: undefined } : v);
  function outgoing(name, data) { if (!/\.json$/.test(name) || data.byteLength > 2e7) return data; try { const t = dec.decode(data), o = JSON.parse(t); let hit = false; const r = JSON.stringify(o, (k, v) => { const x = strip(k, v); if (x !== v) hit = true; return x; }, 1); return hit ? enc.encode(r).buffer : data; } catch { return data; } }
  const showsRoom = (k) => k === 'source' || k === 'other', inOnline = (n) => OWN.has(n) || okFile(n), BIG = 8e6;

  // what went wrong, in words that say what to do. kind: for the page and the tests
  const WORDS = {
    offline: '인터넷에 연결되어 있지 않거나 Hugging Face에 닿지 못했습니다. 연결을 확인하고 다시 해 보세요.',
    token: '토큰이 맞지 않습니다. 만료됐거나, 지워졌거나, 잘못 붙여 넣은 것입니다. 새 토큰을 넣으세요.',
    rights: '이 토큰에는 여기에 쓸 권한이 없습니다. 이 저장 공간의 쓰기 권한이 있는 토큰을 넣으세요.',
    missing: '저장 공간을 찾지 못했습니다. 이 토큰에 이 저장 공간을 볼 권한이 없을 때도 이렇게 나옵니다.',
    busy: '요청이 많아 Hugging Face가 잠시 막았습니다. 몇 분 뒤에 다시 해 보세요.',
    full: 'Hugging Face의 저장 공간이 모자라거나 파일이 너무 큽니다.',
    server: 'Hugging Face 쪽 문제로 답을 받지 못했습니다. 잠시 뒤 다시 해 보세요.',
    gone: '온라인에서 이미 지워졌습니다.', strange: '같은 스캔이나 장소에 이 화면이 읽지 못하는 항목이 있어 지우지 않았습니다. 화면을 새로 고친 뒤 다시 해 보세요.', broken: '받은 내용이 깨졌거나 이 화면이 모르는 모양입니다.', stopped: '그만두었습니다.',
  };
  class OnlineError extends Error { constructor(kind, more = '') { super(WORDS[kind] + (more ? ` (${more})` : '')); this.kind = kind; } }
  const ofStatus = (n) => new OnlineError(n === 401 ? 'token' : n === 403 ? 'rights' : n === 404 ? 'missing' : n === 429 ? 'busy' : n === 402 || n === 413 || n === 507 ? 'full' : 'server', [401, 403, 404].includes(n) ? '' : `답 ${n}`);
  const asOnline = (e, signal) => (e instanceof OnlineError ? e : signal && signal.aborted ? new OnlineError('stopped') : Number.isInteger(e && e.statusCode) ? ofStatus(e.statusCode) : new OnlineError(e instanceof TypeError ? 'offline' : 'server'));

  // ---------------------------------------------------------------- the token: on this device or in this tab, never anywhere else
  const box = (k) => { try { return window[k]; } catch { return null; } };
  const Token = {
    ok: (t) => /^hf_[A-Za-z0-9]{10,200}$/.test(t),
    get() { for (const k of ['sessionStorage', 'localStorage']) try { const t = box(k).getItem(KEY); if (t && Token.ok(t)) return t; } catch { /* not allowed here */ } return ''; },
    put(t, keep) { Token.drop(); try { box(keep ? 'localStorage' : 'sessionStorage').setItem(KEY, t); } catch { /* then only until the page is closed */ } },
    drop() { for (const k of ['sessionStorage', 'localStorage']) try { box(k).removeItem(KEY); } catch { /* nothing there */ } },
    get kept() { try { return !!box('localStorage').getItem(KEY); } catch { return false; } },
  };

  // ---------------------------------------------------------------- Hugging Face. list, read, write, drop: all that the gallery needs
  class HfHub {
    #token; constructor(name, token) { this.name = name; this.#token = token; this.api = `${HUB}/api/buckets/${name}`; this.where = name; }
    // The only door to the network. The token goes to huggingface.co and to nothing else; no address outside Hugging Face is asked at all.
    async #ask(url, { stall = 60000, hint, signal, tries = 2, ...o } = {}) {
      const u = new URL(url), h = new Headers(o.headers), home = u.origin === HUB; if (u.protocol !== 'https:' || !(home || u.hostname.endsWith('.hf.co')) || u.username) throw new OnlineError('server', '모르는 주소');
      for (const [k, v] of h) if (!home && v.includes(this.#token)) h.delete(k); const send = { ...o, headers: h, credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store' };
      for (let n = 0; ; n++) {
        if (signal && signal.aborted) throw new OnlineError('stopped'); let r = null, why = null;
        try { r = hint ? await this.#post(u.href, send, hint, signal, stall) : await this.#fetch(u.href, send, signal, stall); } catch (e) { why = asOnline(e, signal); if (why.kind === 'stopped') throw why; }
        if (r && (r.ok || ![429, 500, 502, 503, 504].includes(r.status))) return r; if (n >= tries) { if (r) return r; throw why; } await pause(Math.min(15000, 1000 * 3 ** n)); // asked again: every writing here has a name of its own, twice is the same as once
      }
    }
    async #fetch(url, o, signal, stall) { const c = new AbortController(), t = setTimeout(() => c.abort(), stall), stop = () => c.abort(); if (signal) signal.addEventListener('abort', stop); try { return await fetch(url, { ...o, signal: c.signal }); } catch (e) { throw signal && signal.aborted ? new OnlineError('stopped') : new OnlineError('offline'); } finally { clearTimeout(t); } }
    #post(url, o, hint, signal, stall) { // with progress, which fetch does not tell
      return new Promise((yes, no) => { const x = new XMLHttpRequest(); let t = 0; const alive = () => { clearTimeout(t); t = setTimeout(() => x.abort(), stall); }, stop = () => x.abort(); x.open(o.method, url); x.responseType = 'arraybuffer'; for (const [k, v] of o.headers) x.setRequestHeader(k, v);
        x.upload.onprogress = (e) => { alive(); if (e.lengthComputable) hint(Math.min(0.999, e.loaded / e.total)); }; x.onloadend = () => { clearTimeout(t); if (signal) signal.removeEventListener('abort', stop); if (x.status >= 200) yes(new Response([204, 205, 304].includes(x.status) ? null : x.response, { status: x.status, headers: { 'Content-Type': x.getResponseHeader('Content-Type') || '' } })); else no(new OnlineError(signal && signal.aborted ? 'stopped' : 'offline')); };
        if (signal) signal.addEventListener('abort', stop); alive(); x.send(o.body); });
    }
    get #auth() { return { Authorization: `Bearer ${this.#token}` }; }
    async #good(url, o) { const r = await this.#ask(url, { ...o, headers: { ...this.#auth, ...(o && o.headers) } }); if (!r.ok) throw ofStatus(r.status); return r; }
    async #json(r, signal) { try { return await r.json(); } catch (e) { throw new OnlineError(signal && signal.aborted ? 'stopped' : e instanceof SyntaxError ? 'broken' : 'offline'); } }
    async list(at, signal) { // -> Map path -> bytes, and .when: path -> time of the service's own clock, where it is told
      const out = new Map(); out.when = new Map(); let url = `${this.api}/tree/${at}?recursive=true&expand=false`;
      for (let n = 0; url; n++) {
        if (n > 300) throw new OnlineError('server', '목록이 끝나지 않음'); let r; try { r = await this.#good(url, { signal }); } catch (e) { if (e.kind !== 'missing' || n) throw e; await this.#good(`${this.api}/tree?recursive=false&expand=false`, { signal }); return out; } // nothing was ever put there, or is the bucket itself not to be seen?
        const a = await this.#json(r, signal); if (!Array.isArray(a)) throw new OnlineError('broken'); for (const x of a) if (x && x.type === 'file' && typeof x.path === 'string' && Number.isInteger(x.size) && x.size >= 0) { out.set(x.path, x.size); const t = Date.parse(x.uploadedAt); if (t > 0) out.when.set(x.path, t); }
        const next = /<([^>]+)>\s*;\s*rel="?next"?/.exec(r.headers.get('Link') || ''); url = next ? new URL(next[1], url).href : null; if (url && new URL(url).origin !== HUB) throw new OnlineError('server', '모르는 주소');
      }
      return out;
    }
    async read(path, size, { signal, on = () => {} } = {}) { // never more than it was said to be. Broken off in the middle: goes on from there, four times
      const url = `${HUB}/buckets/${this.name}/resolve/${path.split('/').map(encodeURIComponent).join('/')}`, out = new Uint8Array(size); let n = 0;
      for (let tries = 0; ; tries++) {
        let rd = null; try {
          const r = await this.#good(url, { signal, ...(n ? { headers: { Range: `bytes=${n}-` } } : {}) }).catch((e) => { throw e.kind === 'missing' ? new OnlineError('gone') : e; }); if (n && r.status !== 206) n = 0; rd = r.body.getReader(); let late = false;
          for (;;) { const t = setTimeout(() => { late = true; rd.cancel().catch(() => {}); }, 60000); let x; try { x = await rd.read(); } finally { clearTimeout(t); } if (late) throw new OnlineError('offline'); if (signal && signal.aborted) throw new OnlineError('stopped'); if (x.done) break; if (n + x.value.length > size) throw new OnlineError('broken'); out.set(x.value, n); n += x.value.length; on(n); }
          if (n !== size) throw new OnlineError('broken'); return out.buffer;
        } catch (e0) { if (rd) rd.cancel().catch(() => {}); const e = e0 instanceof OnlineError ? e0 : new OnlineError(signal && signal.aborted ? 'stopped' : 'offline'); if (e.kind !== 'offline' || !rd || tries >= 4) throw e; await pause(1000 * (tries + 1)); }
      }
    }
    async write(list, { signal, on = () => {} } = {}) { // [{ path, data: Blob }]: all of them or an error. Only here the library of Hugging Face is loaded (the way files are cut and summed is its own)
      let lib; try { lib = await import(new URL('hf-hub.js', document.baseURI).href); } catch { throw new OnlineError('offline', '올리기 부품을 불러오지 못함'); } const size = new Map(list.map((x) => [x.path, x.data.size])), all = [...size.values()].reduce((a, b) => a + b, 0) || 1, did = new Map(); let bad = 0;
      const through = (url, o = {}) => { const { progressHint: p, ...rest } = o; return this.#ask(String(url), { ...rest, signal, ...(p && o.method === 'POST' ? { hint: p.progressCallback, stall: 90000, tries: 4 } : {}) }); };
      try {
        for await (const e of lib.commitIter({ repo: { type: 'bucket', name: this.name }, accessToken: this.#token, title: '', operations: list.map((x) => ({ operation: 'addOrUpdate', path: x.path, content: x.data })), fetch: through, abortSignal: signal })) if (e.event === 'fileProgress') { if (e.state === 'error') bad++; else if (e.progress > (did.get(e.path) || 0)) { did.set(e.path, e.progress); on([...did].reduce((a, [p, f]) => a + f * (size.get(p) || 0), 0) / all); } }
      } catch (e) { throw asOnline(e, signal); } if (bad) throw new OnlineError('server', `파일 ${bad}개를 받지 않음`);
    }
    async drop(paths) { for (let i = 0; i < paths.length; i += 100) { const r = await this.#good(`${this.api}/batch`, { method: 'POST', headers: { 'Content-Type': 'application/x-ndjson' }, body: paths.slice(i, i + 100).map((path) => JSON.stringify({ type: 'deleteFile', path })).join('\n') }); await r.arrayBuffer(); } } // what is really gone: the list is read again afterwards
    async look() { // -> what this token may do. write: asks for a key to write, and writes nothing. The other two are only for a word of warning: null = not told
      const r = await this.#ask(`${this.api}/xet-write-token`, { headers: this.#auth }), write = r.ok; if (!write && ![401, 403, 404].includes(r.status)) throw ofStatus(r.status); let open = null, wide = null;
      try { const q = await this.#ask(this.api, { headers: this.#auth, tries: 0, stall: 15000 }); if (q.ok) { const o = await q.json(); if (typeof o.private === 'boolean') open = !o.private; } } catch { /* not told */ }
      try { const q = await this.#ask(`${HUB}/api/whoami-v2`, { headers: this.#auth, tries: 0, stall: 15000 }); if (q.ok) { const t = ((await q.json()).auth || {}).accessToken || {}, f = t.fineGrained; if (t.role === 'read' || t.role === 'write') wide = true; else if (f && Array.isArray(f.scoped)) wide = (f.global || []).length > 0 || f.scoped.some((x) => x && (x.permissions || []).length && !(x.entity && String(x.entity.name).toLowerCase() === this.name.toLowerCase())); } } catch { /* not told */ }
      return { write, open, wide };
    }
  }

  // ---------------------------------------------------------------- the draft's: in the memory of this page. trouble: what the draft's menu plays
  class FakeHub {
    constructor() { this.m = new Map(); this.trouble = ''; this.where = '시안의 가짜 저장소'; this.slow = 250; }
    async #gate(signal, ms = this.slow) { await pause(ms); if (signal && signal.aborted) throw new OnlineError('stopped'); if (this.trouble && this.trouble !== 'rights') throw new OnlineError(this.trouble); }
    async list(at, signal) { await this.#gate(signal); return new Map([...this.m].filter(([k]) => k.startsWith(`${at}/`)).map(([k, v]) => [k, v.byteLength])); }
    async read(path, size, { signal, on = () => {} } = {}) { await this.#gate(signal, size > 2e5 ? 2 * this.slow : 0); const b = this.m.get(path); if (!b) throw new OnlineError('gone'); on(size); return b.slice(0); }
    async write(list, { signal, on = () => {} } = {}) { if (this.trouble === 'rights') throw new OnlineError('rights'); const n = list.reduce((a, x) => a + x.data.size, 0) > 2e5 ? 12 : 1; for (let i = 1; i <= n; i++) { await this.#gate(signal, this.slow / 2); on(i / n); } for (const x of list) this.m.set(x.path, await x.data.arrayBuffer()); }
    async drop(paths) { if (this.trouble === 'rights') throw new OnlineError('rights'); await this.#gate(); for (const p of paths) this.m.delete(p); }
    async look() { await this.#gate(); return { write: this.trouble !== 'rights', open: false, wide: false }; }
  }

  // ---------------------------------------------------------------- what lies there, as places and scans
  // read: { place(o), scan(o) } of gallery.js: a checked value, or null
  class Online {
    constructor({ read, on = () => {} }) { Object.assign(this, { read, on, hub: null, state: 'off', error: null, at: 0, write: false, open: null, wide: null }); this.#clear(); }
    #clear() { this.places = new Map(); this.scans = new Map(); this.hollow = new Map(); this.left = []; this.strange = { entries: [], files: 0, bytes: 0 }; this.bytes = 0; this.seen = new Map(); this.half = null; this.line = Promise.resolve(); }
    get ready() { return this.state === 'on'; }
    #say(state, error = null) { this.state = state; this.error = error; this.on(); }
    async join(hub) { // -> true, or the error is in .error
      this.hub = hub; this.#clear(); this.#say('checking'); try { await this.refresh(); if (this.hub !== hub) return false; const r = await hub.look(); if (this.hub !== hub) return false; Object.assign(this, r); this.#say('on'); return true; } catch (e) { if (this.hub === hub) this.#say('error', asOnline(e)); return false; }
    }
    leave() { this.hub = null; this.#clear(); this.at = 0; this.write = false; this.open = this.wide = null; this.#say('off'); }
    // Read again from there, always begun after the call. An error does not take away what was seen before; it is thrown, and .state says it
    refresh() { const go = this.line.catch(() => {}).then(() => this.#load()); this.line = go; return go; }
    async #load() {
      const hub = this.hub; if (!hub) throw new OnlineError('stopped');
      try {
        const files = await hub.list(ROOT), when = files.when || new Map(), entries = [], data = new Map(), begun = []; let odd = 0, oddBytes = 0; for (const [path, size] of files) { const e = RE.entry.exec(path), d = !e && RE.data.exec(path); if (e) entries.push({ path, size, what: e[1], id: e[2], rev: e[3] }); else if (d) { const k = `${d[1]}/${d[2]}`; if (!data.has(k)) data.set(k, new Map()); data.get(k).set(d[3], size); } else { const n = RE.pending.exec(path); if (n) begun.push({ path, size, id: n[1], up: n[2] }); else { odd++; oddBytes += size; } } }
        if (entries.length > MOST.entries) throw new OnlineError('broken', '목록이 너무 김'); const seen = new Map(), raw = new Map(), todo = []; for (const e of entries) if (this.seen.has(e.path)) seen.set(e.path, this.seen.get(e.path)); else todo.push(e); // only what was understood is remembered
        const work = async () => { for (let e; (e = todo.shift());) { let o = null; if (e.size > 0 && e.size <= MOST.entry) try { const b = await hub.read(e.path, e.size); o = this.#entry(e, b); if (!o) raw.set(e.path, new TextDecoder().decode(b)); } catch (x) { if (x.kind === 'gone') continue; /* deleted just now */ if (x.kind !== 'broken') { todo.length = 0; throw x; } } if (o) seen.set(e.path, o); else seen.set(e.path, null); } }; await Promise.all(Array.from({ length: 6 }, work)); if (this.hub !== hub) throw new OnlineError('stopped');
        const by = { places: new Map(), scans: new Map() }, strange = []; for (const e of entries) { const o = seen.get(e.path); if (o === undefined) continue; if (!o) { strange.push(e); continue; } const m = by[e.what]; if (!m.has(e.id)) m.set(e.id, []); m.get(e.id).push(o); }
        const heads = (a) => { const old = new Set(a.flatMap((x) => x.replaces)); return a.filter((x) => !old.has(x.rev)).sort((x, y) => (x.rev < y.rev ? 1 : -1)); }, places = new Map(), scans = new Map(), hollow = new Map(), used = new Set(); let bytes = 0;
        for (const [id, a] of by.places) { const h = heads(a); if (h.length) places.set(id, { id, heads: h, revs: a.map((x) => x.rev), value: h[0].value, noWhere: h[0].noWhere }); }
        for (const [id, a] of by.scans) { const h = heads(a), whole = h.filter((x) => x.files.every((f) => (data.get(`${id}/${f.upload}`) || new Map()).get(f.name) === f.size)), files = [...new Map(whole.slice().reverse().flatMap((x) => x.files.map((f) => [f.name, f]))).values()]; /* two devices may each have added a file */ for (const x of a) for (const f of x.files) used.add(`${id}/${f.upload}`); if (!whole.length) { if (h.length) { const x = h[0], there = x.files.filter((f) => (data.get(`${id}/${f.upload}`) || new Map()).get(f.name) === f.size); hollow.set(id, { id, heads: h, revs: a.map((y) => y.rev), uploads: [...new Set(a.flatMap((y) => y.files.map((f) => f.upload)))], value: x.value, place: x.place, placeName: x.placeName, total: x.files.length, there, noWhere: x.noWhere }); } continue; } const x = whole[0]; scans.set(id, { id, heads: whole, revs: a.map((y) => y.rev), uploads: [...new Set(a.flatMap((y) => y.files.map((f) => f.upload)))], value: x.value, place: x.place, placeName: x.placeName, files, bytes: files.reduce((n, f) => n + f.size, 0), leftOut: x.leftOut.filter((f) => !files.some((g) => g.name === f.name)), noWhere: x.noWhere }); }
        // Cleared away is only what this page knows to be its own broken-off upload: a note that it has begun, no end, older than a day by both clocks. What an entry speaks of that
        // cannot be read here (a later format, a broken one) is never touched; if such an entry cannot even be looked into, nothing is
        const blind = strange.some((e) => !raw.has(e.path)), words = [...raw.values()].join('\n'), ids = new Set(strange.map((e) => e.id)), left = [], marked = new Map(begun.map((b) => [`${b.id}/${b.up}`, b])); let loose = 0, looseBytes = 0;
        for (const d of data.values()) for (const n of d.values()) bytes += n;
        for (const [k, d] of new Map([...data, ...[...marked.keys()].filter((k) => !data.has(k)).map((k) => [k, new Map()])])) {
          if (used.has(k)) continue; const [id, up] = k.split('/'), b = marked.get(k), size = [...d.values()].reduce((a, n) => a + n, 0), note = b && b.size <= 2e4 ? await hub.read(b.path, b.size).then((x) => JSON.parse(dec.decode(x)), () => null) : null;
          const ours = note && note.schema === FORMAT && note.kind === 'pending' && note.scan_id === id && note.upload === up, paths = [...d.keys()].map((n) => `${ROOT}/data/${k}/${n}`), last = Math.max(revTime(up), ...[...paths, ...(b ? [b.path] : [])].map((x) => when.get(x) || 0)), named = d.size && [...d.keys()].every((n) => Array.isArray(note && note.files) && note.files.includes(n));
          if (ours && (named || !d.size) && !blind && !ids.has(id) && !words.includes(up)) { if (last < Date.now() - DAY) left.push({ id, up, at: last, names: [...d.keys()], bytes: size, paths: [...paths, b.path] }); } else if (!b) { loose += d.size; looseBytes += size; }
        }
        for (const [k, v] of [...seen]) if (!v) seen.delete(k); Object.assign(this, { places, scans, hollow, left, strange: { entries: strange.map((e) => ({ path: e.path, id: e.id, text: raw.has(e.path) ? raw.get(e.path) : null })), files: odd + loose, bytes: oddBytes + looseBytes }, bytes, seen, files, at: Date.now() }); if (this.state !== 'checking') this.#say('on'); return this;
      } catch (e0) { const e = asOnline(e0); if (this.hub === hub && this.state !== 'checking') this.#say('error', e); throw e; }
    }
    #entry(e, buf) { // one small file of the list -> a checked entry, or null
      let o; try { o = JSON.parse(dec.decode(buf)); } catch { return null; } const kind = e.what === 'places' ? 'place' : 'scan'; if (!o || typeof o !== 'object' || o.schema !== FORMAT || o.kind !== kind || o.rev !== e.rev) return null;
      const replaces = (Array.isArray(o.replaces) ? o.replaces : []).filter((r) => typeof r === 'string' && RE.rev.test(r)).slice(0, 50), base = { rev: e.rev, path: e.path, replaces, noWhere: o.location_left_out === true };
      if (kind === 'place') { const v = o.place && o.place.id === e.id ? this.read.place(o.place) : null; return v && { ...base, value: { ...v, id: e.id } }; }
      const v = o.scan && o.scan.id === e.id ? this.read.scan(o.scan, o) : null, names = new Set(); if (!v || typeof o.place_id !== 'string' || !RE.id.test(o.place_id) || typeof o.upload !== 'string' || !RE.rev.test(o.upload) || !Array.isArray(o.files) || !o.files.length || o.files.length > 60) return null;
      for (const f of o.files) { if (!f || !inOnline(f.name) || (f.upload != null && !(typeof f.upload === 'string' && RE.rev.test(f.upload))) || names.has(f.name) || !(Number.isInteger(f.size) && f.size > 0 && f.size <= MOST.file) || !/^[0-9a-f]{64}$/.test(f.sha256)) return null; names.add(f.name); } if (!names.has('record.json') || !names.has('stream.bin') || o.files.reduce((n, f) => n + f.size, 0) > MOST.scan) return null;
      return { ...base, value: { ...v, id: e.id }, place: o.place_id, placeName: this.read.name(o.place_name), files: o.files.map((f) => ({ name: f.name, size: f.size, sha256: f.sha256, upload: f.upload || o.upload, kind: OWN.has(f.name) ? 'numbers' : kindOf(f.name, f.kind) })), leftOut: (Array.isArray(o.left_out) ? o.left_out : []).filter((f) => f && okFile(f.name)).slice(0, 60).map((f) => ({ name: f.name, kind: kindOf(f.name, f.kind) })), raw: o };
    }
    #file(kind, id, body, replaces) { const rev = newRev(); return { rev, path: `${ROOT}/list/${kind}s/${id}/${rev}.json`, data: new Blob([enc.encode(JSON.stringify({ schema: FORMAT, kind, rev, replaces, ...body }, null, 1))], { type: 'application/json' }) }; }
    async #settled(test, n = 4) { for (let i = 0; i < n; i++) { if (i) await pause(1500); await this.refresh(); if (test()) return true; } return false; } // the list may be a moment behind

    // The big files, into data/<scan>/<up>/. Small ones together, each big one by itself: what is there already is not sent again when the same `up` is tried once more
    async #send(id, up, files, signal, on) {
      const hub = this.hub, dir = `${ROOT}/data/${id}/${up}`, list = [], all = files.reduce((n, f) => n + f.data.byteLength, 0) || 1; if (all > MOST.scan) throw new OnlineError('full');
      for (const f of files) { if (signal && signal.aborted) throw new OnlineError('stopped'); if (!inOnline(f.name) || !f.data.byteLength || f.data.byteLength > MOST.file) throw new OnlineError('full', f.name); list.push({ name: f.name, size: f.data.byteLength, sha256: await sha(f.data), kind: f.kind || kindOf(f.name), upload: up }); }
      const mark = this.#pending(id, up); if (!(await hub.list(`${ROOT}/pending/${id}`, signal)).has(mark)) await hub.write([{ path: mark, data: new Blob([enc.encode(JSON.stringify({ schema: FORMAT, kind: 'pending', scan_id: id, upload: up, files: files.map((f) => f.name) }))]) }], { signal });
      const there = await hub.list(dir, signal), todo = files.filter((f) => there.get(`${dir}/${f.name}`) !== f.data.byteLength), groups = []; let did = all - todo.reduce((n, f) => n + f.data.byteLength, 0), room = 0;
      for (const f of [...todo].sort((a, b) => a.data.byteLength - b.data.byteLength)) { const n = f.data.byteLength; if (!groups.length || n > BIG || room < n) { groups.push([]); room = BIG; } groups.at(-1).push(f); room -= n; }
      for (const g of groups) { const n = g.reduce((a, f) => a + f.data.byteLength, 0); await hub.write(g.map((f) => ({ path: `${dir}/${f.name}`, data: new Blob([f.data], { type: 'application/octet-stream' }) })), { signal, on: (x) => on((did + x * n) / all) }); did += n; on(did / all); }
      for (let i = 0; i < 4; i++) { if (i) await pause(1500); const now = await hub.list(dir, signal); if (list.every((f) => now.get(`${dir}/${f.name}`) === f.size)) return list; } throw new OnlineError('server', '올린 파일이 다 보이지 않음');
    }
    #pending(id, up) { return `${ROOT}/pending/${id}/${up}.json`; }
    async #ended(id, up) { await this.hub.drop([this.#pending(id, up)]).catch(() => {}); } // if this fails the note stays; what the list speaks of is never cleared away
    newUpload() { return newRev(); }
    async clean(id, up) { try { const there = [...(await this.hub.list(`${ROOT}/data/${id}/${up}`)).keys()].filter((p) => RE.data.test(p)); if (there.length) await this.hub.drop(there); await this.#ended(id, up); } catch { /* it is not in the list, and can be cleared away after a day */ } }
    // One scan with its files. place: { id, json, noWhere } is written only if that place is not there yet. up: of newUpload(); after an error the same one goes on where it stopped, or clean(id, up) takes it away. -> { had } when it is there already
    async add({ id, up, scan, place, files, leftOut = [], thumb, noWhere, signal, on = () => {} }) {
      try {
        await this.refresh(); if (this.scans.has(id)) return { had: true }; const list = await this.#send(id, up, files, signal, on); on(1, 'end'); // from here on it is only the small entry: not to be stopped any more
        await this.refresh(); if (this.scans.has(id)) { await this.clean(id, up); return { had: true }; } const entry = [this.#file('scan', id, { place_id: place.id, place_name: place.name, upload: up, files: list, left_out: leftOut, thumb, location_left_out: !!noWhere, scan }, [])]; if (!this.places.has(place.id)) entry.unshift(this.#file('place', place.id, { location_left_out: !!place.noWhere, place: place.json }, []));
        await this.hub.write(entry); await this.#ended(id, up);
      } catch (e) { throw asOnline(e, signal); }
      if (!(await this.#settled(() => this.scans.has(id)))) throw new OnlineError('server', '올렸지만 목록에 아직 보이지 않음. 잠시 뒤 새로 고쳐 보세요'); return { ok: true };
    }
    // More files for a scan that is there: one that was left behind, or one that was made later
    async addFiles({ id, up, files, signal, on = () => {} }) {
      try { const list = await this.#send(id, up, files, signal, on); on(1, 'end'); const o = await this.#put('scan', id, (cur) => { const has = new Set(cur.files.map((f) => f.name)); return this.#body(cur, { files: [...cur.files, ...list.filter((f) => !has.has(f.name))] }); }, null); if (o.gone) await this.clean(id, up); else await this.#ended(id, up); return o; } catch (e) { throw asOnline(e, signal); }
    }
    #body(cur, change) { const { schema, kind, rev, replaces, ...o } = cur.heads[0].raw, files = change.files || cur.files, { files: _, ...more } = change, names = new Set(files.map((f) => f.name)); return { ...o, files, left_out: cur.leftOut.filter((f) => !names.has(f.name)), ...more }; } // eslint-disable-line no-unused-vars
    // -> Map name -> bytes, each as it was written (size and sum). want(file): which ones. What has come whole is kept for the next try
    async take(id, { signal, want = () => true, on = () => {} } = {}) {
      const s = this.scans.get(id); if (!s) throw new OnlineError('gone'); const list = s.files.filter(want), all = list.reduce((n, f) => n + f.size, 0) || 1, got = new Map(); let did = 0; if (!this.half || this.half.id !== id) this.half = { id, have: new Map() };
      for (const f of list) { const k = `${f.upload}/${f.name}`; let b = this.half.have.get(k); if (!b) { b = await this.hub.read(`${ROOT}/data/${id}/${k}`, f.size, { signal, on: (n) => on((did + n) / all) }); if (await sha(b) !== f.sha256) throw new OnlineError('broken', f.name); this.half.have.set(k, b); } got.set(f.name, b); did += f.size; on(did / all); } this.half = null; return got;
    }
    // what the person saw when the form was opened; compared with what is there while saving
    mark(kind, id) { const x = this[`${kind}s`].get(id); return x ? x.heads.map((h) => h.rev).sort().join(' ') : ''; }
    async #put(kind, id, body, mark) { // -> { gone } | { other } (changed meanwhile, nothing written) | { ok }
      await this.refresh(); const cur = this[`${kind}s`].get(id); if (!cur) return { gone: true }; if (mark != null && this.mark(kind, id) !== mark) return { other: cur };
      const f = this.#file(kind, id, body(cur), cur.revs); await this.hub.write([f]); if (!(await this.#settled(() => (this[`${kind}s`].get(id) || { revs: [] }).revs.includes(f.rev)))) { const there = this[`${kind}s`].get(id); if (!there) { await this.hub.drop([f.path]).catch(() => {}); await this.refresh(); return { gone: true }; } throw new OnlineError('server', '고친 것이 아직 보이지 않음'); } // deleted on another device in that moment
      if (!this[`${kind}s`].get(id).revs.some((r) => r !== f.rev)) { await this.hub.drop([f.path]).catch(() => {}); await this.refresh(); return { gone: true }; } // all that was there went away meanwhile and nothing took its place: deleted, and it stays deleted
      const old = cur.revs.map((r) => `${ROOT}/list/${kind}s/${id}/${r}.json`); await this.hub.drop(old).catch(() => {}); await this.refresh(); return { ok: true }; // the replaced ones do not count any more; whether they go is only tidiness
    }
    putPlace(id, json, noWhere, mark) { return this.#put('place', id, () => ({ location_left_out: !!noWhere, place: json }), mark); }
    putScan(id, change, mark) { return this.#put('scan', id, (cur) => this.#body(cur, { scan: { ...cur.heads[0].raw.scan, ...change }, ...(change.location ? { location_left_out: false } : {}) }), mark); }
    // told: marks of what the person was told about. Something else there by now: nothing is deleted, { changed }
    async dropScans(ids, told) { await this.refresh(); const now = ids.map((i) => this.mark('scan', i)).join('|'); if (now !== told) return { changed: true }; await this.#wipe(ids, []); return { ok: true }; }
    async dropPlace(id, told) { await this.refresh(); if (this.markPlace(id) !== told) return { changed: true }; await this.#wipe([...this.scans.values(), ...this.hollow.values()].filter((s) => s.place === id).map((s) => s.id), [id]); return { ok: true }; }
    markPlace(id) { return `${this.mark('place', id)}|${[...this.scans.values(), ...this.hollow.values()].filter((s) => s.place === id).map((s) => `${s.id}:${s.heads.map((x) => x.rev).sort().join(' ')}`).sort().join('|')}`; }
    // entries whose files are not there, or not all: the small picture and the place would stay for ever
    markHollow() { return [...this.hollow.values()].map((s) => `${s.id}:${s.revs.join(' ')}:${s.there.length}`).sort().join('|'); }
    async dropHollow(told) { await this.refresh(); if (this.markHollow() !== told) return { changed: true }; await this.#wipe([...this.hollow.keys()], []); return { ok: true }; }
    async #wipe(scans, places) { // the list first: what is broken off after that is only left-overs
      if (this.strange.entries.some((e) => scans.includes(e.id) || places.includes(e.id) || scans.some((i) => [this.scans.get(i), this.hollow.get(i)].some((x) => x && x.uploads.some((u) => e.text && e.text.includes(u)))))) throw new OnlineError('strange'); // a later version of this page may need what these point to
      const S = scans.flatMap((i) => [this.scans.get(i), this.hollow.get(i)]).filter(Boolean), P = places.map((i) => this.places.get(i)).filter(Boolean), list = [...S.flatMap((s) => s.revs.map((r) => `${ROOT}/list/scans/${s.id}/${r}.json`)), ...P.flatMap((p) => p.revs.map((r) => `${ROOT}/list/places/${p.id}/${r}.json`))], data = S.flatMap((s) => s.uploads.map((u) => `${ROOT}/data/${s.id}/${u}/`)), files = [...this.files.keys()].filter((p) => data.some((d) => p.startsWith(d)));
      if (list.length) await this.hub.drop(list); if (files.length) await this.hub.drop(files); const still = () => list.some((p) => this.files.has(p)); if (!(await this.#settled(() => !still()))) throw new OnlineError('server', '지우지 못함'); const rest = files.filter((p) => this.files.has(p)); if (rest.length) await this.hub.drop(rest);
    }
    markLeft() { return this.left.flatMap((x) => x.paths).sort().join('|'); }
    async tidy(told) { await this.refresh(); if (this.markLeft() !== told) return { changed: true }; const p = this.left.flatMap((x) => x.paths); if (p.length) await this.hub.drop(p); await this.refresh(); return { ok: true }; } // left-overs of uploads that were broken off, those that were shown
  }
  window.LiveOnline = { Online, HfHub, FakeHub, OnlineError, Token, FORMAT, KEY, okFile, kindOf, showsRoom, strip, outgoing, sha };
})();
