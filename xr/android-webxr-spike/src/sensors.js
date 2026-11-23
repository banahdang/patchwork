// Device motion (step detection + imu.csv) and geolocation (gps.csv).
//
// Motion: DeviceMotionEvent needs no prompt on Android Chrome, but the site
// permission "Motion sensors" can be blocked; then no events arrive (or they
// carry nulls). Status: 'ok' | 'denied' | 'no-events' | 'unsupported'.
// The UI shows "걸음 감지 불가" for anything but 'ok' (T-005 feature 6).

async function permissionState(name) {
  try {
    const st = await navigator.permissions.query({ name });
    return st.state; // granted | denied | prompt
  } catch {
    return 'unknown';
  }
}

export class MotionInput {
  constructor(onSample) {
    this.onSample = onSample; // (t_s, ax, ay, az, gx, gy, gz)
    this.status = 'unknown';
    this.events = 0;
    this.handler = (e) => this._on(e);
    this.simulatedDenied = false;
  }

  async start({ simulateDenied = false } = {}) {
    this.simulatedDenied = simulateDenied;
    if (simulateDenied) {
      this.status = 'denied';
      return this.status;
    }
    if (typeof DeviceMotionEvent === 'undefined') {
      this.status = 'unsupported';
      return this.status;
    }
    if (typeof DeviceMotionEvent.requestPermission === 'function') {
      // iOS-style explicit permission (not used on Android, kept for completeness)
      try {
        const r = await DeviceMotionEvent.requestPermission();
        if (r !== 'granted') {
          this.status = 'denied';
          return this.status;
        }
      } catch {
        /* ignore */
      }
    }
    const acc = await permissionState('accelerometer');
    if (acc === 'denied') {
      this.status = 'denied';
      return this.status;
    }
    window.addEventListener('devicemotion', this.handler);
    this.status = 'waiting';
    setTimeout(() => {
      if (this.events === 0 && this.status === 'waiting') this.status = 'no-events';
    }, 2500);
    return this.status;
  }

  stop() {
    window.removeEventListener('devicemotion', this.handler);
  }

  _on(e) {
    const a = e.accelerationIncludingGravity;
    if (!a || a.x === null || a.y === null || a.z === null) return;
    this.events += 1;
    this.status = 'ok';
    const r = e.rotationRate;
    const d2r = Math.PI / 180;
    // W3C: rotationRate.alpha = about z, beta = about x, gamma = about y (deg/s).
    const gx = r && r.beta !== null ? r.beta * d2r : NaN;
    const gy = r && r.gamma !== null ? r.gamma * d2r : NaN;
    const gz = r && r.alpha !== null ? r.alpha * d2r : NaN;
    this.onSample(e.timeStamp / 1000, a.x, a.y, a.z, gx, gy, gz);
  }

  /** Inject a sample (mock mode). */
  inject(t, ax, ay, az) {
    if (this.simulatedDenied) return;
    this.events += 1;
    this.status = 'ok';
    this.onSample(t, ax, ay, az, 0, 0, 0);
  }
}

export class GeoInput {
  constructor(onFix) {
    this.onFix = onFix;
    this.status = 'off';
    this.watch = null;
    this.lastFix = null;
    this.fixes = 0;
  }

  /** Call from a user gesture (settings checkbox) so the prompt appears outside XR. */
  static primePermission() {
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition(
      () => {},
      () => {},
      { enableHighAccuracy: true, timeout: 10000 },
    );
  }

  start() {
    if (!navigator.geolocation) {
      this.status = 'unsupported';
      return;
    }
    this.status = 'waiting';
    this.watch = navigator.geolocation.watchPosition(
      (pos) => {
        this.status = 'ok';
        this.fixes += 1;
        this.lastFix = pos;
        this.onFix(pos);
      },
      (err) => {
        this.status = err.code === 1 ? 'denied' : 'unavailable';
      },
      { enableHighAccuracy: true, maximumAge: 0, timeout: 20000 },
    );
  }

  stop() {
    if (this.watch !== null) navigator.geolocation.clearWatch(this.watch);
    this.watch = null;
  }
}

export { permissionState };
