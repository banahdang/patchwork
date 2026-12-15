import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { TrackingMonitor } from '../src/xr/tracking-state.js';
import { FpsMeter } from '../src/ui/perf.js';
import { fitClock, isoUtcMs, takeClockPair, isoFloorMs, isoCeilMs } from '../src/record/clock.js';
import { parseConfig } from '../src/config.js';
import { REGIONS, SCENES, METHODS, SCHEMA_VERSION, POSES_HEADER, IMU_HEADER, GPS_HEADER, POSE_CONVENTION } from '../src/record/contract.js';
import { webxrIntrinsics, normalizeQuat, fmt, selectFrames } from '../src/record/export-session.js';

const here = dirname(fileURLToPath(import.meta.url));
const CONTRACTS = join(here, '..', '..', '..', 'contracts');

test('tracking: lost / weak (emulated, reset, jump) / normal', () => {
  const m = new TrackingMonitor();
  assert.equal(m.update(0, null), 'lost');
  assert.equal(m.update(0.016, { x: 0, y: 1.4, z: 0, emulated: false }), 'normal');
  assert.equal(m.update(0.033, { x: 0, y: 1.4, z: 0, emulated: true }), 'weak');
  assert.equal(m.update(0.05, { x: 0, y: 1.4, z: 0, emulated: false }), 'normal');
  m.onReset(0.06);
  assert.equal(m.update(0.07, { x: 0, y: 1.4, z: 0, emulated: false }), 'weak');
  assert.equal(m.update(2.2, { x: 0, y: 1.4, z: 0, emulated: false }), 'normal');
  assert.equal(m.update(2.216, { x: 1.5, y: 1.4, z: 0, emulated: false }), 'weak', '1.5 m in 16 ms is a jump');
  assert.equal(m.update(2.3, null), 'lost');
  assert.equal(m.counts.lost, 1);
  assert.equal(m.counts.reset, 1);
  assert.equal(m.counts.jump, 1);
});

test('fps meter: 60 Hz with a few long frames', () => {
  const f = new FpsMeter();
  let t = 0;
  for (let i = 0; i < 600; i++) {
    t += i % 100 === 50 ? 50 : 1000 / 60;
    f.frame(t);
  }
  assert.ok(Math.abs(f.fps1s - 60) < 3, `fps1s ${f.fps1s}`);
  assert.ok(f.low1 < 30, `1% low ${f.low1}`);
  const s = f.summary();
  assert.ok(s.mean_fps > 50 && s.mean_fps < 60);
  assert.ok(s.p50_fps > 55);
});

test('clock: fit matches the validator definition and rounding keeps frames inside', () => {
  const t0 = 411.9;
  const u0 = Date.UTC(2026, 11, 6, 13, 2, 10, 250) / 1000;
  const pairs = [
    { t_device: t0, utc: isoUtcMs(u0) },
    { t_device: t0 + 600, utc: isoUtcMs(u0 + 600.0002) },
  ];
  const c = fitClock(pairs);
  assert.ok(Math.abs(c.scale - 1) < 1e-6);
  assert.ok(Math.abs(c.map(t0 + 300) - (u0 + 300.0001)) < 1e-3);
  assert.ok(Date.parse(isoFloorMs(u0 + 0.0005)) <= (u0 + 0.0005) * 1000);
  assert.ok(Date.parse(isoCeilMs(u0 + 0.0005)) >= (u0 + 0.0005) * 1000);
  const p = takeClockPair('x', { now: () => 1500 }, () => 1.7e12);
  assert.equal(p.t_device, 1.5);
  assert.equal(p.utc, new Date(1.7e12).toISOString());
});

test('config: clamps and defaults', () => {
  const c = parseConfig('?n=5000000&scale=7&cap_hz=0&mock=1&auto=1&bg=weird');
  assert.equal(c.n, 1000000);
  assert.equal(c.scale, 3);
  assert.equal(c.cap_hz, 0.2);
  assert.equal(c.mock, true);
  assert.equal(c.auto, true);
  assert.equal(c.bg, 'sky');
  assert.equal(parseConfig('?auto=1').auto, false, 'auto only with mock');
});

test('intrinsics from a WebXR projection matrix and quaternion normalisation', () => {
  const p = [2.777777778, 0, 0, 0, 0, 1.5625, 0, 0, -0.022222222, -0.015625, -1.00020002, -1, 0, 0, -0.200020002, 0];
  const k = webxrIntrinsics(p, 36, 64);
  assert.ok(Math.abs(k.fx - 50) < 1e-6 && Math.abs(k.fy - 50) < 1e-6);
  assert.ok(Math.abs(k.cx - 18.4) < 1e-6 && Math.abs(k.cy - 31.5) < 1e-6);
  const q = normalizeQuat([0, 0, 0.6, -0.8]);
  assert.deepEqual(q.map((v) => Math.round(v * 1e9) / 1e9), [0, 0, -0.6, 0.8]);
  assert.equal(fmt(-0.0000001, 6), '0');
  assert.equal(fmt(1e-7, 9), '0.0000001');
  assert.equal(fmt(12.5, 6), '12.5');
});

test('selectFrames drops shutter, size-change and non-increasing frames', () => {
  const mk = (id, t, w = 10, h = 20) => ({ frameId: id, tDevice: t, w, h, pose: [0, 0, 0, 0, 0, 0, 1] });
  const { kept, dropped } = selectFrames([mk(0, 1), mk(1, 2), mk(2, 3), mk(3, 3), mk(4, 4, 20, 10), mk(5, 5)], [[1.9, 2.1]]);
  assert.deepEqual(kept.map((f) => f.frameId), [0, 2, 5]);
  assert.deepEqual(dropped, { shutter: 1, size_change: 1, non_increasing: 1, bad_pose: 0 });
});

test('contract constants are in sync with contracts/*.json (T-001)', () => {
  const regions = JSON.parse(readFileSync(join(CONTRACTS, 'regions.json'), 'utf8')).regions;
  assert.deepEqual(
    REGIONS.map((r) => [r.id, r.center, r.radius_km, r.error_km, r.timezone]),
    regions.map((r) => [r.id, r.center, r.radius_km, r.error_km, r.timezone]),
  );
  const schema = JSON.parse(readFileSync(join(CONTRACTS, 'session.schema.json'), 'utf8'));
  assert.deepEqual(SCENES.map((s) => s[0]), schema.properties.scene_code.enum);
  assert.deepEqual(METHODS.map((s) => s[0]), schema.properties.method_code.enum);
  const files = JSON.parse(readFileSync(join(CONTRACTS, 'session.files.json'), 'utf8'));
  // The contract moved on (T-001b: 1.2.x); the validator accepts any 1.x with minor <= its own, so the spike's emitted
  // version only has to be the same major and not newer than the contract.
  const [fa, fb] = files.version.split('.').map(Number);
  const [sa, sb] = SCHEMA_VERSION.split('.').map(Number);
  assert.equal(sa, fa, 'same major version');
  assert.ok(sb <= fb, `spike schema ${SCHEMA_VERSION} must not be newer than contract ${files.version}`);
  assert.equal(files.entries['poses.csv'].header.join(','), POSES_HEADER);
  assert.equal(files.entries['imu.csv'].header.join(','), IMU_HEADER);
  assert.equal(files.entries['gps.csv'].header.join(','), GPS_HEADER);
  const pc = schema.properties.pose_convention.properties;
  for (const [k, v] of Object.entries(POSE_CONVENTION)) assert.equal(pc[k].const, v, k);
});

import { nearestAhead, DepthProximity } from '../src/xr/depth-proximity.js';
import { generateStreet } from '../src/scene/procedural-scene.js';

test('depth proximity: robust nearest distance and warning edge', () => {
  assert.equal(nearestAhead(() => NaN), null, 'no data');
  const wall = nearestAhead((x) => (x < 0.4 ? 0.45 : 2.0));
  assert.ok(wall > 0.4 && wall < 0.5, `nearest ${wall}`);
  const d = new DepthProximity({ requested: true, nearM: 0.6 });
  d.onSession({ enabledFeatures: ['depth-sensing'], depthUsage: 'cpu-optimized', depthDataFormat: 'luminance-alpha' });
  assert.equal(d.status, 'active');
  const frame = { getDepthInformation: () => ({ getDepthInMeters: () => 0.5 }) };
  for (let i = 0; i < 3; i++) d.update(frame, {});
  assert.equal(d.warning, true);
  assert.equal(d.warnings, 1);
  const off = new DepthProximity({ requested: true, nearM: 0.6 });
  off.onSession({ enabledFeatures: ['camera-access'] });
  assert.equal(off.status, 'unsupported', 'optional feature not granted -> session continues without depth');
});

test('procedural street emits exactly n splats, deterministic for a seed', () => {
  for (const n of [1000, 50000]) {
    const pts = [];
    const s = generateStreet(n, 7, (i, x, y, z) => pts.push(i));
    assert.equal(s.count, n);
    assert.equal(pts.length, n);
    assert.equal(pts[n - 1], n - 1);
  }
  const a = [];
  const b = [];
  generateStreet(2000, 3, (i, x, y, z) => a.push(x + y + z));
  generateStreet(2000, 3, (i, x, y, z) => b.push(x + y + z));
  assert.deepEqual(a, b);
});
