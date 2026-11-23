// Export pipeline test with mock XR frame data (T-005 acceptance 3 evidence).
//
// Drives the REAL recorder / mode-state / export / zip code with a scripted
// 10-minute WebXR-shaped session (60 Hz XR frames, 2 Hz capture, shutter
// events incl. 5 rapid toggles and a shutter still closed at export, gain
// changes, tracking loss, IMU 60 Hz, GPS 1 Hz, clock drift 20 ppm).
// Each JPEG contains two coloured markers rendered with WebXR math
// (clip = P * inverse(T_wc) * X); test/validate_export.py re-projects them with
// the contract's conventions.py from the exported poses.csv + intrinsics.json.
//
// Output: test/out/*.zip (+ *.markers.json). Then run: python3 test/validate_export.py

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import jpeg from 'jpeg-js';
import { MemoryStore } from '../src/record/store.js';
import { SessionRecorder } from '../src/record/session-recorder.js';
import { ModeState } from '../src/nav/mode-state.js';
import { prepareExport } from '../src/record/export-session.js';
import { writeSessionZip, ArraySink } from '../src/record/zip-export.js';
import { mockPose, makeProjection, projectWebXR, mockAccel, transformPoint } from '../src/xr/mock-trajectory.js';
import { fitClock } from '../src/record/clock.js';

const here = dirname(fileURLToPath(import.meta.url));
const OUT = join(here, 'out');

const CAM_W = 540;
const CAM_H = 1170;
const RED_CAM = [0.35, 0.55, -2.0]; // camera-space marker positions (m)
const BLUE_CAM = [-0.3, -0.5, -1.5];

function settings(over = {}) {
  return {
    region_id: 'se-malmo',
    area_slug: '',
    scene_code: 'S9',
    method_code: 'M2',
    pseudonym_id: 'p-t005mock01',
    device_id: 's23',
    timezone: 'Europe/Stockholm',
    consent_recorded_utc: '2026-11-28T09:00:00.000Z',
    gps_enabled: true,
    start_point: '',
    ...over,
  };
}

function drawFrame(w, h, markers, seed) {
  const data = Buffer.alloc(w * h * 4);
  for (let j = 0; j < h; j++) {
    for (let i = 0; i < w; i++) {
      const k = (j * w + i) * 4;
      const v = 90 + ((i * 7 + j * 3 + seed * 11) % 60);
      data[k] = v;
      data[k + 1] = v + 10;
      data[k + 2] = v;
      data[k + 3] = 255;
    }
  }
  const disc = (uv, rgb, r = 3.2) => {
    if (!uv) return;
    for (let j = Math.floor(uv[1] - r - 1); j <= Math.ceil(uv[1] + r + 1); j++) {
      for (let i = Math.floor(uv[0] - r - 1); i <= Math.ceil(uv[0] + r + 1); i++) {
        if (i < 0 || j < 0 || i >= w || j >= h) continue;
        if (Math.hypot(i + 0.5 - uv[0], j + 0.5 - uv[1]) <= r) {
          const k = (j * w + i) * 4;
          data[k] = rgb[0];
          data[k + 1] = rgb[1];
          data[k + 2] = rgb[2];
        }
      }
    }
  };
  disc(markers.red, [255, 0, 0]);
  disc(markers.blue, [0, 0, 255]);
  return jpeg.encode({ data, width: w, height: h }, 92).data;
}

/**
 * Simulate one participant session.
 * script: {durS, capScale, shutter:[[tClose,tOpen|null]], scale:[[t,k]], lost:[[a,b]], weak:[[a,b]], gps:fn(t)|null, sizeChangeAt}
 */
async function simulate(name, script, st) {
  const store = new MemoryStore();
  const modeState = new ModeState({ baseMode: 'remote', scale: 3 });
  let simMs = 4200; // page loaded 4.2 s before AR started
  const epochBase = Date.UTC(2026, 11, 6, 12, 58, 3, 117); // 2026-12-06 12:58 UTC (13:58 Malmo)
  const perf = { now: () => simMs, timeOrigin: epochBase };
  const now = () => epochBase + simMs * (1 + 20e-6); // wall clock drifts 20 ppm
  const rec = new SessionRecorder({
    store,
    modeState,
    settings: st,
    capture: { hz: 2, scale: script.capScale ?? 0.2, quality: 0.9 },
    app: { version: '0.1.0+test', build: 'test', runtime: 'node-mock', user_agent: 'node' },
    device: { model: 'Samsung Galaxy S23 (mock)', os_version: '15' },
    simulated: false, // exercise the real-session code path (folder s23); markers make it obviously synthetic
    perf,
    now,
  });
  await rec.start('webxr_local_floor');
  const proj = makeProjection();
  const markers = {};
  const pendingCommits = [];
  const events = [];
  for (const [a, b] of script.shutter) {
    events.push([a, 'close']);
    if (b !== null) events.push([b, 'open']);
  }
  for (const [t, k] of script.scale || []) events.push([t, 'scale', k]);
  events.sort((x, y) => x[0] - y[0]);
  const t0 = simMs / 1000;
  const inRange = (t, list) => (list || []).some(([a, b]) => t >= a && t < b);
  let nextGps = 0;
  let ei = 0;
  for (let n = 0; ; n++) {
    simMs = 4200 + (n * 1000) / 60;
    const t = simMs / 1000;
    const rel = t - t0;
    if (rel > script.durS) break;
    // asynchronous encoder: JPEGs come back one frame later
    while (pendingCommits.length) {
      const [ticket, bytes] = pendingCommits.shift();
      await rec.commitFrame(ticket, bytes);
    }
    while (ei < events.length && events[ei][0] <= rel) {
      const [, type, k] = events[ei++];
      if (type === 'close' && modeState.closeShutter(t)) await rec.onShutterClosed(t);
      if (type === 'open' && modeState.openShutter(t)) await rec.onShutterOpened(t);
      if (type === 'scale') modeState.setScale(k, t);
    }
    const lost = inRange(rel, script.lost);
    const weak = inRange(rel, script.weak);
    const pose = mockPose(rel);
    const camW = script.sizeChangeAt && rel > script.sizeChangeAt ? CAM_H : CAM_W;
    const camH = script.sizeChangeAt && rel > script.sizeChangeAt ? CAM_W : CAM_H;
    const ticket = rec.frame(t, {
      pose: [...pose.position, ...pose.orientation],
      proj,
      camW,
      camH,
      tracking: lost ? 'lost' : weak ? 'weak' : 'normal',
      hasCamera: !lost,
    });
    if (ticket) {
      const red = transformPoint(pose.matrix, RED_CAM);
      const blue = transformPoint(pose.matrix, BLUE_CAM);
      const uvRed = projectWebXR(proj, pose.matrix, red, ticket.w, ticket.h);
      const uvBlue = projectWebXR(proj, pose.matrix, blue, ticket.w, ticket.h);
      markers[ticket.frameId] = { red, blue, uv_red_js: uvRed, uv_blue_js: uvBlue };
      pendingCommits.push([ticket, new Uint8Array(drawFrame(ticket.w, ticket.h, { red: uvRed, blue: uvBlue }, ticket.frameId))]);
    }
    // IMU 60 Hz (gyro in rad/s)
    const a = mockAccel(rel, pose.inPlace);
    rec.imu(t, a[0], a[1], a[2], 0.01, -0.02, 0.03);
    if (script.gps && rel >= nextGps) {
      const g = script.gps(rel);
      rec.gps({ timestamp: now(), coords: { latitude: g[0], longitude: g[1], altitude: 41.3, accuracy: 4.5, altitudeAccuracy: 3, speed: 0, heading: null } });
      nextGps += 1;
    }
    await rec.tick(t);
  }
  while (pendingCommits.length) {
    const [ticket, bytes] = pendingCommits.shift();
    await rec.commitFrame(ticket, bytes);
  }
  const session = await rec.stop('export');
  const frames = await store.listFrameMeta(rec.key);
  const imu = await store.getImuRows(rec.key);
  const prep = prepareExport(session, frames, imu, { allocateSeq: () => ++SEQ });
  return { name, store, rec, session, frames, imu, prep, markers, modeState };
}

async function writeZip(res) {
  const { prep, store, rec } = res;
  const zip = await writeSessionZip(prep, (fid) => store.getFrameImage(rec.key, fid), new ArraySink(), () => {}, new Date(Date.UTC(2026, 11, 6)));
  const path = join(OUT, prep.zipName);
  writeFileSync(path, zip);
  // Sidecar for the validator script (not part of the session).
  const clock = fitClock(res.session.clock_pairs);
  const shutterUtc = res.modeState.closedIntervals(res.session.t_end).map(([a, b]) => [clock.map(a), clock.map(b)]);
  writeFileSync(
    join(OUT, `${prep.zipName}.check.json`),
    JSON.stringify(
      {
        zip: prep.zipName,
        dir: prep.dir,
        hud_saved_frames: res.rec.saved,
        exported_frames: prep.kept.length,
        shutter_utc: shutterUtc,
        markers: res.markers,
        red_cam: RED_CAM,
        blue_cam: BLUE_CAM,
      },
      null,
      1,
    ),
  );
  return { path, bytes: zip.length };
}

let SEQ = 0; // one device, one UTC day: sequence numbers continue across sessions (ADR 3.1)

const malmoGps = (t) => [55.6059 + 1e-6 * t, 13.0007 + 2e-6 * Math.sin(t / 30)];

test('10-minute mock session exports a contract session (zip written for validate.py)', async () => {
  rmSync(OUT, { recursive: true, force: true });
  mkdirSync(OUT, { recursive: true });
  const rapid = [];
  for (let i = 0; i < 5; i++) rapid.push([400 + i * 0.16, 400 + i * 0.16 + 0.08]);
  const res = await simulate(
    'ten-minutes',
    {
      durS: 600,
      shutter: [[120, 135], [300, 302.5], ...rapid, [590, null]],
      scale: [[60, 10], [200, 1], [125, 3]],
      lost: [[250, 252]],
      weak: [[260, 261]],
      gps: malmoGps,
    },
    settings(),
  );
  const { prep, session, rec } = res;
  assert.ok(prep.ok, JSON.stringify(prep.errors));
  // ~2 Hz for ~600 s minus 15 + 2.5 + 0.4 + 10 s shutter and ~3 s tracking problems
  assert.ok(prep.kept.length > 1100 && prep.kept.length < 1160, `frames ${prep.kept.length}`);
  assert.equal(prep.kept.length, rec.saved, 'HUD saved count == exported frames');
  assert.equal(prep.meta.capture.rgb.count, prep.kept.length);
  assert.equal(prep.meta.capture.shutter_closed_intervals.length, 8, '2 + 5 rapid + 1 still closed at export');
  const iv = prep.meta.capture.shutter_closed_intervals;
  for (const f of prep.kept) for (const [a, b] of iv) assert.ok(f.tDevice < a || f.tDevice > b, `frame ${f.frameId} inside shutter`);
  assert.ok(session.clock_pairs.length >= 11, 'start + 9 periodic + shutter + end pairs');
  assert.equal(prep.meta.gps.source, 'browser_geolocation');
  assert.equal(prep.meta.capture.has_imu, true);
  assert.equal(prep.meta.consent.home_zone, true, 'S9 = home room');
  assert.match(prep.sessionId, /^20261206_s23_[0-9]{3}$/);
  const imuText = prep.textFiles.get(`${prep.dir}/imu.csv`);
  assert.ok(imuText.split('\n').length > 30000, 'IMU 60 Hz for ~10 min');
  const { bytes } = await writeZip(res);
  assert.ok(bytes > 100000);
  // gain events recorded (x10 at 60 s, x3 ignored while the shutter was closed at 125 s, x1 at 200 s)
  const scaleEvents = session.mode_events.filter((e) => e.type === 'scale').map((e) => e.value);
  assert.deepEqual(scaleEvents, [10, 1]);
});

test('zz-misc session with a manual start point (no GPS) exports', async () => {
  const res = await simulate(
    'zz-misc',
    { durS: 30, capScale: 0.5, shutter: [[10, 12]], gps: null },
    settings({ region_id: 'zz-misc', area_slug: 'lund', scene_code: 'S11', start_point: '55.7047, 13.1910' }),
  );
  assert.ok(res.prep.ok, JSON.stringify(res.prep.errors));
  assert.equal(res.prep.meta.area_id, 'zz-misc-lund');
  assert.equal(res.prep.meta.gps.source, 'manual_start_point');
  assert.equal(res.prep.meta.environment, 'indoor');
  assert.equal(res.prep.meta.capture.has_imu, true);
  await writeZip(res);
});

test('screen rotation mid-session: frames with another image size are not saved, the rest exports', async () => {
  const res = await simulate('rotation', { durS: 20, shutter: [], sizeChangeAt: 12, gps: malmoGps }, settings({ scene_code: 'S10' }));
  assert.ok(res.prep.ok);
  assert.ok(res.session.stats.skipped.size_change > 400, 'rotated frames skipped at capture time');
  assert.equal(res.rec.saved, res.prep.kept.length, 'HUD count still equals the export');
  assert.ok(res.prep.kept.every((f) => f.tDevice - res.session.t_start < 12.1));
  await writeZip(res);
});

test('preflight refuses what the validator would reject', async () => {
  const noLoc = await simulate('zz-noloc', { durS: 5, shutter: [], gps: null }, settings({ region_id: 'zz-misc', area_slug: 'home' }));
  assert.equal(noLoc.prep.ok, false);
  assert.ok(noLoc.prep.errors.some((e) => e.includes('위치')));
  const far = await simulate('far', { durS: 5, shutter: [], gps: () => [39.77, 3.02] }, settings({ region_id: 'se-malmo' }));
  assert.equal(far.prep.ok, false, 'Mallorca GPS in a se-malmo session');
  assert.ok(far.prep.errors.some((e) => e.includes('zz-misc')));
  const badId = await simulate('badid', { durS: 5, shutter: [], gps: malmoGps }, settings({ pseudonym_id: 'Kim' }));
  assert.equal(badId.prep.ok, false);
  const allClosed = await simulate('closed', { durS: 5, shutter: [[0, null]], gps: malmoGps }, settings());
  assert.equal(allClosed.prep.ok, false, 'shutter closed the whole time -> 0 frames');
  assert.equal(allClosed.frames.length, 0);
});

test('a frame stored with a timestamp inside a closed interval never reaches the export', async () => {
  const res = await simulate('inject', { durS: 10, shutter: [[4, 6]], gps: malmoGps }, settings());
  const key = res.rec.key;
  const f0 = res.frames[0];
  // Simulate a race the recorder already guards against: a late write inside the interval.
  await res.store.putFrame(key, { ...f0, frameId: 9999, tDevice: res.session.t_start + 5 }, new Uint8Array([1, 2, 3]));
  const frames = await res.store.listFrameMeta(key);
  const prep = prepareExport(res.session, frames, [], { allocateSeq: () => 2 });
  assert.ok(prep.ok);
  assert.ok(!prep.kept.some((f) => f.frameId === 9999));
  assert.equal(prep.meta.extensions.t005.capture.dropped_at_export.shutter, 1);
});
