// Values copied from the T-001 session contract (contracts/, schema 1.1.0).
// test/contract-sync.test.mjs fails if these drift from contracts/*.json.

export const SCHEMA_VERSION = '1.1.0';

export const REGIONS = Object.freeze([
  { id: 'se-malmo', name: 'Malmö', center: { lat: 55.605, lon: 13.0038 }, radius_km: 30, error_km: 100, timezone: 'Europe/Stockholm' },
  { id: 'es-sapobla', name: 'Sa Pobla', center: { lat: 39.7697, lon: 3.0236 }, radius_km: 40, error_km: 100, timezone: 'Europe/Madrid' },
  { id: 'kr-seoul', name: 'Seoul', center: { lat: 37.5663, lon: 126.9779 }, radius_km: 30, error_km: 100, timezone: 'Asia/Seoul' },
  { id: 'zz-misc', name: 'Outside the pilots (P0 misc)', center: null, radius_km: null, error_km: null, timezone: null },
]);

export const SCENES = Object.freeze([
  ['S1', '좁은 골목', 'outdoor'],
  ['S2', '광장·열린 공간', 'outdoor'],
  ['S3', '건물 정면', 'outdoor'],
  ['S4', '차량 있는 넓은 거리', 'outdoor'],
  ['S5', '농지·공터', 'outdoor'],
  ['S6', '식생', 'outdoor'],
  ['S7', '야간·저조도', 'outdoor'],
  ['S8', '유리·반사 건물', 'outdoor'],
  ['S9', '작은 방 (집)', 'indoor'],
  ['S10', '넓은 실내', 'indoor'],
  ['S11', '복도·계단', 'indoor'],
  ['S12', '사람 많은 공공 실내', 'indoor'],
]);

export const METHODS = Object.freeze([
  ['M1', '의도적 스캔'],
  ['M2', '탐험형'],
  ['M3', '보행 촬영'],
]);

export const POSES_HEADER = 'frame_id,t_device,tx,ty,tz,qx,qy,qz,qw';
export const IMU_HEADER = 't_device,ax,ay,az,gx,gy,gz';
export const GPS_HEADER = 't_utc,lat,lon,alt,h_acc,v_acc,speed,heading';
export const INTR_FRAMES_HEADER = 'frame_id,fx,fy,cx,cy';

export const POSE_CONVENTION = Object.freeze({
  id: 'patchwork-gl-c2w-v1',
  handedness: 'right',
  world_up: '+y',
  camera_right: '+x',
  camera_up: '+y',
  camera_forward: '-z',
  transform: 'camera_to_world',
  quaternion_order: 'xyzw',
  quaternion_type: 'hamilton',
  position_unit: 'm',
  time_unit: 's',
});

export const SESSION_ID_RE = /^[0-9]{8}_[a-z0-9][a-z0-9-]{1,23}_[0-9]{3}$/;
export const DEVICE_ID_RE = /^[a-z0-9][a-z0-9-]{1,23}$/;
export const PSEUDONYM_RE = /^p-[0-9a-z]{6,16}$/;
export const AREA_ID_RE = /^[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)+$/;
export const TIMEZONE_RE = /^[A-Za-z]+(\/[A-Za-z0-9_+-]+)+$|^UTC$/;

export function regionById(id) {
  return REGIONS.find((r) => r.id === id) || null;
}

export function sceneEnvironment(code) {
  const s = SCENES.find((x) => x[0] === code);
  return s ? s[2] : null;
}

export function haversineKm(lat1, lon1, lat2, lon2) {
  const r = 6371.0088;
  const rad = Math.PI / 180;
  const p1 = lat1 * rad;
  const p2 = lat2 * rad;
  const dp = p2 - p1;
  const dl = (lon2 - lon1) * rad;
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return 2 * r * Math.asin(Math.sqrt(Math.min(1, a)));
}
