// Session recorder: decides WHEN a camera frame is saved and keeps everything the
// export needs (T-005 features 3, 4, 6). It has no WebGL and no DOM, so the same
// code is driven by the WebXR loop on the phone and by mock frames in Node tests.
//
// Capture rule (frame_selection = interval):
//   save the frame at XR time t when
//     - the participant session is recording,
//     - the privacy shutter allows t (ModeState.frameAllowed: closed -> never,
//       and never a timestamp inside a closed interval),
//     - tracking is 'normal' (no emulated position / recent reset / jump),
//     - a camera image exists,
//     - t >= next due time (1 / cap_hz spacing).
// Commit rule: a JPEG that comes back from the encoder is stored only if its t
// is still allowed (the shutter may have closed while it was being encoded).

import { takeClockPair, round6 } from './clock.js';

const CLOCK_PAIR_PERIOD_S = 60;
const PERSIST_PERIOD_S = 10;
const IMU_CHUNK_ROWS = 600;

function uuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const b = new Uint8Array(16);
  globalThis.crypto.getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export class SessionRecorder {
  /**
   * @param o.store       IdbStore | MemoryStore
   * @param o.modeState   ModeState (shutter / mode / gain)
   * @param o.settings    participant settings snapshot (region, scene, method, pseudonym, ...)
   * @param o.capture     {hz, scale, quality}
   * @param o.app         {version, build, runtime, user_agent}
   * @param o.device      {model, os_version}
   * @param o.simulated   true for mock-XR sessions
   * @param o.perf        object with now() in ms (default: performance)
   * @param o.now         () => epoch ms (default: Date.now)
   */
  constructor(o) {
    this.store = o.store;
    this.modeState = o.modeState;
    this.perf = o.perf || globalThis.performance;
    this.now = o.now || (() => Date.now());
    this.capture = { hz: o.capture.hz, scale: o.capture.scale, quality: o.capture.quality };
    this.session = {
      key: uuid(),
      session_uuid: uuid(),
      session_id: null,
      created_utc: new Date(this.now()).toISOString(),
      time_origin_ms: this.perf.timeOrigin ?? null,
      settings: structuredClone(o.settings),
      device: { ...(o.device || {}) },
      app: { ...(o.app || {}) },
      simulated: Boolean(o.simulated),
      capture: { ...this.capture },
      world_frame_type: null,
      clock_pairs: [],
      shutter_intervals: [],
      shutter_events: [],
      events: [],
      gps_fixes: [],
      stats: { skipped: { shutter: 0, tracking: 0, no_camera_image: 0, encoder_busy: 0, discarded_after_close: 0, discarded_before_store: 0, deleted_after_store: 0, size_change: 0, imu_shutter: 0, gps_shutter: 0, imu_deleted_after_close: 0, gps_deleted_after_close: 0 } },
      t_start: null,
      t_end: null,
      ended: false,
    };
    this.recording = false;
    this.imageSize = null; // [camW, camH] of the first saved frame
    this.sizeMismatch = false;
    this.nextDue = -Infinity;
    this.nextFrameId = 0;
    this.saved = 0; // frames confirmed in the store
    this.inFlight = 0; // frames being encoded
    this.maxInFlight = 4;
    this.imuBuf = [];
    this.imuChunk = 0;
    this.lastChunk = null;
    this.lastPair = -Infinity;
    this.lastPersist = -Infinity;
    this.lastThumb = null;
    this.statsProvider = null; // () => partial stats merged at persist time
    this._persisting = Promise.resolve();
  }

  get key() {
    return this.session.key;
  }

  async start(worldFrameType) {
    this.session.world_frame_type = worldFrameType;
    const pair = takeClockPair('session start', this.perf, this.now);
    this.session.clock_pairs.push(pair);
    this.session.t_start = pair.t_device;
    this.lastPair = pair.t_device;
    this.recording = true;
    await this.persist();
  }

  /** Called every XR frame. Returns a capture ticket or null. */
  frame(t, { pose, proj, camW, camH, tracking, hasCamera }) {
    if (!this.recording) return null;
    if (t < this.nextDue) return null;
    if (!this.modeState.frameAllowed(t)) {
      this.session.stats.skipped.shutter += 1;
      this.nextDue = t + 1 / this.capture.hz;
      return null;
    }
    if (tracking !== 'normal') {
      this.session.stats.skipped.tracking += 1;
      return null; // retry on the next frame
    }
    if (!hasCamera || !camW || !camH) {
      this.session.stats.skipped.no_camera_image += 1;
      return null;
    }
    // One intrinsics.json per session: the camera image size is fixed by the first
    // saved frame (portrait). Frames after a screen rotation are skipped and the
    // HUD asks the participant to turn the phone back.
    if (this.imageSize && (camW !== this.imageSize[0] || camH !== this.imageSize[1])) {
      this.session.stats.skipped.size_change += 1;
      this.sizeMismatch = true;
      return null;
    }
    this.sizeMismatch = false;
    if (this.inFlight >= this.maxInFlight) {
      this.session.stats.skipped.encoder_busy += 1;
      return null;
    }
    // Keep a regular grid of due times (no drift), but never schedule in the past.
    const period = 1 / this.capture.hz;
    this.nextDue = Math.max(this.nextDue + period, t + period * 0.5);
    if (!this.imageSize) this.imageSize = [camW, camH];
    const w = Math.max(1, Math.round(camW * this.capture.scale));
    const h = Math.max(1, Math.round(camH * this.capture.scale));
    this.inFlight += 1;
    return {
      frameId: this.nextFrameId++,
      tDevice: round6(t),
      pose: pose.slice(),
      proj: Array.from(proj),
      camW,
      camH,
      w,
      h,
    };
  }

  /** Store an encoded frame (JPEG Blob or Uint8Array). */
  async commitFrame(ticket, jpeg) {
    this.inFlight = Math.max(0, this.inFlight - 1);
    if (!jpeg) return false;
    if (!this.modeState.frameAllowed(ticket.tDevice) || !this.recording) {
      this.session.stats.skipped.discarded_after_close += 1;
      this.session.stats.skipped.discarded_before_store += 1; // never reached the store
      return false;
    }
    const bytes = jpeg.size ?? jpeg.length ?? 0;
    await this.store.putFrame(this.key, { ...ticket, bytes }, jpeg);
    this.saved += 1;
    this.lastThumb = jpeg;
    return true;
  }

  abortFrame() {
    this.inFlight = Math.max(0, this.inFlight - 1);
  }

  /** Shutter closed at t: remove anything already stored with a timestamp at/after t. */
  async onShutterClosed(t) {
    // the interval start as declared in meta (outward-rounded by ModeState): everything stamped at/after it goes
    const iv = this.modeState.intervals[this.modeState.intervals.length - 1];
    if (iv && iv[1] === null) t = Math.min(t, iv[0]);
    this.session.shutter_events.push({ type: 'close', t: round6(t) });
    const n = await this.store.deleteFramesWhere(this.key, (m) => m.tDevice >= t);
    if (n) {
      this.saved -= n;
      this.session.stats.skipped.discarded_after_close += n;
      this.session.stats.skipped.deleted_after_store += n; // had reached the store, removed again
    }
    await this._trimSensorsAfter(t);
    this.session.clock_pairs.push(takeClockPair('shutter close', this.perf, this.now));
    await this.persist();
  }

  async onShutterOpened(t) {
    this.session.shutter_events.push({ type: 'open', t: round6(t) });
    this.nextDue = Math.max(this.nextDue, t);
    await this.persist();
  }

  /** A sample or fix that arrived after the shutter tap but is stamped at/after it never stays in the buffers. */
  async _trimSensorsAfter(t) {
    // rows of the most recently written chunk (a flush may have happened between the tap and this handler)
    const lc = this.lastChunk;
    if (lc) {
      let max = -Infinity;
      for (let k = 0; k + 7 <= lc.data.length; k += 7) max = Math.max(max, lc.data[k]);
      if (max >= t) {
        const keep = [];
        for (let k = 0; k + 7 <= lc.data.length; k += 7) if (!(lc.data[k] >= t)) keep.push(...lc.data.subarray(k, k + 7));
        this.session.stats.skipped.imu_deleted_after_close += lc.data.length / 7 - keep.length / 7;
        lc.data = Float64Array.from(keep);
        await this.store.putImuChunk(this.key, lc.i, lc.data);
      }
    }
    const rows = this.imuBuf.length / 7;
    const keep = [];
    for (let i = 0; i < this.imuBuf.length; i += 7) if (!(this.imuBuf[i] >= t)) keep.push(...this.imuBuf.slice(i, i + 7));
    this.imuBuf = keep;
    this.session.stats.skipped.imu_deleted_after_close += rows - keep.length / 7;
    const closeEpoch = this.now() / 1000 - (this.perf.now() / 1000 - t);
    const before = this.session.gps_fixes.length;
    this.session.gps_fixes = this.session.gps_fixes.filter((g) => !(g.t_utc >= closeEpoch));
    this.session.stats.skipped.gps_deleted_after_close += before - this.session.gps_fixes.length;
  }

  /** DeviceMotion sample (t in s; acceleration incl. gravity m/s^2; gyro rad/s).
   * Same rule as the frames: nothing is stored inside a closed interval (counted in stats.skipped.imu_shutter). */
  imu(t, ax, ay, az, gx, gy, gz) {
    if (!this.recording) return;
    if (!this.modeState.frameAllowed(t)) {
      this.session.stats.skipped.imu_shutter += 1;
      return;
    }
    if (![t, ax, ay, az, gx, gy, gz].every(Number.isFinite)) return;
    this.imuBuf.push(t, ax, ay, az, gx, gy, gz);
    if (this.imuBuf.length >= IMU_CHUNK_ROWS * 7) this.flushImu();
  }

  flushImu() {
    if (!this.imuBuf.length) return Promise.resolve();
    const data = Float64Array.from(this.imuBuf);
    this.imuBuf = [];
    const i = this.imuChunk++;
    this.lastChunk = { i, data }; // kept so that a shutter tap can still remove rows stamped at/after it (see _trimSensorsAfter)
    return this.store.putImuChunk(this.key, i, data);
  }

  /** W3C GeolocationPosition-like fix. */
  gps(fix) {
    if (!this.recording) return;
    // a fix is stamped with the time it arrives (device clock), same rule as frames and IMU
    if (!this.modeState.frameAllowed(this.perf.now() / 1000)) {
      this.session.stats.skipped.gps_shutter += 1;
      return;
    }
    const c = fix.coords;
    this.session.gps_fixes.push({
      t_utc: fix.timestamp / 1000,
      lat: c.latitude,
      lon: c.longitude,
      alt: c.altitude,
      h_acc: c.accuracy,
      v_acc: c.altitudeAccuracy,
      speed: c.speed,
      heading: c.heading,
    });
  }

  event(type, t, extra = {}) {
    this.session.events.push({ type, t: round6(t), ...extra });
  }

  /** Periodic work: extra clock pairs (drift) and crash-safe persistence. */
  async tick(t) {
    if (!this.recording) return;
    if (t - this.lastPair >= CLOCK_PAIR_PERIOD_S) {
      this.session.clock_pairs.push(takeClockPair('periodic', this.perf, this.now));
      this.lastPair = t;
    }
    if (t - this.lastPersist >= PERSIST_PERIOD_S) {
      this.lastPersist = t;
      await this.persist();
    }
  }

  _syncState() {
    const ms = this.modeState;
    this.session.shutter_intervals = ms.intervals.map(([a, b]) => [round6(a), b === null ? null : round6(b)]);
    this.session.mode_events = ms.events.map((e) => ({ ...e, t: round6(e.t) }));
    if (this.statsProvider) Object.assign(this.session.stats, this.statsProvider());
    this.session.stats.frames_saved = this.saved;
  }

  persist() {
    this._syncState();
    const snap = structuredClone(this.session);
    this._persisting = this._persisting.then(() => this.store.putSession(snap)).catch((e) => console.error('persist failed', e));
    return this._persisting;
  }

  async stop(note = 'session end') {
    if (!this.recording) return this.session;
    this.recording = false;
    const pair = takeClockPair(note, this.perf, this.now);
    this.session.clock_pairs.push(pair);
    this.session.t_end = pair.t_device;
    this.session.ended = true;
    await this.flushImu();
    await this.persist();
    return this.session;
  }
}
