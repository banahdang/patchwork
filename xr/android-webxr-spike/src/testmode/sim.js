// Virtual-clock simulation of the test mode (T-012). NOT a device result.
//
// SimClock : a 60 Hz virtual time line that replaces performance.now()/Date.now()
//            for the app, so a 10-minute scenario runs in about a minute of real time.
// SimBody  : scripted "participant body": standing, turning, stepping in place,
//            walking forward, shaking the phone, twisting the torso. Produces
//            XR-shaped poses and accelerometer samples (like src/xr/mock-trajectory.js).
// SimUser  : presses the same buttons and gives the same answers a person would,
//            through the real UI actions (TestUI.act), per phase / question.
//
// Defects (?fault=) are injected by the host (main.js) so that the self-checks can be
// shown to catch them. Everything recorded in a simulation is marked simulated.

import { quatMul, quatAxisAngle, poseMatrix } from '../xr/mock-trajectory.js';

const TAU = Math.PI * 2;
export const STEP_HZ = 1.7;

export class SimClock {
  constructor(baseMs = 20000) {
    this.ms = baseMs;
    this.base = baseMs;
    this.epoch0 = Date.now();
    this.perf = { now: () => this.ms, timeOrigin: this.epoch0 - baseMs };
  }

  advance(dtMs) {
    this.ms += dtMs;
    return this.ms;
  }

  nowS() {
    return this.ms / 1000;
  }

  epochMs() {
    return this.epoch0 + (this.ms - this.base);
  }
}

export class SimBody {
  constructor() {
    this.t = 0;
    this.x = 0;
    this.z = 0;
    this.y = 1.45;
    this.yaw = 0;
    this.pitch = -0.08;
    this.beh = { type: 'still', t0: 0 };
    this.moved = 0;
    this.stepsDone = 0; // completed in-place steps of the current behaviour
  }

  set(beh) {
    this.beh = { ...beh, t0: this.t };
    this.moved = 0;
    this.stepsDone = 0;
  }

  /** Current behaviour finished? (steps reached, distance reached) */
  get done() {
    const b = this.beh;
    if (b.type === 'walk_in_place' && b.steps) return this.stepsDone >= b.steps;
    if (b.type === 'walk_fwd' || b.type === 'walk_back') return this.moved >= (b.dist || 1);
    if (b.type === 'turn' && b.angle) return Math.abs(this.yaw - b.yaw0) >= b.angle;
    return false;
  }

  /** Advance the body to time t (s, mock-relative). */
  advance(t) {
    const dt = Math.max(0, Math.min(t - this.t, 0.2));
    this.t = t;
    const b = this.beh;
    const tau = t - b.t0;
    if (b.yaw0 === undefined) b.yaw0 = this.yaw;
    this.y = 1.45;
    switch (b.type) {
      case 'turn':
        if (!(b.angle && Math.abs(this.yaw - b.yaw0) >= b.angle)) this.yaw += (b.rate || 0.5) * dt;
        // the phone is held in front of the body: turning swings it on a small circle (r = 8 cm)
        this.x = (b.x0 ??= this.x) + 0.08 * (Math.cos(this.yaw - b.yaw0) - 1);
        this.z = (b.z0 ??= this.z) + 0.08 * Math.sin(this.yaw - b.yaw0);
        break;
      case 'turn_fast': {
        // four quick 90 degree turns separated by pauses
        const cyc = 3.3;
        const u = tau % cyc;
        if (u < 0.4 && tau < cyc * 4) this.yaw += ((Math.PI / 2) / 0.4) * dt * (b.dir || 1);
        break;
      }
      case 'walk_in_place': {
        if (!this.done) {
          this.y = 1.45 + 0.018 * Math.sin(TAU * STEP_HZ * tau);
          this.yaw += (b.turn || 0) * dt;
          this.stepsDone = Math.floor(STEP_HZ * tau);
        }
        break;
      }
      case 'walk_fwd':
      case 'walk_back': {
        const dir = b.type === 'walk_fwd' ? 1 : -1;
        const step = Math.min((b.speed || 0.5) * dt, (b.dist || 1) - this.moved);
        if (step > 0) {
          this.x += -Math.sin(this.yaw) * step * dir;
          this.z += -Math.cos(this.yaw) * step * dir;
          this.moved += step;
        }
        break;
      }
      case 'twist':
        this.yaw += 0.9 * Math.cos(TAU * 0.6 * tau) * dt; // about +-45 degrees at 0.6 Hz
        break;
      case 'shake':
        this.x += 0.002 * Math.sin(TAU * 3.3 * tau);
        break;
      case 'mix': {
        // ST-08: turn 8 s, step in place 8 s, stand 8 s
        const u = tau % 24;
        if (u < 8) this.yaw += 0.3 * dt;
        else if (u < 16) {
          this.y = 1.45 + 0.018 * Math.sin(TAU * STEP_HZ * tau);
          this.yaw += 0.1 * dt;
        }
        break;
      }
      default:
        this.y = 1.45 + 0.0008 * Math.sin(tau * 1.3); // breathing
    }
    return this;
  }

  pose() {
    const q = quatMul(quatAxisAngle([0, 1, 0], this.yaw), quatAxisAngle([1, 0, 0], this.pitch));
    const position = [this.x, this.y, this.z];
    return { position, orientation: q, matrix: poseMatrix(position, q), inPlace: this.beh.type === 'walk_in_place' };
  }

  /** accelerationIncludingGravity of a phone held upright (portrait) at time ts (s). */
  accelAt(ts) {
    const g = 9.81;
    const b = this.beh;
    const tau = ts - b.t0;
    switch (b.type) {
      case 'walk_in_place': {
        if (this.done) return [0.02, g, 0.8];
        const ph = TAU * STEP_HZ * tau;
        return [0.3 * Math.sin(ph / 2), g + 2.0 * Math.sin(ph), 0.8 + 0.3 * Math.sin(ph)];
      }
      case 'mix': {
        const u = tau % 24;
        if (u >= 8 && u < 16) {
          const ph = TAU * STEP_HZ * tau;
          return [0.3 * Math.sin(ph / 2), g + 2.0 * Math.sin(ph), 0.8 + 0.3 * Math.sin(ph)];
        }
        return [0.04 * Math.sin(tau * 3), g, 0.8];
      }
      case 'shake':
        return [7 * Math.sin(TAU * 3.5 * tau), g + 1.5 * Math.sin(TAU * 3 * tau + 1), 0.8 + 7 * Math.cos(TAU * 3.1 * tau)];
      case 'twist':
        return [3 * Math.sin(TAU * 0.6 * tau), g + 0.3 * Math.sin(TAU * 0.9 * tau), 0.8 + 2 * Math.cos(TAU * 0.6 * tau)];
      case 'walk_fwd':
      case 'walk_back':
        return [0.15 * Math.sin(ts * 5), g + 0.4 * Math.sin(TAU * 1.5 * ts), 0.8];
      default:
        return [0.03 * Math.sin(ts * 3), g, 0.8];
    }
  }

  script() {
    return { pose: (t) => this.advance(t).pose(), accel: (ts) => this.accelAt(ts) };
  }
}

// ------------------------------------------------------------------ the simulated participant
// plan[scenarioId][phaseId] = list of actions executed in order at virtual time:
//   {beh}            set body behaviour            {wait: s}      wait
//   {until: 'body'}  wait until the body finished  {press: id}    TestUI press
//   {scale: k}       tap the scale button          {shutter: 1}   tap the shutter button
//   {walk: 1}        tap the walk-detect button    {hold: s}      long-press the screen for s
const S = (id) => ({ press: id });
const W = (s) => ({ wait: s });
const B = (beh) => ({ beh });
const STILL = B({ type: 'still' });
const TOGGLES = Array.from({ length: 10 }, () => [{ shutter: 1 }, W(0.25)]).flat();

export const SIM_PLAN = {
  'ST-01': {
    see: [STILL, W(1.5), S('done')],
    look: [B({ type: 'turn', rate: 0.35 })],
    walk: [B({ type: 'walk_fwd', dist: 1.2, speed: 0.5 }), { until: 'body' }, B({ type: 'walk_back', dist: 1.2, speed: 0.5 }), { until: 'body' }, STILL, W(1.5), S('done')],
    minute: [B({ type: 'turn', rate: 0.25 })],
  },
  'ST-02': {
    look: [B({ type: 'turn', rate: 0.35 })],
    walk: [B({ type: 'walk_fwd', dist: 1.2 }), { until: 'body' }, B({ type: 'walk_back', dist: 1.2 }), { until: 'body' }, STILL, W(1.5), S('done')],
    back: [STILL, W(1.5), S('done')],
  },
  'ST-03': {
    wall1: [B({ type: 'walk_fwd', dist: 1.4, speed: 0.3 }), { until: 'body' }, STILL, W(1.5), S('done')],
    wall2: [B({ type: 'turn', rate: 1.2, angle: Math.PI }), { until: 'body' }, B({ type: 'walk_fwd', dist: 1.4, speed: 0.3 }), { until: 'body' }, STILL, W(1.5), S('done')],
  },
  'ST-04': {
    prep: [STILL, W(0.8), S('done')],
    turn_l1: [B({ type: 'turn', rate: 0.55 })],
    turn_r1: [B({ type: 'turn', rate: -0.55 })],
    turn_fast: [B({ type: 'turn_fast' })],
    pick10: [STILL, W(0.5), { scale: 10 }],
    turn_l10: [B({ type: 'turn', rate: 0.55 })],
    turn_r10: [B({ type: 'turn', rate: -0.55 })],
  },
  'ST-05': {
    prep: [STILL, W(1), S('done')],
    cal_walk: [B({ type: 'walk_in_place', steps: 20 }), { until: 'body' }, STILL, W(0.6), S('end')],
    walk1: [B({ type: 'walk_in_place', steps: 20 }), { until: 'body' }, STILL, W(0.4), S('end')],
    settle1: [STILL],
    still5: [STILL],
    shake: [B({ type: 'shake' })],
    twist: [B({ type: 'twist' })],
    walk4: [B({ type: 'walk_in_place', steps: 20, turn: 0.35 }), { until: 'body' }, STILL, W(0.4), S('end')],
    settle4: [STILL],
  },
  'ST-06': Object.fromEntries([
    ['prep', [STILL, W(0.8), S('done')]],
    ...[1, 3, 10].flatMap((k) => [
      [`pick${k}`, [STILL, W(0.6), { scale: k }]],
      [`walk${k}`, [STILL, W(0.5), S('start'), B({ type: 'walk_fwd', dist: 1.0, speed: 0.45 }), { until: 'body' }, STILL, W(0.6), S('end')]],
      [`free${k}`, [B({ type: 'turn', rate: 0.3 })]],
    ]),
    ['back1', [STILL, W(0.6), { scale: 1 }]],
    ['settle', [STILL]],
  ]),
  'ST-07': {
    prep: [STILL, W(1), S('done')],
    close: [STILL, W(1.2), { shutter: 1 }],
    settleA: [STILL],
    seated: [B({ type: 'turn', rate: 0.5 }), W(4), B({ type: 'walk_in_place', turn: 0 }), W(3), { hold: 3 }, STILL],
    open: [STILL, W(0.8), { shutter: 1 }],
    settleC: [B({ type: 'turn', rate: 0.2 })],
    rapid: [STILL, W(0.5), ...TOGGLES],
    final: [STILL],
  },
  'ST-08': {
    prep: [B({ type: 'mix' }), W(1), S('done')],
  },
  'ST-09': {
    export: [STILL, W(1.5), S('export')],
  },
  'ST-10': {
    start: [W(1), S('start')],
  },
  'ST-10b': {
    start: [W(1), S('start')],
    walkbtn: [STILL, W(1), { walk: 1 }],
    observe: [STILL],
  },
};

export const SIM_ANSWERS = {
  orient: 'upright',
  jump: 'no',
  drift: 'same',
  wall_visible: 'yes',
  stop_cm: 50,
  warning: 'no',
  hit: 'none',
  want_inplace: 'yes',
  drift_x1: 'none',
  drift_x10: 'within15',
  sway_x10: 'some',
  sick: 'no',
  cal_actual: 20,
  actual1: 20,
  actual4: 20,
  fatigue: 2,
  comfort1: 5,
  comfort3: 4,
  comfort10: 2,
  sick1: 'no',
  sick3: 'no',
  sick10: 'no',
  jump13: 'no',
  jump310: 'no',
  jump101: 'no',
  best: 3,
  seat_rot: 'yes',
  seat_walk: 'no',
  seat_glide: 'yes',
  temp0: 1,
  temp2: 2,
  temp5: 3,
  temp8: 3,
  temp10: 3,
  alert: 'no',
  file_saved: 'yes',
  moved: 'yes',
  text_ok: 'yes',
  retry: 'worked',
  restored: 'yes',
};

export class SimUser {
  /**
   * @param o.engine, o.ui   the real test engine and UI
   * @param o.body           SimBody
   * @param o.act            {scale(k), shutter(), walk(), hold(on)} host button taps
   * @param o.answers        overrides of SIM_ANSWERS
   */
  constructor({ engine, ui, body, act, answers = {}, now }) {
    this.engine = engine;
    this.ui = ui;
    this.body = body;
    this.act = act;
    this.answers = { ...SIM_ANSWERS, ...answers };
    this.now = now; // () => virtual seconds
    this.queue = [];
    this.key = '';
    this.waitUntil = 0;
    this.untilBody = false;
    this.holdUntil = 0;
    this.onAsk = null;
    this.log = [];
    this.askedAt = -1;
    this.list = [];
    this.results = [];
    this.beginReq = false;
    this.resultAt = -1;
    this.selectedAt = -1;
    this.host = null;
  }

  runList(ids) {
    this.list = ids.slice();
  }

  /** Between scenarios: choose the next one, start it, leave the result screen. */
  orchestrate(t) {
    const eng = this.engine;
    const host = this.host;
    if (eng.status === 'idle') {
      this.beginReq = false;
      if (this.list.length && host.appMode() === 'start' && !this.ui.flashMsg) {
        if (this.selectedAt < 0) this.selectedAt = t;
        if (t - this.selectedAt > 0.5) {
          this.selectedAt = -1;
          this.ui.act('select', this.list.shift());
        }
      } else if (!this.list.length && host.appMode() === 'start') this.finished = true;
      return true;
    }
    if (eng.status === 'intro') {
      if (!this.beginReq && (t - (this.introAt ??= t)) > 0.8) {
        this.beginReq = true;
        this.ui.act('begin');
      }
      return true;
    }
    this.introAt = undefined;
    this.beginReq = false;
    if (eng.status === 'result') {
      if (this.resultAt < 0) this.resultAt = t;
      if (t - this.resultAt > 1.0) {
        this.resultAt = -1;
        const r = eng.lastResult;
        this.results.push({ scenario: r.scenario, verdict: r.verdict });
        const nextId = this.list[0];
        const nextDef = nextId ? eng.byId[nextId] : null;
        if (nextDef && host.inAR() && (!nextDef.needsAR || nextId === 'ST-10')) this.ui.act('end-ar');
        else if (nextDef && host.inAR() && nextDef.needsAR) {
          this.list.shift();
          this.ui.act('next', nextId);
        } else if (host.inAR()) this.ui.act('end-ar');
        else this.ui.act('close');
      }
      return true;
    }
    return false;
  }

  tick() {
    const eng = this.engine;
    const t = this.now();
    if (this.orchestrate(t)) return;
    if (this.holdUntil && t >= this.holdUntil) {
      this.act.hold(false);
      this.holdUntil = 0;
    }
    if (eng.status === 'asking') {
      if (this.askedAt < 0) this.askedAt = t;
      if (t - this.askedAt >= 0.6) {
        const q = eng.currentQuestion();
        if (q) {
          const v = this.answers[q.id];
          this.log.push(`answer ${q.id}=${v}`);
          if (q.type === 'int') {
            this.ui.intDraft = v;
            this.ui.act('answer', 'ok');
          } else this.ui.act('answer', String(v));
        }
        this.askedAt = -1;
      }
      return;
    }
    this.askedAt = -1;
    if (eng.status !== 'running' || !eng.cur?.phase) {
      this.key = '';
      return;
    }
    const sid = eng.cur.def.id;
    const pid = eng.cur.phase.def.id;
    const key = `${eng.cur.run_id}:${pid}`;
    if (key !== this.key) {
      this.key = key;
      this.queue = (SIM_PLAN[sid]?.[pid] || [STILL]).slice();
      this.waitUntil = 0;
      this.untilBody = false;
    }
    while (this.queue.length) {
      if (t < this.waitUntil) return;
      if (this.untilBody) {
        if (!this.body.done) return;
        this.untilBody = false;
      }
      const a = this.queue.shift();
      if (a.beh) this.body.set(a.beh);
      else if (a.wait) this.waitUntil = t + a.wait;
      else if (a.until === 'body') this.untilBody = true;
      else if (a.press) {
        this.log.push(`press ${sid}/${pid}:${a.press}`);
        this.ui.act('press', a.press);
      } else if (a.scale) this.act.scale(a.scale);
      else if (a.shutter) this.act.shutter();
      else if (a.walk) this.act.walk();
      else if (a.hold) {
        this.act.hold(true);
        this.holdUntil = t + a.hold;
        this.waitUntil = t + a.hold;
      }
    }
  }
}
