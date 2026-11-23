// Optional proximity warning from WebXR depth-sensing (ARCore Depth API),
// behind ?depth=1 (T-005 feature 7, 06 doc 6.2: devices without LiDAR use the
// AR runtime's depth estimate).
//
// Requested as an OPTIONAL feature with cpu-optimized usage, so a device or
// Chrome build without depth support still starts the session (status
// 'unsupported'). Every few frames a 5x5 grid over the central 60% of the view is
// sampled with XRCPUDepthInformation.getDepthInMeters(); the 10th-percentile
// distance is the "nearest obstacle ahead".

export const DEPTH_SESSION_INIT = Object.freeze({
  usagePreference: ['cpu-optimized'],
  dataFormatPreference: ['luminance-alpha', 'float32'], // current spec name
  formatPreference: ['luminance-alpha', 'float32'], // name used by Chrome's first implementation (M90)
});

/** Pure: nearest robust distance from a sampler(x, y) -> metres (normalised view coords). */
export function nearestAhead(sample, grid = 5, span = 0.6) {
  const vals = [];
  for (let j = 0; j < grid; j++) {
    for (let i = 0; i < grid; i++) {
      const x = 0.5 + (i / (grid - 1) - 0.5) * span;
      const y = 0.5 + (j / (grid - 1) - 0.5) * span;
      let d;
      try {
        d = sample(x, y);
      } catch {
        d = NaN;
      }
      if (Number.isFinite(d) && d > 0.05) vals.push(d);
    }
  }
  if (vals.length < 3) return null;
  vals.sort((a, b) => a - b);
  return vals[Math.floor(vals.length * 0.1)];
}

export class DepthProximity {
  constructor({ requested, nearM }) {
    this.requested = requested;
    this.nearM = nearM;
    this.status = requested ? 'pending' : 'off'; // off | pending | unsupported | active | no-data | error
    this.usage = null;
    this.format = null;
    this.nearest = null;
    this.minSeen = null;
    this.warnings = 0;
    this.warning = false;
    this.frameCount = 0;
    this.lastValidFrame = -1;
  }

  onSession(session) {
    if (!this.requested) return;
    const enabled = !session.enabledFeatures || session.enabledFeatures.includes('depth-sensing');
    try {
      this.usage = session.depthUsage || null;
      this.format = session.depthDataFormat || null;
    } catch {
      /* attributes throw when depth is not enabled */
    }
    this.status = enabled && this.usage ? 'active' : 'unsupported';
  }

  update(frame, view) {
    if (this.status !== 'active' && this.status !== 'no-data') return;
    this.frameCount += 1;
    if (this.frameCount % 3 !== 0) return;
    let info = null;
    try {
      info = frame.getDepthInformation(view);
    } catch (e) {
      this.status = 'error';
      this.error = String(e?.message || e);
      return;
    }
    if (!info) {
      if (this.frameCount - this.lastValidFrame > 90) this.status = 'no-data';
      return;
    }
    this.status = 'active';
    this.lastValidFrame = this.frameCount;
    const d = nearestAhead((x, y) => info.getDepthInMeters(x, y));
    this.nearest = d;
    if (d !== null) this.minSeen = this.minSeen === null ? d : Math.min(this.minSeen, d);
    const warn = d !== null && d < this.nearM;
    if (warn && !this.warning) {
      this.warnings += 1;
      try {
        navigator.vibrate?.(120);
      } catch {
        /* ignore */
      }
    }
    this.warning = warn;
  }

  summary() {
    return {
      requested: this.requested,
      status: this.status,
      usage: this.usage,
      data_format: this.format,
      near_threshold_m: this.nearM,
      min_distance_seen_m: this.minSeen === null ? null : Math.round(this.minSeen * 100) / 100,
      warnings: this.warnings,
      ...(this.error ? { error: this.error } : {}),
    };
  }
}
