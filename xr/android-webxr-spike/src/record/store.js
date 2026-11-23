// On-device storage for sessions (T-005 feature 4: frames + poses stay on the
// phone until the participant exports; there is no upload code at all).
//
// IndexedDB 'patchwork-t005' (used by the main thread AND the capture worker):
//   sessions : {key, ...session record}                (keyPath 'key')
//   frames   : {s, id, tDevice, pose, proj, camW, camH, w, h, bytes}  (keyPath ['s','id'])
//   images   : {s, id, blob}                           (keyPath ['s','id'])
//   imu      : {s, i, data: Float64Array (rows of 7)}  (keyPath ['s','i'])
// MemoryStore has the same interface (Node tests, IndexedDB unavailable).

const DB_NAME = 'patchwork-t005';
const DB_VERSION = 1;
const MAX_ID = Number.MAX_SAFE_INTEGER;

function req(r) {
  return new Promise((resolve, reject) => {
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

function done(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('transaction aborted'));
  });
}

async function toBytes(img) {
  if (!img) return null;
  if (img instanceof Uint8Array) return img;
  if (img instanceof ArrayBuffer) return new Uint8Array(img);
  if (typeof img.arrayBuffer === 'function') return new Uint8Array(await img.arrayBuffer());
  throw new Error('unsupported image type');
}

export class IdbStore {
  constructor(idb = globalThis.indexedDB) {
    this.idb = idb;
    this.db = null;
    this.kind = 'indexeddb';
  }

  async open() {
    if (this.db) return this;
    const r = this.idb.open(DB_NAME, DB_VERSION);
    r.onupgradeneeded = () => {
      const db = r.result;
      if (!db.objectStoreNames.contains('sessions')) db.createObjectStore('sessions', { keyPath: 'key' });
      if (!db.objectStoreNames.contains('frames')) db.createObjectStore('frames', { keyPath: ['s', 'id'] });
      if (!db.objectStoreNames.contains('images')) db.createObjectStore('images', { keyPath: ['s', 'id'] });
      if (!db.objectStoreNames.contains('imu')) db.createObjectStore('imu', { keyPath: ['s', 'i'] });
    };
    this.db = await req(r);
    return this;
  }

  async putSession(rec) {
    const tx = this.db.transaction('sessions', 'readwrite');
    tx.objectStore('sessions').put(structuredClone(rec));
    await done(tx);
  }

  async getSession(key) {
    return req(this.db.transaction('sessions').objectStore('sessions').get(key));
  }

  async listSessions() {
    const all = await req(this.db.transaction('sessions').objectStore('sessions').getAll());
    return all.sort((a, b) => (a.created_utc < b.created_utc ? 1 : -1));
  }

  async putFrame(s, meta, image) {
    const tx = this.db.transaction(['frames', 'images'], 'readwrite');
    tx.objectStore('frames').put({ ...meta, s, id: meta.frameId });
    tx.objectStore('images').put({ s, id: meta.frameId, blob: image });
    await done(tx);
  }

  async listFrameMeta(s) {
    const range = IDBKeyRange.bound([s, 0], [s, MAX_ID]);
    const rows = await req(this.db.transaction('frames').objectStore('frames').getAll(range));
    return rows.map(({ s: _s, id: _id, ...m }) => m);
  }

  async countFrames(s) {
    return req(this.db.transaction('frames').objectStore('frames').count(IDBKeyRange.bound([s, 0], [s, MAX_ID])));
  }

  async getFrameImage(s, frameId) {
    const row = await req(this.db.transaction('images').objectStore('images').get([s, frameId]));
    return toBytes(row && row.blob);
  }

  async deleteFramesWhere(s, pred) {
    const metas = await this.listFrameMeta(s);
    const doomed = metas.filter(pred).map((m) => m.frameId);
    if (!doomed.length) return 0;
    const tx = this.db.transaction(['frames', 'images'], 'readwrite');
    for (const id of doomed) {
      tx.objectStore('frames').delete([s, id]);
      tx.objectStore('images').delete([s, id]);
    }
    await done(tx);
    return doomed.length;
  }

  async putImuChunk(s, i, data) {
    const tx = this.db.transaction('imu', 'readwrite');
    tx.objectStore('imu').put({ s, i, data });
    await done(tx);
  }

  async getImuRows(s) {
    const range = IDBKeyRange.bound([s, 0], [s, MAX_ID]);
    const chunks = await req(this.db.transaction('imu').objectStore('imu').getAll(range));
    const rows = [];
    for (const c of chunks.sort((a, b) => a.i - b.i)) {
      const d = c.data;
      for (let k = 0; k + 7 <= d.length; k += 7) rows.push(Array.from(d.subarray(k, k + 7)));
    }
    return rows;
  }

  async deleteSession(s) {
    const range = IDBKeyRange.bound([s, 0], [s, MAX_ID]);
    const tx = this.db.transaction(['sessions', 'frames', 'images', 'imu'], 'readwrite');
    tx.objectStore('sessions').delete(s);
    tx.objectStore('frames').delete(range);
    tx.objectStore('images').delete(range);
    tx.objectStore('imu').delete(range);
    await done(tx);
  }
}

export class MemoryStore {
  constructor() {
    this.kind = 'memory';
    this.sessions = new Map();
    this.frames = new Map(); // s -> Map(id -> meta)
    this.images = new Map(); // s -> Map(id -> image)
    this.imu = new Map(); // s -> Map(i -> Float64Array)
  }
  async open() {
    return this;
  }
  async putSession(rec) {
    this.sessions.set(rec.key, structuredClone(rec));
  }
  async getSession(key) {
    const r = this.sessions.get(key);
    return r ? structuredClone(r) : undefined;
  }
  async listSessions() {
    return [...this.sessions.values()].map((r) => structuredClone(r)).sort((a, b) => (a.created_utc < b.created_utc ? 1 : -1));
  }
  _m(map, s) {
    if (!map.has(s)) map.set(s, new Map());
    return map.get(s);
  }
  async putFrame(s, meta, image) {
    this._m(this.frames, s).set(meta.frameId, { ...meta });
    this._m(this.images, s).set(meta.frameId, image);
  }
  async listFrameMeta(s) {
    return [...this._m(this.frames, s).values()].sort((a, b) => a.frameId - b.frameId).map((m) => ({ ...m }));
  }
  async countFrames(s) {
    return this._m(this.frames, s).size;
  }
  async getFrameImage(s, frameId) {
    return toBytes(this._m(this.images, s).get(frameId));
  }
  async deleteFramesWhere(s, pred) {
    let n = 0;
    for (const [id, m] of this._m(this.frames, s)) {
      if (pred(m)) {
        this._m(this.frames, s).delete(id);
        this._m(this.images, s).delete(id);
        n += 1;
      }
    }
    return n;
  }
  async putImuChunk(s, i, data) {
    this._m(this.imu, s).set(i, data);
  }
  async getImuRows(s) {
    const rows = [];
    const chunks = [...this._m(this.imu, s).entries()].sort((a, b) => a[0] - b[0]);
    for (const [, d] of chunks) for (let k = 0; k + 7 <= d.length; k += 7) rows.push(Array.from(d.subarray(k, k + 7)));
    return rows;
  }
  async deleteSession(s) {
    this.sessions.delete(s);
    this.frames.delete(s);
    this.images.delete(s);
    this.imu.delete(s);
  }
}

/** Open IndexedDB, falling back to memory (data then lives only until reload). */
export async function openStore() {
  try {
    if (!globalThis.indexedDB) throw new Error('no indexedDB');
    return await new IdbStore().open();
  } catch (e) {
    console.warn('IndexedDB unavailable, using memory store', e);
    return new MemoryStore();
  }
}
