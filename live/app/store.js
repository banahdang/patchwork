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
  // several things at once, all or nothing: [[name of the store, value], ...]. memory: false = throw when they cannot be kept
  async function save(list, memory = true) {
    if (await open()) try { await run('readwrite', [...new Set(list.map((x) => x[0]))], (...s) => { const of = Object.fromEntries(s.map((x) => [x.name, x])); for (const [n, v] of list) of[n].put(v); }); for (const [n, v] of list) mem[n].delete(v.id); if (why === 'full') why = ''; return true; } catch (e) { failed(e); if (!memory) throw Object.assign(new Error(isFull(e) ? '저장 공간이 가득 찼습니다' : '이 브라우저가 저장을 막았습니다'), { full: isFull(e) }); }
    else if (!memory) throw new Error('이 브라우저가 저장을 막았습니다');
    for (const [n, v] of list) mem[n].set(v.id, v); return false;
  }
  async function all(name) { let a = []; if (await open()) try { a = await run('readonly', name, (s) => s.getAll()); } catch (e) { failed(e); } return [...a.filter((x) => !mem[name].has(x.id)), ...mem[name].values()]; }
  async function get(name, id) { if (mem[name].has(id)) return mem[name].get(id); if (await open()) try { return (await run('readonly', name, (s) => s.get(id))) || null; } catch (e) { failed(e); } return null; }
  async function wipe(list) { for (const [n, id] of list) mem[n].delete(id); if (await open()) try { await run('readwrite', [...new Set(list.map((x) => x[0]))], (...s) => { const of = Object.fromEntries(s.map((x) => [x.name, x])); for (const [n, id] of list) of[n].delete(id); }); } catch { /* gone anyway */ } }
  const scanOf = async (run0) => (await all('scans')).find((s) => s.run === run0) || null;
  window.LiveStore = {
    put: (rec) => save([['records', rec]]),
    async all() { const off = new Set((await all('scans')).filter((s) => s.only).map((s) => s.run)); return (await all('records')).filter((r) => !off.has(r.id)).sort((x, y) => y.at - x.at); }, // the list of records
    get: (id) => get('records', id), // also one that only the gallery still has
    async del(id) { const s = await scanOf(id); if (s) return save([['scans', { ...s, only: true }]]); return wipe([['records', id], ['files', id]]); },
    putFiles: (id, files) => save([['files', { id, files }]]),
    async files(id) { const x = await get('files', id); return x ? x.files : null; },
    async kept() { return open(); },
    // ---- the gallery
    places: () => all('places'), scans: () => all('scans'), scanOf, save, putPlace: (p) => save([['places', p]]), putScan: (s) => save([['scans', s]]),
    async dropScans(list) { await wipe(list.flatMap((s) => [['scans', s.id], ...(s.only ? [['records', s.run], ['files', s.run]] : [])])); },
    async dropPlace(id) { await wipe([['places', id]]); },
    // ---- how safe it is
    get why() { return why; }, loose: (name, id) => (id ? mem[name].has(id) : NAMES.reduce((a, n) => a + mem[n].size, 0)),
    async space() { const s = navigator.storage || {}, o = { lasting: null, used: null, room: null }; try { if (s.persisted) o.lasting = await s.persisted(); } catch { /* not told */ } try { if (s.estimate) { const e = await s.estimate(); o.used = e.usage; o.room = e.quota; } } catch { /* not told */ } return o; },
    async lasting() { try { return !!(navigator.storage && navigator.storage.persist && await navigator.storage.persist()); } catch { return false; } }, // some browsers ask the person
  };
})();
