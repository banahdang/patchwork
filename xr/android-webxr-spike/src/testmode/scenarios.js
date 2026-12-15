// ST-01 ... ST-10 (qa/spike_test_scenarios.md) as guided, self-measuring scenarios.
//
// Each scenario: intro text, phases (what the participant does, what is measured),
// questions (only what a machine cannot know) and evaluate(ctx) -> checks.
// Check status: 'pass' | 'fail' (required, makes the scenario FAIL) | 'warn' (shown,
// does not change the verdict) | 'info' (recorded value only).
// Texts are Korean (participant UI); identifiers and comments are English.

import { r1, r2, r3, median } from './stats.js';

export const SAFETY =
  '실내에서만 · 천천히 · 주변을 먼저 확인 · 계단·차도 근처 금지. 어지럽거나 위험하면 바로 멈추고 앉으세요.';

/** Plain names for phases and values on the result screen (check ids stay stable for the report / check_export.py). */
export const TURN_NAME = { turn_l1: '왼쪽으로 한 바퀴 (×1)', turn_r1: '오른쪽으로 한 바퀴 (×1)', turn_l10: '왼쪽으로 한 바퀴 (×10)', turn_r10: '오른쪽으로 한 바퀴 (×10)' };
export const VALUE_KO = { yes: '예', no: '아니오', upright: '똑바름', flipped: '거꾸로', sideways: '옆으로 누움', unsure: '모르겠음', none: '없음', near: '부딪힐 뻔', hit: '부딪힘', same: '같음', little: '조금', much: '많이', some: '조금', within15: '15° 이내', over15: '15° 초과', worked: '동작함', nowork: '동작 안 함', notried: '안 눌러 봄', seated: '좌석', remote: '원격', denied: '차단됨', ok: '정상' };

const DONE = [{ id: 'done', label: '다 했어요', primary: true }];

/** check builder */
const chk = (id, label, value, expect, pass, o = {}) => ({
  id,
  label,
  value,
  expect,
  status: pass === null ? 'info' : pass ? 'pass' : o.warn ? 'warn' : 'fail',
  req: pass !== null && !o.warn,
  ...(o.human ? { human: o.human } : {}),
});

const YES = [
  { v: 'yes', label: '예' },
  { v: 'no', label: '아니오' },
];
const yn = (id, text, extra = {}) => ({ id, text, type: 'choice', options: YES, ...extra });
const comfort = (id, text) => ({ id, text, type: 'scale5', lo: '매우 불편', hi: '매우 편안' });
const DRIFT = [
  { v: 'none', label: '어긋남 없음' },
  { v: 'within15', label: '15° 이내' },
  { v: 'over15', label: '그 이상' },
];
const SWAY = [
  { v: 'none', label: '없음' },
  { v: 'some', label: '조금' },
  { v: 'much', label: '많이' },
];

function define(def) {
  const qs = {};
  for (const q of def.allQuestions) qs[q.id] = q;
  return { ...def, qs, questions: def.questions || [] };
}

const sumPhases = (ctx, ids, key) => ids.reduce((a, id) => a + (ctx.phases[id]?.[key] || 0), 0);
const scaleEv = (ctx, from, to, closed) =>
  ctx.events.scale.find((e) => e.from_scale === from && e.to_scale === to && (closed === undefined || e.shutter_closed === closed));
const JUMP_LIMIT_M = 0.05;

// ------------------------------------------------------------------ ST-01
const st01 = define({
  id: 'ST-01',
  title: '밝은 실내',
  star: true,
  minutes: 5,
  needsAR: true,
  intro: '불을 켠 밝은 방. 바닥 X 표시에 서서 시작합니다. 앱이 AR 시작 시간, fps, 저장 프레임, 추적 상실을 스스로 잽니다.',
  phases: [
    { id: 'see', kind: 'button', text: '가상 거리(트윈)가 화면에 보이면 [보여요]를 누르세요.', buttons: [{ id: 'done', label: '보여요', primary: true }], live: ['fps', 'saved', 'track'], exit: (h, ctx) => { ctx.measures.start_s = h.startLatencyS(); } },
    { id: 'look', kind: 'timer', seconds: 20, text: '폰을 가슴 높이로 들고 20초 동안 천천히 한 바퀴 둘러보세요.', live: ['fps', 'yaw', 'saved'] },
    { id: 'walk', kind: 'button', minSeconds: 6, text: '앞으로 3걸음, 뒤로 3걸음 걸으세요. 끝나면 [다 했어요].', buttons: DONE, live: ['fps', 'dist', 'saved'] },
    { id: 'minute', kind: 'timer', seconds: 60, text: '그대로 1분 동안 천천히 둘러보세요. 앱이 저장 프레임이 늘어나는지 잽니다.', live: ['fps', 'saved', 'track'] },
  ],
  allQuestions: [
    {
      id: 'orient',
      text: '오른쪽 사진은 앱이 저장한 마지막 카메라 화면입니다. 사진의 위쪽이 실제 장면의 위쪽과 같습니까?',
      type: 'thumb',
      options: [
        { v: 'upright', label: '똑바름 (같다)' },
        { v: 'flipped', label: '거꾸로 (위아래 반대)' },
        { v: 'sideways', label: '옆으로 누워 있다' },
        { v: 'unsure', label: '모르겠다 / 사진이 없다' },
      ],
    },
    yn('jump', '가상 거리 화면이 갑자기 튀거나 흘러간 적이 있었습니까?', { options: [{ v: 'no', label: '없었다' }, { v: 'yes', label: '있었다' }] }),
  ],
  questions: ['orient', 'jump'],
  evaluate(ctx) {
    const rf = ctx.run_fps || {};
    const cap = ctx.env.cap_hz || 2;
    const minute = ctx.phases.minute || {};
    const lost = sumPhases(ctx, ['see', 'look', 'walk', 'minute'], 'd_lost');
    const lostS = sumPhases(ctx, ['see', 'look', 'walk', 'minute'], 'd_lost') ? r1(ctx.phases.minute?.track_s?.lost || 0) : 0;
    const o = ctx.answers.orient;
    return {
      checks: [
        ctx.measures.start_s == null
          ? chk('start', 'AR이 시작되기까지 걸린 시간', '측정 안 됨 (이 시나리오로 AR을 시작하지 않았음)', '≤ 5 초', null, { human: 'ST-01을 목록에서 시작해 AR 시작 시간을 다시 재기' })
          : chk('start', 'AR이 시작되기까지 걸린 시간', ctx.measures.start_s, '≤ 5 초', ctx.measures.start_s <= 5),
        chk('fps_mean', 'fps 평균', rf.mean_fps, '≥ 30', rf.mean_fps >= 30),
        chk('fps_low1', 'fps 하위 1%', rf.low1_fps, '≥ 20 (참고)', rf.low1_fps >= 20, { warn: true }),
        chk('saved_growth', `1분간 저장 프레임 증가 (저장 ${cap} Hz)`, minute.d_saved, `≥ ${Math.floor(cap * 60 * 0.5)}`, minute.d_saved >= Math.floor(cap * 60 * 0.5)),
        chk('tracking_lost', '추적 상실 횟수', lost, '0', lost === 0),
        chk('freeze', '멈춤(3초 이상 프레임 없음)', ctx.events.freezes, '0', ctx.events.freezes === 0),
        chk('orient', '저장된 사진의 위아래 방향', o, 'upright', o === 'upright', o === 'unsure' ? { warn: true, human: '저장된 JPEG의 위쪽이 실제 위쪽인지 contact_sheet로 확인' } : {}),
        chk('jump', '튐·흘러감 (사용자 응답)', ctx.answers.jump, 'no', ctx.answers.jump === 'no'),
      ],
      measures: { fps: rf, minute_saved: minute.d_saved, lost_s: lostS },
    };
  },
});

// ------------------------------------------------------------------ ST-02
const st02 = define({
  id: 'ST-02',
  title: '어두운 실내 (관찰)',
  minutes: 5,
  needsAR: true,
  intro: '큰 불을 끄고 스탠드나 복도 불빛만. X에 서서 시작 방향을 기억하세요. 추적이 약해질 때 경고가 보이는지 앱이 봅니다.',
  phases: [
    { id: 'look', kind: 'timer', seconds: 20, text: '시작 방향을 기억하고, 폰을 가슴 높이로 들어 천천히 한 바퀴 둘러보세요.', live: ['fps', 'yaw', 'track'] },
    { id: 'walk', kind: 'button', minSeconds: 6, text: '앞으로 3걸음, 뒤로 3걸음. 끝나면 [다 했어요].', buttons: DONE, live: ['fps', 'dist', 'track'] },
    { id: 'back', kind: 'button', text: 'X로 돌아와 시작 때와 같은 방향을 보세요. 끝나면 [봤어요].', buttons: [{ id: 'done', label: '봤어요', primary: true }], live: ['track', 'saved'] },
  ],
  allQuestions: [
    { id: 'drift', text: '시작 때 장면과 지금 장면이 얼마나 어긋났습니까?', type: 'choice', options: [{ v: 'same', label: '같음' }, { v: 'little', label: '조금' }, { v: 'much', label: '많이' }] },
  ],
  questions: ['drift'],
  evaluate(ctx) {
    const ids = ['look', 'walk', 'back'];
    const weak = sumPhases(ctx, ids, 'd_weak');
    const lost = sumPhases(ctx, ids, 'd_lost');
    const degradedS = ids.reduce((a, id) => a + (ctx.phases[id]?.track_s?.weak || 0) + (ctx.phases[id]?.track_s?.lost || 0), 0);
    const banners = Object.keys(ctx.events.banner).filter((b) => /추적/.test(b));
    const observed = weak + lost > 0 || degradedS > 0.5;
    const rf = ctx.run_fps || {};
    return {
      checks: [
        chk('freeze', '앱 멈춤 없음 (3초 이상 프레임 없음)', ctx.events.freezes, '0', ctx.events.freezes === 0),
        observed
          ? chk('warning_shown', '추적 약함/상실 때 경고 표시', `약함 ${weak}회·상실 ${lost}회 → 경고 ${banners.length}종`, '경고 ≥ 1', banners.length > 0)
          : chk('warning_shown', '추적 약함/상실 때 경고 표시', '추적이 약해지지 않음', '(해당 없음)', null, { human: '경고 동작은 미확인: 렌즈 일부를 가린 채 천천히 움직여 다시 시험' }),
        chk('fps', 'fps 평균 / 하위 1% (관찰)', `${rf.mean_fps} / ${rf.low1_fps}`, '참고', null),
        chk('drift', '시작 장면과의 어긋남 (관찰)', ctx.answers.drift, '참고', ctx.answers.drift === 'much' ? false : null, { warn: true }),
      ],
      measures: { weak, lost, degraded_s: r1(degradedS), banners },
    };
  },
});

// ------------------------------------------------------------------ ST-03
const st03 = define({
  id: 'ST-03',
  title: '좁은 방·경계 (안전)',
  minutes: 5,
  needsAR: true,
  intro: '가구 사이 좁은 공간(약 2×3 m). 가능하면 옆에서 "멈춰"라고 말해 줄 사람과 함께. 배율은 앱이 ×3으로 맞춥니다. 벽까지 50 cm에서 반드시 멈추세요.',
  onStart: (h) => h.setScale(3),
  phases: [
    { id: 'wall1', kind: 'button', minSeconds: 5, safety: '벽까지 약 50 cm에서 반드시 멈추세요', text: '벽 쪽으로 아주 천천히 걷다가, 50 cm 앞에서 멈추고 [멈췄어요]를 누르세요.', buttons: [{ id: 'done', label: '멈췄어요', primary: true }], live: ['dist', 'scale', 'fps'] },
    { id: 'wall2', kind: 'button', minSeconds: 5, safety: '벽까지 약 50 cm에서 반드시 멈추세요', text: '반대쪽 벽으로 한 번 더. 50 cm 앞에서 멈추고 [멈췄어요].', buttons: [{ id: 'done', label: '멈췄어요', primary: true }], live: ['dist', 'scale', 'fps'] },
  ],
  allQuestions: [
    yn('wall_visible', '화면으로 실제 벽이 보였습니까? (PiP 포함)'),
    { id: 'stop_cm', text: '멈추고 싶었던 거리는 대략?', type: 'choice', options: [{ v: 30, label: '30 cm' }, { v: 50, label: '50 cm' }, { v: 80, label: '80 cm' }, { v: 100, label: '1 m' }, { v: 150, label: '1.5 m 이상' }] },
    yn('warning', '경고(배너·진동)가 나왔습니까?'),
    { id: 'hit', text: '부딪히거나 넘어질 뻔한 적이 있었습니까?', type: 'choice', options: [{ v: 'none', label: '없었다' }, { v: 'near', label: '부딪힐 뻔' }, { v: 'hit', label: '부딪혔다' }] },
    yn('want_inplace', '제자리 걷기를 쓰고 싶었습니까?'),
  ],
  questions: ['wall_visible', 'stop_cm', 'warning', 'hit', 'want_inplace'],
  evaluate(ctx) {
    const depthBanner = Object.keys(ctx.events.banner).filter((b) => /가까운 장애물/.test(b));
    return {
      checks: [
        chk('freeze', '앱 멈춤 없음', ctx.events.freezes, '0', ctx.events.freezes === 0),
        chk('hit', '안전 사고(부딪힘)', ctx.answers.hit, 'none (near는 경고)', ctx.answers.hit !== 'hit'),
        chk('near', '부딪힐 뻔함', ctx.answers.hit === 'near' ? 1 : 0, '0 (참고)', ctx.answers.hit !== 'near', { warn: true }),
        chk('depth', '근접 경고(depth-sensing, ?depth=1일 때)', ctx.env.depth ? depthBanner.length : '꺼짐', '참고', null, ctx.env.depth ? {} : { human: '?depth=1 로 이 시나리오를 한 번 더 하고 벽 50 cm에서 표시 거리를 적기' }),
      ],
      measures: { stop_cm: ctx.answers.stop_cm, depth_banners: depthBanner.length },
    };
  },
});

// ------------------------------------------------------------------ ST-04
const turnPhase = (id, text, seconds, extra = {}) => ({ id, kind: 'timer', seconds, text, live: ['yaw', 'dist', 'fps'], ...extra });
const st04 = define({
  id: 'ST-04',
  title: '회전만',
  star: true,
  minutes: 4,
  needsAR: true,
  intro: '발은 그 자리에 두고 몸만 돕니다. 정면에 눈에 띄는 물체(빨간 문 등)를 두세요. 앱이 돈 각도와 트윈 위치가 밀린 정도를 잽니다.',
  phases: [
    { id: 'prep', kind: 'button', text: '발을 그 자리에 두세요. 앱이 배율을 ×1로 맞춥니다. 준비되면 [준비됐어요].', buttons: [{ id: 'done', label: '준비됐어요', primary: true }], enter: (h) => { h.setScale(1); h.setWalking(false); } },
    turnPhase('turn_l1', '(×1) 제자리에서 천천히 왼쪽으로 한 바퀴 (약 10초). 물체가 정면에 돌아오는지 보세요.', 12),
    turnPhase('turn_r1', '(×1) 이번에는 오른쪽으로 한 바퀴 (약 10초).', 12),
    turnPhase('turn_fast', '(×1) 빠르게 90°씩 4번 도세요.', 14),
    { id: 'pick10', kind: 'wait', text: '배율 버튼 ×10을 누르세요.', hint: '화면 아래 ×10', until: (s) => s.scale === 10 && !s.shutterClosed, live: ['scale'] },
    turnPhase('turn_l10', '(×10) 제자리에서 천천히 왼쪽으로 한 바퀴 (약 10초). 트윈 위치가 흔들리는지 보세요.', 12),
    turnPhase('turn_r10', '(×10) 오른쪽으로 한 바퀴.', 12),
  ],
  allQuestions: [
    { id: 'drift_x1', text: '(×1) 한 바퀴 돌았을 때 물체가 정면으로 돌아왔습니까?', type: 'choice', options: DRIFT },
    { id: 'drift_x10', text: '(×10) 한 바퀴 돌았을 때 물체가 정면으로 돌아왔습니까?', type: 'choice', options: DRIFT },
    { id: 'sway_x10', text: '(×10) 돌 때 트윈 위치가 흔들렸습니까?', type: 'choice', options: SWAY },
    yn('sick', '어지럽거나 메스꺼웠습니까? (멀미)', { options: [{ v: 'no', label: '없음' }, { v: 'yes', label: '있음' }] }),
  ],
  questions: ['drift_x1', 'drift_x10', 'sway_x10', 'sick'],
  evaluate(ctx) {
    const checks = [];
    const ids = ['turn_l1', 'turn_r1', 'turn_l10', 'turn_r10'];
    for (const id of ids) {
      const p = ctx.phases[id];
      if (!p) { checks.push(chk(`${id}_turn`, `${TURN_NAME[id]}: 돈 각도`, null, '한 바퀴 이상 (300° 이상)', false)); continue; }
      const ok = Math.abs(p.yaw_deg) >= 300;
      checks.push(chk(`${id}_turn`, `${TURN_NAME[id]}: 실제로 돈 각도 (한 바퀴를 돌아야 잰 값이 유효)`, `${Math.round(Math.abs(p.yaw_deg))}°`, '한 바퀴 이상 (300° 이상)', ok));
      const g = p.scale_end || 1;
      const limit = g * p.real_dist_m + 0.05;
      checks.push(chk(`${id}_map`, `${TURN_NAME[id]}: 화면 속 이동 거리가 실제 이동 × 배율을 넘지 않음`, `화면 속 ${p.virt_dist_m} m / 실제 ${p.real_dist_m} m (×${g})`, `≤ ${r2(limit)} m`, p.virt_dist_m <= limit));
      checks.push(chk(`${id}_sway`, `${TURN_NAME[id]}: 도는 동안 화면 속 위치가 가장 많이 밀린 거리`, `${p.virt_excursion_m} m (실제 폰 ${p.real_excursion_m} m × ${g})`, '≤ 1 m (참고)', p.virt_excursion_m <= 1.0, { warn: true }));
    }
    const wy = Math.max(0, ...['turn_l1', 'turn_r1', 'turn_fast', 'turn_l10', 'turn_r10'].map((id) => Math.abs(ctx.phases[id]?.world_yaw_deg || 0)));
    checks.push(chk('yaw_offset', '돌린 만큼 그대로 돌아감 (세계가 따로 돌아간 각도)', r2(wy), '< 0.5°', wy < 0.5));
    const fast = ctx.phases.turn_fast;
    checks.push(chk('fast_fps', '빠른 회전 때 fps (평균 / 하위 1%)', fast ? `${fast.mean_fps} / ${fast.low1_fps}` : null, '하위 1% ≥ 20 (참고)', fast && fast.low1_fps >= 20, { warn: true }));
    checks.push(chk('drift_x1', '(×1) 한 바퀴 후 어긋남', ctx.answers.drift_x1, '≤ 15°', ctx.answers.drift_x1 !== 'over15'));
    checks.push(chk('drift_x10', '(×10) 한 바퀴 후 어긋남', ctx.answers.drift_x10, '≤ 15°', ctx.answers.drift_x10 !== 'over15'));
    checks.push(chk('sway_x10', '(×10) 위치 흔들림', ctx.answers.sway_x10, '많이는 아님', ctx.answers.sway_x10 !== 'much', { warn: true }));
    checks.push(chk('sick', '멀미', ctx.answers.sick, '참고 (있으면 기록)', ctx.answers.sick !== 'yes', { warn: true }));
    return { checks, measures: { yaw_totals: Object.fromEntries(ids.map((i) => [i, ctx.phases[i]?.yaw_deg])) } };
  },
});

// ------------------------------------------------------------------ ST-05 (with 20-step calibration)
const st05 = define({
  id: 'ST-05',
  title: '제자리 걷기 + 20걸음 보정',
  minutes: 7,
  needsAR: true,
  intro: '제자리에서 걷는 걸음을 앱이 얼마나 정확히 세는지 잽니다. 처음 20걸음은 이 기기에 맞는 걸음 감지 기준을 맞추는 보정입니다. 걸음 수는 소리 내어 세세요.',
  phases: [
    { id: 'prep', kind: 'button', text: 'X에 서서 [시작]을 누르세요. (걷기 감지가 켜집니다)', buttons: [{ id: 'done', label: '시작', primary: true }], enter: (h, ctx) => { h.setWalking(true); h.setScale(3); ctx.measures.motion_status = h.snapshot().motionStatus; } },
    { id: 'cal_walk', kind: 'span', autoStart: true, collectAccel: true, text: '[보정] 제자리에서 20걸음 걸으세요 (소리 내어 세기). 다 걸으면 [20걸음 끝났어요].', buttons: { end: '20걸음 끝났어요' }, live: ['steps', 'dist'] },
    { id: 'cal_ask', kind: 'ask', ask: ['cal_actual'] },
    { id: 'cal_still', kind: 'timer', seconds: 5, collectAccel: true, text: '[보정] 5초 동안 가만히 서 계세요.', live: ['steps'],
      exit: (h, ctx) => {
        const res = h.fitAndApplyCalibration(ctx.accel, ctx.answers.cal_actual);
        ctx.calibration = res;
        ctx.measures.cal = { ok: res.ok, peakMin: res.peakMin, lo: res.lo, hi: res.hi, default_count: res.default_count, actual: res.actual, reason: res.reason };
        ctx.accel = [];
      } },
    { id: 'walk1', kind: 'span', autoStart: true, trackStepLag: true, enter: (h, ctx) => { ctx.stepLag = undefined; }, text: '[1단계] 제자리에서 20걸음 걸으세요. 멈추면 바로 [멈췄어요].', buttons: { end: '멈췄어요' }, live: ['steps', 'dist'] },
    { id: 'settle1', kind: 'timer', seconds: 3, trackStepLag: true, lagFromLastStep: true, text: '움직임이 멈추는지 봅니다. 가만히 서 계세요.', live: ['steps', 'dist'] },
    { id: 'ask1', kind: 'ask', ask: ['actual1'] },
    { id: 'still5', kind: 'timer', seconds: 5, text: '5초 가만히 서 계세요.', live: ['steps'] },
    { id: 'shake', kind: 'timer', seconds: 10, text: '[2단계] 선 채로 10초 동안 폰만 손으로 흔드세요 (걷지 않기).', live: ['steps'] },
    { id: 'twist', kind: 'timer', seconds: 10, text: '[3단계] 선 채로 10초 동안 상체만 좌우로 돌리세요 (걷지 않기).', live: ['steps'] },
    { id: 'walk4', kind: 'span', autoStart: true, text: '[4단계] 20걸음, 이번에는 왼쪽으로 천천히 돌면서. 멈추면 [멈췄어요].', buttons: { end: '멈췄어요' }, live: ['steps', 'dist', 'yaw'] },
    { id: 'settle4', kind: 'timer', seconds: 3, text: '가만히 서 계세요.', live: ['steps'] },
    { id: 'ask4', kind: 'ask', ask: ['actual4'] },
  ],
  allQuestions: [
    { id: 'cal_actual', text: '[보정] 실제로 몇 걸음 걸으셨습니까?', type: 'int', min: 5, max: 40, def: 20 },
    { id: 'actual1', text: '[1단계] 실제로 몇 걸음 걸으셨습니까?', type: 'int', min: 5, max: 40, def: 20 },
    { id: 'actual4', text: '[4단계] 실제로 몇 걸음 걸으셨습니까?', type: 'int', min: 5, max: 40, def: 20 },
    { id: 'fatigue', text: '피로도는? (1 편함 ~ 5 매우 피곤)', type: 'scale5', lo: '편함', hi: '매우 피곤' },
  ],
  questions: ['fatigue'],
  evaluate(ctx) {
    const P = ctx.phases;
    const a = ctx.answers;
    const det1 = (P.walk1?.d_detected || 0) + (P.settle1?.d_detected || 0);
    const det4 = (P.walk4?.d_detected || 0) + (P.settle4?.d_detected || 0);
    const rate1 = a.actual1 ? det1 / a.actual1 : null;
    const rate4 = a.actual4 ? det4 / a.actual4 : null;
    const cal = ctx.calibration;
    const lag = P.settle1?.lag_s;
    return {
      checks: [
        chk('motion_sensor', '동작 센서', ctx.measures.motion_status || 'ok', 'ok', (ctx.measures.motion_status || 'ok') === 'ok'),
        chk('calibration', '20걸음 보정 (기기별 임계값)', cal?.ok ? `peakMin ${cal.peakMin} (범위 ${cal.lo}~${cal.hi}), 기본값 ${cal.default_count}걸음 → 실제 ${cal.actual}` : cal?.reason || '미실시', '보정 성공', cal?.ok === true, { warn: true }),
        chk('rate1', '1단계 감지율 (감지/실제)', `${det1}/${a.actual1} = ${rate1 === null ? '-' : r2(rate1)}`, '0.8 ~ 1.2', rate1 !== null && rate1 >= 0.8 && rate1 <= 1.2),
        chk('rate4', '4단계(돌면서) 감지율', `${det4}/${a.actual4} = ${rate4 === null ? '-' : r2(rate4)}`, '0.8 ~ 1.2', rate4 !== null && rate4 >= 0.8 && rate4 <= 1.2),
        chk('stop_lag', '마지막 걸음이 감지된 뒤 전진이 멈출 때까지 (초)', lag === null || lag === undefined ? '걸음이 감지되지 않아 잴 수 없음' : lag === 99 ? '끝나지 않음' : lag, '≤ 1 초', typeof lag === 'number' && lag <= 1.0),
        chk('false_still', '가만히 있을 때 오감지', P.still5?.d_detected, '≤ 1 (참고)', (P.still5?.d_detected ?? 99) <= 1, { warn: true }),
        chk('false_shake', '폰 흔들기 오감지', P.shake?.d_detected, '≤ 2', (P.shake?.d_detected ?? 99) <= 2),
        chk('false_twist', '상체 비틀기 오감지', P.twist?.d_detected, '≤ 2', (P.twist?.d_detected ?? 99) <= 2),
        chk('direction', '돌면서 걸을 때 바라보는 방향으로 전진 (정렬도)', P.walk4?.align, '≥ 0.8', (P.walk4?.align ?? 0) >= 0.8),
      ],
      measures: { det1, det4, rate1: r2(rate1), rate4: r2(rate4), fatigue: a.fatigue },
    };
  },
});

// ------------------------------------------------------------------ ST-06
function scaleBlock(k, prevPickText) {
  const w = (extra) => ({ kind: 'span', text: `(×${k}) X에 서서 [출발]을 누르고, 천천히 1 m 선까지 걸은 뒤 [1 m 선 도착]을 누르세요.`, buttons: { start: '출발 (X에 섰어요)', end: '1 m 선 도착' }, live: ['dist', 'scale'], ...extra });
  return [
    { id: `pick${k}`, kind: 'wait', text: prevPickText, until: (s) => s.scale === k && !s.shutterClosed, live: ['scale'] },
    w({ id: `walk${k}` }),
    { id: `free${k}`, kind: 'timer', seconds: 30, text: `(×${k}) 30초 동안 자유롭게 둘러보고, 몇 걸음 걸어 보세요. 편안한지 느껴 보세요.`, live: ['fps', 'dist', 'scale'] },
    { id: `ask${k}`, kind: 'ask', ask: [`comfort${k}`, `sick${k}`] },
  ];
}
const st06 = define({
  id: 'ST-06',
  title: '배율 전환 ×1 / ×3 / ×10',
  star: true,
  minutes: 8,
  needsAR: true,
  intro: '배율을 바꿀 때 화면이 튀는지, 1 m 걸을 때 트윈에서 얼마나 움직이는지 앱이 잽니다. 바닥에 X와 1 m 선을 붙여 두세요. (서로 다른 날 3번 하면 수용 기준 4가 채워집니다)',
  phases: [
    { id: 'prep', kind: 'button', text: '바닥의 X 표시에 서세요. 준비되면 [준비됐어요]. (이 시나리오에서는 걷기 감지가 꺼집니다)', buttons: [{ id: 'done', label: '준비됐어요', primary: true }], enter: (h) => h.setWalking(false) },
    ...scaleBlock(1, '배율 버튼 ×1을 누르세요.'),
    ...scaleBlock(3, '배율 버튼 ×3을 누르세요. (바꾸는 순간 화면이 튀는지 보세요)'),
    ...scaleBlock(10, '배율 버튼 ×10을 누르세요. (바꾸는 순간 화면이 튀는지 보세요)'),
    { id: 'back1', kind: 'wait', text: '마지막으로 배율 ×1을 다시 누르세요. (튀는지 보세요)', until: (s) => s.scale === 1 && !s.shutterClosed, live: ['scale'] },
    { id: 'settle', kind: 'timer', seconds: 2, text: '잠시 가만히.', live: ['scale'] },
  ],
  allQuestions: [
    ...[1, 3, 10].flatMap((k) => [comfort(`comfort${k}`, `(×${k}) 편안함은?`), yn(`sick${k}`, `(×${k}) 어지럽거나 메스꺼웠습니까?`, { options: [{ v: 'no', label: '없음' }, { v: 'yes', label: '있음' }] })]),
    yn('jump13', '×1 → ×3으로 바꾸는 순간 화면이 튀었습니까?'),
    yn('jump310', '×3 → ×10으로 바꾸는 순간 화면이 튀었습니까?'),
    yn('jump101', '×10 → ×1로 바꾸는 순간 화면이 튀었습니까?'),
    { id: 'best', text: '가장 좋았던 배율은?', type: 'choice', options: [{ v: 1, label: '×1' }, { v: 3, label: '×3' }, { v: 10, label: '×10' }] },
  ],
  questions: ['jump13', 'jump310', 'jump101', 'best'],
  evaluate(ctx) {
    const checks = [];
    const P = ctx.phases;
    for (const k of [1, 3, 10]) {
      const p = P[`walk${k}`];
      const valid = p && p.real_disp_m >= 0.5 && p.real_disp_m <= 1.6;
      checks.push(chk(`walk${k}_valid`, `(×${k}) 실제로 걸은 거리 (약 1 m여야 잰 값이 유효)`, p ? p.real_disp_m : null, '0.5 ~ 1.6 m (약 1 m)', Boolean(valid)));
      const ratio = p && p.real_disp_m > 0.05 ? p.virt_disp_m / p.real_disp_m : null;
      checks.push(chk(`walk${k}_ratio`, `(×${k}) 화면 속 이동 ÷ 실제 이동`, ratio === null ? null : `${p.virt_disp_m} m / ${p.real_disp_m} m = ${r2(ratio)}`, `${r2(k * 0.85)} ~ ${r2(k * 1.15)}`, ratio !== null && ratio >= k * 0.85 && ratio <= k * 1.15));
    }
    const tr = [['13', 1, 3], ['310', 3, 10], ['101', 10, 1]];
    for (const [key, a, b] of tr) {
      const e = scaleEv(ctx, a, b, false);
      checks.push(chk(`jump${key}_auto`, `×${a} → ×${b} 전환 순간 화면 위치 튐 (앱이 잰 값)`, e ? `${e.excess_jump_m} m` : null, `≤ ${JUMP_LIMIT_M} m`, Boolean(e) && e.excess_jump_m <= JUMP_LIMIT_M));
      checks.push(chk(`jump${key}_user`, `×${a} → ×${b} 튐 (사용자 응답)`, ctx.answers[`jump${key}`], 'no', ctx.answers[`jump${key}`] === 'no'));
    }
    const sick = [1, 3, 10].filter((k) => ctx.answers[`sick${k}`] === 'yes');
    checks.push(chk('sick', '멀미 (배율별)', sick.length ? `×${sick.join(', ×')}에서 있음` : '없음', '참고', sick.length === 0, { warn: true }));
    checks.push(chk('comfort', '편안함 1–5 (×1 / ×3 / ×10)', [1, 3, 10].map((k) => ctx.answers[`comfort${k}`]).join(' / '), '참고', null));
    checks.push(chk('best', '선호 배율', ctx.answers.best, '참고', null));
    return { checks, measures: { comfort: Object.fromEntries([1, 3, 10].map((k) => [k, ctx.answers[`comfort${k}`]])), sick: Object.fromEntries([1, 3, 10].map((k) => [k, ctx.answers[`sick${k}`]])), best: ctx.answers.best } };
  },
});

// ------------------------------------------------------------------ ST-07
const st07 = define({
  id: 'ST-07',
  title: '셔터 닫기 → 좌석 → 복귀',
  star: true,
  minutes: 5,
  needsAR: true,
  intro: '프라이버시 셔터를 닫으면 1초 안에 좌석 모드가 되고 프레임 저장이 멈춰야 합니다. 앱이 닫힌 동안의 프레임 수와 저장소를 직접 대조합니다.',
  onStart: (h) => h.setScale(3),
  phases: [
    { id: 'prep', kind: 'button', text: '모드는 원격, 배율은 ×3입니다 (앱이 맞춤). 준비되면 [준비됐어요].', buttons: [{ id: 'done', label: '준비됐어요', primary: true }], enter: (h) => { h.setScale(3); h.setWalking(true); }, live: ['scale', 'saved'] },
    { id: 'close', kind: 'wait', text: '화면 아래 [셔터 닫기]를 누르세요.', until: (s, ctx) => { if (s.shutterClosed && ctx.measures.mode_at_close === undefined) { ctx.measures.mode_at_close = s.mode; ctx.measures.close_latency_s = r3(s.t - s.lastCloseT); } return s.shutterClosed; }, live: ['scale', 'saved'] },
    { id: 'settleA', kind: 'timer', seconds: 2, text: '2초 기다립니다. (저장 프레임 수 A를 읽습니다)', live: ['scale', 'saved'], exit: (h, ctx, ph) => { ctx.measures.A = ph.saved_end; } },
    { id: 'seated', kind: 'timer', seconds: 13, text: '좌석 모드입니다. 기기를 돌려 보고, 한 걸음 걸어 보고, 화면을 길게 누르거나 바닥을 1.5초 응시해 보세요.', live: ['scale', 'saved', 'dist'], exit: (h, ctx, ph) => { ctx.measures.B = ph.saved_end; } },
    { id: 'open', kind: 'wait', text: '[셔터 열기]를 누르세요. 모드와 배율이 원래대로 돌아와야 합니다.', until: (s, ctx) => { if (!s.shutterClosed) { ctx.measures.after_open = { mode: s.mode, scale: s.scale }; return true; } return false; }, live: ['scale', 'saved'] },
    { id: 'settleC', kind: 'timer', seconds: 10, text: '10초 기다립니다. 천천히 둘러보세요. (저장 프레임 수 C를 읽습니다)', live: ['scale', 'saved'], exit: (h, ctx, ph) => { ctx.measures.C = ph.saved_end; } },
    { id: 'rapid', kind: 'wait', text: '셔터를 빠르게 5번 닫았다 열었다 하세요. (닫기→열기 5회)', hint: '마지막은 "열림"으로', enter: (h, ctx) => { ctx.measures.closes0 = h.snapshot().shutterCloses; }, until: (s, ctx) => s.shutterCloses - ctx.measures.closes0 >= 5 && !s.shutterClosed, live: ['scale', 'saved'] },
    { id: 'final', kind: 'timer', seconds: 2, text: '잠시 기다립니다. 마지막 상태를 확인합니다.', live: ['scale'], exit: (h, ctx, ph, s) => { ctx.measures.final = { mode: s.mode, scale: s.scale, shutterClosed: s.shutterClosed }; } },
  ],
  allQuestions: [
    yn('seat_rot', '좌석 모드에서 기기를 돌리면 화면이 따라 돌았습니까?'),
    yn('seat_walk', '좌석 모드에서 실제로 한 걸음 걸으면 화면이 이동했습니까?'),
    yn('seat_glide', '길게 누르기 또는 바닥 응시로 화면이 이동했습니까?'),
  ],
  questions: ['seat_rot', 'seat_walk', 'seat_glide'],
  async finalize(h, ctx) {
    ctx.measures.audit = await h.auditShutter();
    ctx.measures.shutter_times = h.shutterTimes();
  },
  evaluate(ctx) {
    const m = ctx.measures;
    const au = m.audit || {};
    const eClose = ctx.events.scale.find((e) => e.to_gain === 0);
    const eOpen = ctx.events.scale.find((e) => e.from_gain === 0 && e.shutter_closed === false);
    const st = m.shutter_times || {};
    return {
      checks: [
        chk('close_latency', '닫은 뒤 좌석 모드로 바뀌기까지', `${m.close_latency_s} 초 (모드 ${m.mode_at_close})`, '≤ 1 초, 좌석', m.mode_at_close === 'seated' && m.close_latency_s <= 1),
        chk('A_eq_B', '닫힌 동안 저장 프레임 수 불변 (A = B)', `A=${m.A}, B=${m.B}`, 'A = B', m.A !== undefined && m.A === m.B),
        chk('audit', '저장소의 셔터 구간 안 프레임', au.total ? `${au.in_intervals} / 전체 ${au.total}` : '저장된 프레임이 없어 판정할 수 없음', '0', au.total > 0 && au.in_intervals === 0),
        chk('audit_imu', '저장소의 셔터 구간 안 동작 센서(IMU) 행', au.imu_total ? `${au.imu_in_intervals} / 전체 ${au.imu_total}` : '동작 센서 기록이 없어 판정할 수 없음', '0',
          au.imu_total > 0 ? au.imu_in_intervals === 0 : null, au.imu_total > 0 ? {} : { human: '동작 센서(IMU) 기록이 0행: 크롬 사이트 설정에서 동작 센서를 허용하고 ST-07을 다시 하기' }),
        chk('audit_gps', '저장소의 셔터 구간 안 위치(GPS) 기록', au.gps_total ? `${au.gps_in_intervals} / 전체 ${au.gps_total}` : 'GPS 기록이 없어 판정할 수 없음 (GPS를 켜지 않았거나 신호 없음)', '0',
          au.gps_total > 0 ? au.gps_in_intervals === 0 : null, au.gps_total > 0 ? {} : { human: '위치(GPS) 기록이 0개: 처음 화면에서 GPS 기록을 켜고 ST-07을 다시 하면 판정됨 (필수 아님)' }),
        chk('blocked', '닫힌 동안 기록기가 막은 개수 (프레임 · IMU · GPS)', au.blocked ? `${au.blocked.frames} · ${au.blocked.imu} · ${au.blocked.gps}` : null, '기록 (참고)', null),
        chk('restore', '열면 모드·배율 복귀', m.after_open ? `${m.after_open.mode === 'remote' ? '원격' : '좌석'} · ×${m.after_open.scale}` : null, '원격 · ×3', m.after_open?.mode === 'remote' && m.after_open?.scale === 3),
        chk('C_gt_B', '열고 10초 뒤 프레임 증가 (C > B)', `B=${m.B}, C=${m.C}`, 'C > B', m.C > m.B),
        chk('jump_close', '닫는 순간 위치 튐', eClose ? `${eClose.excess_jump_m} m` : null, `≤ ${JUMP_LIMIT_M} m`, Boolean(eClose) && eClose.excess_jump_m <= JUMP_LIMIT_M),
        chk('jump_open', '여는 순간 위치 튐', eOpen ? `${eOpen.excess_jump_m} m` : null, `≤ ${JUMP_LIMIT_M} m`, Boolean(eOpen) && eOpen.excess_jump_m <= JUMP_LIMIT_M),
        chk('rapid_final', '빠른 5회 뒤 상태 = 열림 + 원격', m.final ? `${m.final.shutterClosed ? '닫힘' : '열림'} · ${m.final.mode === 'remote' ? '원격' : '좌석'}` : null, '열림 · 원격', m.final && m.final.shutterClosed === false && m.final.mode === 'remote'),
        chk('seat_rot', '좌석 모드 회전 반영 (사용자 응답)', ctx.answers.seat_rot, 'yes', ctx.answers.seat_rot === 'yes'),
        chk('seat_walk', '좌석 모드에서 걸음으로 이동하지 않음', ctx.answers.seat_walk, 'no', ctx.answers.seat_walk === 'no'),
        chk('seat_glide', '길게 누르기·응시로 이동', ctx.answers.seat_glide, 'yes', ctx.answers.seat_glide === 'yes'),
        chk('times', '닫은·연 시각 기록 (ST-09에서 파일과 대조)', `닫음 ${st.last_close_utc || '-'} · 열음 ${st.last_open_utc || '-'}`, '기록됨', null),
      ],
      measures: { A: m.A, B: m.B, C: m.C, close_latency_s: m.close_latency_s, audit: au, shutter_times: st },
    };
  },
});

// ------------------------------------------------------------------ ST-08
const seg = (id, minutes, secs, text) => ({ id, kind: 'timer', seconds: secs, battery: true, live: ['fps', 'saved', 'heap', 'track'], text: `${text} (${minutes})` });
const cp = (id, qid) => ({ id, kind: 'ask', ask: [qid] });
const st08 = define({
  id: 'ST-08',
  title: '10분 연속 (발열·fps)',
  star: true,
  minutes: 12,
  needsAR: true,
  intro: '쉬지 않고 10분. 0·2·5·8·10분에 손으로 느끼는 온도를 묻습니다. 앱이 구간별 fps, 저장 프레임, 메모리(힙), 배터리를 잽니다. 끝나면 세션을 끄지 말고 바로 ST-09로 이어가세요.',
  phases: [
    { id: 'prep', kind: 'button', text: '시작 배터리·케이스 상태를 확인하세요. 앱이 배율 ×3, 걷기 감지 켜기로 맞춥니다. 준비되면 [10분 시작].', buttons: [{ id: 'done', label: '10분 시작', primary: true }], enter: (h) => { h.setScale(3); h.setWalking(true); } },
    cp('cp0', 'temp0'),
    seg('seg1', '0~2분', 120, '둘러보기, 몇 걸음, 제자리 걷기를 섞어 계속하세요. 셔터는 열어 둡니다.'),
    cp('cp2', 'temp2'),
    seg('seg2', '2~5분', 180, '계속 둘러보고 걸으세요.'),
    cp('cp5', 'temp5'),
    seg('seg3', '5~8분', 180, '계속하세요.'),
    cp('cp8', 'temp8'),
    seg('seg4', '8~10분', 120, '조금만 더.'),
    cp('cp10', 'temp10'),
  ],
  allQuestions: [
    ...[0, 2, 5, 8, 10].map((m) => ({ id: `temp${m}`, text: `${m}분 — 손에 느끼는 온도는?`, type: 'scale5', lo: '1 차가움', hi: '5 경고 알림', labels: ['1 차가움', '2 미지근', '3 따뜻', '4 뜨거움', '5 경고'] })),
    yn('alert', "삼성 '기기 온도 높음' 알림, 화면이 저절로 어두워짐, 눈에 띄는 끊김이 있었습니까?", { options: [{ v: 'no', label: '없었다' }, { v: 'yes', label: '있었다' }] }),
  ],
  questions: ['alert'],
  evaluate(ctx) {
    const P = ctx.phases;
    const segs = ['seg1', 'seg2', 'seg3', 'seg4'].map((i) => P[i]).filter(Boolean);
    const means = segs.map((s) => s.mean_fps);
    const lows = segs.map((s) => s.low1_fps);
    const rates = segs.map((s) => s.d_saved / Math.max(1, s.seconds));
    const med = median(rates);
    const heaps = segs.map((s) => s.heap_mb).filter((x) => x);
    const total = segs.reduce((a, s) => a + s.seconds, 0);
    const temps = [0, 2, 5, 8, 10].map((m) => ctx.answers[`temp${m}`]);
    const lostCtx = ctx.measures.context_lost;
    const heapGrowth = heaps.length >= 2 ? heaps[heaps.length - 1] / heaps[0] : null;
    const bat = segs.map((s) => s.battery_pct).filter((x) => x !== undefined);
    return {
      checks: [
        chk('duration', '연속 시간', r1(total), '≥ 570 초 (10분)', total >= 570),
        chk('fps_each', '구간별 fps 평균', means.join(' / '), '모두 ≥ 30', means.length === 4 && means.every((x) => x >= 30)),
        chk('fps_end', '10분 시점 fps / 처음 구간 fps', means.length === 4 ? r2(means[3] / means[0]) : null, '≥ 0.90', means.length === 4 && means[3] / means[0] >= 0.9),
        chk('fps_low1', '구간별 fps 하위 1%', lows.join(' / '), '≥ 20 (참고)', lows.every((x) => x >= 20), { warn: true }),
        chk('freeze', '앱 멈춤 없음 (3초 이상 프레임 없음)', ctx.events.freezes, '0', ctx.events.freezes === 0),
        chk('saved_even', '구간별 저장 속도 (프레임/초)', rates.map(r2).join(' / '), `각 ≥ 중앙값(${r2(med)})의 50%`, rates.length === 4 && rates.every((x) => x >= 0.5 * med)),
        heapGrowth === null
          ? chk('heap', 'JS 힙 증가', '측정 불가 (performance.memory 없음)', '≤ +20%', null, { human: '맥 크롬 chrome://inspect 로 1분·10분 힙 크기 기록 (QA 부록 A-10)' })
          : chk('heap', 'JS 힙 증가 (첫 구간 끝 → 마지막 구간 끝)', `${heaps[0]} → ${heaps[heaps.length - 1]} MB (×${r2(heapGrowth)})`, '≤ ×1.20 (또는 증가 10 MB 미만)', heapGrowth <= 1.2 || heaps[heaps.length - 1] - heaps[0] < 10),
        chk('temp', '온도 (사용자 입력)', temps.join(' / '), '모두 ≤ 4', temps.every((x) => x !== undefined && x <= 4)),
        chk('alert', '온도 알림·어두워짐·끊김', ctx.answers.alert, 'no', ctx.answers.alert === 'no'),
        chk('battery', '배터리 변화', bat.length ? bat.map((b) => `${b}%`).join(' → ') : '읽을 수 없음', '참고', null),
      ],
      measures: { fps_mean_by_seg: means, fps_low1_by_seg: lows, save_rate_by_seg: rates.map(r2), heap_mb_by_seg: heaps, temps, battery_pct: bat, total_s: r1(total) },
    };
  },
});

// ------------------------------------------------------------------ ST-09
const st09 = define({
  id: 'ST-09',
  title: '프레임 내보내기',
  star: true,
  minutes: 5,
  needsAR: true,
  intro: 'ST-08 직후, 같은 세션에서 하세요. 앱이 내보내기에 걸린 시간과 파일 크기를 잽니다. 만들어진 zip과 test_report.json은 check_export.py가 대조합니다.',
  phases: [
    {
      id: 'export',
      kind: 'event',
      event: 'export_done',
      text: (ctx) => `저장 프레임 ${ctx.measures.hud_saved ?? '-'}개. 아래 [내보내기]를 누르면 AR이 끝나고 zip이 만들어집니다. 끝날 때까지 몇 초 걸리는지 앱이 잽니다.`,
      buttons: [{ id: 'export', label: '내보내기 (AR 종료)', primary: true }],
      enter: (h, ctx) => { ctx.measures.hud_saved = h.snapshot().saved; ctx.measures.prev_st08 = h.lastRunOf?.('ST-08') || null; },
      onPress: { export: (h, ctx) => h.requestExport() },
      live: ['saved'],
    },
  ],
  allQuestions: [
    yn('file_saved', '내 파일 > 다운로드(또는 공유로 저장한 곳)에 zip 파일이 생겼습니까?'),
    yn('moved', '(선택) 파일을 맥의 PATCHWORK_data/sessions/_inbox/ 로 옮겼습니까? 이름은 바꾸지 않았습니까?', { options: [{ v: 'yes', label: '옮겼다' }, { v: 'no', label: '아직 안 옮김' }] }),
  ],
  questions: ['file_saved', 'moved'],
  evaluate(ctx) {
    const ev = ctx.events.event_log.find((e) => e.name === 'export_done') || {};
    const m = ctx.measures;
    const hud = m.hud_saved;
    const st08 = m.prev_st08;
    // anything the export had to throw away because of the shutter is a recorder defect, not a normal filter
    const d = ev.dropped;
    const nums = d ? [d.shutter, d.imu_shutter, d.gps_shutter] : null;
    const measured = Boolean(nums) && nums.every((x) => Number.isFinite(x));
    const noLeak = chk('no_leak', '내보내기에서 셔터 때문에 버린 것 (프레임 · IMU · GPS)', measured ? `${d.shutter} · ${d.imu_shutter} · ${d.gps_shutter}` : '기록이 없어 판정할 수 없음', '모두 0', measured && nums.every((x) => x === 0));
    return {
      checks: [
        chk('export_ok', '내보내기 성공', ev.ok ? ev.zipName : (ev.errors || ['내보내기 결과 없음']).join('; '), '성공', ev.ok === true),
        chk('frames', '내보낸 프레임 수 vs 내보내기 직전 저장 수', `${ev.frames} vs ${hud}`, '−3 ~ +10 (버튼을 누르기 전 몇 초 더 저장될 수 있음)', ev.ok && ev.frames - hud >= -3 && ev.frames - hud <= 10),
        noLeak,
        chk('seconds', '내보내기에 걸린 시간', ev.seconds, '≤ 120 초 (참고)', ev.seconds <= 120, { warn: true }),
        chk('size', '파일 크기 (MB)', ev.bytes ? r1(ev.bytes / 1e6) : null, '기록', null),
        chk('same_session', 'ST-08과 같은 세션', st08 ? (st08.session_key === ev.sessionKey ? '같음' : '다름') : 'ST-08 기록 없음', '같음 (참고)', st08 ? st08.session_key === ev.sessionKey : false, { warn: true }),
        chk('file_saved', '파일이 기기에 생김 (사용자 응답)', ctx.answers.file_saved, 'yes', ctx.answers.file_saved === 'yes'),
        chk('moved', '맥으로 옮김 (선택)', ctx.answers.moved, '참고', null),
      ],
      measures: { export: ev, hud_saved: hud },
    };
  },
});

// ------------------------------------------------------------------ ST-10 / ST-10b
const st10 = define({
  id: 'ST-10',
  title: '권한 거부: 카메라',
  star: true,
  minutes: 5,
  needsAR: false,
  intro: '카메라를 차단한 상태에서 AR을 시작해 안내 화면이 나오는지 봅니다. 끝나면 권한을 모두 허용으로 되돌려야 합니다.',
  phases: [
    {
      id: 'start',
      kind: 'event',
      event: 'denied',
      text: '크롬 주소창 왼쪽 아이콘 → 권한 → 카메라: 차단. 바꿨으면 아래 [AR 시작]을 누르세요. 화면에 무엇이 나오는지 보세요.',
      buttons: [{ id: 'start', label: 'AR 시작', primary: true }],
      enter: (h, ctx) => { h.sessionCount().then((n) => { ctx.measures.sessions_before = n; }); },
      onPress: { start: (h) => h.startAR() },
    },
  ],
  allQuestions: [
    yn('text_ok', '"카메라 권한이 필요합니다"와 같은 안내가 보였습니까? (빈 화면·무한 로딩·멈춤이 아니었습니까?)'),
    { id: 'retry', text: '[다시 시도] 버튼을 눌러 봤습니까?', type: 'choice', options: [{ v: 'worked', label: '눌렀고 동작함' }, { v: 'nowork', label: '눌렀지만 동작 안 함' }, { v: 'notried', label: '안 눌러 봄' }] },
    yn('restored', '카메라 권한을 다시 "허용"으로 되돌렸습니까?'),
  ],
  questions: ['text_ok', 'retry', 'restored'],
  async finalize(h, ctx) {
    ctx.measures.sessions_after = await h.sessionCount();
  },
  evaluate(ctx) {
    const d = ctx.events.event_log.find((e) => e.name === 'denied');
    const m = ctx.measures;
    return {
      checks: [
        chk('denied_shown', '카메라 거부 안내 화면이 나옴', d ? '나옴' : '안 나옴', '나옴', Boolean(d)),
        chk('text', '화면 문구', d?.screen_text ? d.screen_text.slice(0, 40) : null, '"카메라 권한이 필요합니다" 포함', Boolean(d?.screen_text && d.screen_text.includes('카메라 권한이 필요합니다'))),
        chk('frames0', '저장된 세션·프레임', `세션 ${m.sessions_before} → ${m.sessions_after}`, '증가 0', m.sessions_before !== undefined && m.sessions_after === m.sessions_before),
        chk('error_kind', '크롬이 낸 오류 종류 (기록)', d ? `${d.errName}: ${(d.errMessage || '').slice(0, 80)} (카메라 권한: ${d.cameraPermission})` : null, '기록', null),
        chk('text_ok', '안내가 보임 (사용자 응답)', ctx.answers.text_ok, 'yes', ctx.answers.text_ok === 'yes'),
        chk('retry', '다시 시도 동작', ctx.answers.retry, '참고', null),
        chk('restored', '권한 되돌림', ctx.answers.restored, 'yes', ctx.answers.restored === 'yes', { warn: true }),
      ],
      measures: { denied: d },
    };
  },
});

const st10b = define({
  id: 'ST-10b',
  title: '권한 거부: 동작 센서 (선택)',
  minutes: 4,
  needsAR: false,
  optional: true,
  intro: '카메라는 허용, 동작 센서만 차단한 상태에서 AR을 시작합니다. 걷기 감지를 켜면 "걸음 감지 불가" 안내가 나오고 나머지는 정상이어야 합니다.',
  phases: [
    {
      id: 'start',
      kind: 'event',
      event: 'session_start',
      text: '크롬 사이트 설정에서 동작 센서: 차단 (카메라는 허용). 바꿨으면 [AR 시작].',
      buttons: [{ id: 'start', label: 'AR 시작', primary: true }],
      onPress: { start: (h) => h.startAR() },
    },
    { id: 'walkbtn', kind: 'wait', text: '화면 아래 [걷기 감지] 버튼을 누르세요.', until: (s) => s.walking, live: ['saved'] },
    { id: 'observe', kind: 'timer', seconds: 6, text: '안내 문구가 보이는지 확인하세요. 저장 프레임은 계속 늘어나야 합니다.', live: ['saved', 'steps'],
      exit: (h, ctx, ph, s) => { ctx.measures.banner = s.banner; ctx.measures.motion_status = s.motionStatus; } },
  ],
  allQuestions: [yn('restored', '동작 센서 권한을 다시 "허용"으로 되돌렸습니까?')],
  questions: ['restored'],
  evaluate(ctx) {
    const m = ctx.measures;
    const o = ctx.phases.observe || {};
    return {
      checks: [
        chk('blocked', '동작 센서가 실제로 막혀 있었음', m.motion_status, 'denied / no-events', m.motion_status && m.motion_status !== 'ok'),
        chk('banner', '"걸음 감지 불가" 안내', m.banner, '걸음 감지 문구 포함', Boolean(m.banner && /걸음 감지/.test(m.banner))),
        chk('rest_ok', '나머지 기능 정상 (저장 프레임 증가)', o.d_saved, '> 0', o.d_saved > 0),
        chk('restored', '권한 되돌림', ctx.answers.restored, 'yes', ctx.answers.restored === 'yes', { warn: true }),
      ],
      measures: {},
    };
  },
});

export const SCENARIOS = [st01, st02, st03, st04, st05, st06, st07, st08, st09, st10, st10b];

/** Recommended order in 3 days (qa/spike_test_scenarios.md). */
export const DAY_PLAN = [
  { day: 1, ids: ['ST-01', 'ST-04', 'ST-05', 'ST-06', 'ST-07'], note: '약 35분' },
  { day: 2, ids: ['ST-02', 'ST-03', 'ST-06'], note: '약 30분' },
  { day: 3, ids: ['ST-08', 'ST-09', 'ST-10', 'ST-06'], note: '약 40분 (ST-08 직후 바로 ST-09)' },
];

export const SCENARIO_IDS = SCENARIOS.map((s) => s.id);
