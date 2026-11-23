// Frame-rate meter for the HUD and the export log (S3 completion criteria:
// mean fps, 1% low fps, memory; T-005 acceptance 1: >= 30 fps on the S23).
//
// Fed with the rAF / XR frame timestamps (ms). Keeps a ring of the last
// `window` frame intervals for the "1% low" (99th percentile interval) and a
// whole-session histogram so the export can report session-level numbers
// without storing every interval.

export class FpsMeter {
  constructor({ window = 600, binsMs = 1, maxMs = 250 } = {}) {
    this.ring = new Float32Array(window);
    this.n = 0;
    this.i = 0;
    this.tPrev = null;
    this.recent = []; // timestamps within the last second
    this.binsMs = binsMs;
    this.hist = new Uint32Array(Math.ceil(maxMs / binsMs) + 1);
    this.total = 0;
    this.sumMs = 0;
    this.minFps1s = Infinity;
  }

  frame(tMs) {
    if (this.tPrev !== null) {
      const d = tMs - this.tPrev;
      if (d > 0 && d < 5000) {
        this.ring[this.i] = d;
        this.i = (this.i + 1) % this.ring.length;
        this.n = Math.min(this.n + 1, this.ring.length);
        const b = Math.min(this.hist.length - 1, Math.floor(d / this.binsMs));
        this.hist[b] += 1;
        this.total += 1;
        this.sumMs += d;
      }
    }
    this.tPrev = tMs;
    this.recent.push(tMs);
    while (this.recent.length && tMs - this.recent[0] > 1000) this.recent.shift();
  }

  /** Frames counted over the last second. */
  get fps1s() {
    if (this.recent.length < 2) return 0;
    const span = this.recent[this.recent.length - 1] - this.recent[0];
    return span > 0 ? ((this.recent.length - 1) * 1000) / span : 0;
  }

  /** 1% low over the recent window: fps at the 99th percentile frame interval. */
  get low1() {
    if (this.n < 10) return 0;
    const arr = Array.from(this.ring.subarray(0, this.n)).sort((a, b) => a - b);
    const p99 = arr[Math.min(arr.length - 1, Math.floor(arr.length * 0.99))];
    return p99 > 0 ? 1000 / p99 : 0;
  }

  /** Session summary from the histogram. */
  summary() {
    if (this.total === 0) return { frames: 0, mean_fps: 0, low1_fps: 0, p50_fps: 0 };
    const q = (p) => {
      const target = this.total * p;
      let acc = 0;
      for (let b = 0; b < this.hist.length; b++) {
        acc += this.hist[b];
        if (acc >= target) return (b + 0.5) * this.binsMs;
      }
      return this.hist.length * this.binsMs;
    };
    const r = (x) => Math.round(x * 10) / 10;
    return {
      frames: this.total,
      mean_fps: r((1000 * this.total) / this.sumMs),
      p50_fps: r(1000 / q(0.5)),
      low1_fps: r(1000 / q(0.99)),
    };
  }
}
