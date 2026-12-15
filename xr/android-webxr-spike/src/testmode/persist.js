// Test progress + test_report.json (T-012). Stored on the device in localStorage so
// the participant can spread the scenarios over several days. Every storage access
// is wrapped in try/catch (private mode, quota, blocked storage): the test then
// continues in memory only and says so.

export const STATE_KEY = 'pw.t012.state';
export const CAL_KEY = 'pw.t012.stepcal';
export const REPORT_SCHEMA = 'patchwork-spike-test-report/1';

function uuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return 'rep-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

/** localStorage with a memory fallback. */
export class SafeStorage {
  constructor(backend) {
    this.backend = backend; // object with getItem/setItem/removeItem or null
    this.mem = new Map();
    this.ok = Boolean(backend);
    this.lastError = null;
  }

  static fromWindow() {
    try {
      const ls = globalThis.localStorage;
      const k = '__pw_probe__';
      ls.setItem(k, '1');
      ls.removeItem(k);
      return new SafeStorage(ls);
    } catch (e) {
      const s = new SafeStorage(null);
      s.lastError = String(e?.message || e);
      return s;
    }
  }

  get(key) {
    try {
      if (this.backend) return this.backend.getItem(key);
    } catch (e) {
      this.ok = false;
      this.lastError = String(e?.message || e);
    }
    return this.mem.get(key) ?? null;
  }

  set(key, value) {
    try {
      if (this.backend) {
        this.backend.setItem(key, value);
        return true;
      }
    } catch (e) {
      this.ok = false;
      this.lastError = String(e?.message || e);
    }
    this.mem.set(key, value);
    return false;
  }

  remove(key) {
    try {
      this.backend?.removeItem(key);
    } catch (e) {
      this.lastError = String(e?.message || e);
    }
    this.mem.delete(key);
  }
}

export class TestStore {
  constructor(storage, { nowIso = () => new Date().toISOString() } = {}) {
    this.storage = storage;
    this.nowIso = nowIso;
    this.state = this._fresh();
    this.load();
  }

  _fresh() {
    return { version: 1, report_id: uuid(), created_utc: this.nowIso(), updated_utc: null, runs: [], sessions: [], calibration: null, draft: null };
  }

  get persistent() {
    return this.storage.ok;
  }

  load() {
    const raw = this.storage.get(STATE_KEY);
    if (!raw) return;
    try {
      const s = JSON.parse(raw);
      if (s && s.version === 1 && Array.isArray(s.runs)) this.state = { ...this._fresh(), ...s };
    } catch {
      /* corrupt state: start fresh, keep the broken text under another key for debugging */
      this.storage.set(STATE_KEY + '.broken', raw);
    }
    if (this.state.draft) {
      // the page was closed in the middle of a scenario
      this.state.runs.push({
        run_id: uuid(),
        scenario: this.state.draft.id,
        title: '',
        verdict: 'ABORT',
        started_utc: this.state.draft.started_utc,
        ended_utc: this.nowIso(),
        simulated: Boolean(this.state.draft.simulated),
        checks: [{ id: 'interrupted', label: '시험 도중 화면이 닫힘 (중단 처리)', value: null, status: 'info' }],
        measures: {},
        phases: {},
        answers: {},
      });
      this.state.draft = null;
      this.save();
    }
  }

  save() {
    this.state.updated_utc = this.nowIso();
    return this.storage.set(STATE_KEY, JSON.stringify(this.state));
  }

  setDraft(d) {
    this.state.draft = d;
    this.save();
  }

  clearDraft() {
    this.state.draft = null;
  }

  addRun(rec) {
    this.state.runs.push(rec);
    this.state.draft = null;
    this.save();
  }

  addSession(info) {
    const i = this.state.sessions.findIndex((s) => s.session_key === info.session_key);
    if (i >= 0) this.state.sessions[i] = { ...this.state.sessions[i], ...info };
    else this.state.sessions.push(info);
    this.save();
  }

  runsOf(id) {
    return this.state.runs.filter((r) => r.scenario === id);
  }

  lastRun(id) {
    const r = this.runsOf(id);
    return r.length ? r[r.length - 1] : null;
  }

  setCalibration(c) {
    this.state.calibration = c;
    this.storage.set(CAL_KEY, JSON.stringify(c));
    this.save();
  }

  getCalibration() {
    try {
      const raw = this.storage.get(CAL_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  }

  reset() {
    const keep = this.getCalibration();
    this.state = this._fresh();
    this.storage.remove(STATE_KEY);
    if (keep) this.storage.set(CAL_KEY, JSON.stringify(keep));
    this.save();
  }

  /** Per-scenario status + acceptance-4 counter (ST-06 on different days). */
  summary(tzOffsetMin = 0) {
    const out = { scenarios: {}, st06_days: [] };
    for (const r of this.state.runs) {
      const s = (out.scenarios[r.scenario] ||= { runs: 0, last: null, last_utc: null, pass: 0, fail: 0, skip: 0, abort: 0 });
      s.runs += 1;
      s.last = r.verdict;
      s.last_utc = r.ended_utc;
      const key = { PASS: 'pass', FAIL: 'fail', SKIP: 'skip', ABORT: 'abort' }[r.verdict];
      if (key) s[key] += 1;
    }
    const days = new Set();
    for (const r of this.runsOf('ST-06')) {
      if (r.verdict !== 'PASS' && r.verdict !== 'FAIL') continue;
      if (r.answers?.comfort1 === undefined) continue; // finished far enough to give comfort answers
      if (r.simulated) continue;
      const t = new Date(r.started_utc).getTime() - tzOffsetMin * 60000;
      days.add(new Date(t).toISOString().slice(0, 10));
    }
    out.st06_days = [...days].sort();
    out.acceptance4_runs_on_distinct_days = out.st06_days.length;
    return out;
  }

  buildReport(env) {
    const tz = env?.tz_offset_min ?? 0;
    return {
      schema: REPORT_SCHEMA,
      report_id: this.state.report_id,
      created_utc: this.state.created_utc,
      exported_utc: this.nowIso(),
      tz_offset_min: tz, // minutes (Date.getTimezoneOffset): the day boundary used for the R16 count
      build: env?.build ?? null,
      app_version: env?.app_version ?? null,
      simulated: this.state.runs.some((r) => r.simulated),
      persistent_storage: this.persistent,
      device: env?.device ?? null,
      page: env?.page ?? null,
      settings: env?.settings ?? null,
      step_calibration: this.getCalibration(),
      sessions: this.state.sessions,
      summary: this.summary(tz),
      runs: this.state.runs,
      notes: [
        'This file is written by the in-app test mode (T-012). Measurements are taken by the app itself.',
        'simulated=true means the data came from the mock XR source (no real phone): not a device result.',
        'Pair it with the exported session zip(s) and run test/check_export.py.',
      ],
    };
  }
}
