// Mode / gain / privacy-shutter state machine (06 doc 2 and 5.3, T-005 feature 3).
//
//  - baseMode: what the participant chose ('remote' = mode B, 'seated' = mode C).
//  - shutterClosed: privacy shutter. Closing it forces seated mode and stops frame
//    saving immediately; opening it restores the mode AND gain that were active
//    when it was closed.
//  - gain (x1 / x3 / x10) cannot be changed while the shutter is closed.
//  - closed intervals are kept in t_device seconds for meta.capture.shutter_closed_intervals.
//
// Pure logic, no DOM: unit-tested in test/mode-state.test.mjs.

import { ALLOWED_SCALES } from '../config.js';

export class ModeState {
  constructor({ baseMode = 'remote', scale = 3 } = {}) {
    if (!ALLOWED_SCALES.includes(scale)) throw new Error(`scale must be one of ${ALLOWED_SCALES}`);
    this.baseMode = baseMode;
    this.scale = scale;
    this.shutterClosed = false;
    this.saved = null; // {baseMode, scale} at the moment the shutter closed
    this.intervals = []; // [[tClose, tOpen|null], ...]
    this.events = []; // [{type, t}] for the export log
  }

  get mode() {
    return this.shutterClosed ? 'seated' : this.baseMode;
  }

  /** Effective translation gain: 0 when seated (rotation only). */
  get effectiveGain() {
    return this.mode === 'seated' ? 0 : this.scale;
  }

  /** Returns true if the state changed. */
  closeShutter(t) {
    if (this.shutterClosed) return false;
    this.shutterClosed = true;
    this.saved = { baseMode: this.baseMode, scale: this.scale };
    this.intervals.push([t, null]);
    this.events.push({ type: 'shutter_close', t });
    return true;
  }

  openShutter(t) {
    if (!this.shutterClosed) return false;
    const last = this.intervals[this.intervals.length - 1];
    // Guarantee a strictly positive interval even for two events in one timer tick.
    last[1] = Math.max(t, last[0] + 1e-6);
    this.shutterClosed = false;
    if (this.saved) {
      this.baseMode = this.saved.baseMode;
      this.scale = this.saved.scale;
    }
    this.saved = null;
    this.events.push({ type: 'shutter_open', t: last[1] });
    return true;
  }

  toggleShutter(t) {
    return this.shutterClosed ? this.openShutter(t) : this.closeShutter(t);
  }

  setScale(k, t) {
    if (!ALLOWED_SCALES.includes(k)) throw new Error(`scale must be one of ${ALLOWED_SCALES}`);
    if (this.shutterClosed || k === this.scale) return false;
    this.scale = k;
    this.events.push({ type: 'scale', t, value: k });
    return true;
  }

  setBaseMode(mode, t) {
    if (!['remote', 'seated'].includes(mode)) throw new Error(`bad mode ${mode}`);
    if (this.shutterClosed || mode === this.baseMode) return false;
    this.baseMode = mode;
    this.events.push({ type: 'mode', t, value: mode });
    return true;
  }

  /** Is a camera frame with time t allowed to be saved? (strictly outside every closed interval) */
  frameAllowed(t) {
    if (this.shutterClosed) return false;
    for (const [a, b] of this.intervals) {
      if (t >= a && (b === null || t <= b)) return false;
    }
    return true;
  }

  /** Intervals for meta.json; an interval still open at export ends at tEnd. */
  closedIntervals(tEnd) {
    return this.intervals.map(([a, b]) => [a, b === null ? Math.max(tEnd, a + 1e-6) : b]);
  }
}
