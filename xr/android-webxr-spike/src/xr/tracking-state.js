// Tracking quality for the HUD: 정상 (normal) / 약함 (weak) / 상실 (lost).
//
// WebXR has no explicit tracking-quality field, so the state is derived from
// what the API does expose (WebXR Device API):
//   - XRFrame.getViewerPose() === null          -> lost
//   - XRPose.emulatedPosition === true          -> weak (position is not tracked)
//   - XRReferenceSpace 'reset' event (recent)   -> weak (origin discontinuity)
//   - implausible position jump between frames  -> weak (tracking relocalised)
// Frames are only saved in the 'normal' state.

export const TRACKING = Object.freeze({ NORMAL: 'normal', WEAK: 'weak', LOST: 'lost' });
export const TRACKING_LABEL_KO = Object.freeze({ normal: '정상', weak: '약함', lost: '상실' });

export class TrackingMonitor {
  constructor({ weakHoldS = 2.0, jumpSpeed = 6.0, jumpMinM = 0.3 } = {}) {
    this.weakHoldS = weakHoldS; // weak state lingers this long after a reset/jump
    this.jumpSpeed = jumpSpeed; // m/s above which a frame-to-frame move is a jump
    this.jumpMinM = jumpMinM;
    this.state = TRACKING.LOST;
    this.weakUntil = -Infinity;
    this.prev = null; // {t, x, y, z}
    this.counts = { lost: 0, weak: 0, reset: 0, jump: 0 };
    this.time = { normal: 0, weak: 0, lost: 0 };
    this.tLast = null;
    this.events = [];
  }

  onReset(t) {
    this.counts.reset += 1;
    this.weakUntil = t + this.weakHoldS;
    this.events.push({ type: 'refspace_reset', t });
  }

  /**
   * @param t seconds
   * @param pose null (no pose) or {x,y,z, emulated:boolean}
   */
  update(t, pose) {
    let next;
    if (!pose) {
      next = TRACKING.LOST;
      this.prev = null;
    } else {
      if (this.prev) {
        const dt = t - this.prev.t;
        const d = Math.hypot(pose.x - this.prev.x, pose.y - this.prev.y, pose.z - this.prev.z);
        if (dt > 0 && d > this.jumpMinM && d / dt > this.jumpSpeed) {
          this.counts.jump += 1;
          this.weakUntil = t + this.weakHoldS;
          this.events.push({ type: 'pose_jump', t, metres: Math.round(d * 1000) / 1000 });
        }
      }
      this.prev = { t, x: pose.x, y: pose.y, z: pose.z };
      next = pose.emulated || t < this.weakUntil ? TRACKING.WEAK : TRACKING.NORMAL;
    }
    if (this.tLast !== null) this.time[this.state] += Math.max(0, t - this.tLast);
    this.tLast = t;
    if (next !== this.state) {
      if (next === TRACKING.LOST) this.counts.lost += 1;
      if (next === TRACKING.WEAK) this.counts.weak += 1;
      this.events.push({ type: 'tracking', t, value: next });
      this.state = next;
    }
    return next;
  }
}
