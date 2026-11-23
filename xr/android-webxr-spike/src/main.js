// PATCHWORK T-005 — Galaxy S23 Chrome WebXR motion-coupled navigation spike.
//
// Three ways to run the same participant pipeline:
//   'xr'     immersive-ar + camera-access on Android Chrome (the real test)
//   'mock'   scripted XR-shaped data on any desktop / headless browser (?mock=1)
//   'viewer' non-XR viewer-tier preview (no camera, no recording)
// See README.md for the feature -> file map.

import * as THREE from 'three';
import { parseConfig } from './config.js';
import { createTwinScene } from './scene/twin-scene.js';
import { ModeState } from './nav/mode-state.js';
import { Locomotion } from './nav/locomotion.js';
import { StepDetector, STEP_DEFAULTS } from './nav/step-detector.js';
import { TrackingMonitor, TRACKING_LABEL_KO } from './xr/tracking-state.js';
import { CameraCapture } from './xr/camera-capture.js';
import { MockXRSource } from './xr/mock-xr.js';
import { DepthProximity, DEPTH_SESSION_INIT } from './xr/depth-proximity.js';
import { FpsMeter } from './ui/perf.js';
import { SessionRecorder } from './record/session-recorder.js';
import { openStore } from './record/store.js';
import { JpegEncoder } from './record/jpeg-encoder.js';
import { prepareExport } from './record/export-session.js';
import { writeSessionZip, BlobSink } from './record/zip-export.js';
import { REGIONS, SCENES, METHODS, PSEUDONYM_RE, DEVICE_ID_RE } from './record/contract.js';
import { MotionInput, GeoInput, permissionState } from './sensors.js';

/* global __BUILD__ */
const BUILD = __BUILD__;
const cfg = parseConfig(location.search);
const $ = (id) => document.getElementById(id);
const nowS = () => performance.now() / 1000;

// ------------------------------------------------------------------ renderer
const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, powerPreference: 'high-performance' });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.domElement.id = 'gl';
renderer.xr.enabled = true;
renderer.xr.setFramebufferScaleFactor(cfg.fb_scale);
$('app').prepend(renderer.domElement);

const twin = createTwinScene(renderer, cfg);
const camera = new THREE.PerspectiveCamera(62, window.innerWidth / window.innerHeight, 0.05, 1000);
camera.position.set(0, 1.6, 3);

window.addEventListener('resize', () => {
  if (renderer.xr.isPresenting) return;
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// ------------------------------------------------------------------ state
const app = {
  mode: 'start', // start | viewer | participant
  kind: null, // xr | mock
  store: null,
  encoder: null,
  capture: null,
  recorder: null,
  modeState: null,
  loco: null,
  steps: new StepDetector(),
  tracking: null,
  fps: new FpsMeter(),
  depth: null,
  mock: null,
  session: null,
  walking: false,
  stepCount: 0,
  pipOn: cfg.pip,
  pipLarge: false,
  lastT: null,
  t0: null,
  pressTimer: null,
  pressActive: false,
  gaze: { since: null, x: 0, z: 0, p: 0 },
  contextLost: false,
  captureError: null,
  heapMaxMb: null,
  lastHud: 0,
  thumbUrl: null,
  exportAfterEnd: false,
  outdoorSince: null,
  auto: null,
  device: { model: 'Samsung Galaxy S23', os_version: '' },
  lastSessionKey: null,
};
const motion = new MotionInput(onMotionSample);
const geo = new GeoInput((pos) => app.recorder?.gps(pos));

window.__t005 = { cfg, build: BUILD, app, twin, lastExport: null, hud: () => hudSnapshot(), errors: [] };
window.addEventListener('error', (e) => window.__t005.errors.push(String(e.message)));
window.addEventListener('unhandledrejection', (e) => window.__t005.errors.push(String(e.reason?.message || e.reason)));

// ------------------------------------------------------------------ settings
const SETTINGS_KEY = 'pw.t005.settings';

function randomPseudonym() {
  const a = new Uint8Array(6);
  crypto.getRandomValues(a);
  return 'p-' + [...a].map((b) => (b % 36).toString(36)).join('') + 'x5';
}

function loadSettings() {
  let s = {};
  try {
    s = JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}');
  } catch {
    s = {};
  }
  return {
    region_id: s.region_id ?? '',
    area_slug: s.area_slug ?? '',
    start_point: s.start_point ?? '',
    scene_code: s.scene_code ?? 'S9',
    method_code: s.method_code ?? 'M2',
    pseudonym_id: s.pseudonym_id || randomPseudonym(),
    device_id: s.device_id || 's23',
    gps_enabled: s.gps_enabled ?? false,
    consent_recorded_utc: s.consent_recorded_utc ?? null,
  };
}

function saveSettings(s) {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(s));
}

function fillSettingsForm() {
  const s = loadSettings();
  saveSettings(s);
  const region = $('region');
  region.innerHTML = '<option value="">— 선택 —</option>' + REGIONS.map((r) => `<option value="${r.id}">${r.id} (${r.name})</option>`).join('');
  $('scene').innerHTML = SCENES.map(([c, n, env]) => `<option value="${c}">${c} ${n} (${env === 'indoor' ? '실내' : '실외'})</option>`).join('');
  $('method').innerHTML = METHODS.map(([c, n]) => `<option value="${c}">${c} ${n}</option>`).join('');
  const f = $('settings');
  f.region_id.value = s.region_id;
  f.area_slug.value = s.area_slug;
  f.start_point.value = s.start_point;
  f.scene_code.value = s.scene_code;
  f.method_code.value = s.method_code;
  f.pseudonym_id.value = s.pseudonym_id;
  f.device_id.value = s.device_id;
  f.gps_enabled.checked = s.gps_enabled;
  f.consent.checked = Boolean(s.consent_recorded_utc);
  f.addEventListener('change', (e) => {
    const cur = loadSettings();
    const next = {
      ...cur,
      region_id: f.region_id.value,
      area_slug: f.area_slug.value.trim(),
      start_point: f.start_point.value.trim(),
      scene_code: f.scene_code.value,
      method_code: f.method_code.value,
      pseudonym_id: f.pseudonym_id.value.trim(),
      device_id: f.device_id.value.trim(),
      gps_enabled: f.gps_enabled.checked,
      consent_recorded_utc: f.consent.checked ? cur.consent_recorded_utc || new Date().toISOString() : null,
    };
    saveSettings(next);
    if (e.target === f.gps_enabled && f.gps_enabled.checked) GeoInput.primePermission();
    refreshStartButtons();
  });
}

function settingsProblems(s) {
  const p = [];
  if (!s.region_id) p.push('지역을 고르세요');
  if (s.region_id === 'zz-misc' && !s.area_slug) p.push('zz-misc는 하위 구역 이름이 필요합니다');
  if (s.region_id === 'zz-misc' && !s.gps_enabled && !s.start_point) p.push('zz-misc는 GPS 기록 또는 시작 지점 좌표가 필요합니다');
  if (!PSEUDONYM_RE.test(s.pseudonym_id)) p.push('가명 ID 형식: p-로 시작, 소문자·숫자 6~16자');
  if (!DEVICE_ID_RE.test(s.device_id)) p.push('기기 토큰 형식 오류');
  if (!s.consent_recorded_utc) p.push('참가자 동의가 필요합니다');
  return p;
}

function sessionSettings(kind) {
  const s = loadSettings();
  return {
    ...s,
    device_id: kind === 'mock' ? 'mock' : s.device_id,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
  };
}

// ------------------------------------------------------------------ start screen
let xrSupported = false;

async function detectSupport() {
  const el = $('support');
  const lines = [];
  if (!window.isSecureContext) lines.push('HTTPS가 아닙니다 → WebXR 불가');
  if (!navigator.xr) {
    lines.push('이 브라우저에는 WebXR이 없습니다 → 관람자 미리보기만 가능 (참가자: 안드로이드 크롬)');
  } else {
    try {
      xrSupported = await navigator.xr.isSessionSupported('immersive-ar');
    } catch {
      xrSupported = false;
    }
    lines.push(
      xrSupported
        ? 'immersive-ar 지원 ✓ (카메라 접근은 시작할 때 확인)'
        : 'immersive-ar 미지원 → 안드로이드 크롬 + Google Play AR 서비스가 필요합니다. 관람자 미리보기는 가능',
    );
  }
  el.textContent = lines.join(' · ');
  el.classList.toggle('bad', !xrSupported);
  refreshStartButtons();
}

function refreshStartButtons() {
  const probs = settingsProblems(loadSettings());
  $('btnAR').disabled = !xrSupported || probs.length > 0;
  $('btnMock').disabled = probs.length > 0;
  $('startMsg').textContent = probs.join(' · ');
}

async function refreshSessions() {
  if (!app.store) return;
  const list = await app.store.listSessions();
  const ul = $('sessions');
  ul.innerHTML = '';
  for (const s of list) {
    const n = await app.store.countFrames(s.key);
    const li = document.createElement('li');
    const sim = s.simulated ? ' <b>[모의]</b>' : '';
    li.innerHTML = `${new Date(s.created_utc).toLocaleString()}${sim} · 프레임 <b>${n}</b> · ${s.settings?.region_id || '?'} ${s.settings?.scene_code || ''}
      ${s.session_id ? ` · <code>${s.session_id}</code>` : ''}${s.ended ? '' : ' · <span class="muted">종료 기록 없음</span>'}
      <div class="buttons"><button data-exp="${s.key}">내보내기</button><button data-del="${s.key}">삭제</button></div>`;
    ul.appendChild(li);
  }
  ul.querySelectorAll('[data-exp]').forEach((b) => (b.onclick = () => exportSession(b.dataset.exp)));
  ul.querySelectorAll('[data-del]').forEach(
    (b) =>
      (b.onclick = async () => {
        if (!confirm('이 세션의 프레임을 기기에서 영구 삭제할까요?')) return;
        await app.store.deleteSession(b.dataset.del);
        refreshSessions();
      }),
  );
  try {
    const est = await navigator.storage?.estimate?.();
    if (est) $('storage').textContent = `사용 ${(est.usage / 1e6).toFixed(0)} MB / 여유 ${((est.quota - est.usage) / 1e9).toFixed(1)} GB`;
  } catch {
    /* ignore */
  }
}

function show(id) {
  for (const s of ['start', 'denied', 'exportPanel']) $(s).classList.toggle('hidden', s !== id);
  $('overlay').classList.toggle('hidden', id !== 'overlay');
}

async function gatherDeviceInfo() {
  const d = { model: 'Samsung Galaxy S23', os_version: '' };
  try {
    const h = await navigator.userAgentData?.getHighEntropyValues?.(['model', 'platformVersion', 'fullVersionList']);
    if (h) {
      const names = { S911: 'Samsung Galaxy S23', S916: 'Samsung Galaxy S23+', S918: 'Samsung Galaxy S23 Ultra' };
      const m = /SM-(S91[168])/.exec(h.model || '');
      d.model = m ? `${names[m[1]]} (${h.model})` : h.model ? `${h.model}` : 'unknown (userAgentData empty)';
      if (h.platformVersion) d.os_version = `Android ${h.platformVersion}`;
      const chrome = (h.fullVersionList || []).find((b) => /Chrome/.test(b.brand));
      if (chrome) d.chrome = chrome.version;
    }
  } catch {
    /* ignore */
  }
  const ua = navigator.userAgent;
  d.runtime = `Chrome/${d.chrome || (/Chrome\/([\d.]+)/.exec(ua) || [])[1] || '?'}; WebXR immersive-ar + camera-access (ARCore via Play Services for AR)`.slice(0, 120);
  d.user_agent = ua;
  app.device = d;
}

// ------------------------------------------------------------------ participant (shared by xr + mock)
async function beginParticipant(kind, worldFrame) {
  const settings = sessionSettings(kind);
  app.kind = kind;
  app.mode = 'participant';
  app.lastT = null;
  app.t0 = null;
  app.stepCount = 0;
  app.walking = false;
  app.pipLarge = false;
  app.captureError = null;
  app.contextLost = false;
  app.steps = new StepDetector();
  app.fps = new FpsMeter();
  app.tracking = new TrackingMonitor();
  app.modeState = new ModeState({ baseMode: 'remote', scale: cfg.scale });
  app.loco = new Locomotion({ gain: app.modeState.effectiveGain, stepLen: cfg.step_len });
  if (!app.depth) app.depth = new DepthProximity({ requested: false, nearM: cfg.near_m });
  try {
    app.capture = new CameraCapture(renderer.getContext());
  } catch (e) {
    app.capture = null;
    app.captureError = `캡처 초기화 실패: ${e.message}`;
  }
  app.recorder = new SessionRecorder({
    store: app.store,
    modeState: app.modeState,
    settings,
    capture: { hz: cfg.cap_hz, scale: cfg.cap_scale, quality: cfg.cap_q },
    app: { version: `${BUILD.version}+${BUILD.id}`.slice(0, 40), build: BUILD.id, runtime: app.device.runtime, user_agent: app.device.user_agent },
    device: { model: kind === 'mock' ? 'SIMULATED mock-xr (desktop/headless)' : app.device.model, os_version: app.device.os_version },
    simulated: kind === 'mock',
  });
  app.recorder.statsProvider = collectStats;
  app.lastSessionKey = app.recorder.key;
  await app.recorder.start(worldFrame);
  twin.world.position.set(0, 0, 0);
  const ms = await motion.start({ simulateDenied: kind === 'mock' && cfg.mock_deny === 'motion' });
  if (kind === 'mock' && cfg.mock_deny !== 'motion') motion.status = 'ok';
  if (settings.gps_enabled) geo.start();
  try {
    await navigator.storage?.persist?.();
  } catch {
    /* ignore */
  }
  $('overlay').classList.remove('viewer');
  $('viewerInfo').classList.add('hidden');
  $('thumb').classList.add('hidden');
  show('overlay');
  updateControls();
  app.recorder.event('participant_start', nowS(), { kind, motion: ms, cfg: { scale: cfg.scale, cap_hz: cfg.cap_hz, cap_scale: cfg.cap_scale, bg: cfg.bg, fb_scale: cfg.fb_scale, depth: cfg.depth } });
}

function collectStats() {
  const mem = performance.memory;
  if (mem) app.heapMaxMb = Math.max(app.heapMaxMb || 0, Math.round(mem.usedJSHeapSize / 1e6));
  const tr = app.tracking;
  return {
    tracking: tr
      ? {
          counts: { ...tr.counts },
          seconds_by_state: Object.fromEntries(Object.entries(tr.time).map(([k, v]) => [k, Math.round(v * 10) / 10])),
          events: tr.events.slice(-300),
        }
      : null,
    steps: {
      counted_for_walking: app.stepCount,
      detector_total: app.steps.count,
      detector_rejected: app.steps.rejected,
      step_len_m: cfg.step_len,
      thresholds: STEP_DEFAULTS,
      motion_status: motion.status,
    },
    locomotion: app.loco
      ? { gain: app.modeState.scale, real_distance_m: round2(app.loco.realDistance), virtual_distance_m: round2(app.loco.virtDistance) }
      : null,
    perf: {
      ...app.fps.summary(),
      splat_count: twin.info.splatCount,
      splat_source: twin.info.source,
      js_heap_max_mb: app.heapMaxMb,
      framebuffer_scale: cfg.fb_scale,
      drawing_buffer: [renderer.getContext().drawingBufferWidth, renderer.getContext().drawingBufferHeight],
    },
    depth: app.depth?.summary(),
    capture_gl: app.capture ? { ...app.capture.stats } : { error: app.captureError },
    jpeg_encoder: app.encoder?.kind,
    gps_status: geo.status,
    context_lost: app.contextLost,
  };
}

const round2 = (x) => Math.round(x * 100) / 100;

function onMotionSample(t, ax, ay, az, gx, gy, gz) {
  if (app.mode !== 'participant') return;
  app.recorder?.imu(t, ax, ay, az, gx, gy, gz);
  const n = app.steps.push(t, ax, ay, az);
  if (n && app.walking && app.modeState.mode === 'remote') {
    for (let k = 0; k < n; k++) app.loco.addStep(app.modeState.scale);
    app.stepCount += n;
  }
}

/** Seated mode (06 doc 2, mode C): long-press glides forward, floor gaze dwell glides there. */
function updateSeatedInput(real, fwd, t) {
  const loco = app.loco;
  const seated = app.modeState.mode === 'seated';
  $('reticle').classList.toggle('hidden', !seated);
  $('seatHint').classList.toggle('hidden', !seated);
  if (!seated) {
    loco.glideSpeed = 0;
    loco.glideTarget = null;
    app.gaze.since = null;
    return;
  }
  if (app.pressActive) {
    loco.glideTarget = null;
    loco.glideSpeed = cfg.seat_speed;
    app.gaze.since = null;
    setReticle(0);
    return;
  }
  if (loco.glideTarget) return; // gliding to a gaze target
  loco.glideSpeed = 0;
  const eyeY = real.y;
  if (fwd.y < -0.17 && eyeY > 0.3) {
    const s = -eyeY / fwd.y;
    const tx = loco.virt.x + s * fwd.x;
    const tz = loco.virt.z + s * fwd.z;
    const dist = Math.hypot(tx - loco.virt.x, tz - loco.virt.z);
    if (dist > 0.8 && dist < 15) {
      if (app.gaze.since === null || Math.hypot(tx - app.gaze.x, tz - app.gaze.z) > 0.12 + 0.06 * dist) {
        app.gaze = { since: t, x: tx, z: tz, p: 0 };
      }
      const p = (t - app.gaze.since) / cfg.gaze_dwell;
      setReticle(Math.min(1, p));
      if (p >= 1) {
        loco.glideTarget = { x: tx, z: tz };
        loco.glideSpeed = cfg.seat_speed;
        app.gaze.since = null;
        app.recorder.event('gaze_move', t, { dist_m: round2(dist) });
      }
      return;
    }
  }
  app.gaze.since = null;
  setReticle(0);
}

function setReticle(p) {
  $('reticle').firstElementChild.style.setProperty('--p', String(p));
}

/** One participant frame (XR or mock). src: pose/proj/camera data of this frame. */
function participantFrame(tMs, src) {
  const t = tMs / 1000;
  if (app.t0 === null) app.t0 = t;
  const dt = app.lastT === null ? 0 : t - app.lastT;
  app.lastT = t;
  app.fps.frame(tMs);
  const trk = app.tracking.update(t, src.pose ? { x: src.pose.position[0], y: src.pose.position[1], z: src.pose.position[2], emulated: src.pose.emulated } : null);
  if (src.accel) for (const a of src.accel) motion.inject(...a);

  if (src.pose) {
    const m = src.pose.matrix;
    const fwd = { x: -m[8], y: -m[9], z: -m[10] };
    const real = { x: src.pose.position[0], y: src.pose.position[1], z: src.pose.position[2] };
    updateSeatedInput(real, fwd, t);
    const r = app.loco.update(real, fwd, dt);
    twin.world.position.set(r.offset.x, 0, r.offset.z);
    twin.world.updateMatrixWorld(true);
  }
  twin.pip.update(src.pose?.matrix, src.proj, app.pipOn ? src.threeTex : null, src.camW && src.camH ? src.camW / src.camH : 0.46, app.pipLarge);

  if (app.kind === 'mock' && src.pose) {
    camera.matrixAutoUpdate = false;
    camera.matrix.fromArray(src.pose.matrix);
    camera.matrixWorld.copy(camera.matrix);
    camera.matrixWorldInverse.copy(camera.matrix).invert();
    camera.projectionMatrix.fromArray(src.proj);
    camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
  }
  renderer.render(twin.scene, camera);

  // ---- capture (after rendering; the camera texture is valid for this callback only)
  let rawGl = false;
  const ticket = app.recorder.frame(t, {
    pose: src.pose ? [...src.pose.position, ...src.pose.orientation] : null,
    proj: src.proj,
    camW: src.camW,
    camH: src.camH,
    tracking: trk,
    hasCamera: Boolean(src.glTex) && Boolean(app.capture) && !app.contextLost,
  });
  if (ticket) {
    try {
      app.capture.capture(src.glTex, ticket);
      rawGl = true;
    } catch (e) {
      app.recorder.abortFrame();
      app.captureError = `캡처 오류: ${e.message}`;
    }
  }
  if (app.capture && app.capture.pending.length) {
    rawGl = true;
    for (const d of app.capture.poll()) handleReadback(d);
  }
  if (rawGl) renderer.resetState();

  app.recorder.tick(t);
  if (tMs - app.lastHud > 250) {
    app.lastHud = tMs;
    updateHud(t);
  }
  if (app.auto) app.auto(t);
}

async function handleReadback({ ticket, pixels }) {
  if (!pixels) {
    app.recorder.abortFrame();
    return;
  }
  let blob;
  try {
    blob = await app.encoder.encode(pixels, ticket.w, ticket.h, cfg.cap_q);
  } catch (e) {
    app.recorder.abortFrame();
    app.captureError = `JPEG 오류: ${e.message}`;
    return;
  }
  try {
    const ok = await app.recorder.commitFrame(ticket, blob);
    if (ok) showThumb(blob);
  } catch (e) {
    app.captureError = `저장 오류: ${e.message}`;
  }
}

function showThumb(blob) {
  if (app.thumbUrl) URL.revokeObjectURL(app.thumbUrl);
  app.thumbUrl = URL.createObjectURL(blob);
  const img = $('thumb').querySelector('img');
  img.src = app.thumbUrl;
  $('thumb').classList.remove('hidden');
}

// ------------------------------------------------------------------ HUD
const MODE_KO = { remote: '원격 (B)', seated: '좌석 (C)' };

function bannerText(t) {
  if (app.contextLost) return ['WebGL 컨텍스트 손실 — 저장된 프레임은 안전합니다. 종료 후 다시 시작하세요', 'bad'];
  if (app.depth?.warning) return [`가까운 장애물 ${app.depth.nearest?.toFixed(2)} m — 멈추세요`, 'bad'];
  const st = app.tracking?.state;
  if (st === 'lost') return ['추적 상실 — 천천히 움직이고 밝은 곳·무늬 있는 곳을 비추세요 (프레임 저장 멈춤)', 'bad'];
  if (st === 'weak') return ['추적 약함 — 프레임 저장 보류', 'info'];
  if (app.recorder?.sizeMismatch) return ['화면이 회전되었습니다 — 세로로 돌려 주세요 (프레임 저장 멈춤)', 'info'];
  if (app.outdoorSince !== null && t - app.outdoorSince > 5) return ['이동 중 감지: 원격 몰입 금지 — 멈추세요 (06 문서 6장)', 'bad'];
  if (app.captureError) return [app.captureError, 'info'];
  if (app.walking && motion.status !== 'ok' && motion.status !== 'waiting')
    return ['동작 센서가 차단되어 걸음 감지를 할 수 없습니다 (사이트 설정 → 동작 센서 허용). 다른 기능은 정상', 'info'];
  if (app.t0 !== null && t - app.t0 > 1800 && (t - app.t0) % 1800 < 60) return ['30분 경과 — 잠시 쉬세요 (06 문서 6장)', 'info'];
  return null;
}

function updateHud(t) {
  const ms = app.modeState;
  const sim = app.kind === 'mock' ? '모의·' : '';
  $('hMode').textContent = sim + MODE_KO[ms.mode] + (ms.shutterClosed ? ' · 셔터 닫힘' : '');
  $('hScale').textContent = `×${ms.scale}${ms.shutterClosed ? ' (보류)' : ''}`;
  $('hFps').textContent = `${app.fps.fps1s.toFixed(0)} (1%↓ ${app.fps.low1.toFixed(0)})`;
  const pend = app.recorder.inFlight;
  $('hFrames').textContent = `${app.recorder.saved}${pend ? ` +${pend}` : ''}`;
  const walkState = motion.status === 'ok' || motion.status === 'waiting' ? (app.walking ? '켬' : '끔') : '불가';
  $('hSteps').textContent = `${app.stepCount} (${walkState})`;
  const st = app.tracking.state;
  const tr = $('hTrack');
  tr.textContent = `${TRACKING_LABEL_KO[st]} · 상실 ${app.tracking.counts.lost}`;
  tr.className = st === 'normal' ? 'ok' : st;
  $('hDist').textContent = `실제 ${app.loco.realDistance.toFixed(2)} m · 트윈 ${app.loco.virtDistance.toFixed(2)} m`;
  $('hBuild').textContent = BUILD.id;
  const mem = performance.memory ? ` · 힙 ${(performance.memory.usedJSHeapSize / 1e6).toFixed(0)} MB` : '';
  const el = app.t0 === null ? 0 : t - app.t0;
  const depth = app.depth?.requested ? ` · 깊이 ${app.depth.status === 'active' ? (app.depth.nearest ? app.depth.nearest.toFixed(2) + ' m' : '-') : app.depth.status}` : '';
  const gps = geo.status !== 'off' ? ` · GPS ${geo.status}` : '';
  const isz = app.recorder.imageSize;
  const cam = isz ? ` · 카메라 ${isz[0]}×${isz[1]} → 저장 ${Math.round(isz[0] * cfg.cap_scale)}×${Math.round(isz[1] * cfg.cap_scale)}` : '';
  $('hExtra').textContent = `스플랫 ${twin.info.splatCount.toLocaleString()} · 경과 ${fmtTime(el)}${mem}${depth}${gps} · 동작센서 ${motion.status}${cam}`;
  if (app.heapMaxMb !== null || performance.memory) collectHeap();
  // outdoor movement rule (06 doc 6.1): GPS speed > 1.5 m/s
  const sp = geo.lastFix?.coords?.speed;
  if (Number.isFinite(sp) && sp > 1.5) {
    if (app.outdoorSince === null) app.outdoorSince = t;
  } else app.outdoorSince = null;
  app.pipLarge = app.pipLarge || (app.outdoorSince !== null && t - app.outdoorSince > 5);
  const b = bannerText(t);
  const banner = $('banner');
  banner.classList.toggle('hidden', !b);
  if (b) {
    banner.textContent = b[0];
    banner.classList.toggle('info', b[1] === 'info');
  }
  const v = cfg.vignette ? Math.max(0, Math.min(0.85, (app.loco.virtSpeed - app.loco.realSpeed) / 2.5)) : 0;
  $('vignette').style.opacity = String(v);
}

function collectHeap() {
  const mem = performance.memory;
  if (mem) app.heapMaxMb = Math.max(app.heapMaxMb || 0, Math.round(mem.usedJSHeapSize / 1e6));
}

function fmtTime(s) {
  const m = Math.floor(s / 60);
  return `${String(m).padStart(2, '0')}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
}

function hudSnapshot() {
  const ids = ['hMode', 'hScale', 'hFps', 'hFrames', 'hSteps', 'hTrack', 'hDist', 'hBuild', 'hExtra'];
  const o = Object.fromEntries(ids.map((id) => [id, $(id).textContent]));
  o.banner = $('banner').classList.contains('hidden') ? null : $('banner').textContent;
  o.saved = app.recorder?.saved ?? 0;
  o.mode = app.modeState?.mode;
  o.scale = app.modeState?.scale;
  o.shutterClosed = app.modeState?.shutterClosed;
  o.tracking = app.tracking?.state;
  o.motion = motion.status;
  o.steps = app.stepCount;
  return o;
}

function updateControls() {
  const ms = app.modeState;
  if (!ms) return;
  const sh = $('btnShutter');
  sh.textContent = ms.shutterClosed ? '셔터 열기 (기록 재개)' : '셔터 닫기 (기록 멈춤 → 좌석)';
  sh.classList.toggle('closed', ms.shutterClosed);
  for (const b of $('scaleSeg').querySelectorAll('button')) {
    b.classList.toggle('on', Number(b.dataset.scale) === ms.scale);
    b.disabled = ms.shutterClosed;
  }
  $('btnWalk').classList.toggle('on', app.walking);
  $('btnWalk').disabled = ms.mode === 'seated';
  $('btnPip').classList.toggle('on', app.pipOn);
}

// ------------------------------------------------------------------ controls
async function onShutter() {
  if (app.mode !== 'participant') return;
  const t = nowS();
  const ms = app.modeState;
  if (!ms.shutterClosed) {
    ms.closeShutter(t); // frames stop at the next XR frame (ModeState.frameAllowed)
    app.loco.setGain(ms.effectiveGain);
    app.loco.pendingStep = 0;
    updateControls();
    await app.recorder.onShutterClosed(t);
  } else {
    ms.openShutter(t);
    app.loco.setGain(ms.effectiveGain);
    app.loco.glideSpeed = 0;
    app.loco.glideTarget = null;
    updateControls();
    await app.recorder.onShutterOpened(t);
  }
  updateHud(t);
}

function onScale(k) {
  if (app.mode !== 'participant') return;
  const t = nowS();
  if (app.modeState.setScale(k, t)) app.loco.setGain(app.modeState.effectiveGain);
  updateControls();
}

function onWalk() {
  if (app.mode !== 'participant') return;
  if (motion.status !== 'ok' && motion.status !== 'waiting') {
    app.walking = true; // shows the "걸음 감지 불가" banner
  } else app.walking = !app.walking;
  app.recorder.event('walking', nowS(), { on: app.walking, motion: motion.status });
  updateControls();
}

function bindControls() {
  $('btnShutter').onclick = onShutter;
  for (const b of $('scaleSeg').querySelectorAll('button')) b.onclick = () => onScale(Number(b.dataset.scale));
  $('btnWalk').onclick = onWalk;
  $('btnZero').onclick = () => app.loco?.resetOdometer();
  $('btnCenter').onclick = () => {
    app.loco?.recenter(0, 0);
    app.recorder?.event('recenter', nowS());
  };
  $('btnPip').onclick = () => {
    app.pipOn = !app.pipOn;
    updateControls();
  };
  $('btnExport').onclick = () => endParticipant(true);
  $('btnExit').onclick = () => endParticipant(false);
  // long-press anywhere outside the buttons = seated glide
  const ov = $('overlay');
  ov.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button, a, #viewerInfo')) return;
    clearTimeout(app.pressTimer);
    app.pressTimer = setTimeout(() => (app.pressActive = true), 300);
  });
  const up = () => {
    clearTimeout(app.pressTimer);
    app.pressActive = false;
  };
  ov.addEventListener('pointerup', up);
  ov.addEventListener('pointercancel', up);
  ov.addEventListener('pointerleave', up);
  // keep taps on the HUD from becoming XR 'select' events
  ov.addEventListener('beforexrselect', (e) => e.preventDefault());

  $('btnAR').onclick = startXR;
  $('btnMock').onclick = startMock;
  $('btnViewer').onclick = startViewer;
  $('btnRetry').onclick = startXR;
  $('btnDeniedViewer').onclick = startViewer;
  $('btnDeniedBack').onclick = backToStart;
  $('btnExportBack').onclick = backToStart;
  $('btnViewerExit').onclick = backToStart;
  $('btnMap').onclick = () => {
    viewer.map = !viewer.map;
  };
}

// ------------------------------------------------------------------ XR session
async function startXR() {
  const probs = settingsProblems(loadSettings());
  if (probs.length) {
    $('startMsg').textContent = probs.join(' · ');
    return;
  }
  app.depth = new DepthProximity({ requested: cfg.depth, nearM: cfg.near_m });
  const init = {
    requiredFeatures: ['camera-access'],
    optionalFeatures: ['local-floor', 'dom-overlay', ...(cfg.depth ? ['depth-sensing'] : [])],
    domOverlay: { root: $('overlay') },
    ...(cfg.depth ? { depthSensing: { ...DEPTH_SESSION_INIT } } : {}),
  };
  // The dom-overlay root must be displayed when the session starts (it becomes the
  // fullscreen element); reveal it synchronously, before the first await.
  $('overlay').classList.remove('viewer');
  $('viewerInfo').classList.add('hidden');
  show('overlay');
  let session;
  try {
    session = await navigator.xr.requestSession('immersive-ar', init); // needs the button's user activation
  } catch (err) {
    const cam = await permissionState('camera');
    const detail = `${err?.name || 'Error'}: ${err?.message || err} (camera permission: ${cam})`;
    if (cam === 'denied' || err?.name === 'NotAllowedError' || err?.name === 'SecurityError') {
      showDenied(detail);
    } else {
      show('start');
      $('startMsg').textContent = `AR 세션을 시작할 수 없습니다 — ${detail}. 크롬과 Google Play AR 서비스를 최신으로 업데이트하세요.`;
    }
    return;
  }
  const feats = session.enabledFeatures;
  if (feats && !feats.includes('camera-access')) {
    await session.end().catch(() => {});
    showDenied('세션은 시작됐지만 camera-access 기능이 허용되지 않았습니다');
    return;
  }
  app.session = session;
  let refType = 'local-floor';
  try {
    await session.requestReferenceSpace('local-floor');
  } catch {
    refType = 'local';
  }
  renderer.xr.setReferenceSpaceType(refType);
  await renderer.xr.setSession(session);
  const ref = renderer.xr.getReferenceSpace();
  ref?.addEventListener?.('reset', () => {
    app.tracking?.onReset(nowS());
    app.recorder?.event('refspace_reset', nowS());
  });
  app.depth.onSession(session);
  session.addEventListener('end', onXREnd);
  await beginParticipant('xr', refType === 'local' ? 'webxr_local' : 'webxr_local_floor');
  if (feats && !feats.includes('dom-overlay')) app.captureError = 'DOM 오버레이 미지원 — 버튼이 보이지 않으면 뒤로 가기로 종료하세요';
  renderer.setAnimationLoop(xrFrame);
}

function xrFrame(time, frame) {
  if (!frame || app.mode !== 'participant') return;
  const ref = renderer.xr.getReferenceSpace();
  const pose = frame.getViewerPose(ref);
  const src = { pose: null, proj: null, camW: 0, camH: 0, glTex: null, threeTex: null };
  if (pose) {
    const view = pose.views[0];
    const p = view.transform.position;
    const o = view.transform.orientation;
    src.pose = { position: [p.x, p.y, p.z], orientation: [o.x, o.y, o.z, o.w], matrix: view.transform.matrix, emulated: pose.emulatedPosition };
    src.proj = view.projectionMatrix;
    if (view.camera) {
      src.camW = view.camera.width;
      src.camH = view.camera.height;
      try {
        src.glTex = renderer.xr.getBinding().getCameraImage(view.camera);
      } catch (e) {
        app.captureError = `카메라 이미지 오류: ${e.message}`;
      }
      src.threeTex = renderer.xr.getCameraTexture(view.camera) || null;
    }
    app.depth?.update(frame, view);
  }
  participantFrame(time, src);
}

async function onXREnd() {
  app.session = null;
  renderer.setAnimationLoop(null);
  await finishParticipant('session end');
  if (app.exportAfterEnd) {
    app.exportAfterEnd = false;
    await exportSession(app.lastSessionKey);
  } else backToStart();
}

function showDenied(detail) {
  $('deniedDetail').textContent = detail || '';
  show('denied');
}

// ------------------------------------------------------------------ mock
async function startMock() {
  const probs = settingsProblems(loadSettings());
  if (probs.length) {
    $('startMsg').textContent = probs.join(' · ');
    return;
  }
  if (cfg.mock_deny === 'camera') {
    showDenied('모의 실행: 카메라 권한 거부를 흉내 냈습니다 (?mock_deny=camera)');
    return;
  }
  app.mock = new MockXRSource(renderer, cfg);
  app.depth = new DepthProximity({ requested: false, nearM: cfg.near_m });
  await beginParticipant('mock', 'webxr_local_floor');
  if (cfg.auto) app.auto = makeAutoScript();
  renderer.setAnimationLoop((tMs) => {
    if (app.mode !== 'participant') return;
    participantFrame(tMs, app.mock.frame(tMs));
  });
}

/** Scripted mock run for the headless smoke test (?mock=1&auto=1&dur=N). */
function makeAutoScript() {
  const D = cfg.dur;
  let t0 = null;
  const steps = [
    [0.12, () => onScale(10)],
    [0.2, () => onWalk()],
    [0.3, () => onShutter()],
    [0.45, () => onShutter()],
    [0.62, () => onScale(1)],
    [0.7, () => (app.pipLarge = true)],
  ];
  for (let i = 0; i < 10; i++) steps.push([0.5 + (i * 0.1) / D, () => onShutter()]);
  steps.sort((a, b) => a[0] - b[0]);
  let k = 0;
  let done = false;
  return (t) => {
    if (t0 === null) t0 = t;
    const u = (t - t0) / D;
    while (k < steps.length && u >= steps[k][0]) steps[k++][1]();
    if (!done && u >= 1) {
      done = true;
      endParticipant(true);
    }
  };
}

// ------------------------------------------------------------------ end / export
async function endParticipant(exportAfter) {
  if (app.mode !== 'participant') return;
  if (app.kind === 'xr' && app.session) {
    app.exportAfterEnd = exportAfter;
    await app.session.end().catch(() => onXREnd());
    return;
  }
  renderer.setAnimationLoop(null);
  await finishParticipant(exportAfter ? 'export' : 'session end');
  if (exportAfter) await exportSession(app.lastSessionKey);
  else backToStart();
}

async function finishParticipant(note) {
  if (app.mode !== 'participant') return;
  app.mode = 'finishing';
  app.auto = null;
  // let in-flight reads/encodes land (the GL context outlives the XR session)
  const deadline = performance.now() + 2500;
  while (app.recorder.inFlight > 0 && performance.now() < deadline) {
    if (app.capture?.pending.length) {
      for (const d of app.capture.poll(0)) await handleReadback(d);
      renderer.resetState();
    }
    await new Promise((r) => setTimeout(r, 30));
  }
  for (const tk of app.capture?.reset() || []) if (tk) app.recorder.abortFrame();
  await app.recorder.stop(note);
  motion.stop();
  geo.stop();
  app.mode = 'start';
}

function allocateSeq(date, device) {
  const key = `pw.t005.seq.${date}.${device}`;
  const next = Number(localStorage.getItem(key) || '0') + 1;
  localStorage.setItem(key, String(next));
  return next;
}

async function exportSession(key) {
  show('exportPanel');
  const msgs = $('exportMsgs');
  msgs.innerHTML = '';
  const link = $('exportLink');
  link.classList.add('hidden');
  $('btnShare').classList.add('hidden');
  const status = $('exportStatus');
  const prog = $('exportProgress');
  prog.value = 0;
  status.textContent = '기기 저장소에서 읽는 중…';
  const t0 = performance.now();
  const session = await app.store.getSession(key);
  if (!session) {
    status.textContent = '세션을 찾을 수 없습니다';
    return null;
  }
  const frames = await app.store.listFrameMeta(key);
  const imu = await app.store.getImuRows(key);
  const prep = prepareExport(session, frames, imu, { allocateSeq });
  const add = (text, cls) => {
    const li = document.createElement('li');
    li.textContent = text;
    li.className = cls;
    msgs.appendChild(li);
  };
  prep.errors.forEach((e) => add(e, 'err'));
  prep.warnings.forEach((w) => add(w, 'warn'));
  if (!prep.ok) {
    status.textContent = '내보낼 수 없습니다 — 아래 문제를 고친 뒤 세션 목록에서 다시 내보내세요';
    window.__t005.lastExport = { ok: false, errors: prep.errors };
    return null;
  }
  if (session.session_id !== prep.sessionId) {
    session.session_id = prep.sessionId;
    await app.store.putSession(session);
  }
  status.textContent = `zip 만드는 중… (${prep.images.length} 프레임)`;
  const blob = await writeSessionZip(prep, (fid) => app.store.getFrameImage(key, fid), new BlobSink(), (d, n) => {
    prog.value = d / n;
  });
  const secs = ((performance.now() - t0) / 1000).toFixed(1);
  const url = URL.createObjectURL(blob);
  link.href = url;
  link.download = prep.zipName;
  link.textContent = `zip 저장 (${(blob.size / 1e6).toFixed(1)} MB)`;
  link.classList.remove('hidden');
  status.textContent = `${prep.zipName} · ${prep.kept.length} 프레임 · ${(blob.size / 1e6).toFixed(1)} MB · ${secs} 초`;
  try {
    const file = new File([blob], prep.zipName, { type: 'application/zip' });
    if (navigator.canShare?.({ files: [file] })) {
      const sb = $('btnShare');
      sb.classList.remove('hidden');
      sb.onclick = () => navigator.share({ files: [file], title: prep.zipName }).catch(() => {});
    }
  } catch {
    /* ignore */
  }
  window.__t005.lastExport = { ok: true, name: prep.zipName, bytes: blob.size, frames: prep.kept.length, sessionId: prep.sessionId, seconds: Number(secs), warnings: prep.warnings };
  link.click(); // may be ignored without user activation; the button stays
  refreshSessions();
  return prep;
}

function backToStart() {
  app.mode = 'start';
  renderer.setAnimationLoop(null);
  show('start');
  refreshSessions();
  refreshStartButtons();
}

// ------------------------------------------------------------------ viewer tier preview
const viewer = { map: false, yaw: 0, pitch: 0, drag: null, t0: null, frames: 0 };
window.__t005.viewer = viewer;

function startViewer() {
  app.mode = 'viewer';
  app.fps = new FpsMeter();
  twin.world.position.set(0, 0, 0);
  twin.pip.mesh.visible = false;
  camera.matrixAutoUpdate = true;
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.fov = 62;
  camera.updateProjectionMatrix();
  $('overlay').classList.add('viewer');
  $('viewerInfo').classList.remove('hidden');
  $('reticle').classList.add('hidden');
  $('seatHint').classList.add('hidden');
  $('banner').classList.add('hidden');
  show('overlay');
  viewer.t0 = null;
  viewer.frames = 0;
  renderer.setAnimationLoop(viewerFrame);
}

function viewerFrame(tMs) {
  if (app.mode !== 'viewer') return;
  if (viewer.t0 === null) viewer.t0 = tMs;
  const t = (tMs - viewer.t0) / 1000;
  app.fps.frame(tMs);
  viewer.frames += 1;
  if (viewer.map) {
    camera.position.set(0, 48, -26);
    camera.up.set(0, 0, -1);
    camera.lookAt(0, 0, -26);
  } else {
    // guided path: walk the street at 0.8 m/s and back (ping-pong), eye height 1.6 m
    const L = 56;
    const u = (t * 0.8) % (2 * L);
    const z = 4 - (u < L ? u : 2 * L - u);
    const dir = u < L ? -1 : 1;
    const x = 0.8 * Math.sin(t * 0.15);
    camera.up.set(0, 1, 0);
    camera.position.set(x, 1.6, z);
    const yaw = viewer.yaw + (dir > 0 ? Math.PI : 0);
    camera.lookAt(x + Math.sin(yaw) * -1 * Math.cos(viewer.pitch), 1.6 + Math.sin(viewer.pitch), z - Math.cos(yaw) * Math.cos(viewer.pitch));
  }
  renderer.render(twin.scene, camera);
  if (tMs - app.lastHud > 250) {
    app.lastHud = tMs;
    $('hMode').textContent = viewer.map ? '관람자 · 지도' : '관람자 · 경로';
    $('hScale').textContent = '-';
    $('hFps').textContent = `${app.fps.fps1s.toFixed(0)} (1%↓ ${app.fps.low1.toFixed(0)})`;
    $('hFrames').textContent = '0 (기록 없음)';
    $('hSteps').textContent = '-';
    $('hTrack').textContent = '-';
    $('hTrack').className = '';
    $('hDist').textContent = '-';
    $('hBuild').textContent = BUILD.id;
    $('hExtra').textContent = `스플랫 ${twin.info.splatCount.toLocaleString()} · ${twin.info.source}${twin.info.error ? ' · 오류: ' + twin.info.error : ''}`;
  }
}

renderer.domElement.addEventListener('pointerdown', (e) => {
  if (app.mode === 'viewer') viewer.drag = { x: e.clientX, y: e.clientY, yaw: viewer.yaw, pitch: viewer.pitch };
});
window.addEventListener('pointermove', (e) => {
  if (app.mode !== 'viewer' || !viewer.drag) return;
  viewer.yaw = viewer.drag.yaw - (e.clientX - viewer.drag.x) * 0.005;
  viewer.pitch = Math.max(-1.2, Math.min(1.2, viewer.drag.pitch - (e.clientY - viewer.drag.y) * 0.005));
});
window.addEventListener('pointerup', () => (viewer.drag = null));

renderer.domElement.addEventListener('webglcontextlost', (e) => {
  e.preventDefault();
  app.contextLost = true;
  window.__t005.errors.push('webglcontextlost');
});

// ------------------------------------------------------------------ boot
async function boot() {
  document.querySelectorAll('[data-build]').forEach((el) => (el.textContent = BUILD.id));
  $('splatInfo').textContent = ` · 스플랫: ${twin.info.source} (${twin.info.splatCount.toLocaleString()}개)`;
  fillSettingsForm();
  bindControls();
  app.store = await openStore();
  app.encoder = new JpegEncoder();
  gatherDeviceInfo();
  await detectSupport();
  await refreshSessions();
  show('start');
  window.__t005.ready = true;
  // dev/test shortcuts
  if (cfg.mock && cfg.auto) startMock();
  else if (new URLSearchParams(location.search).get('viewer') === '1') startViewer();
}

boot().catch((e) => {
  window.__t005.errors.push(String(e?.message || e));
  $('startMsg').textContent = `초기화 오류: ${e?.message || e}`;
});

