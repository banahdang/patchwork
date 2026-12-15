// Build a T-001 session folder (ADR 0001 section 5.2, schema 1.1.0) from what the
// recorder stored on the device. Pure functions: no DOM, no IndexedDB. The same
// code runs in the browser (export button) and in Node (test/export.test.mjs).
//
// Output layout inside the zip (ready to unpack into PATCHWORK_data/sessions/):
//   {region_id}/{YYYYMMDD}_{device_id}_{seq}/meta.json
//                                           poses.csv
//                                           intrinsics.json
//                                           [intrinsics_frames.csv]
//                                           rgb/{frame_id:06d}.jpg
//                                           [imu.csv] [gps.csv]

import {
  SCHEMA_VERSION,
  POSE_CONVENTION,
  POSES_HEADER,
  IMU_HEADER,
  GPS_HEADER,
  INTR_FRAMES_HEADER,
  SESSION_ID_RE,
  DEVICE_ID_RE,
  PSEUDONYM_RE,
  AREA_ID_RE,
  TIMEZONE_RE,
  SCENES,
  METHODS,
  regionById,
  sceneEnvironment,
  haversineKm,
} from './contract.js';
import { fitClock, isoUtcMs, isoFloorMs, isoCeilMs, utcDateCompact } from './clock.js';

export const APP_NAME = 'patchwork-webxr-spike';
export const CLOCK_UNCERTAINTY_S = 0.05; // XR frame time vs. camera exposure: up to ~1 frame (see README)
export const CONSENT_FORM_VERSION = 'team-internal-2026-11';

/** Fixed-point number formatting without exponent notation or '-0'. */
export function fmt(x, digits) {
  let s = Number(x).toFixed(digits);
  if (s.includes('.')) s = s.replace(/0+$/, '').replace(/\.$/, '');
  if (s === '-0') s = '0';
  return s;
}

/** WebXR projection matrix (column-major, 16) -> pinhole intrinsics for a W x H image
 * whose rows are stored top-to-bottom (ADR 0001 section 4). */
export function webxrIntrinsics(p, w, h) {
  return {
    fx: (p[0] * w) / 2,
    fy: (p[5] * h) / 2,
    cx: ((1 - p[8]) * w) / 2,
    cy: ((1 + p[9]) * h) / 2,
  };
}

/** Unit Hamilton quaternion, scalar last, qw >= 0 (patchwork-gl-c2w-v1). */
export function normalizeQuat(q) {
  let [x, y, z, w] = q;
  const n = Math.hypot(x, y, z, w);
  if (!(n > 0)) throw new Error('zero quaternion');
  x /= n;
  y /= n;
  z /= n;
  w /= n;
  if (w < 0) {
    // 0 - v (not -v) so that a zero component never becomes -0
    x = 0 - x;
    y = 0 - y;
    z = 0 - z;
    w = 0 - w;
  }
  return [x, y, z, w];
}

export function makeSessionId(startUtcIso, deviceId, seq) {
  const id = `${utcDateCompact(startUtcIso)}_${deviceId}_${String(seq).padStart(3, '0')}`;
  if (!SESSION_ID_RE.test(id)) throw new Error(`bad session id ${id}`);
  return id;
}

function inIntervals(t, intervals) {
  return intervals.some(([a, b]) => t >= a && t <= b);
}

/**
 * Choose the frames that go into the session.
 * Defence in depth for the privacy shutter: frames inside a closed interval are
 * dropped here even though the recorder never saves them.
 */
export function selectFrames(frames, intervals) {
  const sorted = frames.slice().sort((a, b) => a.tDevice - b.tDevice || a.frameId - b.frameId);
  const kept = [];
  const dropped = { shutter: 0, size_change: 0, non_increasing: 0, bad_pose: 0 };
  let size = null;
  for (const f of sorted) {
    if (inIntervals(f.tDevice, intervals)) {
      dropped.shutter += 1;
      continue;
    }
    if (!f.pose || f.pose.length !== 7 || !f.pose.every(Number.isFinite)) {
      dropped.bad_pose += 1;
      continue;
    }
    if (size === null) size = [f.w, f.h];
    if (f.w !== size[0] || f.h !== size[1]) {
      dropped.size_change += 1; // e.g. screen rotated: one intrinsics.json per session
      continue;
    }
    const prev = kept[kept.length - 1];
    if (prev && (f.frameId <= prev.frameId || f.tDevice <= prev.tDevice)) {
      dropped.non_increasing += 1;
      continue;
    }
    kept.push(f);
  }
  return { kept, dropped };
}

/** Pre-export checks the participant can fix on the phone (mirror of the
 * validator rules that depend on settings rather than on code). */
export function preflight(session, kept, clock) {
  const errors = [];
  const warnings = [];
  const s = session.settings || {};
  const region = regionById(s.region_id);
  if (!region) errors.push(`지역 ID가 올바르지 않습니다: ${s.region_id}`);
  if (!SCENES.some((x) => x[0] === s.scene_code)) errors.push(`장면 코드가 올바르지 않습니다: ${s.scene_code}`);
  if (!METHODS.some((x) => x[0] === s.method_code)) errors.push(`방식 코드가 올바르지 않습니다: ${s.method_code}`);
  if (!PSEUDONYM_RE.test(s.pseudonym_id || '')) errors.push('기여자 가명 ID 형식: p-로 시작, 소문자·숫자 6~16자');
  if (!DEVICE_ID_RE.test(s.device_id || '')) errors.push(`기기 토큰 형식 오류: ${s.device_id}`);
  if (!s.consent_recorded_utc) errors.push('동의 기록이 없습니다');
  if (kept.length === 0) errors.push('저장된 프레임이 없습니다 (프레임 0개는 세션이 될 수 없음)');
  if (clock && Math.abs(clock.scale - 1) > 1e-3) errors.push(`기기 시계와 UTC의 비율 이상 (${clock.scale})`);
  if (s.timezone && !TIMEZONE_RE.test(s.timezone)) errors.push(`시간대 형식 오류: ${s.timezone}`);
  if (region && region.id === 'zz-misc') {
    if (!s.timezone) errors.push('zz-misc 지역은 시간대가 필요합니다');
    if (!s.area_slug) errors.push('zz-misc 지역은 하위 구역 이름이 필요합니다 (예: lund)');
  }
  if (region && s.area_slug && !(AREA_ID_RE.test(`${region.id}-${s.area_slug}`) && `${region.id}-${s.area_slug}`.length <= 64)) {
    errors.push('하위 구역 이름은 영문 소문자·숫자·하이픈만 쓸 수 있습니다');
  }
  const fixes = session.gps_fixes || [];
  if (region && region.center) {
    for (const f of fixes) {
      const d = haversineKm(f.lat, f.lon, region.center.lat, region.center.lon);
      if (d > region.error_km) {
        errors.push(`GPS 위치가 ${region.id} 중심에서 ${Math.round(d)} km 떨어져 있습니다. 파일럿 밖이면 지역을 zz-misc로 바꾸세요`);
        break;
      }
      if (d > region.radius_km) {
        warnings.push(`GPS 위치가 ${region.id} 촬영 반경 밖입니다 (${Math.round(d)} km)`);
        break;
      }
    }
  }
  return { errors, warnings };
}

function parseStartPoint(text) {
  if (!text) return null;
  const parts = String(text).split(',').map((x) => Number(x.trim()));
  if (parts.length !== 2 || !parts.every(Number.isFinite)) return null;
  const [lat, lon] = parts;
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
  return { lat, lon };
}

/**
 * Prepare the export.
 * @param session  session record written by the recorder (see README "Session record")
 * @param frames   [{frameId, tDevice, pose:[tx,ty,tz,qx,qy,qz,qw], proj:[16], camW, camH, w, h}]
 * @param imuRows  [[t_device, ax, ay, az, gx, gy, gz], ...]
 * @param allocateSeq (yyyymmdd, deviceId) => int  next free sequence number (persisted by caller)
 * @returns {{ok, errors, warnings, sessionId, regionId, dir, textFiles: Map, images: [{path, frameId}], meta}}
 */
export function prepareExport(session, frames, imuRows, { allocateSeq }) {
  const settings = session.settings || {};
  const intervalsRaw = session.shutter_intervals || [];
  const tEnd = session.t_end ?? Math.max(0, ...frames.map((f) => f.tDevice));
  const intervals = intervalsRaw.map(([a, b]) => [a, b === null || b === undefined ? Math.max(tEnd, a + 1e-6) : b]);
  const { kept, dropped } = selectFrames(frames, intervals);

  let clock = null;
  const errors = [];
  try {
    clock = fitClock(session.clock_pairs || []);
  } catch (e) {
    errors.push(`시계 대응값 오류: ${e.message}`);
  }
  const pf = preflight(session, kept, clock);
  errors.push(...pf.errors);
  const warnings = pf.warnings.slice();
  // IMU rows and GPS fixes inside a closed interval: the recorder never stores them, so anything found
  // here is a recorder defect. Count them (meta + test report) instead of dropping them silently.
  const imuOk = (imuRows || []).filter((r) => r.length === 7 && r.every(Number.isFinite));
  dropped.imu_invalid = (imuRows || []).length - imuOk.length;
  const imuKept = imuOk.filter((r) => !inIntervals(r[0], intervals));
  dropped.imu_shutter = imuOk.length - imuKept.length;
  const inClosedUtc = (g) => Boolean(clock) && intervals.some(([a, b]) => g.t_utc >= clock.map(a) && g.t_utc <= clock.map(b));
  dropped.gps_shutter = (session.gps_fixes || []).filter(inClosedUtc).length;
  const leak = dropped.shutter + dropped.imu_shutter + dropped.gps_shutter > 0;
  if (leak) {
    warnings.push(
      `기록기 결함 가능성: 셔터 닫힘 구간에 프레임 ${dropped.shutter}개 · IMU ${dropped.imu_shutter}행 · GPS ${dropped.gps_shutter}개가 저장돼 있었고 내보내기에서 뺐습니다. 시험 모드에서는 이 세션이 FAIL로 기록됩니다`,
    );
  }
  if (dropped.size_change) warnings.push(`이미지 크기가 바뀐 프레임 ${dropped.size_change}개를 제외했습니다 (화면 회전?)`);
  if (errors.length) return { ok: false, errors, warnings };

  const region = regionById(settings.region_id);
  const t0 = kept[0].tDevice;
  const t1 = kept[kept.length - 1].tDevice;
  const startEpoch = clock.map(t0);
  let endEpoch = clock.map(t1);
  if (endEpoch - startEpoch < 0.001) endEpoch = startEpoch + 0.001;
  const startUtc = isoFloorMs(startEpoch);
  const endUtc = isoCeilMs(endEpoch);

  // Session id: keep the one assigned at the first export of this session.
  const deviceId = settings.device_id;
  let sessionId = session.session_id;
  if (!sessionId || !sessionId.startsWith(`${utcDateCompact(startUtc)}_${deviceId}_`)) {
    sessionId = makeSessionId(startUtc, deviceId, allocateSeq(utcDateCompact(startUtc), deviceId));
  }

  // ---- intrinsics (stored image size, from the WebXR projection matrix) ----
  const first = kept[0];
  const k0 = webxrIntrinsics(first.proj, first.w, first.h);
  let varies = false;
  const perFrame = kept.map((f) => {
    const k = webxrIntrinsics(f.proj, f.w, f.h);
    if (['fx', 'fy', 'cx', 'cy'].some((n) => Math.abs(k[n] - k0[n]) > 1e-3 * Math.max(1, Math.abs(k0[n])))) varies = true;
    return [f.frameId, k];
  });
  const intrinsics = {
    model: 'pinhole',
    width: first.w,
    height: first.h,
    fx: Number(fmt(k0.fx, 6)),
    fy: Number(fmt(k0.fy, 6)),
    cx: Number(fmt(k0.cx, 6)),
    cy: Number(fmt(k0.cy, 6)),
    ...(varies ? { varies_per_frame: true } : {}),
    source: {
      type: 'webxr_projection_matrix',
      projection_matrix: Array.from(first.proj, (v) => Number(v)),
      original_width: first.camW,
      original_height: first.camH,
      note: `views[0].projectionMatrix + XRCamera ${first.camW}x${first.camH}; stored image scaled to ${first.w}x${first.h}, rows top-down`,
    },
  };

  // ---- poses.csv: raw WebXR view pose, no axis change (ADR 5.2) ----
  const poseLines = [POSES_HEADER];
  for (const f of kept) {
    const [tx, ty, tz] = f.pose;
    const [qx, qy, qz, qw] = normalizeQuat(f.pose.slice(3));
    poseLines.push(
      [f.frameId, fmt(f.tDevice, 6), fmt(tx, 6), fmt(ty, 6), fmt(tz, 6), fmt(qx, 9), fmt(qy, 9), fmt(qz, 9), fmt(qw, 9)].join(','),
    );
  }

  // ---- IMU (outside shutter intervals only) ----
  imuKept.sort((a, b) => a[0] - b[0]);
  const hasImu = imuKept.length > 0;

  // ---- GPS (W3C Geolocation; within session +/- 5 min, outside shutter) ----
  const win = [startEpoch - 300, endEpoch + 300];
  const fixes = (session.gps_fixes || [])
    .filter((g) => g.t_utc >= win[0] && g.t_utc <= win[1])
    .filter((g) => !intervals.some(([a, b]) => g.t_utc >= clock.map(a) && g.t_utc <= clock.map(b)))
    .sort((a, b) => a.t_utc - b.t_utc);
  const startPoint = parseStartPoint(settings.start_point);
  let gps;
  if (fixes.length) gps = { source: 'browser_geolocation', altitude_reference: 'wgs84_ellipsoid' };
  else if (startPoint) gps = { source: 'manual_start_point', start_point: startPoint };
  else gps = { source: 'none' };
  if (region.id === 'zz-misc' && gps.source === 'none') {
    return { ok: false, errors: ['zz-misc 지역은 위치(GPS 또는 시작 지점 좌표)가 필요합니다'], warnings };
  }

  const env = sceneEnvironment(settings.scene_code);
  const homeZone = settings.scene_code === 'S9';
  const simulated = Boolean(session.simulated);
  const utcOf = (t) => isoUtcMs(clock.map(t));
  const ext = session.extensions || {};

  const meta = {
    schema_version: SCHEMA_VERSION,
    session_id: sessionId,
    session_uuid: session.session_uuid,
    region_id: region.id,
    ...(region.id === 'zz-misc' || settings.area_slug ? { area_id: `${region.id}-${settings.area_slug}` } : {}),
    device: {
      id: deviceId,
      model: (session.device?.model || 'Samsung Galaxy S23').slice(0, 80),
      platform: 'android',
      ...(session.device?.os_version ? { os_version: String(session.device.os_version).slice(0, 40) } : {}),
      has_lidar: false,
    },
    app: {
      name: APP_NAME,
      version: String(session.app?.version || 'unrecorded').slice(0, 40),
      mode: simulated ? 'mock-xr' : 'immersive-ar',
      ...(session.app?.runtime ? { runtime: String(session.app.runtime).slice(0, 120) } : {}),
    },
    time: {
      start_utc: startUtc,
      end_utc: endUtc,
      ...(settings.timezone ? { timezone: settings.timezone } : {}),
    },
    clock_sync: {
      device_clock: 'webxr_performance_now',
      method: 'native_pair',
      pairs: session.clock_pairs.map((p) => ({ t_device: p.t_device, utc: p.utc, ...(p.note ? { note: p.note } : {}) })),
      uncertainty_s: CLOCK_UNCERTAINTY_S,
    },
    contributor: { pseudonym_id: settings.pseudonym_id, tier: 'team' },
    consent: {
      status: 'granted',
      basis: 'team_internal',
      form_version: CONSENT_FORM_VERSION,
      recorded_utc: settings.consent_recorded_utc,
      research_use: true,
      public_release: false,
      ...(homeZone ? { home_zone: true } : {}),
    },
    environment: env,
    scene_code: settings.scene_code,
    method_code: settings.method_code,
    capture: {
      pose_source: 'arcore',
      frame_selection: 'interval',
      rgb: { format: 'jpg', count: kept.length },
      has_depth: false,
      has_imu: hasImu,
      shutter_closed_intervals: intervals.map(([a, b]) => [Number(fmt(a, 6)), Number(fmt(b, 6))]),
    },
    gps,
    world_frame: { type: session.world_frame_type === 'webxr_local' ? 'webxr_local' : 'webxr_local_floor', heading: 'arbitrary' },
    pose_convention: { ...POSE_CONVENTION },
    privacy: { faces_blurred: false, plates_blurred: false },
    notes: (
      (simulated ? 'SIMULATED mock-XR session (desktop/headless test) - not real capture data. ' : '') +
      `T-005 S23 WebXR spike export (D2). Images: XRWebGLBinding.getCameraImage, scaled x${session.capture?.scale ?? '?'}, JPEG. ` +
      'Poses: XRViewerPose.views[0].transform (raw, no axis change). Shutter-closed intervals contain no frames, IMU or GPS.'
    ).slice(0, 2000),
    extensions: {
      t005: {
        simulated,
        build: session.app?.build,
        user_agent: session.app?.user_agent,
        page_time_origin_ms: session.time_origin_ms,
        capture: {
          hz: session.capture?.hz,
          scale: session.capture?.scale,
          jpeg_quality: session.capture?.quality,
          camera_image: { width: first.camW, height: first.camH },
          stored_image: { width: first.w, height: first.h },
          frames_saved_on_device: frames.length,
          frames_exported: kept.length,
          dropped_at_export: dropped,
          recorder_leak: leak,
          skipped_at_capture: session.stats?.skipped || {},
        },
        shutter_events: (session.shutter_events || []).map((e) => ({ ...e, utc: utcOf(e.t) })),
        mode_events: (session.mode_events || []).map((e) => ({ ...e, utc: utcOf(e.t) })),
        events: (session.events || []).slice(0, 2000).map((e) => ({ ...e, utc: utcOf(e.t) })),
        tracking: session.stats?.tracking,
        steps: session.stats?.steps,
        locomotion: session.stats?.locomotion,
        perf: session.stats?.perf,
        depth_sensing: session.stats?.depth,
        runtime: {
          capture_gl: session.stats?.capture_gl,
          jpeg_encoder: session.stats?.jpeg_encoder,
          gps_status: session.stats?.gps_status,
          context_lost: session.stats?.context_lost,
        },
        imu_mapping:
          'ax,ay,az = DeviceMotionEvent.accelerationIncludingGravity x,y,z; gx,gy,gz = rotationRate beta,gamma,alpha (deg/s -> rad/s) per W3C; provisional until measured (ADR 5.2)',
        privacy: 'Nothing leaves the device until the participant exports. Frames, IMU and GPS are not recorded while the shutter is closed.',
        ...ext,
      },
    },
  };

  const textFiles = new Map();
  const dir = `${region.id}/${sessionId}`;
  textFiles.set(`${dir}/meta.json`, JSON.stringify(meta, null, 2) + '\n');
  textFiles.set(`${dir}/poses.csv`, poseLines.join('\n') + '\n');
  textFiles.set(`${dir}/intrinsics.json`, JSON.stringify(intrinsics, null, 2) + '\n');
  if (varies) {
    const lines = [INTR_FRAMES_HEADER];
    for (const [fid, k] of perFrame) lines.push([fid, fmt(k.fx, 6), fmt(k.fy, 6), fmt(k.cx, 6), fmt(k.cy, 6)].join(','));
    textFiles.set(`${dir}/intrinsics_frames.csv`, lines.join('\n') + '\n');
  }
  if (hasImu) {
    const lines = [IMU_HEADER];
    for (const r of imuKept) lines.push([fmt(r[0], 6), ...r.slice(1).map((v) => fmt(v, 5))].join(','));
    textFiles.set(`${dir}/imu.csv`, lines.join('\n') + '\n');
  }
  if (gps.source === 'browser_geolocation') {
    const cell = (v, d) => (v === null || v === undefined || !Number.isFinite(v) ? '' : fmt(v, d));
    const lines = [GPS_HEADER];
    for (const g of fixes) {
      lines.push(
        [fmt(g.t_utc, 3), fmt(g.lat, 7), fmt(g.lon, 7), cell(g.alt, 2), cell(g.h_acc, 2), cell(g.v_acc, 2), cell(g.speed, 2), cell(g.heading, 1)].join(','),
      );
    }
    textFiles.set(`${dir}/gps.csv`, lines.join('\n') + '\n');
  }
  const images = kept.map((f) => ({ path: `${dir}/rgb/${String(f.frameId).padStart(6, '0')}.jpg`, frameId: f.frameId }));
  const zipName = `${simulated ? 'SIMULATED_' : ''}patchwork_${region.id}_${sessionId}.zip`;
  return { ok: true, errors, warnings, sessionId, regionId: region.id, dir, textFiles, images, meta, intrinsics, zipName, kept };
}
