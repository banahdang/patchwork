// What is kept on this device: IndexedDB, or memory when the browser does not allow it or is full (then it is gone with the page, and the page must say so).
//   records  one test run: numbers and the 3D stream           files   the result files of that run, same id
//   places   F-005: one place of the gallery                   scans   one scan of a place: points to a run by its id (run), so nothing is kept twice
// A run that is taken off the list of records while a scan still points to it stays, and only the scan remembers it (only: true). Without the scan it goes for good.
(() => {
  'use strict';
  const DB = 'patchwork-live-draft', V = 3, NAMES = ['records', 'files', 'places', 'scans'], mem = Object.fromEntries(NAMES.map((n) => [n, new Map()]));
  let db = null, ok = null, why = ''; // why: '' | 'blocked' (not allowed here) | 'full' | 'stale' (a newer page of this address took over)
  const open = () => ok || (ok = new Promise((done) => {
    let over = false; const no = () => { if (over) return; over = true; why = why || 'blocked'; done(false); }, timer = setTimeout(no, 6000); // another tab may have to let go of the older version first
    try {
      const r = indexedDB.open(DB, V); r.onupgradeneeded = () => { for (const n of NAMES) if (!r.result.objectStoreNames.contains(n)) r.result.createObjectStore(n, { keyPath: 'id' }); }; // only adds: what is there stays untouched
      r.onsuccess = () => { clearTimeout(timer); if (over) return r.result.close(); over = true; db = r.result; db.onversionchange = () => { why = 'stale'; db.close(); }; done(true); }; r.onerror = () => { clearTimeout(timer); no(); };
    } catch { clearTimeout(timer); no(); }
  }));
  const isFull = (e) => !!e && (e.name === 'QuotaExceededError' || /quota|disk|space/i.test(e.message || ''));
  const run = (mode, names, f) => new Promise((yes, no) => { try { const t = db.transaction(names, mode), r = f(...[].concat(names).map((n) => t.objectStore(n))); t.oncomplete = () => yes(r && r.result); t.onabort = () => no(t.error || new Error('aborted')); } catch (e) { no(e); } });
  const failed = (e) => { why = isFull(e) ? 'full' : why || 'blocked'; };
  // Every writing goes through here. In ONE transaction: read what is there now (another tab may have changed it since this page drew its list), let fn decide, write.
  // fn(view) -> { ops: [['put', store, value] | ['del', store, id]], ...anything }, view = { places, scans: lists, records, files: Sets of ids }; it may be called twice and must not wait for anything.
  // -> what fn gave, and safe: false = only in memory. memory: false = throw when it cannot be kept. All or nothing.
  const lay = (name, list) => [...list.filter((x) => !mem[name].has(x.id)), ...mem[name].values()];
  const whole = (ops) => { const out = [...ops], has = new Set(ops.map((o) => `${o[0]} ${o[1]} ${o[0] === 'put' ? o[2].id : o[2]}`)), more = (n, id) => { if (mem[n].has(id) && !has.has(`put ${n} ${id}`) && !has.has(`del ${n} ${id}`)) { has.add(`put ${n} ${id}`); out.push(['put', n, mem[n].get(id)]); } }; for (const [k, n, v] of ops) if (k === 'put' && n === 'scans') { more('places', v.place); more('records', v.run); more('files', v.run); } else if (k === 'put' && n === 'files') more('records', v.id); return out; }; // never half: what a scan needs and only memory has is written with it
  let tell = () => {}, told = -1; const size = () => NAMES.reduce((a, n) => a + mem[n].size, 0), count = () => { if (size() !== told) { told = size(); tell(told); } };
  const radio = (() => { try { return new BroadcastChannel(DB); } catch { return null; } })();
  async function change(fn, memory = true) {
    let out = null, ops = [];
    if (await open()) try {
      await new Promise((yes, no) => {
        let own = null; const t = db.transaction(NAMES, 'readwrite'), st = Object.fromEntries(NAMES.map((n) => [n, t.objectStore(n)])), got = {}; t.oncomplete = () => yes(); t.onabort = () => no(own || t.error || new Error('aborted'));
        for (const n of NAMES) { const q = n === 'places' || n === 'scans' ? st[n].getAll() : st[n].getAllKeys(); q.onsuccess = () => { got[n] = q.result; if (n !== 'scans') return; // the last of the four
          try { out = fn({ places: lay('places', got.places), scans: lay('scans', got.scans), records: new Set([...got.records, ...mem.records.keys()]), files: new Set([...got.files, ...mem.files.keys()]) }) || {}; } catch (e) { own = Object.assign(e, { own: true }); return t.abort(); }
          try { ops = whole(out.ops || []); for (const [k, n1, v] of ops) if (k === 'put') st[n1].put(v); else st[n1].delete(v); } catch (e) { own = e; t.abort(); } }; }
      });
      for (const [k, n, v] of ops) mem[n].delete(k === 'put' ? v.id : v); if (why === 'full' && ops.length) why = ''; count(); if (ops.length && radio) radio.postMessage(1); return { ...out, safe: true };
    } catch (e) { if (e.own) throw e; failed(e); if (!memory) throw Object.assign(new Error(isFull(e) ? '저장 공간이 가득 찼습니다' : '이 브라우저가 저장을 막았습니다'), { full: isFull(e) }); }
    else if (!memory) throw new Error('이 브라우저가 저장을 막았습니다');
    const keys = async (n) => { let k = []; if (db) try { k = await run('readonly', n, (x) => x.getAllKeys()); } catch { k = []; } return new Set([...k, ...mem[n].keys()]); }; out = fn({ places: await all('places'), scans: await all('scans'), records: await keys('records'), files: await keys('files') }) || {}; ops = out.ops || [];
    for (const [k, n, v] of ops) if (k === 'put') mem[n].set(v.id, v); const del = ops.filter((o) => o[0] === 'del'); if (del.length) await wipe(del.map((o) => [o[1], o[2]])); count(); return { ...out, safe: !ops.some((o) => o[0] === 'put') };
  }
  const save = async (list, memory) => (await change(() => ({ ops: list.map(([n, v]) => ['put', n, v]) }), memory)).safe;
  // the scans go, and with them each run that only the gallery had and that no other scan needs
  function without(v, list) { const ops = [], ids = new Set(list.map((s) => s.id)), left = v.scans.filter((s) => !ids.has(s.id)); for (const s of list) ops.push(['del', 'scans', s.id]); for (const r of new Set(list.map((s) => s.run))) { if (!v.scans.some((s) => s.run === r && s.only)) continue; const rest = left.filter((s) => s.run === r); if (rest.length) { for (const s of rest) if (!s.only) ops.push(['put', 'scans', { ...s, only: true }]); } else ops.push(['del', 'records', r], ['del', 'files', r]); } return ops; }
  // What deleting these scans here would do to the 3D of each: 'gone' for good · 'left' among the records · 'shared' with another scan. One text, so that what was said can be compared with what is so
  const fate = (v, ids) => { const has = new Set(ids); return v.scans.filter((s) => has.has(s.id)).map((s) => `${s.id}:${v.scans.some((x) => x.run === s.run && !has.has(x.id)) ? 'shared' : v.scans.some((x) => x.run === s.run && x.only) || !v.records.has(s.run) ? 'gone' : 'left'}`).sort().join(' '); };
  async function all(name) { let a = []; if (await open()) try { a = await run('readonly', name, (s) => s.getAll()); } catch (e) { failed(e); } return [...a.filter((x) => !mem[name].has(x.id)), ...mem[name].values()]; }
  async function get(name, id) { if (mem[name].has(id)) return mem[name].get(id); if (await open()) try { return (await run('readonly', name, (s) => s.get(id))) || null; } catch (e) { failed(e); } return null; }
  async function wipe(list) { for (const [n, id] of list) mem[n].delete(id); if (await open()) try { await run('readwrite', [...new Set(list.map((x) => x[0]))], (...s) => { const of = Object.fromEntries(s.map((x) => [x.name, x])); for (const [n, id] of list) of[n].delete(id); }); } catch { /* gone anyway */ } }
  const scanOf = async (run0) => (await all('scans')).find((s) => s.run === run0) || null;
  window.LiveStore = {
    put: (rec) => save([['records', rec]]),
    async all() { const off = new Set((await all('scans')).filter((s) => s.only).map((s) => s.run)); return (await all('records')).filter((r) => !off.has(r.id)).sort((x, y) => y.at - x.at); }, // the list of records
    get: (id) => get('records', id), // also one that only the gallery still has
    // told: how many scans of the gallery the person was told to have this run. Another number by now: nothing is deleted, { changed }
    del: (id, told = null) => change((v) => { const on = v.scans.filter((s) => s.run === id); if (told != null && told !== on.length) return { changed: true }; return { inGallery: on.length, ops: on.length ? on.map((s) => ['put', 'scans', { ...s, only: true }]) : [['del', 'records', id], ['del', 'files', id]] }; }),
    async putFiles(id, files) { const o = await change((v) => (v.records.has(id) ? { ops: [['put', 'files', { id, files }]] } : { gone: true })); return o.safe && !o.gone; }, // the record was deleted meanwhile: no files without one
    async memo(id, memo) { const rec = await get('records', id); return !!rec && change((v) => (v.records.has(id) ? { ops: [['put', 'records', { ...rec, memo }]] } : {})); },
    async files(id) { const x = await get('files', id); return x ? x.files : null; },
    async kept() { return open(); },
    // ---- the gallery
    places: () => all('places'), scans: () => all('scans'), scanOf, save, change, without,
    async both() { if (await open()) try { const got = await new Promise((yes, no) => { const t = db.transaction(['places', 'scans'], 'readonly'), a = t.objectStore('places').getAll(), b = t.objectStore('scans').getAll(); t.oncomplete = () => yes([a.result, b.result]); t.onabort = () => no(t.error || new Error('aborted')); }); return [lay('places', got[0]), lay('scans', got[1])]; } catch (e) { failed(e); } return [lay('places', []), lay('scans', [])]; }, // of one moment: never a scan without the place that came with it
    fate: async (ids) => (await change((v) => ({ fate: fate(v, ids) }))).fate,
    // told: the fate that the person was told. Another one by now (two windows with a question open): nothing is deleted, { changed }
    dropScans: (list, told = null) => { const ids = new Set(list.map((s) => s.id)); return change((v) => (told != null && told !== fate(v, ids) ? { changed: true } : { ops: without(v, v.scans.filter((s) => ids.has(s.id))) })); },
    // seen: ids of the scans the person was told about. Others there by now: nothing is deleted, { more }
    dropPlace: (id, seen = null, told = null) => change((v) => { const on = v.scans.filter((s) => s.place === id), more = seen ? on.filter((s) => !seen.includes(s.id)).length : 0; return more ? { more } : told != null && told !== fate(v, on.map((s) => s.id)) ? { changed: true } : { ops: [['del', 'places', id], ...without(v, on)] }; }),
    // one run is in the gallery once. o: { scan, place (a new one) | null, where, rec, files } -> { had } it is already there, { gone } that place is not there any more
    add: ({ scan, place, where, rec, files }) => change((v) => {
      const had = v.scans.find((s) => s.run === scan.run); if (had) return { had }; const ops = [['put', 'scans', scan]], old = v.places.find((p) => p.id === scan.place); if (place) ops.push(['put', 'places', place]); else if (!old) return { gone: true }; else if (where && !old.where) ops.push(['put', 'places', { ...old, where, changed: scan.added }]);
      if (!v.records.has(rec.id)) ops.push(['put', 'records', rec]); if (files && !v.files.has(rec.id)) ops.push(['put', 'files', { id: rec.id, files }]); return { ops };
    }),
    // base: the place as the form showed it. Changed by another tab since: { other }, unless sure
    edit: (base, put, sure) => change((v) => { const cur = v.places.find((p) => p.id === base.id), now = Date.now(); if (!cur) return base.lost ? { ops: [['put', 'places', { id: base.id, made: now, ...put, changed: now }]] } : { gone: true }; if (!sure && cur.changed !== base.changed) return { other: cur }; return { ops: [['put', 'places', { ...cur, ...put, changed: now }]] }; }),
    editScan: (id, put) => change((v) => { const cur = v.scans.find((s) => s.id === id); if (!cur) return { gone: true }; if (put.place !== cur.place && !v.places.some((p) => p.id === put.place)) return { noplace: true }; return { ops: [['put', 'scans', { ...cur, ...put, changed: Date.now() }]] }; }),
    packed: (ids, t) => { const has = new Set(ids); return change((v) => ({ ops: v.scans.filter((s) => has.has(s.id)).map((s) => ['put', 'scans', { ...s, packed: t }]) })); }, // these were in a backup of the state at time t
    onOther(fn) { if (radio) radio.onmessage = fn; else addEventListener('visibilitychange', () => { if (!document.hidden) fn(); }); }, // another tab has written
    // ---- how safe it is
    get why() { return why; }, loose: (name, id) => (id ? mem[name].has(id) : size()), onLoose(fn) { tell = fn; told = -1; count(); },
    async space() { const s = navigator.storage || {}, o = { lasting: null, used: null, room: null }; try { if (s.persisted) o.lasting = await s.persisted(); } catch { /* not told */ } try { if (s.estimate) { const e = await s.estimate(); o.used = e.usage; o.room = e.quota; } } catch { /* not told */ } return o; },
    async lasting() { try { return !!(navigator.storage && navigator.storage.persist && await navigator.storage.persist()); } catch { return false; } }, // some browsers ask the person
  };
})();
