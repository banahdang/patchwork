// Motion-coupled locomotion mapping (06 doc 3.2, T-005 features 1-3).
//
// Real camera pose (WebXR, metres, +Y up) -> virtual camera position in the twin.
//
//   rotation:     always 1:1 (no yaw offset is ever introduced)
//   height (y):   always 1:1 (eye height never scales)
//   horizontal:   virt = anchorVirt + gain * (real - anchorReal)
//
// Changing the gain (x1/x3/x10) or entering/leaving seated mode REBASES the
// anchors at the current pose (anchorReal = real, anchorVirt = virt), so the
// virtual position is continuous at the switch: only later motion is scaled.
//
// In-place steps and seated glides move anchorVirt, which keeps the mapping
// continuous as well. The renderer applies the mapping by translating the world
// group by (real - virt); recorded poses stay the raw WebXR poses.
//
// Pure logic, unit-tested in test/locomotion.test.mjs.

export class Locomotion {
  constructor({ gain = 3, stepLen = 0.7, maxStepSpeed = 2.0 } = {}) {
    this.gain = gain; // effective horizontal gain (0 = seated)
    this.stepLen = stepLen;
    this.maxStepSpeed = maxStepSpeed; // real-equivalent m/s at which queued step distance is consumed
    this.anchorReal = null; // {x, z}
    this.anchorVirt = { x: 0, z: 0 };
    this.pendingStep = 0; // virtual metres still to travel from detected steps
    this.lastHeading = { x: 0, z: -1 };
    this.virt = { x: 0, y: 0, z: 0 };
    this.real = null;
    this.glideSpeed = 0; // m/s, seated long-press / gaze glide
    this.glideTarget = null; // {x, z} or null (gaze target)
    this.virtDistance = 0; // odometer (virtual, horizontal)
    this.realDistance = 0; // odometer (real, horizontal)
    this.virtSpeed = 0; // m/s (smoothed) for the comfort vignette
    this.realSpeed = 0;
    this.faultJump = 0; // T-012 simulation only: teleport (m) on every gain change (?fault=scale_jump)
  }

  /** Horizontal unit heading from a camera forward vector (-Z of the view). */
  static headingFromForward(f, fallback) {
    const len = Math.hypot(f.x, f.z);
    if (len < 0.2) return fallback; // looking almost straight up/down: keep the previous heading
    return { x: f.x / len, z: f.z / len };
  }

  rebase() {
    if (!this.real) return;
    this.anchorReal = { x: this.real.x, z: this.real.z };
    this.anchorVirt = { x: this.virt.x, z: this.virt.z };
  }

  setGain(gain) {
    if (gain === this.gain) return;
    this.rebase();
    this.gain = gain;
    if (this.faultJump) this.anchorVirt.x += this.faultJump;
  }

  /** Queue one detected in-place step (real-equivalent length times the gain). */
  addStep(gainForSteps) {
    // Cap the queue at two steps so motion always ends < 1 s after the last step.
    const one = this.stepLen * gainForSteps;
    this.pendingStep = Math.min(this.pendingStep + one, 2 * one);
  }

  /** Teleport-free reset: the current real spot becomes virtual (x0, z0). */
  recenter(x0 = 0, z0 = 0) {
    if (!this.real) return;
    this.anchorReal = { x: this.real.x, z: this.real.z };
    this.anchorVirt = { x: x0, z: z0 };
    this.pendingStep = 0;
    this.virt = { x: x0, y: this.real.y, z: z0 };
  }

  /**
   * @param real {x,y,z} raw WebXR camera position (metres)
   * @param forward {x,y,z} camera forward (-Z axis of the view) in the same frame
   * @param dt seconds since the previous update
   * @returns {{virt:{x,y,z}, offset:{x,y,z}}} offset = translation for the world group
   */
  update(real, forward, dt) {
    const prevReal = this.real;
    this.real = { x: real.x, y: real.y, z: real.z };
    if (!this.anchorReal) {
      this.anchorReal = { x: real.x, z: real.z };
      this.anchorVirt = { x: this.virt.x || 0, z: this.virt.z || 0 };
    }
    const heading = Locomotion.headingFromForward(forward, this.lastHeading);
    this.lastHeading = heading;
    dt = Math.max(0, Math.min(dt, 0.1)); // ignore long stalls (tab hidden, tracking pause)

    // In-place walking: consume queued distance at a bounded speed so the
    // motion is smooth and stops shortly after the last step.
    if (this.pendingStep > 0) {
      const d = Math.min(this.pendingStep, this.maxStepSpeed * Math.max(this.gain, 1) * dt);
      this.anchorVirt.x += heading.x * d;
      this.anchorVirt.z += heading.z * d;
      this.pendingStep -= d;
      if (this.pendingStep < 1e-4) this.pendingStep = 0;
    }

    // Seated glide (long-press: along the heading; gaze: toward a floor target).
    if (this.glideSpeed > 0) {
      let gx = heading.x;
      let gz = heading.z;
      let maxD = Infinity;
      if (this.glideTarget) {
        const vx = this.glideTarget.x - this.virt.x;
        const vz = this.glideTarget.z - this.virt.z;
        const len = Math.hypot(vx, vz);
        if (len < 0.05) {
          this.glideTarget = null;
          this.glideSpeed = 0;
          gx = gz = 0;
        } else {
          gx = vx / len;
          gz = vz / len;
          maxD = len;
        }
      }
      const d = Math.min(this.glideSpeed * dt, maxD);
      this.anchorVirt.x += gx * d;
      this.anchorVirt.z += gz * d;
    }

    const prevVirt = this.virt;
    const g = this.gain;
    this.virt = {
      x: this.anchorVirt.x + g * (real.x - this.anchorReal.x),
      y: real.y,
      z: this.anchorVirt.z + g * (real.z - this.anchorReal.z),
    };
    if (prevReal && dt > 0) {
      const dr = Math.hypot(real.x - prevReal.x, real.z - prevReal.z);
      const dv = Math.hypot(this.virt.x - prevVirt.x, this.virt.z - prevVirt.z);
      this.realDistance += dr;
      this.virtDistance += dv;
      const a = Math.min(1, dt / 0.3);
      this.realSpeed += a * (dr / dt - this.realSpeed);
      this.virtSpeed += a * (dv / dt - this.virtSpeed);
    }
    return {
      virt: this.virt,
      offset: { x: real.x - this.virt.x, y: 0, z: real.z - this.virt.z },
    };
  }

  resetOdometer() {
    this.realDistance = 0;
    this.virtDistance = 0;
  }
}
