// Records on this device: IndexedDB, or memory when the browser does not allow it (private window, some file:// pages).
(() => {
  'use strict';
  const DB = 'patchwork-live-draft', mem = new Map();
  let db = null, ok = null;
  const open = () => ok || (ok = new Promise((done) => {
    const no = () => { db = null; done(false); }, timer = setTimeout(no, 2500);
    try { const r = indexedDB.open(DB, 1); r.onupgradeneeded = () => r.result.createObjectStore('records', { keyPath: 'id' }); r.onsuccess = () => { clearTimeout(timer); db = r.result; done(true); }; r.onerror = r.onblocked = () => { clearTimeout(timer); no(); }; } catch { clearTimeout(timer); no(); }
  }));
  const run = (mode, f) => new Promise((yes, no) => { try { const t = db.transaction('records', mode), r = f(t.objectStore('records')); t.oncomplete = () => yes(r.result); t.onerror = t.onabort = () => no(t.error); } catch (e) { no(e); } });
  window.LiveStore = {
    async put(rec) { if (await open()) try { await run('readwrite', (s) => s.put(rec)); mem.delete(rec.id); return true; } catch { /* full or refused */ } mem.set(rec.id, rec); return false; },
    async all() { let a = []; if (await open()) try { a = await run('readonly', (s) => s.getAll()); } catch { a = []; } return [...a, ...mem.values()].sort((x, y) => y.at - x.at); },
    async del(id) { mem.delete(id); if (await open()) try { await run('readwrite', (s) => s.delete(id)); } catch { /* gone anyway */ } },
    async kept() { return open(); },
  };
})();
