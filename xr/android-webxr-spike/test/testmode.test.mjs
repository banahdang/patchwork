import test from 'node:test';
import assert from 'node:assert/strict';
import { FpsAcc, angDiff, yawFromForward, median } from '../src/testmode/stats.js';
import { fitStepThreshold, countSteps } from '../src/testmode/calibrate.js';
import { SafeStorage, TestStore, STATE_KEY, REPORT_SCHEMA } from '../src/testmode/persist.js';
import { SCENARIOS, SCENARIO_IDS, DAY_PLAN, SAFETY } from '../src/testmode/scenarios.js';

const byId = (id) => SCENARIOS.find((s) => s.id === id);
const failIds = (r) => r.checks.filter((c) => c.status === 'fail' || c.pass === false).map((c) => c.id);

test('FpsAcc: mean and 1% low', () => {
  const a = new FpsAcc();
  let t = 0;
  for (let i = 0; i < 1000; i++) { a.frame(t); t += i % 50 === 49 ? 50 : 16.6667; }
  const s = a.summary();
  assert.ok(s.mean_fps > 55 && s.mean_fps < 62, `mean ${s.mean_fps}`);
  assert.ok(s.low1_fps < 25, `low1 ${s.low1_fps}`);
  assert.ok(s.max_gap_ms >= 49);
  const p = new FpsAcc();
  p.frame(0); p.frame(20000); p.frame(20016);
  assert.equal(p.summary().frames, 1, 'pauses above 10 s are ignored');
});

test('angle helpers', () => {
  assert.ok(Math.abs(angDiff(3.1, -3.1) - (3.1 - -3.1 - 2 * Math.PI)) < 1e-9);
  assert.equal(yawFromForward(0, 0), null);
  assert.ok(Math.abs(yawFromForward(0, -1)) < 1e-9, 'looking along -z is yaw 0');
  assert.ok(yawFromForward(-1, 0) > 0, 'left turn is positive');
  assert.equal(median([3, 1, 2]), 2);
});

// in-place stepping signal: amplitude A m/s^2 at 1.7 Hz, gravity on y
function steps(n, amp, hz = 1.7, fs = 60) {
  const out = [];
  const T = n / hz + 1;
  for (let i = 0; i < T * fs; i++) {
    const t = i / fs;
    const ph = 2 * Math.PI * hz * t;
    out.push([t, 0.2 * Math.sin(ph / 2), 9.81 + amp * Math.max(0, Math.sin(ph)) ** 2 * 2 - amp, 0.3 * Math.sin(ph)]);
  }
  return out;
}

test('calibrate: finds a threshold that reproduces the real step count', () => {
  const s = steps(20, 2.0);
  const r = fitStepThreshold(s, 20);
  assert.equal(r.ok, true, r.reason);
  assert.ok(r.peakMin >= 0.3 && r.peakMin <= 3);
  const c = countSteps(s, { peakMin: r.peakMin });
  assert.ok(Math.abs(c - 20) <= 2, `count ${c}`);
});

test('calibrate: refuses nonsense input', () => {
  assert.equal(fitStepThreshold(steps(20, 2), 2).ok, false);
  assert.equal(fitStepThreshold([[0, 0, 9.8, 0]], 20).ok, false);
  const flat = [];
  for (let i = 0; i < 600; i++) flat.push([i / 60, 0, 9.81, 0]);
  assert.equal(fitStepThreshold(flat, 20).ok, false, 'a motionless phone cannot give 20 steps');
});

test('SafeStorage keeps working when localStorage throws', () => {
  const bad = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('quota'); }, removeItem() { throw new Error('x'); } };
  const s = new SafeStorage(bad);
  assert.equal(s.set('k', 'v'), false);
  assert.equal(s.get('k'), 'v', 'memory fallback');
  assert.equal(s.ok, false);
  s.remove('k');
  assert.equal(s.get('k'), null);
});

function mem() {
  const m = new Map();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: (k) => m.delete(k) };
}

test('TestStore: persists across reloads, leftover draft becomes an ABORT run, calibration survives reset', () => {
  const backend = mem();
  let st = new TestStore(new SafeStorage(backend));
  st.addRun({ run_id: 'a', scenario: 'ST-06', verdict: 'PASS', started_utc: '2026-12-01T10:00:00Z', ended_utc: '2026-12-01T10:20:00Z', simulated: false, answers: { comfort1: 4 } });
  st.setCalibration({ peakMin: 0.8 });
  st.setDraft({ id: 'ST-08', started_utc: '2026-12-01T11:00:00Z' });
  st.save();
  st = new TestStore(new SafeStorage(backend));
  assert.equal(st.runsOf('ST-06').length, 1);
  const aborted = st.runsOf('ST-08');
  assert.equal(aborted.length, 1);
  assert.equal(aborted[0].verdict, 'ABORT');
  st.reset();
  assert.equal(st.state.runs.length, 0);
  assert.equal(st.getCalibration().peakMin, 0.8);
});

test('TestStore: 3-distinct-day counter ignores simulated runs and runs without a comfort answer', () => {
  const st = new TestStore(new SafeStorage(mem()));
  const run = (day, extra = {}) => ({ run_id: day + JSON.stringify(extra), scenario: 'ST-06', verdict: 'PASS', started_utc: `2026-12-${day}T12:00:00Z`, ended_utc: `2026-12-${day}T12:20:00Z`, simulated: false, answers: { comfort1: 4 }, ...extra });
  st.addRun(run('01'));
  st.addRun(run('01', { run_id: 'dup' }));
  st.addRun(run('02', { simulated: true }));
  st.addRun(run('03', { answers: {} }));
  assert.equal(st.summary(0).acceptance4_runs_on_distinct_days, 1);
  st.addRun(run('04'));
  st.addRun(run('05'));
  assert.equal(st.summary(0).acceptance4_runs_on_distinct_days, 3);
  const rep = st.buildReport({ build: 'x', device: { model: 'SM-S911' } });
  assert.equal(rep.schema, REPORT_SCHEMA);
  assert.equal(rep.device.model, 'SM-S911');
  assert.equal(rep.simulated, true);
  assert.ok(STATE_KEY.startsWith('pw.'));
});

test('scenario table: ST-01..ST-10 present, unique, every question referenced exists, safety text', () => {
  for (let i = 1; i <= 10; i++) assert.ok(SCENARIO_IDS.includes(`ST-${String(i).padStart(2, '0')}`));
  assert.equal(new Set(SCENARIO_IDS).size, SCENARIO_IDS.length);
  for (const s of SCENARIOS) {
    assert.ok(s.phases.length > 0, s.id);
    assert.equal(new Set(s.phases.map((p) => p.id)).size, s.phases.length, `${s.id} phase ids unique`);
    for (const q of s.questions) assert.ok(s.qs[q], `${s.id} question ${q}`);
    for (const p of s.phases) {
      assert.ok(['timer', 'button', 'wait', 'span', 'event', 'ask'].includes(p.kind), `${s.id}/${p.id} kind`);
      for (const q of p.ask || []) assert.ok(s.qs[q], `${s.id}/${p.id} asks ${q}`);
    }
  }
  assert.ok(/계단/.test(SAFETY) && /차도/.test(SAFETY));
  assert.deepEqual(DAY_PLAN.flatMap((d) => d.ids).filter((id) => !SCENARIO_IDS.includes(id)), []);
});

const baseCtx = (over = {}) => ({ run_fps: { mean_fps: 60, low1_fps: 55 }, env: { cap_hz: 2 }, events: { freezes: 0, banner: {}, scale: [], event_log: [] }, measures: { start_s: 1.2 }, answers: { orient: 'upright', jump: 'no' }, phases: { minute: { d_saved: 120 } }, ...over });

test('ST-01 criteria: good run passes, slow fps / lost tracking / flipped image fail', () => {
  const st = byId('ST-01');
  assert.deepEqual(failIds(st.evaluate(baseCtx())), []);
  assert.ok(failIds(st.evaluate(baseCtx({ run_fps: { mean_fps: 22, low1_fps: 10 } }))).includes('fps_mean'));
  assert.ok(failIds(st.evaluate(baseCtx({ phases: { minute: { d_saved: 120 }, see: { d_lost: 2 } } }))).includes('tracking_lost'));
  assert.ok(failIds(st.evaluate(baseCtx({ answers: { orient: 'flipped', jump: 'no' } }))).includes('orient'));
  assert.ok(failIds(st.evaluate(baseCtx({ measures: { start_s: 7 } }))).includes('start'));
});

test('ST-07 criteria: frames saved while the shutter was closed fail', () => {
  const st = byId('ST-07');
  const good = { A: 10, B: 10, C: 30, close_latency_s: 0.02, mode_at_close: 'seated', after_open: { mode: 'remote', scale: 3 }, final: { mode: 'remote', scale: 3, shutterClosed: false }, audit: { in_intervals: 0, total: 40, imu_in_intervals: 0, imu_total: 900, gps_in_intervals: 0, gps_total: 12 } };
  const ctx = (m, ans = {}) => ({ measures: m, answers: { seat_rot: 'yes', seat_walk: 'no', seat_glide: 'yes', ...ans }, events: { scale: [{ to_gain: 0, excess_jump_m: 0 }, { from_gain: 0, shutter_closed: false, excess_jump_m: 0 }], freezes: 0, banner: {}, event_log: [] }, phases: {} });
  assert.deepEqual(failIds(st.evaluate(ctx(good))), []);
  assert.ok(failIds(st.evaluate(ctx({ ...good, B: 14 }))).includes('A_eq_B'));
  assert.ok(failIds(st.evaluate(ctx({ ...good, audit: { in_intervals: 3, total: 40 } }))).includes('audit'));
  assert.ok(failIds(st.evaluate(ctx(good, { seat_walk: 'yes' }))).includes('seat_walk'));
});

test('ST-07 (QA M4/M6): IMU or GPS rows inside the closed shutter fail; 0 samples is "cannot judge", never PASS', () => {
  const st = byId('ST-07');
  const au = { in_intervals: 0, total: 40, imu_in_intervals: 0, imu_total: 900, gps_in_intervals: 0, gps_total: 12 };
  const good = { A: 10, B: 10, C: 30, close_latency_s: 0.02, mode_at_close: 'seated', after_open: { mode: 'remote', scale: 3 }, final: { mode: 'remote', scale: 3, shutterClosed: false }, audit: au };
  const ctx = (m) => ({ measures: m, answers: { seat_rot: 'yes', seat_walk: 'no', seat_glide: 'yes' }, events: { scale: [{ to_gain: 0, excess_jump_m: 0 }, { from_gain: 0, shutter_closed: false, excess_jump_m: 0 }], freezes: 0, banner: {}, event_log: [] }, phases: {} });
  const get = (r, id) => r.checks.find((c) => c.id === id);
  assert.ok(failIds(st.evaluate(ctx({ ...good, audit: { ...au, imu_in_intervals: 12 } }))).includes('audit_imu'));
  assert.ok(failIds(st.evaluate(ctx({ ...good, audit: { ...au, gps_in_intervals: 1 } }))).includes('audit_gps'));
  // no IMU / GPS samples at all: the check is 'info' (cannot judge) and says so - not a pass
  const none = st.evaluate(ctx({ ...good, audit: { ...au, imu_total: 0, imu_in_intervals: 0, gps_total: 0, gps_in_intervals: 0 } }));
  assert.equal(get(none, 'audit_imu').status, 'info');
  assert.equal(get(none, 'audit_gps').status, 'info');
  assert.match(get(none, 'audit_imu').human, /판정|다시/);
  // zero stored frames: the frame audit has nothing to judge -> FAIL, not PASS
  assert.ok(failIds(st.evaluate(ctx({ ...good, audit: { ...au, total: 0 } }))).includes('audit'));
  // audit missing entirely
  assert.ok(failIds(st.evaluate(ctx({ ...good, audit: undefined }))).includes('audit'));
});

test('ST-09 criteria: export event with the zip name', () => {
  const st = byId('ST-09');
  const ev = { name: 'export_done', ok: true, zipName: 'a.zip', bytes: 2e7, frames: 1000, seconds: 3, sessionKey: 'k', dropped: { shutter: 0, imu_shutter: 0, gps_shutter: 0, size_change: 0 } };
  const ctx = (e) => ({ events: { event_log: [e], scale: [], freezes: 0, banner: {} }, measures: { hud_saved: 998, prev_st08: { session_key: 'k' } }, answers: { file_saved: 'yes' }, phases: {} });
  assert.deepEqual(failIds(st.evaluate(ctx(ev))), []);
  assert.ok(failIds(st.evaluate(ctx({ ...ev, frames: 700 }))).includes('frames'));
  assert.ok(failIds(st.evaluate(ctx({ name: 'export_done', ok: false, errors: ['x'] }))).includes('export_ok'));
});

test('ST-09 (QA M4): anything the export dropped because of the shutter FAILs the run; a missing count is not a pass', () => {
  const st = byId('ST-09');
  const base = { name: 'export_done', ok: true, zipName: 'a.zip', bytes: 2e7, frames: 1000, seconds: 3, sessionKey: 'k' };
  const ctx = (e) => ({ events: { event_log: [e], scale: [], freezes: 0, banner: {} }, measures: { hud_saved: 998, prev_st08: { session_key: 'k' } }, answers: { file_saved: 'yes' }, phases: {} });
  const z = { shutter: 0, imu_shutter: 0, gps_shutter: 0 };
  assert.deepEqual(failIds(st.evaluate(ctx({ ...base, dropped: z }))), []);
  for (const k of ['shutter', 'imu_shutter', 'gps_shutter']) assert.ok(failIds(st.evaluate(ctx({ ...base, dropped: { ...z, [k]: 1 } }))).includes('no_leak'), k);
  assert.ok(failIds(st.evaluate(ctx(base))).includes('no_leak'), 'no count at all');
  assert.ok(failIds(st.evaluate(ctx({ ...base, dropped: { shutter: 0 } }))).includes('no_leak'), 'a count that is missing is not zero');
  assert.ok(failIds(st.evaluate(ctx({ ...base, dropped: { shutter: null, imu_shutter: 0, gps_shutter: 0 } }))).includes('no_leak'));
});

test('ST-05 (QA M7): stop lag is limited to 1 s and a missing measurement fails', () => {
  const st = byId('ST-05');
  const ctx = (lag) => ({ measures: { motion_status: 'ok' }, answers: { actual1: 20, actual4: 20 }, calibration: { ok: true, peakMin: 0.5, lo: 0.4, hi: 0.6, default_count: 0, actual: 20 }, phases: { walk1: { d_detected: 20 }, settle1: { d_detected: 0, lag_s: lag }, walk4: { d_detected: 20, align: 0.95 }, settle4: { d_detected: 0 }, still5: { d_detected: 0 }, shake: { d_detected: 0 }, twist: { d_detected: 0 } } });
  assert.ok(!failIds(st.evaluate(ctx(0.7))).includes('stop_lag'));
  assert.ok(!failIds(st.evaluate(ctx(1.0))).includes('stop_lag'));
  assert.ok(failIds(st.evaluate(ctx(1.2))).includes('stop_lag'), '1.2 s passed under the old 1.5 s limit');
  assert.ok(failIds(st.evaluate(ctx(1.5))).includes('stop_lag'));
  assert.ok(failIds(st.evaluate(ctx(99))).includes('stop_lag'));
  assert.ok(failIds(st.evaluate(ctx(null))).includes('stop_lag'), 'no step was reported: nothing to measure');
  assert.ok(failIds(st.evaluate(ctx(undefined))).includes('stop_lag'));
});

// ---- engine: the stop lag starts at the DETECTOR's last step, not at the participant's tap ----
import { TestEngine } from '../src/testmode/engine.js';

async function lagRun({ steps, motionEndAfter, neverEnds = false }) {
  const lagScenario = {
    id: 'ST-LAG', title: 'lag', phases: [
      { id: 'walk1', kind: 'timer', seconds: 6, trackStepLag: true },
      { id: 'settle1', kind: 'timer', seconds: 3, trackStepLag: true, lagFromLastStep: true },
    ],
    questions: [], qs: {},
    evaluate: (ctx) => ({ checks: [{ id: 'lag', label: 'lag', value: ctx.phases.settle1.lag_s, status: 'pass' }] }),
  };
  const store = new TestStore(new SafeStorage(mem()));
  const eng = new TestEngine({ host: { env: () => ({}) }, scenarios: [lagScenario], store, simulated: true });
  eng.start('ST-LAG');
  eng.begin();
  const T0 = 10;
  let lastStepT = 9.0; // a step from before the scenario (e.g. the calibration walk): must be ignored
  let last = null;
  for (let i = 0; i <= 11 * 60; i++) {
    const rel = i / 60;
    for (const st of steps) if (Math.abs(rel - st) < 1 / 120) { lastStepT = T0 + st; last = st; }
    const moving = neverEnds || (last !== null && rel < last + motionEndAfter);
    eng.onFrame(T0 + rel, { t: T0 + rel, fwd: { x: 0, z: -1 }, real: { x: 0, z: 0 }, virt: { x: 0, z: 0 }, gain: 3, scale: 3, saved: 0, realDist: 0, virtDist: 0, detected: 0, moved: 0, trackTime: { normal: 0, weak: 0, lost: 0 }, trackCounts: { weak: 0, lost: 0 }, pendingStep: moving ? 1 : 0, virtSpeed: moving ? 1 : 0, lastStepT, shutterClosed: false, banner: null, heapMb: null });
    if (eng.status === 'finishing' || eng.status === 'result') break;
  }
  for (let k = 0; k < 20 && !eng.lastResult; k++) await new Promise((r) => setTimeout(r, 0));
  return eng.lastResult;
}

test('engine stop lag = (motion end) - (last step the detector reported); a late tap does not hide it; old steps are ignored', async () => {
  const r = await lagRun({ steps: [1.0, 3.5, 5.2], motionEndAfter: 0.6 });
  const lag = r.checks[0].value;
  assert.ok(Math.abs(lag - 0.6) < 0.05, `lag ${lag}`);
  const slow = await lagRun({ steps: [1.0, 5.2], motionEndAfter: 1.4 });
  assert.ok(slow.checks[0].value > 1.3, `lag ${slow.checks[0].value} (the old tap-based measure would have read ~0)`);
});

test('engine stop lag: no detected step -> null (no evidence); motion that never ends -> 99', async () => {
  const none = await lagRun({ steps: [], motionEndAfter: 0.5 });
  assert.equal(none.checks[0].value, null);
  const never = await lagRun({ steps: [1.0, 2.0], motionEndAfter: 0.5, neverEnds: true });
  assert.equal(never.checks[0].value, 99);
});
