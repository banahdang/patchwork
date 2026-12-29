// Records on this device: IndexedDB, or memory when the browser does not allow it (private window, some file:// pages).
(() => {
  'use strict';
  const DB = 'patchwork-live-draft', mem = new Map(), memFiles = new Map();
  let db = null, ok = null;
  const open = () => ok || (ok = new Promise((done) => {
    const no = () => { db = null; done(false); }, timer = setTimeout(no, 2500);
    try { const r = indexedDB.open(DB, 2); r.onupgradeneeded = () => { for (const n of ['records', 'files']) if (!r.result.objectStoreNames.contains(n)) r.result.createObjectStore(n, { keyPath: 'id' }); }; r.onsuccess = () => { clearTimeout(timer); db = r.result; db.onversionchange = () => db.close(); done(true); }; r.onerror = r.onblocked = () => { clearTimeout(timer); no(); }; } catch { clearTimeout(timer); no(); }
  }));
  const run = (mode, f, name = 'records') => new Promise((yes, no) => { try { const t = db.transaction(name, mode), r = f(t.objectStore(name)); t.oncomplete = () => yes(r.result); t.onerror = t.onabort = () => no(t.error); } catch (e) { no(e); } });
  window.LiveStore = {
    async put(rec) { if (await open()) try { await run('readwrite', (s) => s.put(rec)); mem.delete(rec.id); return true; } catch { /* full or refused */ } mem.set(rec.id, rec); return false; },
    async all() { let a = []; if (await open()) try { a = await run('readonly', (s) => s.getAll()); } catch { a = []; } return [...a, ...mem.values()].sort((x, y) => y.at - x.at); },
    async del(id) { mem.delete(id); memFiles.delete(id); if (await open()) try { await run('readwrite', (s) => s.delete(id)); await run('readwrite', (s) => s.delete(id), 'files'); } catch { /* gone anyway */ } },
    async putFiles(id, files) { if (await open()) try { await run('readwrite', (s) => s.put({ id, files }), 'files'); return true; } catch { /* full or refused */ } memFiles.set(id, files); return false; },
    async files(id) { if (memFiles.has(id)) return memFiles.get(id); if (await open()) try { const x = await run('readonly', (s) => s.get(id), 'files'); return x ? x.files : null; } catch { /* gone */ } return null; },
    async kept() { return open(); },
  };
})();
