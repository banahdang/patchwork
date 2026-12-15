// Small pure helpers for the test mode (T-012): frame-rate accumulator, rounding,
// angle unwrapping. No DOM, unit-tested in test/testmode.test.mjs.

export const r1 = (x) => (Number.isFinite(x) ? Math.round(x * 10) / 10 : null);
export const r2 = (x) => (Number.isFinite(x) ? Math.round(x * 100) / 100 : null);
export const r3 = (x) => (Number.isFinite(x) ? Math.round(x * 1000) / 1000 : null);

/** Frame-interval accumulator: mean fps, 1% low (99th percentile interval), longest gap. */
export class FpsAcc {
  constructor(binMs = 1, maxMs = 400) {
    this.binMs = binMs;
    this.hist = new Uint32Array(Math.ceil(maxMs / binMs) + 1);
    this.n = 0;
    this.sumMs = 0;
    this.maxGapMs = 0;
    this.tPrev = null;
  }

  reset() {
    this.hist.fill(0);
    this.n = 0;
    this.sumMs = 0;
    this.maxGapMs = 0;
    this.tPrev = null;
  }

  /** tMs: frame timestamp in ms. Intervals above 10 s are treated as pauses and ignored. */
  frame(tMs) {
    if (this.tPrev !== null) {
      const d = tMs - this.tPrev;
      if (d > 0 && d < 10000) {
        this.hist[Math.min(this.hist.length - 1, Math.floor(d / this.binMs))] += 1;
        this.n += 1;
        this.sumMs += d;
        if (d > this.maxGapMs) this.maxGapMs = d;
      }
    }
    this.tPrev = tMs;
  }

  quantileMs(p) {
    if (!this.n) return 0;
    const target = this.n * p;
    let acc = 0;
    for (let b = 0; b < this.hist.length; b++) {
      acc += this.hist[b];
      if (acc >= target) return (b + 0.5) * this.binMs;
    }
    return this.hist.length * this.binMs;
  }

  summary() {
    if (!this.n) return { frames: 0, mean_fps: 0, low1_fps: 0, max_gap_ms: 0 };
    return {
      frames: this.n,
      mean_fps: r1((1000 * this.n) / this.sumMs),
      low1_fps: r1(1000 / Math.max(this.binMs, this.quantileMs(0.99))),
      max_gap_ms: Math.round(this.maxGapMs),
    };
  }
}

/** Smallest signed difference a - b of two angles (rad), in [-pi, pi]. */
export function angDiff(a, b) {
  let d = a - b;
  while (d > Math.PI) d -= 2 * Math.PI;
  while (d < -Math.PI) d += 2 * Math.PI;
  return d;
}

/** Yaw (rad, left turn positive) of a horizontal forward vector; null if looking up/down. */
export function yawFromForward(fx, fz) {
  if (Math.hypot(fx, fz) < 0.2) return null;
  return Math.atan2(-fx, -fz);
}

export function median(a) {
  if (!a.length) return NaN;
  const s = a.slice().sort((x, y) => x - y);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}
