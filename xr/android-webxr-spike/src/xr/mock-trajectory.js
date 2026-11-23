// Scripted camera trajectory + camera model for the mock XR source.
// Used by the desktop/headless mock mode (?mock=1) and by the Node export test,
// so that both exercise the same WebXR-shaped data:
//   position (m), orientation quaternion (x,y,z,w, Hamilton), 4x4 column-major
//   transform (camera->world), projectionMatrix (column-major, WebXR style).
// Pure math, no three.js.

const TAU = Math.PI * 2;

export function quatMul(a, b) {
  const [ax, ay, az, aw] = a;
  const [bx, by, bz, bw] = b;
  return [
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
    aw * bw - ax * bx - ay * by - az * bz,
  ];
}

export function quatAxisAngle(axis, angle) {
  const s = Math.sin(angle / 2);
  return [axis[0] * s, axis[1] * s, axis[2] * s, Math.cos(angle / 2)];
}

/** camera->world 4x4, column-major (like XRRigidTransform.matrix). */
export function poseMatrix(p, q) {
  const [x, y, z, w] = q;
  const xx = x * x, yy = y * y, zz = z * z, xy = x * y, xz = x * z, yz = y * z, wx = w * x, wy = w * y, wz = w * z;
  return [
    1 - 2 * (yy + zz), 2 * (xy + wz), 2 * (xz - wy), 0,
    2 * (xy - wz), 1 - 2 * (xx + zz), 2 * (yz + wx), 0,
    2 * (xz + wy), 2 * (yz - wx), 1 - 2 * (xx + yy), 0,
    p[0], p[1], p[2], 1,
  ];
}

/** Apply a column-major 4x4 to a point. */
export function transformPoint(m, v) {
  return [
    m[0] * v[0] + m[4] * v[1] + m[8] * v[2] + m[12],
    m[1] * v[0] + m[5] * v[1] + m[9] * v[2] + m[13],
    m[2] * v[0] + m[6] * v[1] + m[10] * v[2] + m[14],
  ];
}

/** Inverse of a rigid column-major 4x4. */
export function invertRigid(m) {
  const r = [m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10]]; // columns of R
  const t = [m[12], m[13], m[14]];
  // R^T
  const out = [
    r[0], r[3], r[6], 0,
    r[1], r[4], r[7], 0,
    r[2], r[5], r[8], 0,
    0, 0, 0, 1,
  ];
  out[12] = -(out[0] * t[0] + out[4] * t[1] + out[8] * t[2]);
  out[13] = -(out[1] * t[0] + out[5] * t[1] + out[9] * t[2]);
  out[14] = -(out[2] * t[0] + out[6] * t[1] + out[10] * t[2]);
  return out;
}

/** WebXR-style perspective projection (column-major) with an off-centre principal point. */
export function makeProjection({ fovYDeg = 66, aspect = 540 / 1170, near = 0.05, far = 1000, offX = 0.012, offY = -0.009 } = {}) {
  const f = 1 / Math.tan((fovYDeg * Math.PI) / 360);
  const p = new Array(16).fill(0);
  p[0] = f / aspect;
  p[5] = f;
  p[8] = offX;
  p[9] = offY;
  p[10] = -(far + near) / (far - near);
  p[11] = -1;
  p[14] = (-2 * far * near) / (far - near);
  return p;
}

/**
 * Project a world point to stored-image pixels (u right, v down, pixel-corner origin)
 * the WebXR way: clip = P * inverse(T_wc) * X, NDC -> pixels, rows top-down.
 */
export function projectWebXR(proj, t_wc, X, w, h) {
  const v = invertRigid(t_wc);
  const c = transformPoint(v, X);
  const cx = proj[0] * c[0] + proj[4] * c[1] + proj[8] * c[2] + proj[12];
  const cy = proj[1] * c[0] + proj[5] * c[1] + proj[9] * c[2] + proj[13];
  const cw = proj[3] * c[0] + proj[7] * c[1] + proj[11] * c[2] + proj[15];
  if (cw <= 0) return null;
  const nx = cx / cw;
  const ny = cy / cw;
  return [((nx + 1) / 2) * w, ((1 - ny) / 2) * h];
}

/**
 * Scripted 60 s loop (metres, seconds), WebXR local-floor frame (+Y up):
 *   0-15 s  turn a full circle in place
 *  15-30 s  walk in place (vertical bounce) while turning slowly
 *  30-45 s  walk 1 m forward (-Z) and back
 *  45-60 s  look around +/-60 deg and side-step 0.5 m
 * Returns {position:[x,y,z], orientation:[x,y,z,w], matrix:[16], inPlace:boolean}.
 */
export function mockPose(t) {
  const u = ((t % 60) + 60) % 60;
  const loop = Math.floor(t / 60);
  let x = 0, z = 0, yaw = 0, pitch = -0.08, inPlace = false;
  let y = 1.45;
  if (u < 15) {
    yaw = TAU * (u / 15);
  } else if (u < 30) {
    const s = u - 15;
    inPlace = true;
    y = 1.45 + 0.02 * Math.sin(TAU * 1.8 * s);
    yaw = 0.4 * Math.sin((TAU * s) / 15);
  } else if (u < 45) {
    const s = (u - 30) / 15;
    z = -Math.sin(Math.PI * s);
    yaw = 0.15 * Math.sin(TAU * s);
  } else {
    const s = (u - 45) / 15;
    yaw = (Math.PI / 3) * Math.sin(TAU * s);
    x = 0.5 * Math.sin(Math.PI * s);
    pitch = -0.08 + 0.15 * Math.sin(TAU * 2 * s);
  }
  yaw += loop * 0.3; // every loop starts a little rotated: exercises qw < 0 as well
  const q = quatMul(quatAxisAngle([0, 1, 0], yaw), quatAxisAngle([1, 0, 0], pitch));
  const position = [x, y, z];
  return { position, orientation: q, matrix: poseMatrix(position, q), inPlace };
}

/** Synthetic accelerationIncludingGravity for the mock (phone upright, portrait). */
export function mockAccel(t, inPlace) {
  const g = 9.81;
  if (!inPlace) return [0.05 * Math.sin(t * 3), g, 0.8];
  const ph = TAU * 1.8 * t;
  const bounce = 2.2 * 2 * Math.max(0, Math.sin(ph)) ** 2 - 1.1;
  return [0.3 * Math.sin(ph / 2), g + bounce, 0.8 + 0.4 * Math.sin(ph)];
}
