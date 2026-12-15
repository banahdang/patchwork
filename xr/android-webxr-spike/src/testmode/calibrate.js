// Per-device step threshold calibration (T-012). The participant walks in place
// for 20 steps (plus 5 s of standing still) and enters the real step count. The
// recorded acceleration is replayed through the same StepDetector with a grid of
// peak thresholds; the threshold range that reproduces the real count (+-10 %)
// is found and its log-midpoint is stored for this device.
//
// Why: public walking data (real walking) differs from in-place stepping, so the
// default threshold is only a starting point (see tools/step_eval).

import { StepDetector, STEP_DEFAULTS } from '../nav/step-detector.js';

export const CAL_GRID = (() => {
  const g = [];
  for (let v = 0.3; v <= 3.01; v += 0.1) g.push(Math.round(v * 100) / 100);
  return g;
})();

export function countSteps(samples, opts = {}) {
  const d = new StepDetector(opts);
  for (const [t, ax, ay, az] of samples) d.push(t, ax, ay, az);
  return d.count;
}

/**
 * @param samples [[t_s, ax, ay, az], ...] raw accelerationIncludingGravity (walk + still)
 * @param actual  real number of steps the participant took
 * @returns {{ok, peakMin, lo, hi, actual, counts, default_count, reason?}}
 */
export function fitStepThreshold(samples, actual, { tol = 0.1, base = {} } = {}) {
  const out = { ok: false, actual, peakMin: null, lo: null, hi: null, counts: [], default_count: null, n_samples: samples.length };
  if (!Number.isFinite(actual) || actual < 5) return { ...out, reason: 'actual step count too small' };
  if (samples.length < 100) return { ...out, reason: 'too few acceleration samples (motion sensor blocked?)' };
  out.default_count = countSteps(samples, base);
  const lo = Math.floor(actual * (1 - tol));
  const hi = Math.ceil(actual * (1 + tol));
  const ok = [];
  for (const pm of CAL_GRID) {
    const c = countSteps(samples, { ...base, peakMin: pm });
    out.counts.push([pm, c]);
    if (c >= lo && c <= hi) ok.push(pm);
  }
  if (!ok.length) return { ...out, reason: `no threshold in ${CAL_GRID[0]}..${CAL_GRID[CAL_GRID.length - 1]} gives ${lo}..${hi} steps` };
  // longest contiguous run of feasible grid values
  let best = [ok[0], ok[0]];
  let cur = [ok[0], ok[0]];
  for (let i = 1; i < ok.length; i++) {
    if (Math.abs(ok[i] - ok[i - 1] - 0.1) < 1e-6) cur[1] = ok[i];
    else cur = [ok[i], ok[i]];
    if (cur[1] - cur[0] > best[1] - best[0]) best = [...cur];
  }
  out.lo = best[0];
  out.hi = best[1];
  out.peakMin = Math.round(Math.sqrt(best[0] * best[1]) * 100) / 100;
  out.ok = true;
  return out;
}

export const DEFAULT_PEAK_MIN = STEP_DEFAULTS.peakMin;
