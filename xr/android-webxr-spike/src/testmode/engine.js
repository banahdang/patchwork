// Test-mode engine (T-012): walks the participant through one ST-xx scenario,
// measures automatically from per-frame snapshots, collects the human answers,
// evaluates PASS / FAIL and produces a run record for test_report.json.
//
// No DOM and no WebXR here. The host (src/main.js, or a fake in the Node tests)
// supplies snapshots and a few actions. All time is the XR frame time in seconds,
// so the same engine runs on the phone and in the virtual-clock simulation.

import { FpsAcc, angDiff, yawFromForward, r1, r2, r3 } from './stats.js';
import { fitStepThreshold } from './calibrate.js';

const FREEZE_GAP_MS = 3000;

function uuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return 'r-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

export class TestEngine {
  /**
   * @param o.host        see README "시험 모드" (snapshot, setScale, setWalking, ...)
   * @param o.scenarios   array of scenario definitions (scenarios.js)
   * @param o.store       TestStore (persist.js)
   * @param o.onChange    () => void  (UI refresh)
   * @param o.simulated   true when the data comes from the mock XR source
   */
  constructor({ host, scenarios, store, onChange = () => {}, simulated = false }) {
    this.host = host;
    this.scenarios = scenarios;
    this.byId = Object.fromEntries(scenarios.map((s) => [s.id, s]));
    this.store = store;
    this.onChange = onChange;
    this.simulated = simulated;
    this.status = 'idle'; // idle | intro | running | asking | finishing | result
    this.cur = null;
    this.lastResult = null;
    this.prev = null; // previous frame snapshot
    this.yaw = { last: null, total: 0 };
    this.runFps = new FpsAcc();
    this.lastSnap = null;
  }

  // ------------------------------------------------------------ lifecycle
  start(id) {
    const def = this.byId[id];
    if (!def) throw new Error(`unknown scenario ${id}`);
    this.cur = this._newRun(def);
    this.status = 'intro';
    this.lastResult = null;
    this.onChange();
  }

  /** intro -> first phase */
  begin() {
    if (this.status !== 'intro') return;
    this.cur.started_utc = new Date().toISOString();
    this.store.setDraft({ id: this.cur.def.id, started_utc: this.cur.started_utc });
    this.status = 'running';
    this.cur.def.onStart?.(this.host, this.cur.ctx);
    this._enterPhase(0);
  }

  _newRun(def) {
    return {
      def,
      run_id: uuid(),
      started_utc: null,
      phaseIdx: -1,
      phase: null,
      ctx: {
        phases: {},
        answers: {},
        events: { scale: [], banner: {}, freezes: 0, event_log: [] },
        marks: {},
        accel: [],
        measures: {},
        env: this.host.env?.() || {},
        sessionKey: null,
        calibration: null,
      },
      runFps: new FpsAcc(),
      baseSnap: null,
      asking: null,
    };
  }

  _enterPhase(i) {
    const cur = this.cur;
    const def = cur.def;
    if (i >= def.phases.length) {
      this._startQuestions(def.questions || [], 'final');
      return;
    }
    const pdef = def.phases[i];
    cur.phaseIdx = i;
    cur.phase = {
      def: pdef,
      idx: i,
      startSnap: null,
      fps: new FpsAcc(),
      pressed: {},
      stage: pdef.kind === 'span' && !pdef.autoStart ? 'ready' : 'run',
      align: [0, 0],
      maxExc: [0, 0], // largest excursion from the phase start: real, virtual (m)
      detectedAtStop: null,
      yaw0: this.yaw.total,
      maxGapMs: 0,
    };
    pdef.enter?.(this.host, cur.ctx);
    if (pdef.kind === 'ask') {
      this._startQuestions(pdef.ask, 'phase');
      return;
    }
    this.status = 'running';
    this.onChange();
  }

  // ------------------------------------------------------------ per-frame
  /** Called by the host once per XR frame. */
  onFrame(tS, snap) {
    this.lastSnap = snap;
    const prev = this.prev;
    this.prev = snap;
    const yawRad = yawFromForward(snap.fwd.x, snap.fwd.z);
    if (yawRad !== null) {
      if (this.yaw.last !== null) this.yaw.total += angDiff(yawRad, this.yaw.last);
      this.yaw.last = yawRad;
    }
    snap.yawDeg = (this.yaw.total * 180) / Math.PI;
    const run = this.cur;
    if (!run || !['running', 'asking'].includes(this.status) || !run.started_utc) return;
    const ctx = run.ctx;
    if (!run.baseSnap) run.baseSnap = snap;
    run.runFps.frame(tS * 1000);
    if (prev) {
      const gapMs = (tS - prev.t) * 1000;
      if (gapMs > FREEZE_GAP_MS && gapMs < 600000) ctx.events.freezes += 1;
      // translation-gain changes (scale buttons, shutter): continuity of the virtual position
      if (prev.gain !== snap.gain) {
        const dvx = snap.virt.x - prev.virt.x;
        const dvz = snap.virt.z - prev.virt.z;
        const drx = snap.real.x - prev.real.x;
        const drz = snap.real.z - prev.real.z;
        const expectX = snap.gain * drx;
        const expectZ = snap.gain * drz;
        ctx.events.scale.push({
          t: r3(tS),
          from_gain: prev.gain,
          to_gain: snap.gain,
          from_scale: prev.scale,
          to_scale: snap.scale,
          shutter_closed: snap.shutterClosed,
          excess_jump_m: r3(Math.hypot(dvx - expectX, dvz - expectZ)),
        });
      }
      // banner log
      if (snap.banner) {
        const b = (ctx.events.banner[snap.banner] ||= { seconds: 0, first_t: r1(tS), count: 0 });
        if (prev.banner !== snap.banner) b.count += 1;
        b.seconds = r2(b.seconds + (tS - prev.t));
      }
    }
    if (this.status !== 'running' || !run.phase) return;
    const ph = run.phase;
    if (!ph.startSnap && ph.stage !== 'ready') ph.startSnap = snap;
    if (ph.startSnap) {
      ph.fps.frame(tS * 1000);
      const s0 = ph.startSnap;
      ph.maxExc[0] = Math.max(ph.maxExc[0], Math.hypot(snap.real.x - s0.real.x, snap.real.z - s0.real.z));
      ph.maxExc[1] = Math.max(ph.maxExc[1], Math.hypot(snap.virt.x - s0.virt.x, snap.virt.z - s0.virt.z));
      if (prev) {
        const dvx = snap.virt.x - prev.virt.x;
        const dvz = snap.virt.z - prev.virt.z;
        const dv = Math.hypot(dvx, dvz);
        const h = Math.hypot(snap.fwd.x, snap.fwd.z);
        if (h > 0.2 && dv > 1e-6) {
          ph.align[0] += (dvx * snap.fwd.x + dvz * snap.fwd.z) / h;
          ph.align[1] += dv;
        }
      }
    }
    const p = ph.def;
    // stop lag (ST-05): from the last step the DETECTOR reported to the moment the step-driven forward motion has ended
    // (the queued step distance is used up; the smoothed speed is not used: its 0.3 s filter alone takes ~1.4 s to fall below 0.05).
    // The participant's tap is not used (a person taps after stopping, which would hide the lag).
    if (p.trackStepLag) {
      const lg = (ctx.stepLag ||= { base: snap.lastStepT ?? null, lastStepT: null, endT: null });
      if (snap.lastStepT != null && snap.lastStepT !== lg.base && snap.lastStepT > (lg.lastStepT ?? -Infinity)) {
        lg.lastStepT = snap.lastStepT;
        lg.endT = null;
      }
      if (lg.lastStepT !== null && lg.endT === null && snap.pendingStep <= 1e-3 && tS - lg.lastStepT > 0.05) lg.endT = tS;
    }
    if (p.kind === 'timer' && ph.startSnap && tS - ph.startSnap.t >= p.seconds) this._completePhase(snap);
    else if (p.kind === 'wait' && p.until(snap, ctx, ph)) this._completePhase(snap);
    else if (p.kind === 'span' && ph.stage === 'run' && p.autoEnd?.(snap, ctx, ph)) this._completePhase(snap);
    // live view refresh a few times a second is the UI's job (it polls view())
  }

  onMotion(t, ax, ay, az) {
    const run = this.cur;
    if (!run || this.status !== 'running' || !run.phase) return;
    if (run.phase.def.collectAccel) run.ctx.accel.push([t, ax, ay, az]);
  }

  // ------------------------------------------------------------ buttons
  /** Generic button inside a phase: 'done' (button phases), span 'start' / 'end', or custom ids. */
  press(id) {
    const run = this.cur;
    if (this.status !== 'running' || !run?.phase) return;
    const ph = run.phase;
    const p = ph.def;
    const snap = this.lastSnap;
    ph.pressed[id] = snap ? snap.t : null;
    if (p.onPress?.[id]) {
      p.onPress[id](this.host, run.ctx, snap);
      this.onChange();
      return;
    }
    if (p.kind === 'span') {
      if (ph.stage === 'ready' && id === 'start') {
        ph.stage = 'run';
        ph.startSnap = null; // taken at the next frame
        p.onSpanStart?.(this.host, run.ctx);
      } else if (ph.stage === 'run' && id === 'end') {
        this._completePhase(snap);
      }
    } else if (p.kind === 'button' || p.kind === 'timer' || p.kind === 'wait') {
      if (id === 'done') {
        if (p.kind === 'button' && p.minSeconds && ph.startSnap && snap && snap.t - ph.startSnap.t < p.minSeconds) return;
        this._completePhase(snap);
      }
    }
    this.onChange();
  }

  _completePhase(snap) {
    const run = this.cur;
    const ph = run.phase;
    if (!ph) return;
    const p = ph.def;
    const s0 = ph.startSnap || snap || this.lastSnap;
    const s1 = snap || this.lastSnap;
    const summary = {
      id: p.id,
      seconds: r2(s1 && s0 ? s1.t - s0.t : 0),
      ...ph.fps.summary(),
      d_saved: s1 && s0 ? s1.saved - s0.saved : 0,
      saved_end: s1?.saved ?? null,
      real_dist_m: s1 && s0 ? r3(s1.realDist - s0.realDist) : null,
      virt_dist_m: s1 && s0 ? r3(s1.virtDist - s0.virtDist) : null,
      real_disp_m: s1 && s0 ? r3(Math.hypot(s1.real.x - s0.real.x, s1.real.z - s0.real.z)) : null,
      virt_disp_m: s1 && s0 ? r3(Math.hypot(s1.virt.x - s0.virt.x, s1.virt.z - s0.virt.z)) : null,
      real_excursion_m: r3(ph.maxExc[0]),
      virt_excursion_m: r3(ph.maxExc[1]),
      yaw_deg: r1(s1 && s0 ? s1.yawDeg - s0.yawDeg : 0),
      d_detected: s1 && s0 ? s1.detected - s0.detected : 0,
      d_moved_steps: s1 && s0 ? s1.moved - s0.moved : 0,
      track_s: s1 && s0 ? {
        normal: r1(s1.trackTime.normal - s0.trackTime.normal),
        weak: r1(s1.trackTime.weak - s0.trackTime.weak),
        lost: r1(s1.trackTime.lost - s0.trackTime.lost),
      } : null,
      d_lost: s1 && s0 ? s1.trackCounts.lost - s0.trackCounts.lost : 0,
      d_weak: s1 && s0 ? s1.trackCounts.weak - s0.trackCounts.weak : 0,
      align: ph.align[1] > 0.02 ? r2(ph.align[0] / ph.align[1]) : null,
      scale_start: s0?.scale ?? null,
      scale_end: s1?.scale ?? null,
      mode_end: s1?.mode ?? null,
      world_yaw_deg: s1?.worldYawDeg ?? null,
      shutter_closed_end: s1?.shutterClosed ?? null,
      heap_mb: s1?.heapMb ?? null,
      pressed: ph.pressed,
      t0: r3(s0?.t ?? 0),
      t1: r3(s1?.t ?? 0),
    };
    if (p.lagFromLastStep) {
      const lg = run.ctx.stepLag;
      summary.last_step_t = lg?.lastStepT != null ? r3(lg.lastStepT) : null;
      summary.motion_end_t = lg?.endT != null ? r3(lg.endT) : null;
      // null = the detector reported no step at all (no evidence); 99 = the motion never ended
      summary.lag_s = lg?.lastStepT == null ? null : lg.endT !== null ? r2(lg.endT - lg.lastStepT) : 99;
    }
    run.ctx.phases[p.id] = summary;
    p.exit?.(this.host, run.ctx, summary, s1);
    if (p.battery) this._battery(p.id);
    run.phase = null;
    this._enterPhase(run.phaseIdx + 1);
  }

  async _battery(key) {
    try {
      const b = await this.host.battery?.();
      if (b && this.cur) this.cur.ctx.phases[key] && (this.cur.ctx.phases[key].battery_pct = b);
    } catch {
      /* ignore */
    }
  }

  // ------------------------------------------------------------ questions
  _startQuestions(ids, resume) {
    const run = this.cur;
    const def = run.def;
    const list = ids.map((id) => def.qs[id]).filter(Boolean);
    if (!list.length) {
      if (resume === 'phase') {
        run.phase = null;
        this._enterPhase(run.phaseIdx + 1);
      } else this._finish();
      return;
    }
    run.asking = { list, i: 0, resume };
    this.status = 'asking';
    this.onChange();
  }

  answer(qid, value) {
    const run = this.cur;
    if (this.status !== 'asking' || !run?.asking) return;
    const a = run.asking;
    const q = a.list[a.i];
    if (!q || q.id !== qid) return;
    run.ctx.answers[qid] = value;
    run.ctx.answers[qid + '_utc'] = new Date().toISOString();
    a.i += 1;
    if (a.i < a.list.length) {
      this.onChange();
      return;
    }
    const resume = a.resume;
    run.asking = null;
    if (resume === 'phase') {
      run.phase = null;
      this.status = 'running';
      this._enterPhase(run.phaseIdx + 1);
    } else this._finish();
  }

  currentQuestion() {
    const a = this.cur?.asking;
    return a ? a.list[a.i] : null;
  }

  // ------------------------------------------------------------ external events
  /** Named external events: 'denied', 'export_done', 'session_end', 'motion_banner'. */
  event(name, data = {}) {
    const run = this.cur;
    if (!run) return;
    run.ctx.events.event_log.push({ name, t: r3(this.lastSnap?.t ?? 0), ...data });
    if (name === 'session_start' && data.sessionKey) run.ctx.sessionKey = data.sessionKey;
    if (this.status === 'running' && run.phase) {
      const p = run.phase.def;
      if (p.kind === 'event' && p.event === name) {
        run.ctx.marks[name] = data;
        this._completePhase(this.lastSnap);
      }
    }
  }

  // ------------------------------------------------------------ end of run
  skip(reason = 'user') {
    if (!this.cur || this.status === 'idle' || this.status === 'result') return;
    this._conclude('SKIP', [{ id: 'skip', label: '건너뜀', value: reason, status: 'info' }]);
  }

  /** "어지러워요 / 위험해요": stop at once; this is a recorded result (motion sickness / unsafe). */
  abort(reason = 'sickness') {
    if (!this.cur || this.status === 'idle' || this.status === 'result') return;
    const label = reason === 'sickness' ? '멀미·어지러움으로 중단' : '위험(안전)으로 중단';
    this._conclude('FAIL', [{ id: 'abort', label, value: reason, expect: '중단 없이 끝까지', status: 'fail', req: true }], { sick: reason === 'sickness' });
  }

  async _finish() {
    const run = this.cur;
    this.status = 'finishing';
    run.ctx.run_fps = run.runFps.summary();
    this.onChange();
    const def = run.def;
    try {
      await def.finalize?.(this.host, run.ctx);
    } catch (e) {
      run.ctx.measures.finalize_error = String(e?.message || e);
    }
    let ev;
    try {
      ev = def.evaluate(run.ctx, this);
    } catch (e) {
      ev = { checks: [{ id: 'evaluate', label: '판정 계산 오류', value: String(e?.message || e), status: 'fail', req: true }] };
    }
    const hardFail = ev.checks.some((c) => c.status === 'fail');
    this._conclude(hardFail ? 'FAIL' : 'PASS', ev.checks, ev.measures);
  }

  _conclude(verdict, checks, extra = {}) {
    const run = this.cur;
    const ctx = run.ctx;
    const rec = {
      run_id: run.run_id,
      scenario: run.def.id,
      title: run.def.title,
      verdict,
      started_utc: run.started_utc || new Date().toISOString(),
      ended_utc: new Date().toISOString(),
      simulated: this.simulated,
      fault: this.host.env?.().fault || null,
      session_key: ctx.sessionKey || this.host.sessionKey?.() || null,
      run_fps: run.runFps.summary(),
      checks,
      measures: { ...(ctx.measures || {}), ...(extra && !extra.sick ? extra : {}) },
      phases: ctx.phases,
      answers: ctx.answers,
      events: ctx.events,
      calibration: ctx.calibration || undefined,
      sick_stop: Boolean(extra?.sick) || undefined,
    };
    this.store.addRun(rec);
    this.store.clearDraft();
    this.lastResult = rec;
    this.status = 'result';
    this.cur = null;
    this.onChange();
    return rec;
  }

  /** Back to the list. */
  close() {
    if (this.status === 'result') {
      this.status = 'idle';
      this.lastResult = null;
    }
    this.onChange();
  }

  // ------------------------------------------------------------ view for the UI
  view() {
    const run = this.cur;
    const v = { status: this.status, result: this.lastResult };
    if (!run) return v;
    const def = run.def;
    v.scenario = { id: def.id, title: def.title, star: Boolean(def.star), minutes: def.minutes, intro: def.intro, needsAR: def.needsAR };
    v.total = def.phases.length;
    v.index = Math.max(0, run.phaseIdx);
    if (run.phase) {
      const ph = run.phase;
      const p = ph.def;
      const snap = this.lastSnap;
      const elapsed = ph.startSnap && snap ? snap.t - ph.startSnap.t : 0;
      v.phase = {
        id: p.id,
        text: typeof p.text === 'function' ? p.text(run.ctx) : p.text,
        hint: p.hint || '',
        kind: p.kind,
        stage: ph.stage,
        buttons: p.buttons || [],
        remaining: p.kind === 'timer' ? Math.max(0, p.seconds - elapsed) : null,
        minLeft: p.minSeconds ? Math.max(0, p.minSeconds - elapsed) : 0,
        seconds: p.seconds || null,
        elapsed,
        waiting: p.kind === 'wait' || p.kind === 'event',
        live: this.liveValues(p, ph, snap),
        safety: p.safety || '',
      };
    }
    if (this.status === 'asking') {
      const q = this.currentQuestion();
      v.question = q ? { ...q, text: typeof q.text === 'function' ? q.text(run.ctx) : q.text, n: run.asking.i + 1, of: run.asking.list.length } : null;
    }
    return v;
  }

  liveValues(p, ph, snap) {
    if (!snap) return [];
    const keys = p.live || ['fps', 'saved', 'track'];
    const s0 = ph.startSnap || snap;
    const out = [];
    for (const k of keys) {
      if (k === 'fps') out.push(['fps', `${snap.fps1s?.toFixed?.(0) ?? '-'} (1%↓ ${snap.low1?.toFixed?.(0) ?? '-'})`]);
      else if (k === 'saved') out.push(['저장 프레임', String(snap.saved)]);
      else if (k === 'track') out.push(['추적', `${{ normal: '정상', weak: '약함', lost: '상실' }[snap.tracking]} (상실 ${snap.trackCounts.lost}회)`]);
      else if (k === 'yaw') out.push(['돈 각도', `${Math.round(Math.abs(snap.yawDeg - s0.yawDeg))}°`]);
      else if (k === 'dist') out.push(['이동(실제→트윈)', `${(snap.realDist - s0.realDist).toFixed(2)} m → ${(snap.virtDist - s0.virtDist).toFixed(2)} m`]);
      else if (k === 'steps') out.push(['감지 걸음', `${snap.detected - s0.detected}`]);
      else if (k === 'scale') out.push(['배율/모드', `×${snap.scale} · ${snap.mode === 'seated' ? '좌석' : '원격'}${snap.shutterClosed ? ' · 셔터 닫힘' : ''}`]);
      else if (k === 'heap') out.push(['힙', snap.heapMb ? `${snap.heapMb} MB` : '-']);
    }
    return out;
  }
}
