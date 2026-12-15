// T-012 QA round 1 (M4): IMU and GPS get the same shutter rule as camera frames, and whatever the
// export had to throw away is COUNTED (meta + report) so the self-check can fail on it.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MemoryStore } from '../src/record/store.js';
import { SessionRecorder } from '../src/record/session-recorder.js';
import { ModeState } from '../src/nav/mode-state.js';
import { prepareExport } from '../src/record/export-session.js';

const EPOCH = Date.UTC(2026, 11, 6, 12, 0, 0);
function settings() {
  return { region_id: 'se-malmo', area_slug: '', scene_code: 'S9', method_code: 'M2', pseudonym_id: 'p-t012test01', device_id: 's23', timezone: 'Europe/Stockholm', consent_recorded_utc: '2026-11-28T09:00:00.000Z', gps_enabled: true, start_point: '' };
}

/** 0..10 s: frames at 2 Hz, IMU at 100 Hz, GPS at 1 Hz; the shutter is closed 4..7 s. Hooks let a test sabotage the recorder. */
async function session({ fault = false, leakImu = false, leakGps = false } = {}) {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let ms = 20000;
  const perf = { now: () => ms, timeOrigin: EPOCH - 20000 };
  const now = () => EPOCH + (ms - 20000);
  const rec = new SessionRecorder({ store, modeState, settings: settings(), capture: { hz: 2, scale: 0.2, quality: 0.9 }, app: { version: 't', build: 't' }, device: { model: 'test' }, simulated: true, perf, now });
  if (fault) modeState.faultIgnoreShutter = true;
  // QA defect A: a recorder that stores IMU / GPS whatever the shutter says
  if (leakImu) rec.imu = function (t, ...v) { this.imuBuf.push(t, ...v); };
  if (leakGps) rec.gps = function (fix) { const c = fix.coords; this.session.gps_fixes.push({ t_utc: fix.timestamp / 1000, lat: c.latitude, lon: c.longitude, alt: null, h_acc: 4, v_acc: null, speed: null, heading: null }); };
  await rec.start('webxr_local_floor');
  const proj = new Array(16).fill(0); proj[0] = 1.2; proj[5] = 2.6; proj[10] = -1; proj[11] = -1; proj[14] = -0.02;
  let closed = false, opened = false;
  for (let k = 0; k <= 1000; k++) {
    ms = 20000 + k * 10;
    const t = ms / 1000;
    const rel = k / 100;
    if (!closed && rel >= 4) { closed = true; modeState.closeShutter(t); await rec.onShutterClosed(t); }
    if (!opened && rel >= 7) { opened = true; modeState.openShutter(t); await rec.onShutterOpened(t); }
    if (k % 50 === 0) {
      const tk = rec.frame(t, { pose: [0, 1.4, 0, 0, 0, 0, 1], proj, camW: 540, camH: 1170, tracking: 'normal', hasCamera: true });
      if (tk) await rec.commitFrame(tk, new Uint8Array([1, 2, 3]));
    }
    rec.imu(t, 0, 9.81, 0.8, 0, 0, 0);
    if (k % 100 === 0) rec.gps({ timestamp: now(), coords: { latitude: 55.6059, longitude: 13.0007, altitude: 40, accuracy: 4, altitudeAccuracy: 3, speed: 0, heading: null } });
    await rec.tick(t);
  }
  const s = await rec.stop('end');
  const frames = await store.listFrameMeta(rec.key);
  const imu = await store.getImuRows(rec.key);
  const prep = prepareExport(s, frames, imu, { allocateSeq: () => 1 });
  return { rec, s, frames, imu, prep, store };
}

test('normal recorder: nothing from the closed interval reaches the store, the blocks are counted, nothing is dropped at export', async () => {
  const r = await session();
  assert.equal(r.prep.ok, true, r.prep.errors.join(';'));
  const sk = r.s.stats.skipped;
  assert.ok(sk.imu_shutter >= 290 && sk.imu_shutter <= 310, `blocked IMU ${sk.imu_shutter}`);
  assert.equal(sk.gps_shutter, 4, 'GPS fixes at 4, 5, 6 and 7 s (interval end is inclusive) were refused');
  assert.equal(r.imu.filter((x) => x[0] >= 24.0 && x[0] <= 27.0).length, 0, 'store holds no IMU row inside 4..7 s');
  const d = r.prep.meta.extensions.t005.capture.dropped_at_export;
  assert.deepEqual([d.shutter, d.imu_shutter, d.gps_shutter], [0, 0, 0]);
  assert.equal(r.prep.meta.extensions.t005.capture.recorder_leak, false);
  assert.equal(r.prep.warnings.filter((w) => /기록기 결함/.test(w)).length, 0);
});

test('QA defect A: a recorder that stores IMU during the closed shutter -> export counts it, warns, marks recorder_leak', async () => {
  const r = await session({ leakImu: true });
  const d = r.prep.meta.extensions.t005.capture.dropped_at_export;
  assert.ok(d.imu_shutter >= 290, `dropped IMU rows ${d.imu_shutter}`);
  assert.equal(d.gps_shutter, 0);
  assert.equal(r.prep.meta.extensions.t005.capture.recorder_leak, true);
  assert.ok(r.prep.warnings.some((w) => /기록기 결함 가능성/.test(w) && /IMU/.test(w)));
  const csv = r.prep.textFiles.get(`${r.prep.dir}/imu.csv`);
  assert.ok(csv, 'the exported file itself is still clean');
  const t = csv.split('\n').slice(1).filter(Boolean).map((l) => Number(l.split(',')[0]));
  assert.equal(t.filter((x) => x >= 24.0 && x <= 27.0).length, 0);
});

test('a recorder that stores GPS fixes during the closed shutter -> counted as gps_shutter', async () => {
  const r = await session({ leakGps: true });
  const d = r.prep.meta.extensions.t005.capture.dropped_at_export;
  assert.equal(d.gps_shutter, 4);
  assert.equal(r.prep.meta.extensions.t005.capture.recorder_leak, true);
});

test('?fault=shutter_save style defect (the shutter gate is off) leaks frames, IMU and GPS and all three are counted', async () => {
  const r = await session({ fault: true });
  const d = r.prep.meta.extensions.t005.capture.dropped_at_export;
  assert.ok(d.shutter >= 5 && d.imu_shutter >= 290 && d.gps_shutter === 4, JSON.stringify(d));
  assert.equal(r.prep.meta.extensions.t005.capture.recorder_leak, true);
});

test('samples stamped at/after the tap that arrive before the close handler runs are removed again and counted', async () => {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let ms = 20000;
  const rec = new SessionRecorder({ store, modeState, settings: settings(), capture: { hz: 2, scale: 0.2, quality: 0.9 }, app: {}, device: {}, simulated: true, perf: { now: () => ms, timeOrigin: EPOCH - 20000 }, now: () => EPOCH + (ms - 20000) });
  await rec.start('webxr_local_floor');
  for (let i = 0; i < 20; i++) rec.imu(24.9 + i * 0.01, 0, 9.8, 0.8, 0, 0, 0); // 24.90 .. 25.09
  ms = 25000;
  modeState.closeShutter(25.0);
  await rec.onShutterClosed(25.0);
  assert.equal(rec.imuBuf.length / 7, 10, 'rows stamped before the tap stay');
  assert.equal(rec.session.stats.skipped.imu_deleted_after_close, 10);
});

test('frame discards are told apart: refused before the store vs deleted after it', async () => {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let ms = 20000;
  const rec = new SessionRecorder({ store, modeState, settings: settings(), capture: { hz: 2, scale: 0.2, quality: 0.9 }, app: {}, device: {}, simulated: true, perf: { now: () => ms, timeOrigin: EPOCH - 20000 }, now: () => EPOCH + (ms - 20000) });
  await rec.start('webxr_local_floor');
  const proj = new Array(16).fill(0); proj[0] = 1; proj[5] = 2;
  const a = rec.frame(24.0, { pose: [0, 1, 0, 0, 0, 0, 1], proj, camW: 100, camH: 200, tracking: 'normal', hasCamera: true });
  await rec.commitFrame(a, new Uint8Array([1]));
  const b = rec.frame(24.6, { pose: [0, 1, 0, 0, 0, 0, 1], proj, camW: 100, camH: 200, tracking: 'normal', hasCamera: true }); // encoding while the shutter closes
  modeState.closeShutter(24.5);
  await rec.onShutterClosed(24.5);
  await rec.commitFrame(b, new Uint8Array([1])); // comes back late, stamped inside the closed interval
  const sk = rec.session.stats.skipped;
  assert.equal(sk.discarded_before_store, 1);
  assert.equal(sk.deleted_after_store, 0, 'frame a (24.0) is before the close and stays');
  assert.equal(sk.discarded_after_close, sk.discarded_before_store + sk.deleted_after_store);
});

test('rounding: a sample 4e-13 s before the tap is stored or blocked consistently with the 6-decimal interval written to meta', async () => {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let ms = 20000;
  const rec = new SessionRecorder({ store, modeState, settings: settings(), capture: { hz: 2, scale: 0.2, quality: 0.9 }, app: {}, device: {}, simulated: true, perf: { now: () => ms, timeOrigin: EPOCH - 20000 }, now: () => EPOCH + (ms - 20000) });
  await rec.start('webxr_local_floor');
  const tapT = 36.52693333333335; // QA / sim case: the frame time and the sample time differ by float noise
  rec.imu(36.5269, 0, 9.8, 0.8, 0, 0, 0); // clearly before
  rec.imu(36.526933333332984, 0, 9.8, 0.8, 0, 0, 0); // before the raw tap, but at/after the declared (rounded) start 36.526933
  modeState.closeShutter(tapT);
  await rec.onShutterClosed(tapT);
  assert.equal(rec.imuBuf.length / 7, 1, 'only the clearly-earlier row is kept');
  assert.equal(rec.session.stats.skipped.imu_deleted_after_close, 1);
  rec.imu(36.55, 0, 9.8, 0.8, 0, 0, 0);
  assert.equal(rec.session.stats.skipped.imu_shutter, 1, 'while closed everything is refused');
  modeState.openShutter(36.79359999999);
  const [a, b] = modeState.intervals[0];
  assert.equal(a, 36.526933);
  assert.ok(b >= 36.79359999999 && Math.abs(b * 1e6 - Math.round(b * 1e6)) < 1e-6, `end rounded up to 6 decimals: ${b}`);
});

test('a row of an already flushed chunk that is stamped at/after the tap is removed from the store too', async () => {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let ms = 20000;
  const rec = new SessionRecorder({ store, modeState, settings: settings(), capture: { hz: 2, scale: 0.2, quality: 0.9 }, app: {}, device: {}, simulated: true, perf: { now: () => ms, timeOrigin: EPOCH - 20000 }, now: () => EPOCH + (ms - 20000) });
  await rec.start('webxr_local_floor');
  for (let i = 0; i < 10; i++) rec.imu(30 + i * 0.01, 0, 9.8, 0.8, 0, 0, 0); // 30.00 .. 30.09
  await rec.flushImu(); // a chunk boundary right before the tap
  modeState.closeShutter(30.05);
  await rec.onShutterClosed(30.05);
  const rows = await store.getImuRows(rec.key);
  assert.equal(rows.length, 5, 'rows 30.05 .. 30.09 are gone (>= the tap)');
  assert.ok(rows.every((r) => r[0] < 30.05));
  assert.equal(rec.session.stats.skipped.imu_deleted_after_close, 5);
});
