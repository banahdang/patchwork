// Deterministic synthetic "street block" made of Gaussian splats (no download,
// no licence question). Stand-in until a P0 reconstruction is passed with
// ?splat=<url>. Designed for the field tests:
//   - 1 m ruler (10 cm black/white) on the floor from the spawn point to -3 m (ST-06)
//   - cross lines every 1 m and coloured posts every 5 m along the street (gain check)
//   - a red door at (x=-5.9, z=-6) straight ahead-left and a striped tower at the
//     end of the street (z=-62) as rotation landmarks (ST-04)
//   - facades with windows on both sides, trees, cobbles
// Coordinates: metres, +Y up, the participant spawns at the origin facing -Z.
//
// generateStreet(n, seed, put) calls put(i, x,y,z, sx,sy,sz, qx,qy,qz,qw, opacity, r,g,b)
// exactly n times and returns a summary.

export function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const STREET_HALF = 6; // facade planes at x = +/-6 m
const Z_NEAR = 8;
const Z_FAR = -62;

export function generateStreet(n, seed, put) {
  const rnd = mulberry32(seed);
  const budget = {
    ground: Math.floor(n * 0.4),
    facades: Math.floor(n * 0.43),
    trees: Math.floor(n * 0.1),
  };
  budget.landmarks = n - budget.ground - budget.facades - budget.trees;
  let i = 0;
  const emit = (x, y, z, sx, sy, sz, a, r, g, b) => {
    if (i >= n) return;
    put(i++, x, y, z, sx, sy, sz, 0, 0, 0, 1, a, r, g, b);
  };
  const jitter = (v, amt) => Math.min(1, Math.max(0, v + (rnd() - 0.5) * amt));

  // ---- ground: cobbles, sidewalks, 1 m cross lines, ruler, spawn ring ----
  const gArea = 2 * STREET_HALF * (Z_NEAR - Z_FAR);
  const gS = Math.sqrt(gArea / Math.max(1, budget.ground)) * 0.75;
  for (let k = 0; k < budget.ground; k++) {
    const x = (rnd() * 2 - 1) * STREET_HALF;
    const z = Z_NEAR - rnd() * (Z_NEAR - Z_FAR);
    let r, g, b;
    const tile = ((Math.floor(x / 0.35) + Math.floor(z / 0.25)) & 1) === 0;
    if (Math.abs(x) > STREET_HALF - 1.6) {
      // sidewalks: light stone
      r = g = b = 0.62 + (tile ? 0.04 : 0);
      g += 0.01;
    } else {
      r = 0.42 + (tile ? 0.05 : 0);
      g = 0.39 + (tile ? 0.04 : 0);
      b = 0.35;
    }
    const fz = z - Math.round(z);
    if (Math.abs(fz) < 0.015 && Math.abs(x) < STREET_HALF - 1.6) {
      // white cross line every metre, yellow every 5 m
      const five = Math.round(z) % 5 === 0;
      r = 0.95;
      g = five ? 0.85 : 0.95;
      b = five ? 0.2 : 0.95;
    }
    if (Math.abs(x) < 0.06 && z <= 0 && z >= -3) {
      // 1 m ruler: 10 cm black/white segments
      const seg = Math.floor(-z / 0.1) & 1;
      r = g = b = seg ? 0.05 : 0.97;
    }
    const d = Math.hypot(x, z);
    if (d > 0.55 && d < 0.62) {
      r = 0.1;
      g = 0.85;
      b = 0.95; // spawn ring
    }
    emit(x, 0.002, z, gS, gS * 0.08, gS, 1, jitter(r, 0.04), jitter(g, 0.04), jitter(b, 0.04));
  }

  // ---- facades with windows (planes x = +/-6), 10 m wide buildings ----
  const palette = [
    [0.78, 0.62, 0.48],
    [0.86, 0.8, 0.66],
    [0.62, 0.36, 0.3],
    [0.9, 0.88, 0.82],
    [0.55, 0.6, 0.66],
    [0.8, 0.7, 0.4],
  ];
  const heights = [];
  for (let b = 0; b < 8; b++) heights.push(8 + Math.floor(rnd() * 7));
  const fArea = 2 * (Z_NEAR - Z_FAR) * 11;
  const fS = Math.sqrt(fArea / Math.max(1, budget.facades)) * 0.75;
  for (let k = 0; k < budget.facades; k++) {
    const side = rnd() < 0.5 ? -1 : 1;
    const z = Z_NEAR - rnd() * (Z_NEAR - Z_FAR);
    const bi = Math.min(7, Math.floor((Z_NEAR - z) / 10));
    const h = heights[(bi + (side > 0 ? 3 : 0)) % 8];
    const y = rnd() * h;
    let [r, g, b] = palette[(bi * 2 + (side > 0 ? 1 : 0)) % palette.length];
    // windows: 1.2 x 1.5 m every 2.5 m, from the second floor up
    const wz = ((z % 2.5) + 2.5) % 2.5;
    const wy = y % 3.2;
    if (y > 2.8 && wz > 0.6 && wz < 1.8 && wy > 0.9 && wy < 2.4) {
      r = 0.16;
      g = 0.22;
      b = 0.32;
    }
    // ground floor shop band
    if (y < 0.35) r = g = b = 0.3;
    // landmark: red door on the left at z = -6
    if (side < 0 && Math.abs(z + 6) < 0.6 && y < 2.2) {
      r = 0.85;
      g = 0.08;
      b = 0.06;
    }
    const x = side * (STREET_HALF + (rnd() - 0.5) * 0.04);
    emit(x, y, z, fS * 0.1, fS, fS, 1, jitter(r, 0.05), jitter(g, 0.05), jitter(b, 0.05));
  }

  // ---- trees: trunks + canopies along both sidewalks ----
  const treeZ = [-3, -13, -23, -33, -43, -53];
  const perTree = Math.floor(budget.trees / (treeZ.length * 2));
  for (const tz of treeZ) {
    for (const side of [-1, 1]) {
      const cx = side * 4.6;
      const cz = tz + (side > 0 ? 5 : 0);
      for (let k = 0; k < perTree; k++) {
        if (k < perTree * 0.12) {
          const a = rnd() * Math.PI * 2;
          emit(cx + Math.cos(a) * 0.15, rnd() * 2.6, cz + Math.sin(a) * 0.15, 0.05, 0.12, 0.05, 1, 0.35, 0.25, 0.15);
        } else {
          // canopy: fuzzy ellipsoid shell
          const u = rnd() * 2 - 1;
          const a = rnd() * Math.PI * 2;
          const s = Math.sqrt(1 - u * u);
          const rr = 1.6 * (0.75 + 0.25 * rnd());
          const g = 0.35 + 0.3 * rnd();
          emit(cx + s * Math.cos(a) * rr, 3.6 + u * rr * 0.9, cz + s * Math.sin(a) * rr, 0.12, 0.12, 0.12, 0.9, 0.12 + 0.1 * rnd(), g, 0.1);
        }
      }
    }
  }

  // ---- landmarks: striped tower at the end of the street, posts every 5 m ----
  const lm = n - i;
  const posts = Math.floor(lm * 0.35);
  for (let k = 0; k < posts; k++) {
    const zi = Math.floor(rnd() * 14); // z = 0, -5, ..., -65
    const z = -5 * zi;
    if (z < Z_FAR) continue;
    const side = rnd() < 0.5 ? -1 : 1;
    const y = rnd() * 1.2;
    const col = zi % 2 === 0 ? [0.95, 0.75, 0.1] : [0.95, 0.35, 0.1];
    emit(side * 3.9 + (rnd() - 0.5) * 0.08, y, z + (rnd() - 0.5) * 0.08, 0.04, 0.04, 0.04, 1, ...col);
  }
  while (i < n) {
    const a = rnd() * Math.PI * 2;
    const y = rnd() * 24;
    const stripe = Math.floor(y / 2) & 1;
    emit(Math.cos(a) * 1.5, y, Z_FAR - 2 + Math.sin(a) * 1.5, 0.12, 0.12, 0.12, 1, 0.95, stripe ? 0.95 : 0.1, stripe ? 0.95 : 0.1);
  }
  return { count: i, bounds: { x: [-STREET_HALF, STREET_HALF], z: [Z_FAR - 4, Z_NEAR], y: [0, 24] } };
}
