// In-place walking step detector v0 (T-005 feature 2, 09 guide 4: "peak detection
// of acceleration + minimum interval").
//
// Input: DeviceMotionEvent.accelerationIncludingGravity samples (m/s^2, device
// body frame) with their timestamps in seconds. The detector
//   1. estimates gravity with a slow low-pass filter,
//   2. projects the linear acceleration on the gravity direction (vertical bounce
//      of the body while stepping) and keeps the horizontal remainder,
//   3. smooths the vertical signal (about 4 Hz) and finds peaks above a threshold
//      with hysteresis and a minimum interval,
//   4. rejects peaks when the horizontal energy dominates (shaking the phone,
//      twisting the torso) or the peak is implausibly large,
//   5. requires a walking cadence: an isolated bump is held as "pending" and only
//      counted when a second peak follows within maxInterval.
// Thresholds are provisional (to be tuned with ST-05 on the S23).

export const STEP_DEFAULTS = Object.freeze({
  gravityTau: 0.6, // s, gravity low-pass
  smoothTau: 0.04, // s, vertical signal low-pass (~4 Hz); T-012 keeps the original value: 0.08 lowered the small-amplitude sensitivity (README 11.4)
  energyTau: 0.6, // s, RMS trackers
  peakMin: 0.9, // m/s^2, vertical peak threshold
  rearm: 0.5, // m/s^2, signal must fall below this between peaks (hysteresis)
  peakMax: 14, // m/s^2, larger peaks are knocks/drops, not steps
  minInterval: 0.35, // s (max ~2.9 steps/s)
  maxInterval: 1.4, // s, longer gaps end the walking bout
  horizRatio: 2.0, // reject when horizontal RMS > horizRatio * vertical RMS + horizSlack
  horizSlack: 0.4,
});

export class StepDetector {
  constructor(opts = {}) {
    this.o = { ...STEP_DEFAULTS, ...opts };
    this.reset();
  }

  reset() {
    this.g = null; // gravity estimate [x,y,z]
    this.v = 0; // smoothed vertical linear acceleration
    this.vPrev = 0;
    this.vPrev2 = 0;
    this.vRms2 = 0;
    this.hRms2 = 0;
    this.tPrev = null;
    this.armed = true;
    this.lastPeakT = -Infinity; // last accepted candidate peak
    this.pending = null; // time of an isolated first peak
    this.count = 0;
    this.rejected = 0;
    this.stepTimes = this.o.recordTimes ? [] : null; // offline evaluation only (tools/step_eval.mjs)
  }

  /**
   * Push one sample. Returns the number of steps emitted by this sample (0, 1 or 2).
   * @param t seconds; ax, ay, az accelerationIncludingGravity (m/s^2)
   */
  push(t, ax, ay, az) {
    const o = this.o;
    if (![t, ax, ay, az].every(Number.isFinite)) return 0;
    if (this.tPrev === null || t <= this.tPrev) {
      if (this.tPrev === null) this.g = [ax, ay, az];
      this.tPrev = t;
      return 0;
    }
    const dt = Math.min(t - this.tPrev, 0.2);
    this.tPrev = t;
    const ag = dt / (o.gravityTau + dt);
    const g = this.g;
    g[0] += ag * (ax - g[0]);
    g[1] += ag * (ay - g[1]);
    g[2] += ag * (az - g[2]);
    const gn = Math.hypot(g[0], g[1], g[2]) || 1;
    const lx = ax - g[0];
    const ly = ay - g[1];
    const lz = az - g[2];
    const vert = (lx * g[0] + ly * g[1] + lz * g[2]) / gn; // + = away from the ground
    const hx = lx - (vert * g[0]) / gn;
    const hy = ly - (vert * g[1]) / gn;
    const hz = lz - (vert * g[2]) / gn;
    const horiz2 = hx * hx + hy * hy + hz * hz;

    const as = dt / (o.smoothTau + dt);
    this.vPrev2 = this.vPrev;
    this.vPrev = this.v;
    this.v += as * (vert - this.v);
    const ae = dt / (o.energyTau + dt);
    this.vRms2 += ae * (vert * vert - this.vRms2);
    this.hRms2 += ae * (horiz2 - this.hRms2);

    if (this.v < o.rearm) this.armed = true;

    // Local maximum of the smoothed vertical signal at the previous sample.
    const isPeak = this.vPrev > this.vPrev2 && this.vPrev >= this.v && this.vPrev >= o.peakMin;
    let emitted = 0;
    if (isPeak && this.armed) {
      const tp = t - dt;
      const vR = Math.sqrt(this.vRms2);
      const hR = Math.sqrt(this.hRms2);
      const shaky = hR > o.horizRatio * vR + o.horizSlack;
      if (this.vPrev > o.peakMax || shaky) {
        this.rejected += 1;
        this.armed = false;
      } else if (tp - this.lastPeakT >= o.minInterval) {
        this.armed = false;
        const gap = tp - this.lastPeakT;
        this.lastPeakT = tp;
        if (gap <= o.maxInterval) {
          if (this.pending !== null) {
            emitted = 2; // the held first step + this one
            if (this.stepTimes) this.stepTimes.push(this.pending, tp);
            this.pending = null;
          } else {
            emitted = 1;
            if (this.stepTimes) this.stepTimes.push(tp);
          }
        } else {
          this.pending = tp; // isolated: wait for a second peak
        }
      }
    }
    // Drop a pending peak that never got a partner.
    if (this.pending !== null && t - this.pending > o.maxInterval) this.pending = null;
    this.count += emitted;
    return emitted;
  }
}
