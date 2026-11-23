// Device clock <-> UTC correspondence (session contract 3.4, clock_sync).
//
// t_device is the WebXR / DOM high-resolution timeline in SECONDS
// (XRFrame rAF time / 1000, DeviceMotionEvent.timeStamp / 1000,
// performance.now() / 1000). All of them share the document's time origin.
// UTC comes from Date (wall clock). The fit is the same as the validator's
// ClockMap (contracts/validate.py): one pair = offset, >= 2 pairs = least squares.

/** Take one (t_device, utc) pair. The wall clock is read between two
 * monotonic reads and paired with their midpoint to halve the read jitter. */
export function takeClockPair(note, perf = globalThis.performance, now = () => Date.now()) {
  const a = perf.now();
  const wall = now();
  const b = perf.now();
  return { t_device: round6((a + b) / 2000), utc: isoUtcMs(wall / 1000), note };
}

export function round6(x) {
  return Math.round(x * 1e6) / 1e6;
}

/** Epoch seconds -> 'YYYY-MM-DDTHH:MM:SS.sssZ' (millisecond precision). */
export function isoUtcMs(epochSec) {
  return new Date(Math.round(epochSec * 1000)).toISOString();
}

export function parseIsoUtc(text) {
  if (typeof text !== 'string' || !text.endsWith('Z')) throw new Error(`not a UTC Z timestamp: ${text}`);
  const ms = Date.parse(text);
  if (!Number.isFinite(ms)) throw new Error(`bad timestamp: ${text}`);
  return ms / 1000;
}

/** Fit utc(t) = offset + scale * t from pairs [{t_device, utc}]. */
export function fitClock(pairs) {
  if (!pairs || pairs.length === 0) throw new Error('no clock pairs');
  const pts = pairs.map((p) => [Number(p.t_device), parseIsoUtc(p.utc)]);
  if (pts.length === 1) {
    const offset = pts[0][1] - pts[0][0];
    return { scale: 1, offset, map: (t) => offset + t };
  }
  const n = pts.length;
  const mt = pts.reduce((s, p) => s + p[0], 0) / n;
  const mu = pts.reduce((s, p) => s + p[1], 0) / n;
  let varT = 0;
  let cov = 0;
  for (const [t, u] of pts) {
    varT += (t - mt) ** 2;
    cov += (t - mt) * (u - mu);
  }
  if (varT === 0) throw new Error('all clock pairs have the same t_device');
  const scale = cov / varT;
  const offset = mu - scale * mt;
  return { scale, offset, map: (t) => offset + scale * t };
}

/** Floor / ceil to the millisecond so that rounding never pushes a frame outside [start, end]. */
export function isoFloorMs(epochSec) {
  return new Date(Math.floor(epochSec * 1000)).toISOString();
}
export function isoCeilMs(epochSec) {
  return new Date(Math.ceil(epochSec * 1000)).toISOString();
}

/** UTC calendar date 'YYYYMMDD' of an ISO 'Z' timestamp. */
export function utcDateCompact(iso) {
  return iso.slice(0, 10).replaceAll('-', '');
}
