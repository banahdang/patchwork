#!/usr/bin/env node
// Small-amplitude sensitivity of the in-place step detector (T-012, QA round 1 finding 6.2).
//
// Question: does a given parameter set still count 20 steps of a gentle in-place march, and
// if not, does the 20-step calibration (src/testmode/calibrate.js) bring it back?
//
// Synthetic signal (the same shape as test/step-detector.test.mjs): vertical bounce of
// amplitude A (m/s^2, peak of the bounce term) at a cadence, 2 s of standing before and 5 s
// after, sensor noise +-0.075. Deterministic. "Counts" = 16..24 detected for 20 real steps
// (the QA band of ST-05). After calibration the SAME 20-step walk is used to fit peakMin
// and a second, independent walk (other noise seed) is counted with the fitted value.
//
//   node tools/step_sensitivity.mjs [--json out.json]

import { writeFileSync } from 'node:fs';
import { STEP_DEFAULTS } from '../src/nav/step-detector.js';
import { fitStepThreshold, countSteps } from '../src/testmode/calibrate.js';

const G = 9.81;
const rng = (seed) => { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 2 ** 32 - 0.5; }; };

export function marchSignal(amp, cadence, seed = 3, n = 20) {
  const r = rng(seed);
  const fs = 60;
  const out = [];
  for (let i = 0; i < 2 * fs; i++) out.push([i / fs, 0.15 * r(), G + 0.15 * r(), 0.8 + 0.15 * r()]);
  const T = n / cadence;
  for (let i = 0; i < T * fs; i++) {
    const tt = i / fs;
    const ph = 2 * Math.PI * cadence * tt;
    const b = amp * Math.max(0, Math.sin(ph)) ** 2 * 2 - amp / 2;
    out.push([2 + tt, 0.3 * Math.sin(ph / 2) + 0.15 * r(), G + b + 0.15 * r(), 0.8 + 0.4 * Math.sin(ph) + 0.15 * r()]);
  }
  for (let i = 0; i < 5 * fs; i++) out.push([2 + T + i / fs, 0.15 * r(), G + 0.15 * r(), 0.8 + 0.15 * r()]);
  return out;
}

export const VARIANTS = {
  'HEAD (T-005 원래 기본값)': { ...STEP_DEFAULTS, smoothTau: 0.04, rearm: 0.15, minInterval: 0.3, horizRatio: 1.3 },
  'T-012 1차 (smoothTau 0.08)': { ...STEP_DEFAULTS, smoothTau: 0.08 },
  '현재 기본값 (smoothTau 0.04)': { ...STEP_DEFAULTS },
};
export const AMPS = [3, 2.2, 1.6, 1.2, 1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3];
export const CADENCES = [1.5, 1.8, 2.2];

export function measure(base, amp, cadence) {
  const s = marchSignal(amp, cadence, 3);
  const def = countSteps(s, base);
  const fit = fitStepThreshold(s, 20, { base });
  let cal = null;
  if (fit.ok) cal = { peakMin: fit.peakMin, fit_count: countSteps(s, { ...base, peakMin: fit.peakMin }), next_count: countSteps(marchSignal(amp, cadence, 11), { ...base, peakMin: fit.peakMin }) };
  return { amp, cadence, default_count: def, default_ok: def >= 16 && def <= 24, calibrated: cal, calibrated_ok: Boolean(cal) && cal.fit_count >= 18 && cal.fit_count <= 22 && cal.next_count >= 16 && cal.next_count <= 24 };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const result = {};
  for (const [name, base] of Object.entries(VARIANTS)) {
    result[name] = { params: base, rows: [] };
    for (const cad of CADENCES) for (const amp of AMPS) result[name].rows.push(measure(base, amp, cad));
    const minAmp = (key) => CADENCES.map((c) => Math.min(...result[name].rows.filter((r) => r.cadence === c && r[key]).map((r) => r.amp), Infinity));
    result[name].min_amp_default = minAmp('default_ok');
    result[name].min_amp_calibrated = minAmp('calibrated_ok');
  }
  console.log(`가장 작은 진폭(m/s²)으로 20걸음을 세는 값 — 걸음 빠르기 ${CADENCES.join(' / ')} Hz`);
  for (const [name, v] of Object.entries(result)) {
    console.log(`${name.padEnd(30)} 보정 전 ${v.min_amp_default.join(' / ')}   보정 후 ${v.min_amp_calibrated.join(' / ')}`);
  }
  const j = process.argv.includes('--json') ? process.argv[process.argv.indexOf('--json') + 1] : null;
  if (j) writeFileSync(j, JSON.stringify({ amps: AMPS, cadences: CADENCES, match_band: '16..24 (보정 뒤 같은 걸음 18..22)', variants: result }, null, 1));
}
