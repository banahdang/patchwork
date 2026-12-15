// Test-mode screens (T-012). Plain DOM, no framework. Two containers show the same
// engine state: #testPanel (inside the AR overlay, compact) and #testScreen (full
// screen outside AR: scenario list, intro, questions after the AR ended, results).

import { SCENARIOS, DAY_PLAN, SAFETY, VALUE_KO } from './scenarios.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const VERDICT_KO = { PASS: 'PASS 통과', FAIL: 'FAIL 실패', SKIP: '건너뜀', ABORT: '중단' };
const NEXT = { 'ST-01': 'ST-04', 'ST-04': 'ST-05', 'ST-05': 'ST-06', 'ST-06': 'ST-07', 'ST-02': 'ST-03', 'ST-08': 'ST-09', 'ST-09': 'ST-10' };
/** Safety strip: the general text is ALWAYS there; a screen-specific line (e.g. the 50 cm wall rule) is added, never a replacement. */
export function safetyHtml(extra = '') {
  return `<div class="t-safety">${extra ? `<b>${esc(extra)}</b><br>` : ''}${esc(SAFETY)}</div>`;
}
const showVal = (v) => (typeof v === 'string' && Object.hasOwn(VALUE_KO, v) ? VALUE_KO[v] : v);
const MARK = { pass: '✔', fail: '✖', warn: '⚠', info: '·' };

export class TestUI {
  /**
   * @param o.engine TestEngine   o.store TestStore   o.host (see main.js)   o.panel, o.screen elements
   */
  constructor({ engine, store, host, panel, screen }) {
    this.engine = engine;
    this.store = store;
    this.host = host;
    this.panel = panel;
    this.screen = screen;
    this.intDraft = null;
    this.lastKey = '';
    this.showHome = false;
    this.confirmReset = false;
    for (const el of [panel, screen]) {
      el.addEventListener('click', (e) => {
        const b = e.target.closest('[data-a]');
        if (!b || b.disabled) return;
        e.stopPropagation();
        this.act(b.dataset.a, b.dataset.v);
      });
      // keep taps on the panel from becoming XR 'select' / seated long-press
      el.addEventListener('beforexrselect', (e) => e.preventDefault());
      el.addEventListener('pointerdown', (e) => e.stopPropagation());
    }
  }

  // ------------------------------------------------------------ actions
  act(a, v) {
    const eng = this.engine;
    const h = this.host;
    switch (a) {
      case 'home':
        this.showHome = true;
        this.confirmReset = false;
        break;
      case 'select':
        eng.start(v);
        this.showHome = false;
        break;
      case 'begin': {
        const def = eng.cur?.def;
        if (def?.needsAR && !h.inAR()) {
          const probs = h.startProblems();
          if (probs.length) return this.flash(probs.join(' · '));
          h.startAR('test-begin'); // engine.begin() is called once the participant session runs
        } else eng.begin();
        break;
      }
      case 'press':
        eng.press(v);
        break;
      case 'answer': {
        const q = eng.currentQuestion();
        if (!q) break;
        let val = v;
        if (q.type === 'scale5') val = Number(v);
        else if (q.type === 'int') val = this.intDraft ?? q.def;
        else if (q.type === 'choice' || q.type === 'thumb') {
          const o = q.options.find((x) => String(x.v) === String(v));
          val = o ? o.v : v;
        }
        this.intDraft = null;
        eng.answer(q.id, val);
        break;
      }
      case 'int': {
        const q = eng.currentQuestion();
        if (!q) break;
        const cur = this.intDraft ?? q.def;
        this.intDraft = Math.max(q.min, Math.min(q.max, cur + Number(v)));
        break;
      }
      case 'skip':
        eng.skip('user');
        break;
      case 'abort':
        eng.abort('sickness');
        break;
      case 'abort-safety':
        eng.abort('safety');
        break;
      case 'cancel-intro':
        eng.cur = null;
        eng.status = 'idle';
        break;
      case 'close':
        eng.close();
        this.showHome = true;
        break;
      case 'next': {
        const id = v;
        eng.close();
        eng.start(id);
        this.showHome = false;
        break;
      }
      case 'end-ar':
        h.endAR();
        eng.close();
        this.showHome = true;
        break;
      case 'download':
        h.downloadReport();
        break;
      case 'save-zip':
        h.saveZip();
        break;
      case 'start-page':
        this.showHome = false;
        h.toStart();
        break;
      case 'exit':
        h.exitTestMode();
        break;
      case 'reset':
        if (!this.confirmReset) this.confirmReset = true;
        else {
          this.store.reset();
          this.confirmReset = false;
        }
        break;
      case 'retry-denied':
        h.showTestScreen();
        break;
      default:
    }
    this.render(true);
  }

  flash(msg) {
    this.flashMsg = msg;
    this.render(true);
    setTimeout(() => {
      this.flashMsg = '';
      this.render(true);
    }, 4000);
  }

  // ------------------------------------------------------------ rendering
  /** Called by the host a few times a second and after every state change. */
  render(force = false) {
    const eng = this.engine;
    const view = eng.view();
    const inAR = this.host.inAR();
    const active = this.host.testActive();
    // which container is visible
    const needScreen = active && !inAR && (this.showHome || eng.status !== 'idle') && !this.host.coverScreenVisible();
    const needPanel = active && inAR && eng.status !== 'idle';
    this.screen.classList.toggle('hidden', !needScreen);
    this.panel.classList.toggle('hidden', !needPanel);
    if (!needScreen && !needPanel) return;
    const el = needPanel ? this.panel : this.screen;
    const html = needPanel ? this.renderPanel(view) : this.renderScreen(view);
    const key = html + (this.flashMsg || '');
    if (!force && key === this.lastKey && el === this.lastEl) return;
    this.lastKey = key;
    this.lastEl = el;
    el.innerHTML = html + (this.flashMsg ? `<div class="t-flash">${esc(this.flashMsg)}</div>` : '');
  }

  // ---------- compact panel (inside AR)
  renderPanel(v) {
    if (v.status === 'intro') {
      return `${safetyHtml()}
        <div class="t-head"><b>${esc(v.scenario.id)} ${esc(v.scenario.title)}${v.scenario.star ? ' ★' : ''}</b><span>${v.scenario.minutes}분</span></div>
        <p class="t-text">${esc(v.scenario.intro)}</p>
        <div class="t-btns"><button class="t-big primary" data-a="begin">시작</button>
        <button data-a="skip">건너뜀</button><button data-a="end-ar">AR 끝내고 목록으로</button></div>`;
    }
    if (v.status === 'running' && v.phase) return this.phaseHtml(v, true);
    if (v.status === 'asking') return this.questionHtml(v, true);
    if (v.status === 'finishing') return '<div class="t-text">판정 계산 중…</div>';
    if (v.status === 'result') return this.resultHtml(v, true);
    return '';
  }

  phaseHtml(v, compact) {
    const p = v.phase;
    const prog = Math.round(((v.index + (p.kind === 'timer' && p.seconds ? Math.min(1, p.elapsed / p.seconds) : 0)) / v.total) * 100);
    let buttons = '';
    if (p.kind === 'span') {
      const b = p.buttons || {};
      buttons = p.stage === 'ready'
        ? `<button class="t-big primary" data-a="press" data-v="start">${esc(b.start || '시작')}</button>`
        : `<button class="t-big primary" data-a="press" data-v="end">${esc(b.end || '끝')}</button>`;
    } else if (Array.isArray(p.buttons) && p.buttons.length && p.kind !== 'timer') {
      buttons = p.buttons.map((b) => {
        const wait = b.id === 'done' && p.minLeft > 0;
        return `<button class="t-big ${b.primary ? 'primary' : ''}" data-a="press" data-v="${esc(b.id)}" ${wait ? 'disabled' : ''}>${esc(b.label)}${wait ? ` (${Math.ceil(p.minLeft)}초 후)` : ''}</button>`;
      }).join('');
    }
    const timer = p.kind === 'timer' && p.remaining !== null ? `<div class="t-timer">${Math.ceil(p.remaining)}초</div>` : '';
    const waiting = p.waiting ? `<div class="t-wait">${esc(p.hint || '기다리는 중… 화면 아래 버튼을 누르면 자동으로 다음으로 넘어갑니다')}</div>` : '';
    const live = p.live.map(([k, val]) => `<span><i>${esc(k)}</i> ${esc(val)}</span>`).join('');
    return `${safetyHtml(p.safety)}
      <div class="t-head"><b>${esc(v.scenario.id)} ${esc(v.scenario.title)}</b><span>${v.index + 1}/${v.total}</span></div>
      <div class="t-prog"><div style="width:${prog}%"></div></div>
      <p class="t-text">${esc(p.text)}</p>${timer}${waiting}
      <div class="t-live">${live}</div>
      <div class="t-btns">${buttons}</div>
      <div class="t-btns small"><button data-a="skip">건너뜀</button><button class="danger" data-a="abort">어지러워요·중단</button><button class="danger" data-a="abort-safety">위험·중단</button></div>`;
  }

  questionHtml(v, compact) {
    const q = v.question;
    if (!q) return '';
    let body = '';
    if (q.type === 'scale5') {
      body = `<div class="t-scale">${[1, 2, 3, 4, 5].map((n) => `<button class="t-big" data-a="answer" data-v="${n}">${n}${q.labels ? `<small>${esc(q.labels[n - 1].replace(/^\d\s*/, ''))}</small>` : ''}</button>`).join('')}</div>
        <div class="t-scale-l"><span>${esc(q.lo || '')}</span><span>${esc(q.hi || '')}</span></div>`;
    } else if (q.type === 'int') {
      const val = this.intDraft ?? q.def;
      body = `<div class="t-int"><button class="t-big" data-a="int" data-v="-1">−</button><b>${val}</b><button class="t-big" data-a="int" data-v="1">＋</button></div>
        <div class="t-btns"><button class="t-big primary" data-a="answer" data-v="ok">확인</button></div>`;
    } else {
      const thumb = q.type === 'thumb' ? this.host.thumbUrl() : null;
      const img = q.type === 'thumb'
        ? (thumb ? `<img class="t-thumb" src="${esc(thumb)}" alt="저장된 마지막 프레임" />` : '<div class="t-wait">저장된 프레임이 아직 없습니다</div>')
        : '';
      body = `${img}<div class="t-opts">${q.options.map((o) => `<button class="t-big" data-a="answer" data-v="${esc(o.v)}">${esc(o.label)}</button>`).join('')}</div>`;
    }
    return `${safetyHtml()}
      <div class="t-head"><b>${esc(v.scenario.id)} ${esc(v.scenario.title)}</b><span>질문 ${q.n}/${q.of}</span></div>
      <p class="t-text">${esc(q.text)}</p>${body}
      <div class="t-btns small"><button data-a="skip">건너뜀</button></div>`;
  }

  resultHtml(v, compact) {
    const r = v.result;
    if (!r) return '';
    const cls = { PASS: 'pass', FAIL: 'fail', SKIP: 'skip', ABORT: 'skip' }[r.verdict] || '';
    const rows = r.checks
      .map((c) => `<li class="c-${c.status}"><span class="m">${MARK[c.status]}</span><span class="l">${esc(c.label)}</span><span class="v">${esc(showVal(c.value) ?? '-')}${c.expect !== undefined && c.expect !== null ? `<em> · 기대 ${esc(showVal(c.expect))}</em>` : ''}${c.human ? `<em class="h"> · 사람 확인: ${esc(c.human)}</em>` : ''}</span></li>`)
      .join('');
    const next = NEXT[r.scenario];
    const inAR = this.host.inAR();
    const zip = r.scenario === 'ST-09' ? this.host.exportLink() : null;
    return `<div class="t-head"><b>${esc(r.scenario)} ${esc(r.title)}</b><span>${r.simulated ? '모의' : '실기기'}</span></div>
      <div class="t-verdict ${cls}">${esc(VERDICT_KO[r.verdict] || r.verdict)}</div>
      ${r.simulated ? '<div class="t-wait">모의 실행 결과입니다 — 실기기 판정이 아닙니다</div>' : ''}
      <ul class="t-checks">${rows}</ul>
      ${zip ? `<div class="t-btns"><button class="t-big" data-a="save-zip">zip 저장 (${esc(zip.name)})</button></div>` : ''}
      <div class="t-btns">
        ${next && inAR && r.scenario !== 'ST-08' ? `<button class="t-big primary" data-a="next" data-v="${next}">다음: ${next}</button>` : ''}
        ${next && !inAR ? `<button class="t-big primary" data-a="next" data-v="${next}">다음 권장: ${next}</button>` : ''}
        ${r.scenario === 'ST-08' ? '<button class="t-big primary" data-a="next" data-v="ST-09">바로 ST-09 (같은 세션)</button>' : ''}
        <button class="t-big" data-a="select" data-v="${esc(r.scenario)}">다시 하기</button>
        ${inAR ? '<button class="t-big" data-a="end-ar">AR 끝내고 목록으로</button>' : '<button class="t-big" data-a="close">시험 목록</button>'}
      </div>`;
  }

  // ---------- full screen (outside AR)
  renderScreen(v) {
    if (v.status === 'intro') {
      const def = v.scenario;
      const needsAR = def.needsAR;
      const probs = needsAR ? this.host.startProblems() : [];
      return `${safetyHtml()}
        <h2>${esc(def.id)} ${esc(def.title)}${def.star ? ' ★' : ''}</h2>
        <p class="t-text">${esc(def.intro)}</p>
        <p class="muted">예상 ${def.minutes}분</p>
        ${probs.length ? `<div class="card warn">${esc(probs.join(' · '))}<div class="t-btns"><button data-a="start-page">처음 화면에서 설정하기</button></div></div>` : ''}
        <div class="t-btns"><button class="t-big primary" data-a="begin" ${probs.length ? 'disabled' : ''}>${needsAR ? 'AR 시작하고 시험 시작' : '시작'}</button>
        <button class="t-big" data-a="cancel-intro">목록으로</button><button data-a="skip">건너뜀</button></div>`;
    }
    if (v.status === 'running' && v.phase) return this.phaseHtml(v, false);
    if (v.status === 'asking') return this.questionHtml(v, false) + this.exportBox();
    if (v.status === 'finishing') return '<div class="t-text">판정 계산 중…</div>';
    if (v.status === 'result') return this.resultHtml(v, false);
    return this.homeHtml();
  }

  exportBox() {
    const z = this.host.exportLink();
    return z && this.engine.cur?.def?.id === 'ST-09' ? `<div class="t-btns"><button data-a="save-zip">zip 저장 (${esc(z.name)})</button></div>` : '';
  }

  homeHtml() {
    const sum = this.store.summary(this.host.env().tz_offset_min || 0);
    const rows = SCENARIOS.map((s) => {
      const info = sum.scenarios[s.id];
      const last = info?.last;
      const cls = { PASS: 'pass', FAIL: 'fail', SKIP: 'skip', ABORT: 'skip' }[last] || 'none';
      return `<li class="t-row"><div><b>${esc(s.id)}</b> ${esc(s.title)}${s.star ? ' ★' : ''}<small>${s.minutes}분 · ${info ? `${info.runs}회 (통과 ${info.pass}·실패 ${info.fail}·건너뜀 ${info.skip}${info.abort ? `·중단 ${info.abort}` : ''})` : '아직 안 함'}</small></div>
        <span class="t-chip ${cls}">${last ? esc(VERDICT_KO[last]) : '미실시'}</span>
        <button data-a="select" data-v="${esc(s.id)}">${info ? '다시' : '시작'}</button></li>`;
    }).join('');
    const plan = DAY_PLAN.map((d) => `<li><b>${d.day}일차</b> ${d.ids.join(' → ')} <small>${esc(d.note)}</small></li>`).join('');
    const env = this.host.env();
    const storeWarn = this.store.persistent ? '' : '<div class="card warn">이 브라우저는 저장소 접근이 막혀 있어 진행 상태가 이 화면을 닫으면 사라집니다. 끝나기 전에 보고서를 내려받으세요.</div>';
    return `${safetyHtml()}
      <h2>시험 모드 <span class="tag">T-012</span></h2>
      <p class="sub">빌드 <b>${esc(env.build)}</b> · ${esc(env.device?.model || '')} · 기록은 이 기기에 저장됩니다</p>
      ${storeWarn}
      <div class="card"><b>ST-06 서로 다른 날 완료: ${sum.acceptance4_runs_on_distinct_days}회 / 3회</b> ${sum.st06_days.length ? `<small>(${esc(sum.st06_days.join(', '))})</small>` : ''}</div>
      <ul class="t-list">${rows}</ul>
      <details class="card"><summary>3일 권장 순서</summary><ul>${plan}</ul></details>
      <div class="t-btns">
        <button class="t-big primary" data-a="download">test_report.json 내려받기</button>
        <button data-a="start-page">처음 화면 (설정·저장 세션 zip)</button>
        <button data-a="exit">시험 모드 끝내기</button>
        <button class="danger" data-a="reset">${this.confirmReset ? '정말 지울까요? 한 번 더 누르면 삭제' : '시험 기록 지우기'}</button>
      </div>
      <p class="muted">세션 zip은 시험 후 처음 화면의 "기기에 저장된 세션"에서 내보내거나 ST-09에서 만들어집니다. test_report.json과 함께 맥으로 옮기세요.</p>`;
  }
}
