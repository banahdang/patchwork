import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Locomotion } from '../src/nav/locomotion.js';
import { ModeState } from '../src/nav/mode-state.js';

const FWD = { x: 0, y: 0, z: -1 };
const close = (a, b, eps = 1e-9) => Math.abs(a - b) <= eps;

function walk(loco, from, to, steps, dt = 1 / 60, fwd = FWD) {
  let out;
  for (let i = 1; i <= steps; i++) {
    const u = i / steps;
    out = loco.update({ x: from.x + (to.x - from.x) * u, y: 1.45, z: from.z + (to.z - from.z) * u }, fwd, dt);
  }
  return out;
}

test('gain x1/x3/x10: 1 m of real walking moves 1/3/10 m in the twin', () => {
  for (const g of [1, 3, 10]) {
    const loco = new Locomotion({ gain: g });
    loco.update({ x: 0.2, y: 1.45, z: 0.1 }, FWD, 1 / 60);
    const r = walk(loco, { x: 0.2, z: 0.1 }, { x: 0.2, z: -0.9 }, 60);
    assert.ok(close(r.virt.z, -g, 1e-9), `gain ${g}: virt.z=${r.virt.z}`);
    assert.ok(close(r.virt.x, 0, 1e-9));
    assert.equal(r.virt.y, 1.45, 'eye height is never scaled');
  }
});

test('switching the gain does not move the virtual camera (rebase), later motion is scaled', () => {
  const loco = new Locomotion({ gain: 1 });
  loco.update({ x: 0, y: 1.45, z: 0 }, FWD, 1 / 60);
  let r = walk(loco, { x: 0, z: 0 }, { x: 0, z: -0.5 }, 30);
  const before = { ...r.virt };
  for (const g of [3, 10, 1, 10]) {
    loco.setGain(g);
    r = loco.update({ x: 0, y: 1.45, z: -0.5 }, FWD, 1 / 60); // same real pose
    assert.ok(close(r.virt.x, before.x) && close(r.virt.z, before.z), `jump after switching to x${g}`);
  }
  loco.setGain(10);
  r = walk(loco, { x: 0, z: -0.5 }, { x: 0, z: -0.6 }, 10);
  assert.ok(close(r.virt.z, before.z - 1.0, 1e-9), `0.1 m real at x10 = 1 m virtual, got ${r.virt.z - before.z}`);
});

test('rotation stays 1:1: the world offset is a pure translation, independent of heading', () => {
  const loco = new Locomotion({ gain: 10 });
  const real = { x: 0.3, y: 1.4, z: -0.2 };
  loco.update(real, FWD, 1 / 60);
  for (let deg = 0; deg <= 720; deg += 15) {
    const a = (deg * Math.PI) / 180;
    const r = loco.update(real, { x: Math.sin(a), y: 0, z: -Math.cos(a) }, 1 / 60);
    // Turning in place never moves the virtual camera (no yaw-induced drift).
    assert.ok(close(r.virt.x, 0) && close(r.virt.z, 0), `turning moved the camera at ${deg} deg`);
    assert.equal(r.offset.y, 0);
  }
});

test('seated mode (gain 0) ignores real translation; leaving it restores the previous gain without a jump', () => {
  const ms = new ModeState({ scale: 3 });
  const loco = new Locomotion({ gain: ms.effectiveGain });
  loco.update({ x: 0, y: 1.45, z: 0 }, FWD, 1 / 60);
  let r = walk(loco, { x: 0, z: 0 }, { x: 0, z: -1 }, 30);
  assert.ok(close(r.virt.z, -3));
  ms.closeShutter(10);
  loco.setGain(ms.effectiveGain);
  assert.equal(ms.mode, 'seated');
  r = walk(loco, { x: 0, z: -1 }, { x: 0.5, z: -2 }, 30);
  assert.ok(close(r.virt.z, -3) && close(r.virt.x, 0), 'seated: real steps must not move the twin');
  ms.openShutter(20);
  loco.setGain(ms.effectiveGain);
  assert.equal(ms.mode, 'remote');
  assert.equal(ms.scale, 3);
  r = loco.update({ x: 0.5, y: 1.45, z: -2 }, FWD, 1 / 60);
  assert.ok(close(r.virt.z, -3) && close(r.virt.x, 0), 'no jump when the shutter opens');
  r = walk(loco, { x: 0.5, z: -2 }, { x: 0.5, z: -3 }, 30);
  assert.ok(close(r.virt.z, -6), 'x3 again after reopening');
});

test('in-place steps advance along the horizontal heading and stop within 1 s', () => {
  const loco = new Locomotion({ gain: 3, stepLen: 0.7 });
  const real = { x: 0, y: 1.45, z: 0 };
  const heading = { x: 1, y: -0.3, z: 0 }; // looking right and slightly down
  loco.update(real, heading, 1 / 60);
  let r;
  // 5 steps at 2 steps/s, then stand still for 1 s.
  for (let i = 0; i < 150; i++) {
    if (i % 30 === 0) loco.addStep(3);
    r = loco.update(real, heading, 1 / 60);
  }
  for (let i = 0; i < 60; i++) r = loco.update(real, heading, 1 / 60);
  assert.ok(close(r.virt.x, 5 * 0.7 * 3, 1e-6), `advance ${r.virt.x}`);
  assert.ok(close(r.virt.z, 0, 1e-9));
  assert.equal(loco.pendingStep, 0, 'queued distance fully consumed within 1 s after the last step');
  // A burst of queued steps is capped so motion still ends within 1 s.
  for (let i = 0; i < 10; i++) loco.addStep(3);
  for (let i = 0; i < 60; i++) loco.update(real, heading, 1 / 60);
  assert.equal(loco.pendingStep, 0);
});

test('heading falls back to the previous one when looking straight down', () => {
  const loco = new Locomotion({ gain: 1 });
  loco.update({ x: 0, y: 1.45, z: 0 }, { x: 0, y: 0, z: -1 }, 1 / 60);
  loco.addStep(1);
  let r;
  for (let i = 0; i < 60; i++) r = loco.update({ x: 0, y: 1.45, z: 0 }, { x: 0.01, y: -1, z: 0 }, 1 / 60);
  assert.ok(close(r.virt.z, -0.7, 1e-6) && close(r.virt.x, 0, 1e-6));
});

test('seated glide toward a gaze target stops at the target', () => {
  const loco = new Locomotion({ gain: 0 });
  const real = { x: 0, y: 1.45, z: 0 };
  loco.update(real, FWD, 1 / 60);
  loco.glideTarget = { x: 2, z: -2 };
  loco.glideSpeed = 1.4;
  let r;
  for (let i = 0; i < 240; i++) r = loco.update(real, FWD, 1 / 60);
  assert.ok(Math.hypot(r.virt.x - 2, r.virt.z + 2) < 0.06, `ended at ${r.virt.x},${r.virt.z}`);
  assert.equal(loco.glideSpeed, 0);
});

test('odometer: real vs virtual distance at x3', () => {
  const loco = new Locomotion({ gain: 3 });
  loco.update({ x: 0, y: 1.45, z: 0 }, FWD, 1 / 60);
  walk(loco, { x: 0, z: 0 }, { x: 0, z: -1 }, 60);
  assert.ok(close(loco.realDistance, 1, 1e-9) && close(loco.virtDistance, 3, 1e-9));
});
