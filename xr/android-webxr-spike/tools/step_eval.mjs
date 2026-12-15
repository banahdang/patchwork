#!/usr/bin/env node
// Offline evaluation + tuning of the in-place step detector on PUBLIC walking data (T-012).
//
// Data: Oxford step-counter project "DataSet/validation" (github.com/Oxford-step-counter/DataSet,
// CC BY 4.0): 12 traces of ~200 s, Samsung S6, ~100 Hz accelerometer incl. gravity, the phone in
// the hand / front pocket / back pocket / neck pouch / bag / armband, two users, with ground-truth
// step events from a foot-mounted device. The data are real WALKING. Our use is stepping IN PLACE
// with the phone held in front, so the numbers below do NOT predict in-place performance
// (that is what the on-device 20-step calibration is for).
//
// The detector is the very same JS module the app uses (src/nav/step-detector.js).
//
//   node tools/step_eval.mjs <DataSet/validation dir> [--out result.json] [--tune] [--freeze peakMin]

import { readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { StepDetector, STEP_DEFAULTS } from '../src/nav/step-detector.js';

const argv = process.argv.slice(2);
const dir = argv.find((a) => !a.startsWith('--')) || '/tmp/data_oxford/DataSet/validation';
const outPath = argv.includes('--out') ? argv[argv.indexOf('--out') + 1] : null;
const TUNE = argv.includes('--tune');
// --freeze a,b : keep these parameters at their default during tuning (e.g. peakMin: walking amplitude is not in-place amplitude)
const FREEZE = argv.includes('--freeze') ? argv[argv.indexOf('--freeze') + 1].split(',') : [];
const MATCH_TOL_S = 0.3;

// ------------------------------------------------------------ data
function loadTrace(path) {
  const lines = readFileSync(path, 'utf8').trim().split('\n');
  const n = lines.length;
  const t = new Float64Array(n);
  const a = new Float32Array(n * 3);
  const gtT = [];
  let prevGt = 0;
  let t0 = null;
  for (let i = 0; i < n; i++) {
    const p = lines[i].split(',');
    const ts = Number(p[0]);
    if (t0 === null) t0 = ts;
    t[i] = (ts - t0) / 1e9;
    a[3 * i] = Number(p[1]);
    a[3 * i + 1] = Number(p[2]);
    a[3 * i + 2] = Number(p[3]);
    const gt = Number(p[5]);
    for (let k = prevGt; k < gt; k++) gtT.push(t[i]);
    prevGt = gt;
  }
  return { n, t, a, gtT, duration: t[n - 1] };
}

const files = readdirSync(dir).filter((f) => f.endsWith('.csv')).sort();
const traces = files.map((f) => {
  const m = /^(user\d)_([a-z]+)_/.exec(f);
  return { file: f, user: m[1], position: m[2], ...loadTrace(join(dir, f)) };
});

// ------------------------------------------------------------ detector run + matching
function detect(tr, params) {
  const d = new StepDetector({ ...params, recordTimes: true });
  for (let i = 0; i < tr.n; i++) d.push(tr.t[i], tr.a[3 * i], tr.a[3 * i + 1], tr.a[3 * i + 2]);
  return d.stepTimes.slice().sort((x, y) => x - y);
}

/** Greedy one-to-one matching within tol after shifting detections by offset. */
function match(det, gt, offset, tol = MATCH_TOL_S) {
  let tp = 0;
  let j = 0;
  const used = new Uint8Array(gt.length);
  for (const d0 of det) {
    const d = d0 - offset;
    while (j < gt.length && gt[j] < d - tol) j++;
    let best = -1;
    let bd = tol + 1;
    for (let k = j; k < gt.length && gt[k] <= d + tol; k++) {
      if (!used[k] && Math.abs(gt[k] - d) < bd) {
        bd = Math.abs(gt[k] - d);
        best = k;
      }
    }
    if (best >= 0) {
      used[best] = 1;
      tp++;
    }
  }
  return { tp, fp: det.length - tp, fn: gt.length - tp };
}

function medianNearestOffset(det, gt) {
  const diffs = [];
  let j = 0;
  for (const d of det) {
    while (j + 1 < gt.length && gt[j + 1] < d) j++;
    let best = gt[j];
    if (j + 1 < gt.length && Math.abs(gt[j + 1] - d) < Math.abs(best - d)) best = gt[j + 1];
    diffs.push(d - best);
  }
  diffs.sort((a, b) => a - b);
  return diffs.length ? diffs[diffs.length >> 1] : 0;
}

function evaluate(params, subset = traces, offset = 0) {
  const per = [];
  let TP = 0, FP = 0, FN = 0, DET = 0, GT = 0;
  for (const tr of subset) {
    const det = detect(tr, params);
    const m = match(det, tr.gtT, offset);
    TP += m.tp; FP += m.fp; FN += m.fn; DET += det.length; GT += tr.gtT.length;
    per.push({ file: tr.file, user: tr.user, position: tr.position, gt: tr.gtT.length, detected: det.length, ...m, precision: m.tp / Math.max(1, det.length), recall: m.tp / Math.max(1, tr.gtT.length) });
  }
  const precision = TP / Math.max(1, DET);
  const recall = TP / Math.max(1, GT);
  return { precision, recall, f1: (2 * precision * recall) / Math.max(1e-9, precision + recall), count_error: (DET - GT) / GT, detected: DET, gt: GT, per };
}

// ------------------------------------------------------------ synthetic constraints (same as test/step-detector.test.mjs)
const G = 9.81;
const rng = (seed) => { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 2 ** 32 - 0.5; }; };
function synth(params, seconds, fn, t0, seed) {
  const det = new StepDetector(params);
  const r = rng(seed);
  let steps = 0;
  const feed = (T, f, s0) => { for (let i = 0; i < T * 60; i++) { const t = s0 + i / 60; const [x, y, z] = f(t - s0); steps += det.push(t, x + 0.15 * r(), y + 0.15 * r(), z + 0.15 * r()); } };
  feed(2, () => [0, G, 0.8], 0);
  steps = 0;
  feed(seconds, fn, 2);
  return steps;
}
function syntheticOk(params) {
  for (const cad of [1.5, 1.8, 2.2]) {
    const n = synth(params, 20 / cad, (t) => { const ph = 2 * Math.PI * cad * t; const b = 2.2 * Math.max(0, Math.sin(ph)) ** 2 * 2 - 1.1; return [0.3 * Math.sin(ph / 2), G + b, 0.8 + 0.4 * Math.sin(ph)]; }, 2, 1);
    if (n < 16 || n > 24) return false;
  }
  for (const f of [3, 5, 8]) {
    const n = synth(params, 10, (t) => [6 * Math.sin(2 * Math.PI * f * t), G + 0.8 * Math.sin(2 * Math.PI * f * t + 1), 0.8 + 3 * Math.cos(2 * Math.PI * f * t)], 2, 7);
    if (n > 2) return false;
  }
  const n = synth(params, 10, (t) => { const a = 0.9 * Math.sin(2 * Math.PI * 0.6 * t); return [2.5 * Math.sin(2 * Math.PI * 0.6 * t), G * Math.cos(a * 0.1), 0.8 + 2.0 * Math.cos(2 * Math.PI * 0.6 * t)]; }, 2, 3);
  return n <= 2;
}

// ------------------------------------------------------------ tuning (coordinate descent on F1, synthetic constraints must hold)
const GRID = {
  peakMin: [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.4, 1.7, 2.0],
  rearm: [0.0, 0.05, 0.15, 0.3, 0.5],
  minInterval: [0.25, 0.3, 0.35, 0.4, 0.45],
  smoothTau: [0.02, 0.03, 0.04, 0.06, 0.08],
  horizRatio: [0.8, 1.0, 1.3, 2.0, 3.0, 5.0],
  horizSlack: [0.2, 0.4, 0.8, 1.5],
  maxInterval: [1.0, 1.4, 2.0, 3.0],
};

function tune(subset, offset, start = {}) {
  let cur = { ...STEP_DEFAULTS, ...start };
  let best = evaluate(cur, subset, offset).f1;
  for (let pass = 0; pass < 3; pass++) {
    let improved = false;
    for (const [k, vals] of Object.entries(GRID)) {
      if (FREEZE.includes(k)) continue;
      for (const v of vals) {
        if (v === cur[k]) continue;
        const cand = { ...cur, [k]: v };
        if (!syntheticOk(cand)) continue;
        const f1 = evaluate(cand, subset, offset).f1;
        if (f1 > best + 1e-4) {
          best = f1;
          cur = cand;
          improved = true;
        }
      }
    }
    if (!improved) break;
  }
  return cur;
}

// ------------------------------------------------------------ main
const defaults = { ...STEP_DEFAULTS };
// one global time offset between the detector's peak time and the ground-truth device (feet vs phone)
const offs = [];
for (const tr of traces) offs.push(medianNearestOffset(detect(tr, defaults), tr.gtT));
offs.sort((a, b) => a - b);
const OFFSET = offs[offs.length >> 1];

const result = { dataset: { source: 'github.com/Oxford-step-counter/DataSet (validation/)', license: 'CC BY 4.0', files: files.length, total_seconds: Math.round(traces.reduce((a, t) => a + t.duration, 0)), gt_steps: traces.reduce((a, t) => a + t.gtT.length, 0), phone: 'Samsung S6, ~100 Hz' }, match_tolerance_s: MATCH_TOL_S, offset_s: Math.round(OFFSET * 1000) / 1000 };
const before = evaluate(defaults, traces, OFFSET);
result.before = { params: defaults, ...before };
console.log(`files ${files.length}  GT steps ${result.dataset.gt_steps}  offset ${OFFSET.toFixed(3)} s`);
const line = (name, r) => console.log(`${name.padEnd(28)} P ${r.precision.toFixed(3)}  R ${r.recall.toFixed(3)}  F1 ${r.f1.toFixed(3)}  count err ${(100 * r.count_error).toFixed(1)}%  (det ${r.detected} / gt ${r.gt})`);
line('default (before), all', before);

if (TUNE) {
  const u1 = traces.filter((t) => t.user === 'user1');
  const u2 = traces.filter((t) => t.user === 'user2');
  const tuned1 = tune(u1, OFFSET);
  const tuned2 = tune(u2, OFFSET);
  const tunedAll = tune(traces, OFFSET);
  result.cross_user = {
    tuned_on_user1_test_on_user2: { params: tuned1, before: evaluate(defaults, u2, OFFSET), after: evaluate(tuned1, u2, OFFSET) },
    tuned_on_user2_test_on_user1: { params: tuned2, before: evaluate(defaults, u1, OFFSET), after: evaluate(tuned2, u1, OFFSET) },
  };
  for (const [k, v] of Object.entries(result.cross_user)) {
    line(`${k} before`, v.before);
    line(`${k} after`, v.after);
  }
  const after = evaluate(tunedAll, traces, OFFSET);
  result.after = { params: tunedAll, ...after };
  result.synthetic_constraints_hold = syntheticOk(tunedAll);
  line('tuned on all (after, in-sample)', after);
  console.log('tuned params', JSON.stringify(tunedAll));
  // by position, hand held is the closest to our use
  result.by_position = {};
  for (const pos of [...new Set(traces.map((t) => t.position))]) {
    const sub = traces.filter((t) => t.position === pos);
    result.by_position[pos] = { before: evaluate(defaults, sub, OFFSET), after: evaluate(tunedAll, sub, OFFSET) };
    const b = result.by_position[pos].before;
    const a = result.by_position[pos].after;
    console.log(`  ${pos.padEnd(12)} before P ${b.precision.toFixed(3)} R ${b.recall.toFixed(3)}  ->  after P ${a.precision.toFixed(3)} R ${a.recall.toFixed(3)}`);
  }
}
const slim = (r) => { if (r && r.per) r.per = r.per.map((p) => ({ ...p, precision: Math.round(p.precision * 1000) / 1000, recall: Math.round(p.recall * 1000) / 1000 })); };
slim(result.before); slim(result.after);
if (result.cross_user) for (const v of Object.values(result.cross_user)) { slim(v.before); slim(v.after); }
if (result.by_position) for (const v of Object.values(result.by_position)) { slim(v.before); slim(v.after); }
if (outPath) writeFileSync(outPath, JSON.stringify(result, null, 1));
