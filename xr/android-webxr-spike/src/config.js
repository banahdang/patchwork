// URL-parameter configuration for the T-005 spike.
// Every tunable has a default, a clamp and a one-line meaning so that
// field tests can change behaviour without a rebuild (README lists them).

export const DEFAULTS = Object.freeze({
  // splat scene
  splat: '', // URL of a .spz/.ply/.splat/.ksplat/.sog file; empty = procedural scene
  n: 250000, // procedural splat count (clamped to 1,000,000: T-005 perf budget)
  seed: 7, // procedural scene RNG seed
  splat_pos: '0,0,0', // position of an external splat (metres, world frame)
  splat_quat: '0,0,0,1', // rotation of an external splat (x,y,z,w)
  splat_flip: 0, // 1 = rotate external splat 180 deg about X (OpenCV-style y-down data)
  splat_scale: 1, // uniform scale of an external splat
  // capture
  cap_hz: 2, // frames per second written to the session (frame_selection = interval)
  cap_scale: 0.5, // stored image size / camera image size
  cap_q: 0.9, // JPEG quality
  // locomotion
  scale: 3, // initial translation gain (1, 3 or 10)
  step_len: 0.7, // metres of real-equivalent walking per detected in-place step (multiplied by the gain)
  seat_speed: 1.4, // m/s glide speed in seated mode (long-press / gaze), not multiplied by the gain
  gaze_dwell: 1.5, // seconds of stable gaze at the floor before a seated glide starts
  // display
  bg: 'sky', // 'sky' = opaque twin (magic window), 'pass' = camera passthrough where no splats
  pip: 1, // 1 = show the live camera picture-in-picture (safety)
  fb_scale: 1, // WebXR framebuffer scale factor (lower = fewer pixels to shade, for the fps test)
  vignette: 0, // 1 = comfort vignette while the virtual speed exceeds the real one
  // optional features
  depth: 0, // 1 = request WebXR depth-sensing (ARCore depth) for a proximity warning
  near_m: 0.6, // proximity warning distance (depth flag)
  // dev / test
  mock: 0, // 1 = simulated XR source (desktop/headless); data is marked SIMULATED
  auto: 0, // 1 = scripted run (mock only): shutter, scale changes, export
  dur: 20, // scripted run length in seconds (mock auto)
  mock_deny: '', // 'camera' | 'motion' : simulate a denied permission (mock only)
  mock_cam_w: 540, // simulated camera image width (texels)
  mock_cam_h: 1170, // simulated camera image height (texels)
  // T-012 test mode
  test: 0, // 1 = open the guided test mode (ST-01..ST-10) at start
  sim: 0, // 1 = virtual-clock simulation of the test mode (needs mock=1): no real user, no real phone
  sim_run: '', // comma list of scenario ids the simulated participant performs, e.g. ST-01,ST-04
  sim_render: 0, // 1 = also render the 3D scene in the simulation (slow in headless Chrome)
  fault: '', // simulation only: shutter_save | fps_drop | track_loss | scale_jump | step_blind (defect injection)
});

const CLAMPS = {
  n: [1000, 1000000],
  cap_hz: [0.2, 10],
  cap_scale: [0.1, 1],
  cap_q: [0.5, 0.98],
  step_len: [0.2, 1.2],
  seat_speed: [0.2, 5],
  gaze_dwell: [0.5, 5],
  near_m: [0.2, 3],
  dur: [5, 900],
  mock_cam_w: [32, 4096],
  mock_cam_h: [32, 4096],
  splat_scale: [0.001, 1000],
  fb_scale: [0.25, 1],
};

export const ALLOWED_SCALES = Object.freeze([1, 3, 10]);

function clamp(v, [lo, hi]) {
  return Math.min(hi, Math.max(lo, v));
}

export function parseVec(text, n, fallback) {
  const parts = String(text).split(',').map((s) => Number(s.trim()));
  if (parts.length !== n || parts.some((x) => !Number.isFinite(x))) return fallback.slice();
  return parts;
}

/** Parse a query string (e.g. location.search) into a frozen config object. */
export function parseConfig(search = '') {
  const params = new URLSearchParams(search);
  const cfg = {};
  for (const [key, def] of Object.entries(DEFAULTS)) {
    const raw = params.get(key);
    if (raw === null || raw === '') {
      cfg[key] = def;
      continue;
    }
    if (typeof def === 'number') {
      const v = Number(raw);
      cfg[key] = Number.isFinite(v) ? (CLAMPS[key] ? clamp(v, CLAMPS[key]) : v) : def;
    } else {
      cfg[key] = raw;
    }
  }
  cfg.n = Math.round(cfg.n);
  if (!ALLOWED_SCALES.includes(cfg.scale)) cfg.scale = DEFAULTS.scale;
  cfg.splatPos = parseVec(cfg.splat_pos, 3, [0, 0, 0]);
  cfg.splatQuat = parseVec(cfg.splat_quat, 4, [0, 0, 0, 1]);
  cfg.mock = cfg.mock === 1;
  cfg.test = cfg.test === 1;
  cfg.sim = cfg.sim === 1 && cfg.mock;
  cfg.sim_render = cfg.sim_render === 1;
  if (!['', 'shutter_save', 'fps_drop', 'track_loss', 'scale_jump', 'step_blind'].includes(cfg.fault) || !cfg.sim) cfg.fault = '';
  cfg.auto = cfg.auto === 1 && cfg.mock;
  cfg.depth = cfg.depth === 1;
  cfg.pip = cfg.pip === 1;
  cfg.vignette = cfg.vignette === 1;
  cfg.splat_flip = cfg.splat_flip === 1;
  if (!['sky', 'pass'].includes(cfg.bg)) cfg.bg = 'sky';
  if (!['', 'camera', 'motion'].includes(cfg.mock_deny)) cfg.mock_deny = '';
  return Object.freeze(cfg);
}
