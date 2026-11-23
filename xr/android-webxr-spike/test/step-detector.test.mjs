// Synthetic-signal tests for the in-place step detector v0. The pass bands
// follow QA ST-05 (provisional): 20 real steps -> 16..24 detected, shaking or
// torso twisting -> at most 2 false steps per 10 s, motion stops within 1 s.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { StepDetector } from '../src/nav/step-detector.js';

const G = 9.81;
const HZ = 60;

// Deterministic noise.
function rng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32 - 0.5;
  };
}

/** Phone held upright in portrait: gravity along +y of the device body frame. */
function run(det, seconds, fn, t0 = 0, seed = 1) {
  const r = rng(seed);
  let steps = 0;
  const stepTimes = [];
  for (let i = 0; i < seconds * HZ; i++) {
    const t = t0 + i / HZ;
    const [x, y, z] = fn(t - t0);
    const n = det.push(t, x + 0.15 * r(), y + 0.15 * r(), z + 0.15 * r());
    if (n) {
      steps += n;
      stepTimes.push(t);
    }
  }
  return { steps, stepTimes, tEnd: t0 + seconds };
}

const still = () => [0, G, 0.8];
// Walking in place: each step is a vertical bounce, ~1.8 steps/s.
const walkInPlace = (cadence = 1.8, amp = 2.2) => (t) => {
  const ph = 2 * Math.PI * cadence * t;
  const bounce = amp * Math.max(0, Math.sin(ph)) ** 2 * 2 - amp * 0.5;
  return [0.3 * Math.sin(ph / 2), G + bounce, 0.8 + 0.4 * Math.sin(ph)];
};

test('20 steps in place are detected within +/-20%', () => {
  for (const cadence of [1.5, 1.8, 2.2]) {
    const det = new StepDetector();
    run(det, 2, still);
    const seconds = 20 / cadence;
    const { steps } = run(det, seconds, walkInPlace(cadence), 2);
    assert.ok(steps >= 16 && steps <= 24, `cadence ${cadence}: ${steps} steps`);
  }
});

test('shaking the phone by hand gives at most 2 false steps in 10 s', () => {
  for (const f of [3, 5, 8]) {
    const det = new StepDetector();
    run(det, 2, still);
    const shake = (t) => [6 * Math.sin(2 * Math.PI * f * t), G + 0.8 * Math.sin(2 * Math.PI * f * t + 1), 0.8 + 3 * Math.cos(2 * Math.PI * f * t)];
    const { steps } = run(det, 10, shake, 2, 7);
    assert.ok(steps <= 2, `${f} Hz shake: ${steps} false steps`);
  }
});

test('twisting the torso (no stepping) gives at most 2 false steps in 10 s', () => {
  const det = new StepDetector();
  run(det, 2, still);
  const twist = (t) => {
    const a = 0.9 * Math.sin(2 * Math.PI * 0.6 * t);
    return [G * 0 + 2.5 * Math.sin(2 * Math.PI * 0.6 * t), G * Math.cos(a * 0.1), 0.8 + 2.0 * Math.cos(2 * Math.PI * 0.6 * t)];
  };
  const { steps } = run(det, 10, twist, 2, 3);
  assert.ok(steps <= 2, `${steps} false steps`);
});

test('standing still gives no steps; steps stop when walking stops', () => {
  const det = new StepDetector();
  assert.equal(run(det, 10, still).steps, 0);
  const walk = run(det, 6, walkInPlace(1.8), 10);
  assert.ok(walk.steps > 5);
  const after = run(det, 5, still, walk.tEnd, 9);
  assert.equal(after.steps, 0, 'no step after the person stops');
  const last = walk.stepTimes[walk.stepTimes.length - 1];
  assert.ok(walk.tEnd - last < 1.0, 'last step is reported less than 1 s before stopping');
});

test('a single bump (knock) is not a step', () => {
  const det = new StepDetector();
  run(det, 2, still);
  const bump = (t) => (t > 1 && t < 1.12 ? [0, G + 4, 0.8] : still());
  assert.equal(run(det, 4, bump, 2).steps, 0);
});

test('non-finite samples are ignored', () => {
  const det = new StepDetector();
  assert.equal(det.push(0, NaN, 1, 2), 0);
  assert.equal(det.push(0.1, null, 1, 2), 0);
});
