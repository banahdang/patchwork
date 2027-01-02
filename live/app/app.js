// Five screens on top of an engine object: the real one (engine-real.js) or the stand-in (fake-engine.js), same interface. Plain script, no external code, works from file://.
// r.real: this run went through a server. Three states that must never look alike (mode): draft = no server, all made up; stand = a server with the
// test model, the transport is real and the 3D is an example building; real = the 3D is made of the person's own pictures. unknown = the server has not said yet.
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id), { FakeEngine, simulate, building, camera } = window.LiveFake, { View, Player, Cloud, unpack } = window.Live3D, Store = window.LiveStore, { RealEngine, parseAddress, knock } = window.LiveReal, Frames = window.LiveFrames, Mesh = window.LiveMesh, Geo = window.LiveGeo, { paint, plain } = window.LivePaint;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
  const num = (n) => Math.round(n).toLocaleString('ko-KR'), mmss = (s) => `${Math.floor(Math.max(0, s) / 60)}:${String(Math.floor(Math.max(0, s) % 60)).padStart(2, '0')}`;
  const sec = (ms) => (ms == null ? '–' : `${(ms / 1000).toFixed(ms < 9950 ? 2 : 1)}<small> 초</small>`), usd = (v) => `$${v.toFixed(2)}`;
  const HOLD_MIN = 10, UNKNOWN = '아직 알 수 없음', LIMIT_GB = 1; // HOLD_MIN: the default when a server is switched on (decision of 12-28); when a running server ends, only the server itself knows. 1 GB: a proposal
  const PRESET = { preview: ['빠른 미리보기', '약 1초 만에 화면에 보입니다. 폰에서 실제로 재 본 설정입니다'], balanced: ['균형', '더 많은 사진을 묶어 계산해 화면에 늦게 나옵니다. 진짜 서버에서는 아직 재 보지 않았습니다'], precise: ['정밀', '가장 많은 사진을 묶어 계산합니다. 진짜 서버에서는 아직 재 보지 않았습니다'] };
  const KIND = { video: '영상', photos: '사진 묶음', camera: '촬영', sample: '예시' };
  let engine = null; const SRC = new Map(); // run id -> { files, source }: what was chosen, kept while this page is open
  const A = { screen: 'home', kind: 'video', pick: null, opt: { preset: null, refine: null, compare: null, mesh: null, pace: 'real', fps: 2, side: 640 }, run: null, pending: null, warned: false, sel: new Set(), follow: true, playing: false, errors: [], tour: false };
  const fixed = !!document.querySelector('meta[name="live-fixed"]'); // F-005: this page lies at a fixed address of its own (build_static.py); servers come and go, each by its connection code
  window.LIVE = { A, get engine() { return engine; }, SRC }; // for the test
  try { Object.assign(A.opt, JSON.parse(localStorage.getItem('live-opt2') || '{}')); } catch { /* default */ }
  // what a run will use: the person's choice where this server offers it (null = never chosen), else the server's own setting. options null = the server cannot be asked
  function chosen(kind) {
    const c = engine.choices, own = (engine.real ? engine.server.info && engine.server.info.settings : engine.settings) || {}, o = A.opt, yes = (list, v, d) => (list || []).includes(true) && (v == null ? !!d : v);
    return { pace: kind === 'camera' || !engine.modern ? 'real' : kind === 'photos' ? 'max' : o.pace, options: c ? { preset: c.preset[o.preset] ? o.preset : own.preset, refine: yes(c.refine, o.refine, own.t2), compare: yes(c.compare, o.compare, own.accuracy), ...(meshes(c) ? { mesh: c.mesh.includes(o.mesh) ? o.mesh : c.mesh.includes(own.mesh) ? own.mesh : c.mesh.includes('print') ? 'print' : 'off' } : {}) } : null };
  }
  const meshes = (c) => !!(c && Array.isArray(c.mesh) && c.mesh.some((x) => x !== 'off')); // can this server make a 3D model?
  const span = (v) => (v < 60 ? `${Math.floor(v)}초` : `${Math.floor(v / 60)}분`);
  const longest = () => engine.longest('video', chosen('video').pace, A.opt.fps); // seconds of film for one run

  // ---------------------------------------------------------------- draft, test model or real
  const MODE = { draft: ['시안 (가짜 자료)', '시안입니다. 서버가 없습니다.', '3D와 수치, 비용은 모두 지어낸 예시입니다. 올린 자료는 처리하지 않습니다.', '가짜 자료'], stand: ['시험 모델 (가짜 3D)', '이 서버는 시험용 모델입니다. 3D는 예시 건물입니다.', '사진은 진짜로 서버에 오가지만, 올리거나 찍은 것이 3D로 나오지는 않습니다.', '시험 모델'], real: ['진짜 서버', '진짜 서버입니다.', '올리거나 찍은 자료로 3D를 만듭니다.', '진짜 3D'], none: ['서버 연결 안 됨', '서버에 연결되어 있지 않습니다.', '시험하려면 시작 화면에 연결 코드를 넣으세요. 갤러리와 기록은 그대로 볼 수 있습니다.', ''], unknown: ['서버 확인 중', '진짜 모델인지 아직 모릅니다.', '늦어도 시험을 시작하면 이 자리에 표시합니다.', '모델 모름'] };
  const modeNow = () => (!engine.real ? (fixed && !A.tour ? 'none' : 'draft') : engine.server.standIn == null ? 'unknown' : engine.server.standIn ? 'stand' : 'real'), modeOf = (r) => (!r.real ? 'draft' : !r.server ? 'unknown' : r.server.stand_in ? 'stand' : 'real');
  const modeTag = (r) => { const m = modeOf(r); return `<span class="tagm" data-mode="${m}">${MODE[m][3]}</span>`; };
  function drawMode() { // on every screen: the badge above says what is connected, the band what comes out. The result screen says it about the run it shows
    const m = modeNow(), off = engine.real && engine.server.state === 'off', live = A.run && A.run.live && A.run.kind === 'camera' && !A.run.stopped; document.body.dataset.mode = m; $('fake').textContent = m === 'unknown' ? (off ? '연결 안 됨' : engine.server.state !== 'checking' ? '모델 모름' : MODE.unknown[0]) : MODE[m][0];
    $('band').hidden = (A.screen === 'result' && !!A.run) || (A.screen === 'capture' && live) || (m === 'unknown' && off) || (A.screen === 'gallery' && m !== 'draft'); const html = `<b>${MODE[m][1]}</b>${MODE[m][2]}`; if ($('band').dataset.h !== html) { paint($('band'), html); $('band').dataset.h = html; }
  }

  // ---------------------------------------------------------------- small parts
  let toastT; function toast(t) { $('toast').textContent = t; $('toast').className = 'on'; clearTimeout(toastT); toastT = setTimeout(() => { $('toast').className = ''; }, 4500); }
  function dialog(html, acts = {}) { delete $('dlg').dataset.hold; paint($('dlgbody'), html); if (!$('dlg').open) $('dlg').showModal(); $('dlgbody').onclick = (e) => { const b = e.target.closest('[data-act]'); if (!b) return; if (!b.dataset.keep) $('dlg').close(); if (acts[b.dataset.act]) acts[b.dataset.act](b); }; }
  $('dlg').addEventListener('click', (e) => { if (e.target === $('dlg') && !$('dlg').dataset.hold) $('dlg').close(); }); $('dlg').addEventListener('cancel', (e) => { if ($('dlg').dataset.hold) e.preventDefault(); }); $('dlg').addEventListener('close', () => { if ($('dlg').dataset.hold) $('dlg').showModal(); }); // hold: something is on its way, it has a button of its own to stop it
  const TITLE = { home: '시작', upload: '올리기', capture: '촬영', result: '결과', records: '기록', gallery: '갤러리' };
  function go(s) {
    if (A.run && A.run.live && A.run.kind === 'camera' && !A.run.stopped && s !== 'capture') return dialog('<h2>촬영을 끝낼까요?</h2><p>지금까지 찍은 것으로 결과를 만들거나, 결과 없이 버릴 수 있습니다.</p><div class="row"><button class="main" data-act="end">끝내고 결과 보기</button><button data-act="no">계속 찍기</button></div><button class="plain wide" data-act="drop" style="margin-top:10px">결과 없이 바로 그만두기</button>', { end: stopCapture, drop: () => engine.cancel('user') });
    A.screen = s; $('title').textContent = TITLE[s]; for (const k in TITLE) $(k).hidden = k !== s;
    document.querySelectorAll('nav [data-go]').forEach((b) => (b.dataset.go === s ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current')));
    if (s !== 'result') pause(); if (s !== 'gallery') gallery.leave(); scrollTo(0, 0); drawMode();
    ({ home: drawHome, upload: drawUpload, capture: drawCapture, result: drawResult, records: drawRecords, gallery: gallery.draw })[s]();
  }
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-go]'); if (!b) return; if (b.dataset.kind && b.dataset.kind !== A.kind) { A.kind = b.dataset.kind; A.pick = null; } go(b.dataset.go); });

  // ---------------------------------------------------------------- 1 start
  const MARK = { on: ['●', '켜짐'], preparing: ['◐', '준비 중'], off: ['○', '꺼짐'], failed: ['✕', '켜지 못함'] };
  const RMARK = { checking: ['preparing', '◐', '서버 확인 중'], on: ['on', '●', '서버 켜짐'], reachable: ['on', '●', '서버에 닿음'], busy: ['preparing', '◐', '다른 시험 처리 중'], preparing: ['preparing', '◐', '서버 준비 중'], closing: ['preparing', '◐', '서버가 곧 꺼짐'], off: ['off', '○', '서버에 닿지 않음'], failed: ['failed', '✕', '모델을 불러오지 못함'] };
  const rmark = (s) => `<span class="mark ${RMARK[s][0]}" aria-hidden="true">${RMARK[s][1]}</span>${RMARK[s][2]}`;
  const mark = (s) => `<span class="mark ${s}" aria-hidden="true">${MARK[s][0]}</span>`;
  function chip() { const s = engine.server; if (engine.real) paint($('srvchip'), rmark(A.run && A.run.live && A.run.server ? 'on' : s.state) + (engine.left != null && s.state !== 'off' ? ` ${mmss(engine.left)}` : '')); else if (modeNow() === 'none') $('srvchip').textContent = ''; else paint($('srvchip'), `${mark(s.state)}서버 ${MARK[s.state][1]}${s.state === 'on' ? ` ${mmss(s.left)}` : ''}`); $('livedot').hidden = !(A.run && A.run.live); drawMode(); }
  function drawHome() { drawServer(); drawRecent(); }
  function drawServer() {
    if (engine.real) return drawRealServer(); if (modeNow() === 'none') return drawJoin();
    const s = engine.server, el = $('server'), facts = (rows) => `<dl class="facts">${rows.map(([a, b, id]) => `<div><dt>${a}</dt><dd${id ? ` id="${id}"` : ''}>${b}</dd></div>`).join('')}</dl>`;
    const head = `<h1>${mark(s.state)}서버 ${MARK[s.state][1]}</h1>`, pend = A.pending ? `<div class="warnbox"><p>켜지면 바로 이어집니다: ${esc(A.pending.what)}</p><button data-s="nopend">이어 가지 않기</button></div>` : '';
    if (s.state === 'off' || s.state === 'failed') paint(el, `${head}${s.state === 'failed' ? '<div class="badbox"><p>계산용 컴퓨터를 빌리지 못했습니다. 잠시 뒤 다시 켜 보세요.</p></div>' : '<p>시험하려면 먼저 켜야 합니다. 꺼져 있는 동안에는 돈이 들지 않습니다.</p>'}
      <label class="inline">켜 두는 시간<select id="minutes"><option value="10" selected>10분 (기본)</option><option value="20">20분</option><option value="30">30분</option><option value="60">1시간</option></select></label>${facts([['예상 비용', usd(HOLD_MIN / 60 * engine.price), 'est'], ['시간당', usd(engine.price)]])}
      <p class="note">시간이 지나면 저절로 꺼집니다. 실제로 켜지는 데 걸리는 시간과 꺼졌을 때의 비용은 아직 확인 전입니다. 시안에서는 몇 초면 켜집니다.</p><button class="main wide" data-s="on">서버 켜기</button><button class="plain wide" data-s="connect" style="margin-top:10px">서버 주소로 연결</button>`);
    else if (s.state === 'preparing') paint(el, `${head}<p>다 되면 알려 드립니다. 다른 화면을 봐도 됩니다.</p>${pend}<ol class="prep">${['계산용 컴퓨터 빌리기', '3D 모델 불러오기', '스스로 점검하기'].map((t, k) => `<li class="${k < s.step ? 'did' : k === s.step ? 'now' : ''}">${k < s.step ? '✓' : k === s.step ? '◐' : '○'} ${t}${k === s.step ? ' (하는 중)' : ''}</li>`).join('')}</ol>${facts([['지난 시간', '', 'since'], ['지금까지 비용', '', 'spent']])}<button class="plain wide" data-s="off">켜기 그만두기</button>`);
    else paint(el, `${head}<p>${A.run && A.run.live ? '시험을 처리하고 있습니다.' : '바로 시험할 수 있습니다.'}</p><div id="leftwarn"></div>${facts([['꺼지는 시각', clockAt(s.left)], ['남은 시간', '', 'left'], ['지금까지 비용(추정)', '', 'spent'], ['끝까지 켜 두면', '', 'willspend']])}<div class="row"><button data-s="more">10분 더</button><button class="stop" data-s="off">서버 끄기</button></div>`);
    tickServer();
  }
  function drawJoin() { paint($('server'), `<h1>${mark('off')}연결 안 됨</h1><p>서버를 켤 때 나오는 연결 코드(APP_URL이나 PHONE_URL의 주소)를 통째로 붙여 넣으세요.</p><form id="joinform"><label>연결 코드<input type="text" id="join" inputmode="url" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" placeholder="https://.../#t=..."></label><p class="note" id="joinkey"></p><p class="bad" id="joinbad" role="alert"></p><button class="main wide">연결</button></form><p class="note" style="margin-top:12px">코드에는 접속 열쇠가 들어 있습니다. 남에게 보이지 마세요. 이 탭을 닫으면 잊습니다.</p><button class="plain wide" data-s="tour">가짜 자료로 둘러보기</button>`); }
  const clockAt = (left) => new Date(Date.now() + 1000 * left).toLocaleTimeString('ko-KR', { hour: 'numeric', minute: '2-digit' });
  function drawRealServer() {
    const s = engine.server, i = s.info, mine = A.run && A.run.live, T0 = { checking: '서버에 묻고 있습니다.', on: '바로 시험할 수 있습니다.', reachable: '서버가 답합니다. 준비가 끝났는지는 시작할 때 알 수 있습니다.', busy: '한 번에 하나만 처리합니다. 지금 시작하면 앞의 시험이 끝날 때까지 기다립니다.', preparing: '3D 모델을 불러오고 있습니다. 끝나면 저절로 바뀝니다.', closing: '새 시험을 받지 않습니다.', off: '서버가 꺼졌거나 주소가 바뀌었을 수 있습니다. 새 주소를 받았으면 아래에서 바꾸세요.', failed: '서버 쪽 문제입니다. 서버를 다시 켜야 합니다.' };
    const door = engine.same && s.space && (s.badKey || (s.needsKey && !engine.key)), key = door ? keyForm(s.badKey) : s.badKey ? '<div class="badbox"><p><b>접속 열쇠가 틀립니다.</b> 받은 주소를 # 뒤까지 그대로 다시 넣으세요.</p></div>' : s.needsKey && !engine.key ? '<div class="badbox"><p><b>접속 열쇠가 없습니다.</b> 주소가 잘렸을 수 있습니다. 받은 주소를 # 뒤까지 그대로 넣으세요.</p></div>' : '';
    const why = s.state === 'off' || s.state === 'checking' || key ? '' : !engine.readable ? '다른 주소의 서버라 남은 시간, 비용, 계산 설정을 이 화면에서 볼 수 없습니다. 그 서버의 주소를 직접 열면 보입니다.' : !engine.modern ? '예전 버전의 서버라 꺼질 시각과 비용을 알려 주지 않고, 계산 설정도 고를 수 없습니다.' : '';
    const rows = [['주소', esc(engine.host)], ['지금 하는 일', mine ? '내 시험' : { on: '없음', busy: '다른 시험' }[s.state] || UNKNOWN]], own = i && i.settings;
    if (i && s.space === 'entrance') rows.push(['서버의 기본 설정', settingsText(own)], ['비용', '무료 CPU']); else if (i) rows.push(['꺼지는 시각', engine.left == null ? '서버가 정하지 않음' : clockAt(engine.left)], ['남은 시간', engine.left == null ? '–' : mmss(engine.left), 'left'], ['지금까지 비용(추정)', engine.spent == null ? '서버가 알려 주지 않음' : usd(engine.spent), 'spent'], ['시간당', i.price_per_h == null ? '–' : usd(i.price_per_h)], ['서버의 기본 설정', settingsText(own)]);
    paint($('server'), `<h1>${rmark(mine ? 'on' : s.state)}</h1><p>${mine ? '시험을 처리하고 있습니다.' : key ? '서버는 답하지만 이대로는 시험할 수 없습니다.' : engine.linked && s.state === 'off' ? 'GPU 서버의 답을 기다리고 있습니다. 막 켜졌으면 조금 걸립니다.' : T0[s.state]}</p>${key}<div id="leftwarn"></div><dl class="facts">${rows.map(([a, b, id]) => `<div><dt>${a}</dt><dd${id ? ` id="${id}"` : ''}>${b}</dd></div>`).join('')}</dl>${why ? `<p class="note">${why}</p>` : ''}${i && s.space !== 'entrance' ? `<p class="note">꺼지는 시각은 이 서버가 알려 준 값입니다. ${engine.linked || s.space ? '' : `서버를 켤 때 정하며, 켤 때의 기본값은 ${HOLD_MIN}분입니다. `}비용은 켜진 시간으로 어림한 값이고 청구액이 아닙니다.</p>` : ''}${engine.linked ? `<p class="note">시험 없이 ${Math.round(gpu.s.idle_min)}분이 지나면 꺼집니다.</p>` : gpu || s.space ? '' : '<p class="note">켜기와 끄기는 아직 이 화면에서 할 수 없습니다.</p>'}<p class="note" id="asked"></p>${engine.same && s.space && engine.key && !key ? `<label class="inline">이 기기에 접속 열쇠 기억<input type="checkbox" id="keepkey"${keptKey() ? ' checked' : ''}></label>` : ''}<div class="row"><button data-s="check">다시 확인</button>${engine.linked ? '' : '<button data-s="connect">주소 바꾸기</button>'}</div>`); tickServer(); drawGpu();
  }
  function tickServer() {
    const s = engine.server, set = (id, v) => { const e = $(id); if (e && e.textContent !== v) e.textContent = v; }, warn = (left, t) => { const w = $('leftwarn'), low = left != null && left < 120; if (w && low !== !!w.innerHTML) paint(w, low ? `<div class="warnbox"><p>${t}</p></div>` : ''); };
    if (engine.real) { if (!s.info) return; if (engine.left != null) set('left', mmss(engine.left)); if (engine.spent != null) set('spent', usd(engine.spent)); warn(engine.left, '2분 안에 꺼집니다. 새 시험은 끝까지 가지 못할 수 있습니다.'); set('asked', engine.resting ? '2분 동안 손대지 않아 확인을 멈췄습니다. 화면을 누르면 다시 확인합니다.' : ''); return; }
    set('since', mmss(s.since)); set('spent', usd(s.spent)); set('left', mmss(s.left)); set('willspend', usd(s.spent + Math.max(0, s.left) / 3600 * engine.price));
    warn(s.left, '2분 안에 꺼집니다. 더 쓰려면 시간을 늘리세요.');
  }
  $('server').addEventListener('change', (e) => { if (e.target.id === 'keepkey') { keepKey(e.target.checked ? engine.key : null); toast(e.target.checked ? '이 기기에서는 열쇠 없이 주소만 열면 됩니다' : '이 기기에서 열쇠를 지웠습니다'); } if (e.target.id === 'minutes') $('est').textContent = usd(e.target.value / 60 * engine.price); });
  let code = null; // the address and key out of the pasted code. The box only shows the address from then on
  const codeIn = () => { const v = parseAddress($('join').value); if (!v.error && v.key) { code = v; $('join').value = v.base; } const held = code && !v.error && code.base === v.base; $('joinkey').textContent = held ? '접속 열쇠: 받아 두었습니다 (화면에는 보이지 않습니다)' : ''; return v.error ? v : { ...v, key: held ? code.key : '' }; };
  $('server').addEventListener('input', (e) => { if (e.target.id === 'join' && /#(t|k)=.{8}/.test(e.target.value)) setTimeout(codeIn, 300); });
  async function join() {
    const v = codeIn(), say = (t) => { if ($('joinbad')) $('joinbad').textContent = t; }; if (v.error) return say(v.error); if (!v.key) return say('접속 열쇠가 없습니다. 주소를 # 뒤까지 모두 복사하세요'); const b = $('joinform').querySelector('button'); b.disabled = true; b.textContent = '확인 중'; say('');
    const how = await reach(v.base); if (!b.isConnected) return; b.disabled = false; b.textContent = '연결'; if (!how) return say('그 서버에 닿지 않습니다. 꺼졌거나 주소가 바뀌었을 수 있습니다'); code = null; if (how === 'open') return connect({ ...v, open: true }); connectDialog(v, true);
  }
  // may this page read that server's answers? 'open': yes (the server was started with LIVE_ORIGINS=<this address>). 'closed': only the live connection works. null: nothing there
  async function reach(base) { if (fixed) try { const c = new AbortController(), t = setTimeout(() => c.abort(), 6000), r = await fetch(`${base}/healthz`, { cache: 'no-store', signal: c.signal }); clearTimeout(t); if (r.ok && (await r.json()).instance) return 'open'; } catch { /* not for this page, or not there */ } return (await knock(base)) ? 'closed' : null; }
  const connect = (v) => { if ($('dlg').open) $('dlg').close(); remember({ base: v.base, key: v.key, open: !!v.open }); useEngine(new RealEngine(v)); chip(); go('home'); };
  $('server').addEventListener('submit', (e) => { e.preventDefault(); if (e.target.id === 'joinform') return join(); const k = $('keyin').value.trim(); if (!k) return; const v = k.includes('#') ? parseAddress(k) : { key: k }; if (v.error || !v.key) return toast('열쇠가 아닙니다'); if ($('keyin2').checked) keepKey(v.key); enter(v.key); });
  $('server').addEventListener('click', (e) => { const b = e.target.closest('[data-s]'); if (!b) return;
    if (b.dataset.s === 'tour') { A.tour = true; chip(); return go('home'); }
    if (b.dataset.s === 'connect') return connectDialog(); if (b.dataset.s === 'check') { b.disabled = true; return engine.check().then(drawServer); }
    if (b.dataset.s === 'on') engine.power(true, +$('minutes').value);
    if (b.dataset.s === 'more') { engine.extend(10); A.warned = false; toast('10분 늘렸습니다'); }
    if (b.dataset.s === 'nopend') { A.pending = null; drawServer(); }
    if (b.dataset.s === 'off') { if (A.run && A.run.live) dialog('<h2>처리 중인 시험이 있습니다</h2><p>지금 끄면 여기까지의 결과만 남습니다.</p><div class="row"><button data-act="off" class="stop">그래도 끄기</button><button data-act="no">켜 두기</button></div>', { off: () => engine.power(false) }); else { A.pending = null; engine.power(false); } } });
  async function drawRecent() { const r = (await Store.all()).slice(0, 3); paint($('recent'), r.length ? `<h2>최근 결과</h2>${r.map((x) => `<button class="reclink" data-rec="${x.id}"><b>${esc(x.name)}</b><span>${when(x.at)}</span></button>`).join('')}` : ''); }
  $('recent').addEventListener('click', (e) => { const b = e.target.closest('[data-rec]'); if (b) openRecord(b.dataset.rec); });
  $('sample').onclick = () => withServer('예시 자료로 시험', () => startRun({ name: '예시 건물', kind: 'video', sample: true, seconds: 30 }));
  // what: words for the start screen while the server wakes up
  async function withServer(what, fn) {
    if (A.run && A.run.live) return dialog('<h2>다른 시험을 처리하고 있습니다</h2><p>한 번에 하나만 처리할 수 있습니다.</p><div class="row"><button class="main" data-act="see">그 시험 보기</button><button data-act="no">닫기</button></div>', { see: () => go(A.run.kind === 'camera' && !A.run.stopped ? 'capture' : 'result') });
    if (engine.real) {
      if (A.asking) return; A.asking = true; const wait = setTimeout(() => toast('서버를 확인하는 중입니다'), 700), st = await engine.check(); clearTimeout(wait); A.asking = false; const bad = engine.server.badKey ? ['접속 열쇠가 틀립니다', '받은 주소를 # 뒤까지 그대로 다시 넣으세요.'] : engine.server.needsKey && !engine.key ? ['접속 열쇠가 없습니다', '받은 주소를 # 뒤까지 그대로 넣으세요.'] : { off: ['서버에 닿지 않습니다', '인터넷 연결을 확인하세요. 서버가 꺼졌거나 주소가 바뀌었을 수 있습니다.'], closing: ['서버가 곧 꺼집니다', '새로 시작할 수 없습니다.'], failed: ['서버가 모델을 불러오지 못했습니다', '서버를 다시 켜야 합니다.'] }[st];
      return bad ? dialog(`<h2>${bad[0]}</h2><p>${bad[1]}</p><div class="row"><button class="main" data-act="addr">주소 바꾸기</button><button data-act="no">닫기</button></div>`, { addr: () => setTimeout(() => connectDialog()) }) : fn();
    }
    if (modeNow() === 'none') { go('home'); return toast('먼저 서버의 연결 코드를 넣으세요'); }
    if (engine.server.state === 'on') return fn();
    if (engine.server.state === 'preparing') { A.pending = { what, fn }; go('home'); return toast('서버가 켜지면 바로 시작합니다'); }
    dialog(`<h2>서버가 꺼져 있습니다</h2><p>${HOLD_MIN}분 동안 켜면 약 ${usd(engine.price * HOLD_MIN / 60)}입니다. 켜지는 대로 바로 시작합니다.</p><div class="row"><button class="main" data-act="on">켜고 시작</button><button data-act="no">닫기</button></div>`, { on: () => { A.pending = { what, fn }; engine.power(true, HOLD_MIN); go('home'); } });
  }

  // ---------------------------------------------------------------- S-001: the GPU server behind the entrance
  let gpu = null, want = false, door0 = null; // want: this person switched it on, so the page goes over to it when it is up. door0: the entrance's own address and key
  const KEPT = 'live-key', WANT = 'live-gpu-want', keptKey = () => { try { return localStorage.getItem(KEPT) || ''; } catch { return ''; } }, keepKey = (k) => { try { if (k) localStorage.setItem(KEPT, k); else localStorage.removeItem(KEPT); } catch { /* fine */ } };
  const wish = (v) => { want = v; try { if (v) sessionStorage.setItem(WANT, '1'); else sessionStorage.removeItem(WANT); } catch { /* fine */ } };
  const keyForm = (bad) => `<form id="keyform" class="badbox"><p><b>${bad ? '접속 열쇠가 틀립니다.' : '접속 열쇠가 필요합니다.'}</b></p><label>접속 열쇠<input type="password" id="keyin" autocomplete="off" autocapitalize="off" spellcheck="false"></label><label class="inline">이 기기에 기억<input type="checkbox" id="keyin2" checked></label><button class="main wide">들어가기</button></form>`;
  function enter(key) { remember({ base: location.origin, key }); useEngine(new RealEngine({ base: location.origin, key })); chip(); go('home'); }
  const GPU = { off: ['off', '○', 'GPU 꺼짐', '과금되지 않습니다.'], sleeping: ['off', '○', 'GPU 잠듦', '과금되지 않습니다. 곧 일시정지로 바꿉니다.'], asked: ['preparing', '◐', 'GPU 켜는 중', '켜 달라고 요청했습니다.'], building: ['preparing', '◐', 'GPU 켜는 중', '서버 이미지를 만들고 있습니다. 이 동안은 과금되지 않습니다.'], starting: ['preparing', '◐', 'GPU 켜는 중', '서버를 시작하고 있습니다. 지금부터 과금됩니다.'], on: ['on', '●', 'GPU 켜짐', '과금되고 있습니다.'], error: ['failed', '✕', 'GPU 서버 오류', 'Hugging Face에서 로그를 확인해야 합니다.'], unknown: ['preparing', '?', 'GPU 상태 모름', '상태를 확인하지 못했습니다. 켜져 있으면 과금되고 있을 수 있습니다.'] };
  function gpuHeard() {
    if (A.run && A.run.live) return drawGpu(); // never change the engine under a running test
    if (gpu.state === 'on' && want && !engine.linked) { useEngine(new RealEngine({ base: gpu.s.url, key: door0.key, linked: true, gate: () => gpu.gate() })); chip(); if (A.screen === 'home') drawServer(); }
    else if (engine.linked && !['on', 'unknown'].includes(gpu.state)) backToDoor(['off', 'sleeping'].includes(gpu.state) ? 'GPU가 꺼졌습니다. 시험 모델로 돌아왔습니다' : 'GPU 서버가 끊겨 시험 모델로 돌아왔습니다');
    drawGpu();
  }
  function backToDoor(text) { wish(false); useEngine(new RealEngine(door0)); chip(); if (A.screen === 'home') drawServer(); else go(A.screen); if (text) toast(text); }
  function gpuFor() { // the entrance said that it has a switch
    if (gpu || !engine.same || !engine.key || !(engine.server.info && engine.server.info.gpu_switch)) return; door0 = { base: engine.base, key: engine.key }; try { want = sessionStorage.getItem(WANT) === '1'; } catch { want = false; } gpu = new LiveGpu.GpuSwitch(door0); gpu.on(gpuHeard); gpu.refresh();
  }
  function drawGpu() {
    const el = $('gpu'); el.hidden = !gpu; if (!gpu || A.screen !== 'home') return; const s = gpu.s, st = gpu.state, g = GPU[st] || GPU.unknown; if (!s) { paint(el, '<p class="note">GPU 상태를 확인하는 중입니다.</p>'); return; }
    const up = gpu.billed_s, ready = engine.linked && ['on', 'busy'].includes(engine.server.state), step = ready ? 4 : { asked: 0, building: 1, starting: 2, on: 3 }[st], showSteps = (gpu.moving || (st === 'on' && want && !ready)) && step != null, li = ['켜기 요청', '이미지 준비 (과금 없음)', '서버 시작 (과금 시작)', '3D 모델 불러오기'].map((t, k) => `<li class="${k < step ? 'did' : k === step ? 'now' : ''}">${k < step ? '●' : k === step ? '◐' : '○'} ${t}</li>`).join('');
    const html = `<h2><span class="mark ${g[0]}" aria-hidden="true">${g[1]}</span>${g[2]}</h2><p>${esc((gpu.lost ? s.message : null) || g[3])}</p>${showSteps ? `<ol class="prep">${li}</ol>` : ''}<dl class="facts"><div><dt>켜져 있는 동안</dt><dd>시간당 ${usd(s.price_per_h)}</dd></div>${up != null && s.billed ? `<div><dt>이번에 켜진 시간</dt><dd>${mmss(up)} · 약 ${usd(s.price_per_h * up / 3600)}</dd></div>` : ''}<div><dt>저절로 꺼지는 때</dt><dd>${engine.linked && engine.left != null ? clockAt(engine.left) : `${Math.round(s.idle_min)}분 쉬면, 길어도 ${Math.round(s.max_min)}분`}</dd></div></dl>
      ${s.can_switch ? '' : '<div class="warnbox"><p>입구 서버에 토큰이 없어 이 화면에서 켜고 끌 수 없습니다.</p></div>'}<div class="row">${['off', 'sleeping', 'error'].includes(st) && s.can_switch ? '<button data-g="on" class="main">GPU 켜기</button>' : ''}${st === 'on' && !engine.linked && !want ? '<button data-g="use" class="main">GPU로 시험하기</button>' : ''}${engine.linked ? '<button data-g="door">시험 모델로</button>' : ''}${(gpu.moving || ['on', 'unknown', 'error'].includes(st)) && s.can_switch ? '<button data-g="off" class="stop">GPU 끄기</button>' : ''}</div>`;
    if (el.dataset.h !== html) { paint(el, html); el.dataset.h = html; }
  }
  $('gpu').addEventListener('click', (e) => {
    const b = e.target.closest('[data-g]'); if (!b) return; const s = gpu.s, tell = (o) => { if (!o.ok) dialog(`<h2>되지 않았습니다</h2><p>${esc(o.message || '')}</p><div class="row"><button data-act="no">닫기</button></div>`); };
    if (b.dataset.g === 'on') dialog(`<h2>GPU를 켤까요?</h2><p><b>켜면 과금됩니다. 시간당 ${usd(s.price_per_h)}, ${Math.round(s.idle_min)}분에 약 ${usd(s.price_per_h * s.idle_min / 60)}입니다.</b></p><p>모델을 불러오는 몇 분도 과금됩니다. ${Math.round(s.idle_min)}분 동안 시험이 없으면 저절로 꺼지고, 길어도 ${Math.round(s.max_min)}분이면 꺼집니다.</p><div class="row"><button class="main" data-act="on">켜기 (과금 시작)</button><button data-act="no">닫기</button></div>`, { on: async () => { wish(true); const o = await gpu.power(true); if (!o.ok) { wish(false); drawGpu(); } tell(o); } });
    if (b.dataset.g === 'use') { wish(true); gpu.refresh(); }
    if (b.dataset.g === 'door') { if (A.run && A.run.live) return toast('처리 중인 시험이 끝난 뒤에 바꿀 수 있습니다'); backToDoor('시험 모델로 돌아왔습니다. GPU는 아직 켜져 있습니다'); }
    if (b.dataset.g === 'off') { const go1 = async () => { b.disabled = true; tell(await gpu.power(false)); }; if (engine.linked && ((A.run && A.run.live) || engine.server.state === 'busy')) dialog('<h2>처리 중인 시험이 있습니다</h2><p>지금 끄면 그 시험의 결과를 잃을 수 있습니다.</p><div class="row"><button data-act="off" class="stop">그래도 끄기</button><button data-act="no">켜 두기</button></div>', { off: go1 }); else go1(); }
  });

  // ---------------------------------------------------------------- which engine
  function useEngine(e) {
    if (engine) engine.close(); engine = e; A.pending = null; engine.on(heard); if (e.real) engine.isDrawn = drawnNow;
    document.body.classList.toggle('real', !!e.real); if (gpu && !e.linked && !(e.same && e.key === door0.key)) { gpu.close(); gpu = null; $('gpu').hidden = true; } $('sample').hidden = !!e.real || (fixed && !A.tour); $('capsetnote').hidden = !!e.real; $('capsend').textContent = e.real || fixed ? '사진은 서버로 전송됩니다. 사람, 화면, 서류가 보이지 않게 하세요.' : '사람, 화면, 서류가 보이지 않게 하세요. 이 시안에서는 사진을 보내지 않습니다.';
  }
  const SAVED = 'live-server'; // address and key, for this tab only
  const remember = (v) => { try { if (v) sessionStorage.setItem(SAVED, JSON.stringify(v)); else sessionStorage.removeItem(SAVED); } catch { /* fine */ } };
  const recall = () => { try { return JSON.parse(sessionStorage.getItem(SAVED)); } catch { return null; } };
  // given: { base, key } or nothing. The key is never written on the screen: people send screenshots
  function connectDialog(given = engine.real ? engine : null, told = false, link = false) { // link: the address came out of the link that opened this page, nobody typed it
    if (A.run && A.run.live) return toast('처리 중인 시험이 끝난 뒤에 바꿀 수 있습니다');
    let held = given && given.key ? { base: given.base, key: given.key } : null;
    dialog(`${link ? `<h2>이 링크가 다른 서버에 연결하려 합니다</h2><div class="warnbox"><p><b>${esc(new URL(given.base).host)}</b></p><p>직접 켠 서버가 아니면 연결하지 마세요. 고르거나 찍은 사진이 이 서버로 갑니다.</p></div>` : '<h2>서버에 연결</h2>'}<p>${link ? '직접 켠 서버라면 그대로 연결하고, 아니면 닫으세요. 주소를 바꾸려면 ' : ''}받은 주소를 # 뒤까지 그대로 붙여 넣으세요. 연결하면 고른 영상에서 뽑은 사진이 그 서버로 전송됩니다.</p><label>서버 주소<input type="text" id="addr" inputmode="url" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" value="${esc(given ? given.base : '')}" placeholder="https://.../#t=..."></label><p class="note" id="addrkey" style="margin:8px 0 0"></p><p class="bad" id="addrbad" role="alert"></p><div class="row" style="margin-top:14px"><button class="main" data-act="go" data-keep="1">연결</button><button data-act="no">닫기</button></div>${engine.real ? `<button class="plain wide" data-act="draft" style="margin-top:10px">${fixed ? '연결 끊기' : '시안(가짜 자료)으로 보기'}</button>` : ''}`, {
      go: async (b) => {
        hide(); const v = parseAddress($('addr').value); if (v.error) { $('addrbad').textContent = v.error; return; } if (held && held.base === v.base && !v.key) v.key = held.key; if (v.base === location.origin) return use(v);
        b.disabled = true; b.textContent = '확인 중'; $('addrbad').textContent = ''; const there = await reach(v.base); if (!b.isConnected || !$('dlg').open) return; b.disabled = false; b.textContent = '연결'; if (there === 'open') return use({ ...v, open: true });
        if (!there) { $('addrbad').textContent = '그 주소에 닿지 않습니다. 서버가 꺼졌거나 주소가 잘렸을 수 있습니다. 주소를 브라우저의 주소창에 직접 열어 볼 수도 있습니다'; return; }
        closed(v);
      },
      draft: () => { remember(null); A.tour = false; useEngine(new FakeEngine()); chip(); go('home'); } });
    const closed = (v) => dialog(`<h2>서버에 닿았습니다</h2><p>${esc(new URL(v.base).host)}</p>${fixed ? '<div class="warnbox"><p>이 서버는 이 화면이 답을 읽는 것을 허락하지 않았습니다. 서버를 켤 때 <b>LIVE_ORIGINS</b>에 이 화면의 주소를 넣으면 여기서 모두 쓸 수 있습니다.</p></div>' : ''}${fixed ? '' : '<button class="main pick" data-act="move">그 서버의 화면으로 옮기기 (권장)<small>남은 시간과 비용, 계산 설정, 결과 파일까지 모두 쓸 수 있습니다. 이 화면의 기록은 이 주소에 남습니다.</small></button>'}<button class="pick" data-act="stay">이 화면에서 연결<small>실제 속도로 올리기와 촬영만 됩니다. 옮긴 화면이 열리지 않는 예전 서버에 쓰세요.</small></button><button class="plain wide" data-act="no">닫기</button>`, { move: () => !fixed && location.assign(`${v.base}/app/${v.key ? `#t=${encodeURIComponent(v.key)}` : ''}`), stay: () => use(v) });
    const use = connect;
    if (told) return closed(given);
    const say = () => { const v = parseAddress($('addr').value); $('addrkey').textContent = held && held.base === v.base ? '접속 열쇠: 받아 두었습니다 (화면에는 보이지 않습니다)' : ''; }, hide = () => { const v = parseAddress($('addr').value); if (!v.error && v.key) { held = { base: v.base, key: v.key }; $('addr').value = v.base; } say(); };
    $('addr').addEventListener('paste', () => setTimeout(hide)); $('addr').addEventListener('change', hide); $('addr').addEventListener('input', say); say();
  }
  async function boot() {
    const h = new URLSearchParams(location.hash.slice(1)), key = h.get('t') || h.get('k') || '', known = keptKey(), web = /^https?:$/.test(location.protocol) && !document.querySelector('meta[name="live-draft"]'), given = new URLSearchParams(location.search).get('server'), kept = recall(); let e = null, ask = null;
    if (given) { const v = parseAddress(given); if (!v.error) { if (kept && kept.base === v.base && (!key || key === kept.key)) e = new RealEngine({ base: v.base, key: key || kept.key }); else if (v.base === location.origin) e = new RealEngine({ base: v.base, key }); else ask = { base: v.base, key: key || v.key }; } } // another address out of a link: the person says yes first, pictures would go there
    else if (kept && !(web && key)) e = new RealEngine(kept); // a key in the address: this server was opened on purpose
    else if (web && !fixed) { e = new RealEngine({ base: location.origin, key: key || known }); if (!key) { const h0 = await Promise.race([e.health(), new Promise((ok) => setTimeout(ok, 2500))]); if (!h0 || h0.instance == null) { e.close(); e = null; } } } // this page came from an engine server
    if (e && e.same && key && !given) { remember({ base: e.base, key }); if (recall()) history.replaceState(null, '', location.pathname); } // out of the address bar, for the same reason. A reload in this tab still knows it
    useEngine(e || new FakeEngine()); $('nojs').hidden = true; $('app').hidden = false; chip(); go('home'); if (ask) connectDialog(ask, false, true);
  }
  addEventListener('hashchange', () => { if (!(A.run && A.run.live)) location.reload(); });

  // ---------------------------------------------------------------- 2 upload
  function drawUpload() {
    document.querySelectorAll('.seg [data-kind]').forEach((b) => b.setAttribute('aria-checked', b.dataset.kind === A.kind));
    const v = A.kind === 'video'; $('file').accept = v ? 'video/*,.mov,.mp4,.m4v,.webm' : 'image/*,.jpg,.jpeg,.png,.heic'; $('file').multiple = !v;
    $('dropt').textContent = A.pick ? (v ? '다른 영상 고르기' : '다른 사진 고르기') : v ? '영상 고르기' : '사진 여러 장 고르기'; $('droph').textContent = v ? `MP4, MOV. ${span(longest())}까지. 책상에서는 끌어다 놓아도 됩니다` : 'JPG, PNG. 이름 순서대로 처리합니다. 20장 이상이 좋습니다';
    drawPicked(); drawOpts();
  }
  document.querySelector('#upload .seg').addEventListener('click', (e) => { const b = e.target.closest('[data-kind]'); if (b) { if (A.kind !== b.dataset.kind) A.pick = null; A.kind = b.dataset.kind; drawUpload(); } });
  $('file').onchange = (e) => { const f = [...e.target.files]; e.target.value = ''; if (f.length) take(f); };
  for (const t of ['dragover', 'dragleave', 'drop']) $('drop').addEventListener(t, (e) => { e.preventDefault(); $('drop').classList.toggle('over', t === 'dragover'); if (t === 'drop' && e.dataTransfer.files.length) take([...e.dataTransfer.files]); });
  let taking = 0;
  async function take(files) { // only reads the files here, sends nothing
    const id = ++taking, video = A.kind === 'video', good = files.filter((f) => (video ? /^video\//.test(f.type) || /\.(mov|mp4|m4v|webm)$/i.test(f.name) : /^image\//.test(f.type) || /\.(jpe?g|png|heic)$/i.test(f.name)));
    const size = good.reduce((a, f) => a + f.size, 0), base = { files: good.length, size, name: good.length ? good[0].name : files[0].name };
    if (!good.length) { A.pick = { ...base, error: 'type' }; return drawUpload(); }
    base.list = good; A.pick = { ...base, reading: true }; drawUpload();
    const [p, geo] = await Promise.all([video ? readVideo(good[0]) : readPhotos(good.sort((a, b) => a.name.localeCompare(b.name, 'ko', { numeric: true }))), Geo.read(A.kind, good)]);
    if (id !== taking) return; A.pick = { ...base, ...p, geo }; drawUpload();
  }
  const wait = (el, ev, ms) => new Promise((ok, no) => { const t = setTimeout(() => no(new Error('time')), ms); el.addEventListener(ev, () => { clearTimeout(t); ok(); }, { once: true }); el.addEventListener('error', () => { clearTimeout(t); no(new Error('cannot read')); }, { once: true }); });
  const thumb = (src, w, h) => { const c = document.createElement('canvas'), k = 160 / Math.max(w, h); c.width = w * k; c.height = h * k; c.getContext('2d').drawImage(src, 0, 0, c.width, c.height); return c; };
  async function readVideo(f) {
    const v = document.createElement('video'), url = URL.createObjectURL(f); v.muted = true; v.playsInline = true; v.preload = 'metadata';
    try {
      const meta = wait(v, 'loadedmetadata', 8000); v.src = url; v.load(); await meta; let d = v.duration;
      if (d === Infinity) { const w = wait(v, 'durationchange', 3000).catch(() => {}); v.currentTime = 1e7; await w; d = v.duration; } // recordings of a browser do not carry their length
      const out = { seconds: Number.isFinite(d) ? d : null, w: v.videoWidth, h: v.videoHeight, thumbs: [] };
      for (const k of [0.05, 0.35, 0.65, 0.95]) { try { const s = wait(v, 'seeked', 2500); v.currentTime = (out.seconds || 1) * k; await s; out.thumbs.push(thumb(v, out.w, out.h)); } catch { break; } }
      return out;
    } catch { return { unread: true, seconds: null }; } finally { v.removeAttribute('src'); v.load(); URL.revokeObjectURL(url); }
  }
  async function readPhotos(files) {
    const sizes = new Map(), thumbs = []; let bad = 0; const step = Math.max(1, Math.ceil(files.length / 24)); // a sample is enough to see mixed sizes
    for (let i = 0; i < files.length; i += step) { const url = URL.createObjectURL(files[i]), im = new Image(); try { const w = wait(im, 'load', 5000); im.src = url; await w; const k = `${im.naturalWidth} × ${im.naturalHeight}`; sizes.set(k, (sizes.get(k) || 0) + 1); if (thumbs.length < 4) thumbs.push(thumb(im, im.naturalWidth, im.naturalHeight)); } catch { bad++; } finally { URL.revokeObjectURL(url); } }
    const top = [...sizes].sort((a, b) => b[1] - a[1])[0];
    return { n: files.length, seconds: null, dim: top && top[0], mixed: sizes.size > 1, bad, unread: !top, thumbs, few: files.length < 10 };
  }
  const usable = () => { const p = A.pick; return p && !p.error && !p.reading && !(p.seconds > longest() && !p.cut) && (engine.real || !(p.size > LIMIT_GB * 1e9)); };
  const mb = (b) => (b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b > 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`);
  function drawPicked() {
    const p = A.pick, el = $('picked'), v = A.kind === 'video'; if (!p) { paint(el, ''); return; }
    if (p.reading) { paint(el, '<p class="state" style="margin-top:14px">파일을 읽는 중입니다</p>'); return; }
    if (p.error === 'type') { paint(el, `<div class="badbox"><p><b>${esc(p.name)}</b></p><p>${v ? '영상 파일이 아닙니다. MP4나 MOV 파일을 고르세요.' : '사진 파일이 아닙니다. JPG나 PNG 파일을 고르세요.'}</p></div>`); return; }
    const fps = engine.real ? A.opt.fps : 2, rows = [], most = longest(), use = Math.min(p.seconds || 0, most), long = p.seconds > most, max = chosen(A.kind).pace === 'max', room = engine.real && !v ? engine.plan('photos', 'max', { fps }).most : 1500;
    if (v) rows.push(['길이', p.seconds ? mmss(p.seconds) : '읽지 못함'], ['화면 크기', p.w ? `${p.w} × ${p.h}` : '읽지 못함'], [engine.real ? '뽑아 보낼 사진' : '서버가 뽑아 쓸 사진', p.seconds ? `약 ${num(use * fps)}장 (1초에 ${fps}장)` : engine.real ? '시작하면 확인' : '서버에서 확인']);
    else rows.push(['장수', `${num(p.n)}장`], ['사진 크기', p.dim || '읽지 못함'], ...(max ? [] : [['재생 길이', `${mmss(p.n / fps)} (1초에 ${fps}장으로 봄)`]]));
    rows.push(['파일 크기', mb(p.size)]); if (p.geo) rows.push(['파일에 든 위치', p.geo.where ? Geo.show(p.geo.where) : p.geo.heic ? 'HEIC 사진에서는 읽지 못함' : '없음'], ['촬영 시각', p.geo.shot ? when(p.geo.shot.t, true) : '파일에 없음']);
    paint(el, `<div class="thumbs"></div><dl class="facts">${rows.map(([a, b]) => `<div><dt>${a}</dt><dd>${b}</dd></div>`).join('')}</dl>
      ${long && !p.cut ? `<div class="badbox"><p><b>영상이 너무 깁니다.</b> 한 번에 ${span(most)}까지 처리할 수 있습니다.</p><button data-p="cut">앞 ${span(most)}만 쓰기</button></div>` : ''}${long && p.cut ? `<div class="warnbox"><p>앞 ${span(most)}만 씁니다.</p></div>` : ''}${p.n > room ? `<div class="warnbox"><p>한 번에 ${num(room)}장까지라 앞 ${num(room)}장만 씁니다.</p></div>` : ''}
      ${!engine.real && p.size > LIMIT_GB * 1e9 ? `<div class="badbox"><p><b>파일이 너무 큽니다.</b> ${LIMIT_GB} GB보다 작은 파일을 고르거나 짧게 잘라 주세요.</p></div>` : ''}
      ${p.unread ? `<div class="warnbox"><p>이 브라우저가 파일 내용을 읽지 못했습니다. 아이폰의 고효율 형식일 수 있습니다. ${engine.real ? '사파리에서 열면 읽힐 수 있습니다.' : '그대로 올리면 서버에서 다시 확인합니다.'}</p></div>` : ''}
      ${p.mixed ? '<div class="warnbox"><p>크기가 다른 사진이 섞여 있습니다. 가장 많은 크기의 사진만 쓰입니다.</p></div>' : ''}${p.few ? '<div class="warnbox"><p>사진이 적습니다. 20장 넘게 넣어야 3D가 잘 나옵니다.</p></div>' : ''}
      <p class="note">파일 이름: ${esc(p.name)}${p.files > 1 ? ` 외 ${p.files - 1}개` : ''}. ${p.geo && p.geo.where ? '파일에 든 위치는 갤러리용으로 이 기기에만 두고 서버로 보내지 않습니다. ' : ''}${engine.real ? `파일은 이 기기에 남고, 여기서 뽑은 사진만 <b>${esc(engine.host)}</b>로 전송됩니다. 서버는 그 사진을 시험이 끝나면 지웁니다. ${{ none: '점 지도와 수치도 밖으로 올리지 않습니다.', metrics: '수치만 시험 기록으로 서버 쪽에 남습니다.', maps: '점 지도와 수치가 시험 기록으로 서버 쪽에 남습니다.' }[(engine.server.info || {}).uploads] || '점 지도와 수치는 시험 기록으로 서버 쪽에 남을 수 있습니다.'} 이 화면을 열어 둔 동안 같은 파일을 다시 돌릴 수 있습니다(서버에는 파일을 보관하지 않습니다).` : '<b>시안에서는 이 파일을 처리하지 않습니다.</b> 어디로도 보내지 않고, 결과 화면에는 예시 건물이 나옵니다.'}</p>`);
    for (const t of p.thumbs || []) el.querySelector('.thumbs').append(t);
  }
  $('picked').addEventListener('click', (e) => { if (e.target.closest('[data-p=cut]')) { A.pick.cut = true; drawUpload(); } });
  const radio = (name, val, on, t, s) => `<label class="opt"><input type="radio" name="${name}" value="${val}"${on ? ' checked' : ''}><b>${t}</b><small>${s}</small></label>`, tick = (name, on, t, s) => `<label class="opt"><input type="checkbox" name="${name}"${on ? ' checked' : ''}><b>${t}</b><small>${s}</small></label>`;
  const MESH = { off: ['만들지 않음', '점만 받습니다'], surface: ['보이는 겉면만', '찍힌 면만 있는 얇은 모델입니다. 3D 프로그램에서 보기 좋지만 그대로는 프린트할 수 없습니다'], print: ['프린트용', '구멍을 메우고 두께를 준 닫힌 모델입니다. 실제 모양과 조금 다릅니다(근사)'] };
  const meshHtml = (c, w) => (meshes(c) ? `<fieldset><legend>3D 모델 만들기 (프린트용)</legend>${c.mesh.map((k) => radio('mesh', k, w.mesh === k, (MESH[k] || [k])[0], (MESH[k] || ['', ''])[1])).join('')}<p class="note">시험이 끝난 뒤에 만들어 ${engine.limits && engine.limits.mesh_s ? `최대 ${Math.ceil(engine.limits.mesh_s)}초` : '그만큼'} 더 걸립니다. OBJ와 STL로 내려받습니다. “프린트용”을 고르면 겉면 모델도 함께 받습니다.</p></fieldset>` : '<p class="note">이 서버는 3D 모델(OBJ, STL) 만들기를 지원하지 않습니다. 점 파일만 받을 수 있습니다.</p>');
  function calcHtml(kind) { // how to calculate: only what this server offers. The same for films and for filming
    const c = engine.choices, w = chosen(kind).options, last = A.run && A.run.real && A.run.server;
    if (!c) return `<fieldset><legend>계산 설정</legend><p class="note">${!engine.real || engine.modern ? '서버에 닿으면 고를 수 있는 것이 나옵니다.' : '이 서버는 켤 때 정한 설정으로만 계산하고, 3D 모델(OBJ, STL)은 만들지 못합니다.'}${last ? ` 이 서버: ${serverText(last)}` : ''}</p></fieldset>`;
    const names = Object.keys(c.preset), note = [names.length === 1 ? `이 서버에서는 ${(PRESET[names[0]] || names)[0]} 하나만 쓸 수 있습니다.` : '', c.refine.includes(true) ? '' : '다듬기 없이 켜진 서버입니다.', c.compare.includes(true) ? '' : '비교 없이 켜진 서버입니다.'].filter(Boolean).join(' ');
    return `<fieldset><legend>어떻게 계산할까요</legend>${names.map((k) => radio('preset', k, w.preset === k, (PRESET[k] || [k])[0], `${(PRESET[k] || ['', ''])[1]}. 사진 ${c.preset[k].window}장씩`)).join('')}</fieldset>${c.refine.includes(true) || c.compare.includes(true) ? `<fieldset><legend>더 할 일</legend>${c.refine.includes(true) ? tick('refine', w.refine, '구간마다 한 번 더 다듬기', '먼저 점을 보여 주고, 조금 뒤 다듬은 점을 덧그립니다') : ''}${c.compare.includes(true) ? tick('compare', w.compare, '끝난 뒤 한꺼번에 계산해 비교', '실시간 결과가 얼마나 어긋났는지 봅니다. 끝나고 최대 1분 더 걸립니다') : ''}</fieldset>` : ''}${note ? `<p class="note">${note}</p>` : ''}${meshHtml(c, w)}`;
  }
  function drawOpts() {
    const o = A.opt, v = A.kind === 'video', p = A.pick, w = chosen(A.kind), max = w.pace === 'max', len = p && p.seconds ? Math.min(p.seconds, longest()) : null, sel = (id, t, list, u) => `<label class="inline">${t}<select id="${id}">${list.map((x) => `<option value="${x}"${o[id.slice(2)] === x ? ' selected' : ''}>${x}${u}</option>`).join('')}</select></label>`, stand = modeNow() === 'stand', left = engine.real ? engine.left : null;
    const pace = !engine.modern ? '<p class="note">이 서버는 실제 속도로만 받습니다. 찍는 것처럼 흘려보내 지연을 잽니다.</p>' : v ? radio('pace', 'real', !max, '실제 속도', '지금 찍는 것처럼 흘려보내 화면까지의 지연을 잽니다. 영상 길이만큼 걸립니다') + radio('pace', 'max', max, '최대 속도', '되는 대로 빨리 보냅니다. 지연 대신 처리 속도를 잽니다. 사진을 건너뛰지 않습니다') : '<p class="note">사진 묶음은 언제나 최대 속도로 처리합니다. 찍은 시각이 없어 지연은 재지 않습니다.</p>';
    const time = !p || p.error || p.reading ? '' : engine.real ? `${max ? '사진을 모두 뽑은 다음 한꺼번에 보냅니다.' : len == null ? '' : `사진을 뽑고 ${mmss(len)} 동안 보낸 뒤 마무리합니다.`} 끝날 때까지 이 화면을 켜 두세요.` : len == null ? '' : `계산은 대략 ${mmss(max ? len * 0.6 + 15 : len + 15)} 걸립니다(시안의 추정).`;
    paint($('opts'), `<fieldset><legend>처리 속도</legend>${pace}</fieldset>${calcHtml(A.kind)}${engine.real ? `<fieldset><legend>사진 뽑기</legend>${v || !engine.modern ? sel('o-fps', '1초에', [1, 2, 3, 4, 5], '장') : ''}${sel('o-side', '사진 긴 변', [518, 640, 960], ' px')}<p class="note">${v ? '2장, 640 px가' : '640 px가'} 폰 촬영과 같은 값입니다.</p></fieldset>` : ''}
      ${left != null && !max && len != null && len + 30 > left ? '<div class="warnbox"><p>서버가 이 영상이 끝나기 전에 꺼질 수 있습니다. 최대 속도로 하거나 더 짧은 영상을 쓰세요.</p></div>' : ''}${stand ? '<div class="warnbox"><p><b>시험용 모델입니다.</b> 올린 자료가 아니라 예시 건물이 3D로 나옵니다.</p></div>' : ''}<p class="note" id="esttime">${time}</p><button class="main wide" id="upgo"${usable() ? '' : ' disabled'}>${usable() ? (stand ? '시험 모델로 시작' : engine.real ? '시작' : '시안으로 시작') : p ? '파일을 먼저 바꿔 주세요' : '파일을 먼저 고르세요'}</button>`);
  }
  function setOpt(t) { if (t.id === 'o-fps' || t.id === 'o-side') A.opt[t.id.slice(2)] = +t.value; else if (['preset', 'pace', 'refine', 'compare', 'mesh'].includes(t.name)) A.opt[t.name] = t.type === 'checkbox' ? t.checked : t.value; try { localStorage.setItem('live-opt2', JSON.stringify(A.opt)); } catch { /* fine */ } }
  $('opts').addEventListener('submit', (e) => e.preventDefault());
  $('opts').addEventListener('change', (e) => { const t = e.target, find = t.id ? `#${t.id}` : `#opts [name="${t.name}"]${t.type === 'radio' ? `[value="${t.value}"]` : ''}`; setOpt(t); drawUpload(); const f = document.querySelector(find); if (f) f.focus(); });
  $('capopts').addEventListener('change', (e) => setOpt(e.target));
  $('opts').addEventListener('click', (e) => { if (e.target.id !== 'upgo') return; const p = A.pick, k = A.kind; withServer(`${KIND[k]} ${p.name}`, () => startRun({ name: p.name.replace(/\.[^.]+$/, ''), kind: k, seconds: Math.min(p.seconds || (p.n || 60) / 2, longest()), files: p.list, source: madeOf(p.list, k), geo: p.geo })); });
  // the pictures already taken out of these very files, if they are what a new run needs: then the same bytes go out again
  function madeOf(files, kind) { if (!engine.real || !files) return undefined; const v = [...SRC.values()].find((x) => x.files === files && x.source && x.source.done && !x.source.error); if (!v) return undefined; const a = v.source.o, b = engine.plan(kind, chosen(kind).pace, { fps: A.opt.fps, side: A.opt.side }); return a.side === b.side && (kind === 'photos' ? a.step === b.step && a.most === b.most : a.fps === b.fps && (a.first_s === b.first_s || v.source.length < Math.min(a.first_s, b.first_s) - 1)) ? v.source : undefined; }

  // ---------------------------------------------------------------- one run
  function startRun({ name, kind, seconds, sample, files, source, cam, geo }) {
    const id = `r${Date.now()}`; for (const v of SRC.values()) if (v.source !== source) v.source = null; // the pictures of one file at a time; the file itself stays with the page
    if (files) SRC.set(id, { name, kind, seconds, files, source: null, geo }); const found = { where: (geo && geo.where) || null, shot: kind === 'camera' ? { t: Date.now(), src: 'camera' } : (geo && geo.shot) || null }; if (kind === 'camera') watch = $('c-place').checked ? new Geo.Watch() : null;
    if (engine.real) {
      const capture = cam ? { fps: +$('c-fps').value, side: +$('c-side').value, gps: $('c-gps').checked } : { fps: A.opt.fps, side: A.opt.side };
      const w = chosen(kind), r = A.run = { id, at: Date.now(), name, kind, ...found, real: true, opts: { kind, pace: w.pace, ...w.options, ...capture }, price: engine.server.info ? engine.server.info.price_per_h : null, events: [], status: [], live: true, phase: kind === 'camera' ? 'connect' : 'extract', final: null, conn: 'connecting', stopped: kind !== 'camera', done: 0, server: null };
      r.job = engine.start({ kind, files, source, capture, pace: w.pace, options: w.options, video: $('video'), ...cam }); if (files) SRC.get(id).source = r.job.src; A.follow = true; shown = null; chip(); if (kind !== 'camera') go('result'); return;
    }
    const w = chosen(kind), o = { ...w.options, pace: sample ? 'real' : w.pace, kind, seconds: Math.max(6, Math.min(40, seconds)) };
    A.run = { id, at: Date.now(), name, kind: sample ? 'sample' : kind, ...found, opts: o, shortened: seconds > 40, events: [], status: [], live: true, phase: 'upload', final: null, spent0: engine.server.spent, conn: 'ok', stopped: kind !== 'camera', done: 0 };
    A.run.kind = kind === 'camera' ? 'camera' : A.run.kind; engine.start(o); A.follow = true; shown = null; chip(); if (kind !== 'camera') go('result');
  }
  const headOf = (e) => e.head || (e.head = e.buf ? unpack(e.buf)[0] : null);
  const drawnNow = (ev) => { const p = document.hidden ? null : A.screen === 'capture' ? capPlayer : A.screen === 'result' ? player : null, r = A.run; if (!p || !r || p.events !== r.events) return false; const k = r.events.indexOf(ev); return k >= 0 && k < p.i; };
  function heard(type, d) {
    const r = A.run;
    if (type === 'server') { gpuFor(); chip(); if (A.screen === 'home') drawServer(); if (engine.real) { const k = JSON.stringify([engine.choices, d.standIn, d.v]); if (k !== A.offer) { A.offer = k; if (A.screen === 'upload') drawUpload(); if (A.screen === 'capture') drawCapture(); } return; } if (d.state === 'on') { A.warned = false; if (A.pending) { const p = A.pending; A.pending = null; p.fn(); } else if (d.since < 60 && A.screen !== 'home') toast('서버가 켜졌습니다'); } if (d.state === 'failed') { A.pending = null; if (A.screen !== 'home') toast('서버를 켜지 못했습니다. 시작 화면에서 다시 켜 보세요'); } }
    else if (type === 'tick') { if (gpu && !(r && r.live)) { if (engine.linked ? !['on', 'unknown'].includes(gpu.state) : gpu.state === 'on' && want) return gpuHeard(); if (A.screen === 'home') drawGpu(); } if (engine.real) { if (r && r.live) drawLive(); chip(); if (A.screen === 'home') tickServer(); const l = engine.left; if (l != null && l > 0 && l < 120 && !A.warned && d.state !== 'off') { A.warned = true; if (A.screen !== 'home') toast('서버가 2분 안에 꺼집니다'); } if (l > 120) A.warned = false; return; } const k = Math.floor(d.left); if (k !== A.lastSec) { A.lastSec = k; chip(); if (d.state === 'on' && d.left < 120 && !A.warned && !A.pending) { A.warned = true; if (A.screen !== 'home') toast('서버가 2분 안에 꺼집니다. 시작 화면에서 늘릴 수 있습니다'); } } if (A.screen === 'home') tickServer(); }
    else if (type === 'autooff') toast('정한 시간이 지나 서버를 껐습니다');
    else if (!r) return;
    else if (type === 'phase') { r.phase = d.phase; r.done = 0; if (A.screen === 'result') drawRun(); }
    else if (type === 'progress') { r.done = d.done; r.n = d.n; r.of = d.of; if (A.screen === 'result') drawSteps(); }
    else if (type === 'conn') { r.conn = d.state; r.connWhy = d.message; if (d.welcome) { r.server = d.welcome; Object.assign(r.opts, { pace: d.welcome.pace }, d.welcome.options ? { preset: d.welcome.options.preset, refine: d.welcome.options.refine, compare: d.welcome.options.compare, ...(d.welcome.options.mesh && meshes(engine.choices) ? { mesh: d.welcome.options.mesh } : {}) } : {}); if (d.state === 'ok') chip(); } if (d.state === 'gone') endRun('연결이 끊어진 채 돌아오지 않아 여기까지의 결과만 남겼습니다'); else { if (d.state === 'back') { toast('다시 연결됐습니다'); r.conn = 'ok'; } drawLive(); } }
    else if (type === 'cancelled') endRun(d.message ? `${d.message}` : d.why === 'server' ? '서버가 꺼져 여기까지의 결과만 남겼습니다' : '그만두어 여기까지의 결과만 남겼습니다');
    else if (type === 'message') { r.events.push(engine.real ? d : d.msg ? { t: d.t, msg: d.msg } : { t: d.t, buf: d.buf }); if (d.msg && d.msg.type === 'final') { r.final = d.msg; return endRun(d.msg.error); } if (d.msg) r.status.push(d); drawLive(); }
  }
  let watch = null; const spot = () => { if (!watch) return; const r = A.run, w = watch.stop(); if (r && w) r.where = w; else if (r) r.nowhere = watch.why || '위치를 아직 찾지 못했습니다'; watch = null; }; // the phone's places while filming: one of them goes into the run, the rest is forgotten
  async function endRun(why) {
    const r = A.run; if (!r || !r.live) return; r.live = false; spot(); r.why = why || ''; r.cost = r.real ? (r.price == null ? null : r.price * (Date.now() - r.at) / 3.6e6) : engine.server.spent - r.spent0; if (r.real) { const j = r.job; r.taken = Array.from(j.taken, (t) => (t - j.t0) / 1000); r.slips = j.src && !isMax(r) ? Array.from(j.slips, (t) => t / 1000) : null; r.wait = j.src ? j.waited : null; r.page = r.final ? r.final.page : j.page(); r.how = j.src ? { how: j.src.how, took_s: j.src.took, reused: j.reused, tried: j.src.tried, rate: j.src.rate, off: j.src.off, skipped: j.src.skipped, total: j.src.total } : null; r.short = j.short; if (!why && j.why) r.note = j.why; r.job = null; r.stopped = true; trim(r); } if (r.kind === 'camera') closeCamera(); chip();
    r.cut = !r.final || !!r.final.error; r.phase = 'done'; const files = r.final && !r.final.error && r.final.result; if (files) r.bundle = { state: 'getting', p: 0, until: Date.now() + 1000 * (files.expires_s || 0) }; const has = r.events.some((e) => e.buf);
    // said first, then saved: writing can take seconds, and until then the page would say that it is still working
    A.follow = false; if (A.screen === 'capture' || A.screen === 'result') { shown = null; go('result'); } else toast('시험이 끝났습니다. 결과 화면에서 볼 수 있습니다');
    if (has) { saving(r.id, '기록을 이 기기에 저장하는 중입니다'); try { r.saved = await Store.put(record(r)); } finally { if (!files) saving(r.id, null); } if (!r.saved) toast(Store.why === 'full' ? '저장 공간이 가득 차 이 기록을 저장하지 못했습니다. 창을 닫기 전에 내려받으세요' : '이 브라우저는 저장을 막아 두어, 창을 닫으면 기록이 사라집니다'); } if (here(r)) { A.run.saved = r.saved; if (A.screen === 'result') drawDownloads(); } if (files) getFiles(r);
  }
  const here = (r) => A.run && A.run.id === r.id && !A.run.live; // the same run, perhaps opened again from the records
  // closed before the files are here, the record would have none: said on every screen, and the browser asks where it can (not on an iPhone)
  const ask = (e) => { e.preventDefault(); e.returnValue = ''; }, writing = new Map(); let asking = false; // run id -> what is being written. Also asked while something is only in memory
  function guard() { const on = writing.size > 0 || Store.loose() > 0; if (on !== asking) { asking = on; (on ? addEventListener : removeEventListener)('beforeunload', ask); } const t = [...writing.values()].pop(); $('saving').hidden = !t; if (t) $('saving').textContent = `${t}. 끝날 때까지 이 창을 닫지 마세요`; }
  const saving = (id, t) => { if (t) writing.set(id, t); else writing.delete(id); guard(); };
  let busyFiles = null; // the run whose files are on their way
  async function getFiles(r) { // the server keeps its result files for some minutes only: fetched at once, kept on this device
    const show = (b) => { r.bundle = b; busyFiles = b.state === 'getting' ? r.id : null; saving(r.id, b.state === 'getting' ? `결과 파일을 이 기기에 저장하는 중입니다 (${Math.round(100 * b.p)}%)` : null); if (here(r)) { A.run.bundle = b; if (A.screen === 'result') drawDownloads(); } }, until = r.bundle.until; show({ state: 'getting', p: 0, until }); r.model = undefined;
    try { const res = r.final.result, names = new Set(res.files.map((f) => f.name)), twice = new Set(['map_shown.ply', 'model.stl', ...(names.has('model_obj.zip') && window.DecompressionStream ? TRIO('model') : [])]), files = await engine.take({ ...res, files: res.files.filter((f) => !twice.has(f.name)) }, /* what this page makes itself or finds in the ZIP is not sent twice */ (p) => show({ state: 'getting', p, until })); const kept = await Store.putFiles(r.id, files); show({ state: 'have', files, kept }); if (!kept && Store.why === 'full') toast('저장 공간이 가득 차 결과 파일을 저장하지 못했습니다. 창을 닫기 전에 내려받으세요'); } catch (e) { show({ state: 'failed', why: e.message, gone: !!e.gone || !r.final.result.id, until }); }
  }
  const record = (r) => ({ id: r.id, at: r.at, name: r.name, kind: r.kind, opts: r.opts, events: r.events.map((e) => (e.msg ? { t: e.t, msg: e.msg } : { t: e.t, buf: e.buf, ...(e.s == null ? {} : { s: e.s }) })), final: r.final, cost: r.cost, why: r.why, cut: r.cut, memo: r.memo || '', where: r.where || null, shot: r.shot || null, ...(r.nowhere ? { nowhere: r.nowhere } : {}), shortened: r.shortened, fake: !r.real, ...(r.real ? { real: true, server: r.server, taken: r.taken, slips: r.slips, wait: r.wait, page: r.page, how: r.how, short: r.short, note: r.note } : {}) });
  // after a reconnect the server sends the whole map again: a very long record drops what came before the last such point
  function trim(r) { const size = r.events.reduce((a, e) => a + (e.buf ? e.buf.byteLength : 0), 0); if (size < 60e6) return; let k = -1; r.events.forEach((e, i) => { if (e.buf && headOf(e).type === 'map' && headOf(e).reset) k = i; }); if (k > 0) r.events = r.events.filter((e, i) => i >= k || e.msg); }

  // ---------------------------------------------------------------- 3 capture
  let capView, capPlayer, fakeCam, stream = null, camGen = 0;
  function drawCapture() { const live = A.run && A.run.live && A.run.kind === 'camera' && !A.run.stopped; $('capintro').hidden = live; $('caplive').hidden = !live; drawMode(); if (!live) { paint($('capopts'), calcHtml('camera')); $('capgo').textContent = modeNow() === 'stand' ? '시험 모델로 촬영 시작' : '촬영 시작'; } }
  $('capgo').onclick = () => { $('capwarn').textContent = ''; if (!engine.real && engine.server.state === 'on' && !(A.run && A.run.live)) startCapture(); else if (engine.real) withServer('촬영', startReal); else withServer('촬영 화면 열기', () => { go('capture'); toast('서버가 켜졌습니다. 촬영을 시작하세요'); }); };
  async function startReal() { // tap -> camera -> server, with the same stamps as the phone page
    const gen = ++camGen, tap = performance.now(); $('capgo').disabled = true; $('capwarn').textContent = '';
    try {
      const c = await Frames.openCamera($('video')); if (gen !== camGen || A.screen !== 'capture') return c.off();
      stream = c.stream; stream.getVideoTracks()[0].onended = () => { if (A.run && A.run.live && !A.run.stopped) { const j = engine.job; stopCapture(); if (j) j.why = '카메라가 꺼져서 여기까지로 마쳤습니다'; } };
      if (!capView) { capView = new View($('capview'), { tint: true }); capPlayer = new Player(capView); } capPlayer.load([]); $('video').hidden = false; $('fakecam').hidden = true;
      startRun({ name: '촬영', kind: 'camera', cam: { tap, cam: performance.now() } }); drawCapture(); drawCapLive();
    } catch (e) { $('capwarn').textContent = e.message; } finally { $('capgo').disabled = false; }
  }
  async function startCapture() {
    const gen = ++camGen; $('capgo').disabled = true; let why = '';
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('none');
      const s = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } } });
      if (gen !== camGen || A.screen !== 'capture') { s.getTracks().forEach((t) => t.stop()); $('capgo').disabled = false; return; }
      stream = s; $('video').srcObject = s; await $('video').play().catch(() => {});
    } catch (e) { why = e.name === 'NotAllowedError' ? '카메라가 허용되지 않아 가짜 화면을 보여 줍니다' : e.message === 'none' || !window.isSecureContext ? '이렇게 연 파일에서는 카메라를 쓸 수 없어 가짜 화면을 보여 줍니다' : '카메라를 찾지 못해 가짜 화면을 보여 줍니다'; }
    $('capgo').disabled = false; startRun({ name: '촬영', kind: 'camera', seconds: 300 }); A.run.camNote = why;
    if (!capView) { capView = new View($('capview'), { tint: true }); capPlayer = new Player(capView); } capPlayer.load([]);
    $('video').hidden = !stream; $('fakecam').hidden = !!stream;
    if (!stream && !fakeCam) { fakeCam = new View($('fakecam'), { fixed: true }); const S = building(), c = fakeCam.cloud; c.n = S.n; c.pos = S.pos; c.col = new Uint8Array(4 * S.n).map((_, i) => (i % 4 === 3 ? 255 : S.col[3 * (i >> 2) + (i % 4)])); c.dirty = true; }
    drawCapture(); drawCapLive(); if (!stream) requestAnimationFrame(camLoop);
  }
  function camLoop() { const j = engine.job; if (!A.run || !A.run.live || A.run.stopped || stream || !j) return; fakeCam.eye = camera(Math.max(0, j.t)); fakeCam.draw(); requestAnimationFrame(camLoop); }
  function closeCamera() { camGen++; if (stream) stream.getTracks().forEach((t) => t.stop()); stream = null; $('video').srcObject = null; }
  function stopCapture() { const r = A.run; if (!r || r.stopped) return; r.stopped = true; r.name = `촬영 ${mmss(engine.job.t)}`; spot(); engine.stop(); closeCamera(); go('result'); }
  $('capstop').onclick = stopCapture;
  addEventListener('pagehide', closeCamera);
  const isMax = (r) => r.opts.pace === 'max' && r.opts.kind !== 'camera';
  // how fast so far: seconds of film per second (photos: photos per second), as long as pictures were still being taken in
  function speeds(r) { if (!isMax(r)) return []; const per = r.opts.kind === 'photos' ? 1 : 1 / (r.real ? r.opts.fps : 2), out = []; let was = 0; for (const e of r.events) if (e.msg && e.msg.type === 'status' && e.t > 0.5 && e.msg.taken > was) { was = e.msg.taken; out.push({ t: e.t, v: was * per / e.t }); } return out; }
  // the whole run: v = film (or photos) per second the person WAITED (pictures out of the film + sending + calculating), server = the calculating alone. null parts = not known
  function speedOf(r) {
    const i = (r.final && r.final.input) || {}, last = speeds(r).slice(-1)[0], took = i.wall_s || (last && last.t), n = i.wall_s ? (r.opts.kind === 'photos' ? r.final.n_frames : i.media_s) : last ? last.v * last.t : null; if (!took || n == null) return null;
    const j = r.live && engine.real ? engine.job : null, w = j && j.src ? j.waited : r.wait, extract = !r.real ? 6 : w ? w.extract_s : r.how && r.how.took_s != null ? r.how.took_s : null, total = !r.real ? 6 + took : w && w.total_s > 0 ? Math.max(w.total_s, took) : extract == null ? null : extract + took;
    return { v: total ? n / total : null, total, extract, rest: total == null || extract == null ? null : total - extract, server: n / took, took, reused: !!(w && w.reused), film: i.media_s, end: !!i.wall_s };
  }
  const speedText = (r, v) => (v == null ? '–' : r.opts.kind === 'photos' ? `${v.toFixed(1)}<small> 장/초</small>` : `${v.toFixed(v < 1 ? 2 : 1)}<small> 배</small>`);
  const slower = (r, v) => (r.opts.kind === 'photos' || v == null ? '' : v < 0.95 ? ', 실제보다 느림' : v > 1.05 ? ', 실제보다 빠름' : '');
  const partsText = (r, x) => (x.total == null ? '사진 뽑은 시간을 알 수 없음' : `${x.reused ? '뽑아 둔 사진을 다시 씀' : `${r.real ? '' : '올리기와 '}사진 ${r.opts.kind === 'photos' ? '읽기' : '뽑기'} ${x.extract.toFixed(1)}초`}, 전송과 계산 ${x.rest.toFixed(1)}초`);
  const lastOf = (r, t = Infinity) => { let s = null; for (const e of r.events) { if (e.t > t) break; if (e.msg && e.msg.type === 'status') s = e.msg; } return s; };
  const capAt = (r, f, rate = 1) => (!r.real ? f / 2 / rate : r.taken ? r.taken[f] : r.job && r.job.taken[f] != null ? (r.job.taken[f] - r.job.t0) / 1000 : null);
  const slipAt = (r, f) => { if (r.slips) return r.slips[f] || 0; const j = r.live && engine.real ? engine.job : null; return j && j.slips && j.slips[f] ? j.slips[f] / 1000 : 0; };
  // the browser could not take the pictures out in time. new: the wait is known for every picture and kept apart. old records (before 12-31): it is mixed into their delays, only its size is known
  function heldUp(r) { if (!r.real || r.kind === 'camera' || isMax(r)) return null; const w = r.live && engine.real && engine.job ? engine.job.waited : r.wait; if (w) return w.slip_s > 0.3 ? { s: w.slip_s, n: w.stalls } : null; const l = r.final && r.final.legs_ms && r.final.legs_ms.capture_to_send; return l && l.max > 1000 ? { s: l.max / 1000, mixed: true, server: r.final.server_ms } : null; }
  function delays(r) { if (r.real) { if (isMax(r)) return []; let seen = -1; const out = []; for (const e of r.events) { if (e.s == null || headOf(e).type !== 'map' || headOf(e).covers !== headOf(e).update) continue; const f = headOf(e).tracking.newest_frame, c = capAt(r, f); if (f > seen && c != null) { seen = f; out.push({ t: e.s, v: e.s - c, all: e.s - c + slipAt(r, f) }); } } return out; } // only what was really drawn
    const fps = 2, rate = r.opts.pace === 'max' && r.opts.kind !== 'camera' ? null : 1; if (!rate) return []; return r.events.filter((e) => e.buf && headOf(e).type === 'map').map((e) => ({ t: e.t, v: e.t - headOf(e).tracking.newest_frame / fps })); }
  const statsHtml = (a) => a.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
  function drawCapLive() {
    const r = A.run; if (A.screen !== 'capture' || !r || !engine.job) return; const t = engine.job.t, s = lastOf(r), d = delays(r).slice(-1)[0], c = capView.cloud;
    capPlayer.events = r.events; capPlayer.seek(t);
    $('camtag').textContent = `${stream ? '카메라' : '가짜 카메라'} ${mmss(t)} / 5:00`; $('camnote').textContent = r.camNote || ''; $('camnote').hidden = !r.camNote; $('maptag').textContent = c.n || c.provN ? `점 ${num(c.alive)}개${c.provN ? `, 노랑은 잠정 ${num(c.provN)}개` : ''}${c.refN ? `, 초록은 다듬은 곳 ${c.ref.size}군데` : ''}` : '첫 점을 기다리는 중입니다';
    const [text, cls] = stateText(r, s); $('capstate').textContent = text; $('capstate').className = `state ${cls}`;
    if (r.real) { const j = engine.job, p = j.page(), last = j.first[j.first.length - 1], lost = s ? s.lost + s.late + Object.values(s.rejected).reduce((a, b) => a + b, 0) : 0; if (r.server && r.server.stand_in) $('maptag').textContent = `시험 모델: 예시 건물 (찍은 장소가 아님). ${$('maptag').textContent}`; paint($('capstats'), statsHtml([['촬영→화면', sec(last)], ['전송 왕복', sec(p.rtt_ms)], ['보낸 사진', num(p.sent)], ['버린 사진', num(p.dropped + lost)]])); return; }
    paint($('capstats'), statsHtml([['촬영→화면', d ? sec(d.v * 1000) : '–'], ['전송 왕복', s ? sec(s.rtt_ms) : '–'], ['보낸 사진', num(s ? s.received : 0)], ['서버가 바쁜 정도', s ? s.load.toFixed(2) : '–']]));
  }
  const ENDED = { limit_time: '한 번에 처리할 수 있는 시간이 지나 마쳤습니다', limit_frames: '한 번에 처리할 수 있는 장수를 채워 마쳤습니다', limit_bytes: '한 번에 보낼 수 있는 양을 채워 마쳤습니다', limit_disk: '서버 저장 공간이 부족해 마쳤습니다', no_frames: '사진이 1분 동안 오지 않아 마쳤습니다', resume_timeout: '연결이 오래 끊겨 그때까지 받은 것으로 마쳤습니다', server: '서버가 꺼지면서 마쳤습니다' };
  function realState(r, s) {
    if (!r.live) { const f = r.final || {}, drop = (r.page || {}).dropped; if (r.cut) return [r.why || '중간에 끝났습니다', 'bad']; if (r.note && (!f.n_keyframes || (f.keyframes && f.keyframes.updates === 0))) return [`${r.note}. 3D가 나오기 전이라 결과가 없습니다`, 'warn']; if (!f.n_keyframes) return ['사진이 적어 3D를 만들지 못했습니다. 20초 넘는 영상으로 해 보세요', 'bad']; if (f.keyframes && f.keyframes.updates === 0) return ['3D가 나오기에는 자료가 짧습니다. 20초 넘는 영상으로 해 보세요', 'bad']; const t = r.note || ENDED[f.stopped_by] || (r.short ? '서버의 시간 제한까지만 보냈습니다' : '끝났습니다'); const h = heldUp(r); return [`${t}${drop ? `. 회선이 느려 사진 ${num(drop)}장을 건너뛰었습니다` : ''}${h ? '. 브라우저가 사진을 뽑는 속도가 느려 실제 속도를 맞추지 못했습니다' : ''}`, drop || h ? 'warn' : 'ok']; }
    if (r.phase === 'extract') { const v = engine.job && engine.job.src && r.kind !== 'photos' && r.n >= 6 ? engine.job.src.speed : null; return [r.of ? `${r.kind === 'photos' ? '사진을 읽는' : '영상에서 사진을 뽑는'} 중입니다 (${num(r.n || 0)} / ${num(r.of)}장)${v && v < 1 && !isMax(r) ? '. 브라우저가 사진을 뽑는 속도가 느려, 먼저 뽑아 둔 다음 보냅니다' : ''}` : '파일을 여는 중입니다', v && v < 1 && !isMax(r) ? 'warn' : 'ok']; }
    if (r.conn === 'lost') return ['연결이 끊겨 다시 잇는 중입니다. 30초 안에 이으면 그대로 이어집니다', 'warn']; if (r.conn === 'waiting') return [`${r.connWhy}. 자리가 나면 저절로 시작합니다`, 'warn'];
    if (r.conn === 'connecting' || r.phase === 'connect') return ['서버에 연결하는 중입니다', 'ok'];
    if (r.phase === 'accuracy') return ['실시간 결과를 한꺼번에 계산한 것과 비교하는 중입니다', 'ok']; if (r.phase === 'save') return ['결과를 정리하는 중입니다', 'ok'];
    if (r.phase === 'mesh') return ['3D 모델(OBJ, STL)을 만드는 중입니다', 'ok'];
    if (r.phase !== 'map') return [s && s.segments > s.refined ? `다듬는 중입니다 (${s.refined} / ${s.segments} 구간)` : '마지막 부분을 계산하는 중입니다', 'ok'];
    const j = engine.job, turned = j && j.rejected.size_changed; if (turned && turned !== r.turned) { r.turned = turned; return ['폰을 돌리면 이어 찍을 수 없습니다. 처음 방향으로 되돌리세요', 'warn']; }
    if (s && s.tracking === 'failed') return ['서버에서 3D 계산이 실패하고 있습니다', 'bad']; if (s && s.tracking === 'degraded') return [r.kind === 'camera' ? '정렬이 불안정합니다. 옆으로 조금 움직이세요' : '정렬이 불안정한 구간입니다', 'warn'];
    if (j && j.starved) return ['브라우저가 사진을 뽑는 속도가 느려 실제 속도를 못 맞추고 있습니다. 기다린 시간은 지연에서 따로 뺍니다', 'warn'];
    if (j && j.linkLate) return ['전송이 막혀 사진이 늦게 가고 있습니다', 'warn']; if (s && s.late_cause === 'link' && !isMax(r)) return ['늦게 도착한 사진을 따라잡는 중입니다', 'warn']; if (s && s.behind_s > 3 && !isMax(r)) return [`서버가 약 ${Math.round(s.behind_s)}초 밀리고 있습니다`, 'warn'];
    if (isMax(r)) return [`최대 속도로 계산하는 중입니다 (${num(r.n || 0)} / ${num(r.of || 0)}장)`, 'ok']; if (!s || s.tracking === 'waiting') return ['첫 점을 만드는 중입니다', 'ok']; return [r.kind === 'camera' ? '찍는 중입니다. 천천히 옆으로 움직이세요' : `실제 속도로 보내며 3D를 계산하는 중입니다 (${num(r.n || 0)} / ${num(r.of || 0)}장)`, 'ok'];
  }
  function stateText(r, s) {
    if (r.real) return realState(r, s);
    if (r.conn === 'lost') return ['연결이 끊겨 다시 잇는 중입니다. 30초 안에 이으면 그대로 이어집니다', 'warn'];
    if (!r.live) return r.cut ? [r.why || '중간에 끝났습니다', 'bad'] : ['끝났습니다', 'ok'];
    if (s && s.behind_s > 1) return [`서버가 약 ${s.behind_s.toFixed(0)}초 밀리고 있습니다`, 'warn'];
    if (r.phase === 'upload') return [`올리는 중 ${Math.round(100 * r.done)}%`, 'ok']; if (r.phase === 'extract') return ['영상에서 사진을 뽑는 중입니다', 'ok'];
    if (r.phase === 'refine') return [`다듬는 중입니다 (${s ? s.refined : 0} / ${s ? s.segments : 0} 구간)`, 'ok']; if (r.phase === 'save') return ['결과를 정리하는 중입니다', 'ok'];
    if (!s || s.tracking === 'waiting') return ['첫 점을 만드는 중입니다', 'ok']; return [r.kind === 'camera' && !r.stopped ? '찍는 중입니다. 천천히 옆으로 움직이세요' : '3D를 계산하는 중입니다', 'ok'];
  }
  function drawLive() { if (A.screen === 'capture') drawCapLive(); else if (A.screen === 'result') drawRun(); }

  // ---------------------------------------------------------------- 4 result
  let view, player, shown = null, T = null; // T: facts of the shown run that do not change with the time cursor
  function drawResult() { const r = A.run; $('resempty').hidden = !!r; $('resbody').hidden = !r; if (!r) return; if (!view) { view = new View($('view')); player = new Player(view); } drawRun(); }
  function drawRun() {
    const r = A.run; if (!r || $('result').hidden) return;
    const key = `${r.id}${r.live}`; if (shown !== key) { shown = key; player.load(r.events); view.setMesh(null); showModel(null); if (!r.live) { player.frame(); A.t = Infinity; } drawDownloads(); paint($('stats'), ''); }
    player.events = r.events; timeFacts(r);
    if (r.live && A.follow) A.t = engine.job ? Math.max(0, engine.job.t) : T.end;
    A.t = Math.min(A.t == null ? T.end : A.t, T.end); drawAt();
    $('resname').textContent = r.name; $('rescancel').hidden = !r.live; drawSteps();
    if (isMax(r)) { const ph = r.opts.kind === 'photos'; lineChart('chart1', T.speed, { top: 1, ref: ph ? 0 : 1, refText: '1 = 실제 속도', unit: ph ? '장/초' : '배', digits: 1, empty: '계산이 시작되면 그려집니다' }); paint($('cap1'), `서버의 처리 속도 <span>${ph ? '1초에 계산한 사진, 그때까지 평균' : '실제 속도의 몇 배, 그때까지 평균. 사진 뽑기는 빼고'}</span>`); }
    else { const held = heldUp(r), apart = held && !held.mixed; lineChart('chart1', T.delay, { top: 0, extra: apart, unit: '초', digits: 1, empty: '첫 점이 나오면 그려집니다' }); paint($('cap1'), `촬영에서 화면까지 <span>초, 갱신마다 가장 새 사진${apart ? '. 파랑: 브라우저 대기를 뺀 값, 주황 점선: 더한 값' : ''}</span>`); }
    lineChart('chart2', T.load, { top: 1.2, ref: 1, refText: '1을 넘으면 밀림', unit: '', digits: 2, empty: '계산이 시작되면 그려집니다' }); paint($('cap2'), `서버가 바쁜 정도 <span>${isMax(r) ? '실제 속도로 찍었다면. ' : ''}1 = 쉴 틈 없음</span>`);
    cursor('chart1', A.t); cursor('chart2', A.t); if ($('numbers').open || !r.live) drawNumbers();
  }
  function timeFacts(r) { // for every photo that became a keyframe: when provisional, confirmed, refined
    const kf = new Map(), rate = r.real ? 1 : r.opts.pace === 'max' && r.opts.kind !== 'camera' ? 0.9 / window.LiveFake.PRESETS[r.opts.preset].load : 1; let nf = -1;
    for (const e of r.events) { const h = headOf(e); if (!h) continue;
      if (h.type === 'preview') for (const [f] of h.frames) { const k = kf.get(f) || {}; if (k.p == null) k.p = e.t; kf.set(f, k); }
      if (h.type === 'map') { for (const c of h.cams) { const k = kf.get(c[0]) || {}; k.c = e.t; kf.set(c[0], k); } nf = Math.max(nf, h.tracking.newest_frame); }
      if (h.type === 'refined') for (const [f, k] of kf) if (f >= h.frame_range[0] && f <= h.frame_range[1]) k.r = e.t; }
    const last = r.events.length ? r.events[r.events.length - 1].t : 0, now = r.live && engine.job ? Math.max(0, engine.job.t) : last;
    T = { rate, kf, end: Math.max(now, 0.1), delay: delays(r), speed: speeds(r), load: r.events.filter((e) => e.msg && e.msg.type === 'status' && e.msg.load > 0).map((e) => ({ t: e.t, v: e.msg.load })), film: (nf + 1) / 2 / rate };
  }
  const noteHtml = (r) => { const m = modeOf(r), it = r.kind === 'camera' ? '찍은 장소' : '올린 자료'; return { draft: r.kind === 'sample' ? '<b>시안의 예시 건물입니다.</b> 3D와 수치는 모두 지어낸 것입니다.' : `<b>시안이라 ${r.kind === 'camera' ? '찍은 화면' : '올린 파일'}은 처리하지 않았습니다.</b> 아래 3D는 예시 건물이고 수치도 지어낸 것입니다. 진짜 3D는 진짜 서버에 연결한 뒤부터 나옵니다.`, stand: `<b>시험용 모델 서버의 결과입니다. 아래 3D는 ${it}가 아니라 예시 건물입니다.</b> 사진 전송과 걸린 시간만 진짜입니다.`, real: `<b>진짜 서버의 결과입니다.</b> 아래 3D는 ${it}로 만든 것입니다.`, unknown: '' }[m]; };
  function drawAt() { // everything that follows the time cursor
    const r = A.run, t = A.t; player.seek(t, !r.live); { const txt = noteHtml(r), mn = $('mocknote'); mn.hidden = !txt; mn.dataset.mode = modeOf(r); if (mn.dataset.h !== txt) { paint(mn, txt); mn.dataset.h = txt; } } if (!r.live && !view.center) player.frame(); const c = view.cloud, any = c.n || c.provN;
    $('viewhint').hidden = !!any; if (!any) $('viewhint').textContent = r.live ? (r.real && r.phase === 'extract' ? '사진을 뽑고 있습니다. 조금 뒤 첫 점이 나옵니다' : '첫 점을 기다리는 중입니다') : r.events.some((e) => e.buf) ? '이 시각에는 아직 점이 없습니다' : '점이 만들어지기 전에 끝났습니다';
    const lay = [['prov', '잠정', c.provN, '<circle cx="6" cy="8" r="4.5" fill="#f0b23e"/>'], ['map', '확정', c.alive, '<path d="M2 4h8v8H2z" fill="#cfd8d6"/>'], ['ref', '다듬음', c.refN, '<path d="M6 1.5l5 6-5 6-5-6z" fill="#2fb67c"/>']];
    if ($('layers').children.length !== 3) paint($('layers'), lay.map(([k]) => `<button data-l="${k}"></button>`).join(''));
    lay.forEach(([k, n, v, ic], i) => { const b = $('layers').children[i], html = `<svg viewBox="0 0 12 15" aria-hidden="true">${ic}</svg>${n}<b>${num(v)}개</b>`; if (b.dataset.h !== html) { paint(b, html); b.dataset.h = html; } b.setAttribute('aria-pressed', view.show[k]); });
    const s = lastOf(r, t), max = isMax(r), sp = max ? speedOf(r) : null, now = max ? T.speed.filter((x) => x.t <= t).slice(-1)[0] : null, d = T.delay.filter((x) => x.t <= t).slice(-1)[0], past = T.delay.filter((x) => x.t <= t).map((x) => x.v).sort((a, b) => a - b), med = past[past.length >> 1], held = max ? null : heldUp(r), ph = r.opts.kind === 'photos';
    const busy = [max ? '바쁜 정도 (실제 속도였다면)' : '서버가 바쁜 정도', s ? (s.load || (T.load.filter((x) => x.t <= t).slice(-1)[0] || { v: 0 }).v).toFixed(2) : '–'], got = [r.real ? '서버가 받은 사진' : '쓴 사진', `${num(s ? s.received : 0)}<small> 장</small>`], srv = r.live ? now && now.v : sp && sp.server;
    paint($('stats'), statsHtml(max ? [[`${ph ? '1초에 처리한 사진' : '처리 속도 (실제의 몇 배)'}, 기다린 전체 시간 기준${sp ? slower(r, sp.v) : ''}`, speedText(r, sp && sp.v)], [sp ? `${r.live ? '지금까지 ' : ''}기다린 시간: ${partsText(r, sp)}` : '기다린 시간', sp && sp.total != null ? `${sp.total.toFixed(1)}<small> 초</small>` : '–'], [`서버 계산만${sp ? ` (${sp.took.toFixed(1)}초)` : ''}`, speedText(r, srv)], got]
      : [[`촬영→화면, 이 시각까지 중앙값${held ? (held.mixed ? ' (브라우저 대기가 섞임)' : ' (브라우저 대기 뺌)') : ''}`, med == null ? '–' : sec(med * 1000)], [held && !held.mixed ? '가장 최근, 브라우저 대기를 더하면' : '촬영→화면, 가장 최근', d ? sec((held && !held.mixed ? d.all : d.v) * 1000) : '–'], busy, got]));
    { const w = $('waitnote'), html = !held ? '' : held.mixed ? `<b>이 지연은 서버가 느린 것이 아닙니다.</b> 브라우저가 영상에서 사진을 뽑느라 기다린 시간(최대 ${held.s.toFixed(0)}초)이 섞여 있습니다.${held.server && held.server.median ? ` 서버가 쓴 시간은 ${(held.server.median / 1000).toFixed(2)}초(중앙값)입니다.` : ''}` : `브라우저가 사진을 뽑는 속도가 느려 실제 속도를 못 맞췄습니다. 영상을 ${held.n}번, 모두 ${held.s.toFixed(1)}초 멈춰 기다렸고, 그 시간은 지연에서 뺐습니다.`; w.hidden = !html; if (w.dataset.h !== html) { paint(w, html); w.dataset.h = html; } }
    const [text, cls] = stateText(r, s); const full = !r.live && !r.cut && r.shortened ? '끝났습니다. 시안이라 앞 40초만 흉내 냈습니다' : text; if ($('resstate').textContent !== full) $('resstate').textContent = full; $('resstate').className = `state ${cls}`;
    $('clock').textContent = `${mmss(t)} / ${mmss(T.end)}`; $('seek').max = T.end; $('seek').value = t; $('seek').setAttribute('aria-valuetext', `${Math.round(t)}초`);
    paint($('play'), A.playing ? '<svg viewBox="0 0 20 20"><path d="M4 3h4v14H4zM12 3h4v14h-4z"/></svg>' : '<svg viewBox="0 0 20 20"><path d="M5 2l12 8-12 8z"/></svg>'); $('play').setAttribute('aria-label', A.playing ? '멈춤' : '재생'); $('play').disabled = r.live;
    drawStrip(t); cursor('chart1', t); cursor('chart2', t);
  }
  // the time band: one column per photo, at the time it was taken; height AND colour say how far it has come at the cursor
  function drawStrip(t) {
    const w = $('strip').clientWidth || 300, x = (v) => (v / T.end) * w, ks = [...T.kf].sort((a, b) => a[0] - b[0]); let g = `<rect x="0" y="31" width="${w}" height="1" fill="#52656b"/>`;
    ks.forEach(([f, k], i) => { const a = capAt(A.run, f, T.rate), b = (ks[i + 1] && capAt(A.run, ks[i + 1][0], T.rate)) || Math.min(T.end, a + 0.5 / T.rate); if (a == null || a > t) return; const st = k.r <= t ? ['#2fb67c', 32] : k.c <= t ? ['#cfd8d6', 21] : k.p <= t ? ['#f0b23e', 11] : ['#52656b', 4], ww = Math.max(1, x(b) - x(a) - (x(b) - x(a) > 4 ? 1 : 0)); g += `<rect x="${x(a).toFixed(1)}" y="${32 - st[1]}" width="${ww.toFixed(1)}" height="${st[1]}" fill="${st[0]}"/>`; });
    const c = Math.max(6, Math.min(w - 6, x(t))); paint($('stripsvg'), `${g}<path d="M${c} 0v32" stroke="#fff" stroke-width="2"/><circle cx="${c}" cy="38" r="7" fill="#fff"/>`); $('stripsvg').setAttribute('style', 'overflow:visible');
  }
  const seekTo = (t) => { A.follow = A.run.live && t >= T.end - 0.4; A.t = t; drawAt(); };
  $('seek').oninput = () => { pause(); seekTo(+$('seek').value); };
  let raf = 0; function pause() { A.playing = false; cancelAnimationFrame(raf); }
  $('play').onclick = () => { if (A.playing) { pause(); return drawAt(); } if (A.t >= T.end - 0.1) A.t = 0; A.playing = true; let p = performance.now(); const f = (n) => { if (!A.playing) return; A.t = Math.min(T.end, A.t + (n - p) / 1000 * 4); p = n; if (A.t >= T.end) A.playing = false; drawAt(); if (A.playing) raf = requestAnimationFrame(f); }; raf = requestAnimationFrame(f); drawAt(); }; // four times faster than it happened
  $('layers').onclick = (e) => { const b = e.target.closest('[data-l]'); if (b) { view.show[b.dataset.l] = !view.show[b.dataset.l]; view.request(); drawAt(); } };
  document.querySelector('.zoom').onclick = (e) => { const z = e.target.dataset.z; if (z) z === 'home' ? view.home() : view.turn(0, 0, +z); };
  $('solid').onclick = () => { view.show.solid = !view.show.solid; $('solid').setAttribute('aria-pressed', view.show.solid); $('solid').textContent = view.show.solid ? '사진 색으로 보기' : '상태 색으로 보기'; view.request(); };
  $('rescancel').onclick = () => { // two different ends: "stop" still brings the numbers and the files, "cancel" throws the rest away
    const j = engine.job; if (!j) return; const going = engine.real ? j.running && !j.stopped : j.t >= 0 && !j.ended && j.t < j.sim.span, max = A.run.opts.pace === 'max';
    dialog(`<h2>시험을 그만둘까요?</h2>${going ? `<button class="main pick" data-act="end">여기까지만 하고 끝내기<small>더 보내지 않고, 이미 보낸 사진까지 계산해 마무리합니다. 끝 수치와 내려받을 결과가 남습니다.${max ? ' 보내 둔 사진이 있어 조금 걸립니다.' : ''}</small></button>` : ''}<button class="stop pick" data-act="y">바로 그만두기<small>${engine.modern ? '서버가 남은 계산을 버리고 곧 다음 시험을 받습니다.' : '이 서버는 하던 계산을 마저 해야 다음 시험을 받습니다.'} 화면에 나온 3D만 남고, 끝 수치와 결과 파일은 없습니다.</small></button><button class="plain wide" data-act="n">계속하기</button>`, { end: () => engine.stop('여기까지만 하고 끝냈습니다'), y: () => engine.cancel('user') });
  };
  addEventListener('resize', () => { if (A.screen === 'result' && A.run) drawRun(); });
  function drawSteps() {
    if (A.run.real) {
      const r = A.run, use = r.kind === 'camera' ? ['map', 'refine', 'save'] : ['extract', 'map', 'refine', 'save'], N = { extract: r.kind === 'photos' ? '사진 읽기' : '사진 뽑기', map: '보내며 3D 계산', refine: '남은 계산', save: '마무리' }, at = use.indexOf({ connect: 'map', accuracy: 'save', mesh: 'save' }[r.phase] || r.phase), s = lastOf(r), done = r.phase === 'refine' ? (s && s.segments ? s.refined / s.segments : 0) : r.done || 0;
      $('steps').hidden = !r.live; if (!r.live) return; paint($('steps'), use.map((k, i) => `<li class="${i < at ? 'did' : i === at ? 'now' : ''}"><i style="${i === at ? `width:${Math.round(100 * done)}%` : ''}"></i>${N[k]}</li>`).join(''));
      if (r.phase === 'extract' || r.phase === 'map') { const [x, c] = stateText(r, s); if ($('resstate').textContent !== x) $('resstate').textContent = x; $('resstate').className = `state ${c}`; } return;
    }
    const r = A.run, all = r.kind === 'camera' ? ['map', 'refine', 'save'] : ['upload', 'extract', 'map', 'refine', 'save'], N = { upload: '올리기', extract: r.kind === 'photos' ? '사진 정리' : '사진 뽑기', map: '3D 계산', refine: '다듬기', save: '정리' }, use = all.filter((k) => k !== 'refine' || r.opts.refine), at = use.indexOf(r.phase);
    $('steps').hidden = !r.live; if (!r.live) return;
    const j = engine.job, done = r.phase === 'map' && r.opts.kind !== 'camera' && j ? Math.min(1, j.t / j.sim.span) : r.phase === 'refine' ? (lastOf(r) || { refined: 0 }).refined / Math.max(1, (lastOf(r) || { segments: 1 }).segments) : r.done || 0;
    paint($('steps'), use.map((k, i) => `<li class="${i < at ? 'did' : i === at ? 'now' : ''}"><i style="${i === at ? `width:${Math.round(100 * done)}%` : ''}"></i>${N[k]}</li>`).join(''));
    if (r.phase === 'upload' || r.phase === 'extract') { const [x] = stateText(r); if ($('resstate').textContent !== x) $('resstate').textContent = x; }
  }
  const charts = {};
  function lineChart(id, pts, o) {
    const el = $(id), w = el.clientWidth || 340, h = el.clientHeight || 120, L = 30, R = 10, B = 20, Tp = 8, hi = Math.max(o.top, ...pts.map((p) => (o.extra ? p.all : p.v))) * 1.12 || 1, x = (t) => L + (t / T.end) * (w - L - R), y = (v) => h - B - (v / hi) * (h - B - Tp);
    if (!pts.length) { paint(el, `<p class="note">${o.empty}</p>`); delete charts[id]; return; }
    const step = [0.2, 0.5, 1, 2, 5, 10, 20].find((s) => hi / s <= 4) || 50, xs = [5, 10, 15, 30, 60, 120].find((s) => T.end / s <= 6) || 300; let g = '';
    for (let v = 0; v <= hi; v += step) g += `<path d="M${L} ${y(v)}H${w - R}" stroke="#2f3c41"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${+v.toFixed(1)}</text>`;
    for (let t = 0; t <= T.end; t += xs) g += `<text x="${x(t)}" y="${h - 4}" text-anchor="middle">${mmss(t)}</text>`;
    if (o.ref) g += `<path d="M${L} ${y(o.ref)}H${w - R}" stroke="#f0b23e" stroke-dasharray="5 4"/><text x="${w - R}" y="${y(o.ref) - 5}" text-anchor="end">${o.refText}</text>`;
    if (o.extra) g += `<path d="M${pts.map((p) => `${x(p.t).toFixed(1)} ${y(p.all).toFixed(1)}`).join('L')}" fill="none" stroke="#f0b23e" stroke-width="2" stroke-dasharray="4 4"/>`;
    paint(el, `<svg role="img" aria-label="${$(id === 'chart1' ? 'cap1' : 'cap2').textContent}">${g}<path d="M${pts.map((p) => `${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join('L')}" fill="none" stroke="#3a9fd0" stroke-width="2" stroke-linejoin="round"/><g class="cur"></g></svg><div class="tip" hidden></div>`);
    charts[id] = { pts, x, y, w, h, L, R, B, o };
    const at = (e) => Math.max(0, Math.min(T.end, (e.clientX - el.getBoundingClientRect().left - L) / (w - L - R) * T.end));
    el.onpointermove = (e) => { const t = at(e), p = pts.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a)), tip = el.querySelector('.tip'); if (!tip) return; tip.hidden = false; tip.textContent = `${mmss(p.t)}에 ${p.v.toFixed(o.digits)}${o.unit}${o.extra ? `, 더하면 ${p.all.toFixed(o.digits)}${o.unit}` : ''}`; tip.style.left = `${Math.min(w - tip.offsetWidth, Math.max(0, x(p.t) - tip.offsetWidth / 2))}px`; };
    el.onpointerleave = () => { const tip = el.querySelector('.tip'); if (tip) tip.hidden = true; }; el.onclick = (e) => { pause(); seekTo(at(e)); };
  }
  function cursor(id, t) { const c = charts[id], g = document.querySelector(`#${id} .cur`); if (!c || !g) return; const p = c.pts.filter((q) => q.t <= t).slice(-1)[0]; paint(g, `<path d="M${c.x(t)} 8V${c.h - c.B}" stroke="#fff" stroke-opacity=".6"/>${p ? `<circle cx="${c.x(p.t)}" cy="${c.y(p.v)}" r="5" fill="#3a9fd0" stroke="#0f1416" stroke-width="2"/>` : ''}`); }
  const settingsText = (w) => (w ? `${(PRESET[w.preset] || [esc(w.preset || '설정 모름')])[0]}, 다듬기 ${w.t2 ? '켬' : '끔'}, 비교 ${w.accuracy ? '켬' : '끔'}` : UNKNOWN);
  const serverText = (w) => `${w.settings ? settingsText(w.settings) : (PRESET[w.preset] || [esc(w.preset || '설정 모름')])[0]} (사진 ${esc(w.window)}장씩 묶어, 새 사진 ${esc(w.stride)}장마다 계산)`;
  const speedRows = (r, x) => { const s1 = (v) => (v == null ? '–' : `${v.toFixed(1)}<small> 초</small>`), k = x || {}; return [['처리 속도', `${r.opts.kind === 'photos' ? '1초에 처리한 사진' : '영상 길이 ÷ 기다린 전체 시간. 1보다 크면 실제보다 빠름'}`, speedText(r, k.v), null], ['기다린 전체 시간', '시작을 누른 때부터 마지막 지도까지. 다른 시험을 기다린 시간, 다듬기, 비교는 빼고', s1(k.total), k.total == null ? null : k.total, 1], ['그중 사진 뽑기', `이 브라우저가 쓴 시간${k.reused ? '. 앞에서 뽑아 둔 사진을 다시 씀' : ''}`, s1(k.extract), k.extract == null ? null : k.extract, 1], ['서버 계산만의 속도', '영상 길이 ÷ 서버가 받아 계산한 시간. 사진 뽑기는 빼고'.replace('영상 길이', r.opts.kind === 'photos' ? '사진 수' : '영상 길이'), speedText(r, k.server), null], ['계산에 걸린 시간', '첫 사진이 서버에 닿은 때부터 마지막 지도까지', s1(k.took), k.took == null ? null : k.took, 1]]; };
  const WAY = { codec: '바로 풀기(WebCodecs)', play: '빨리 재생하며 잡기', seek: '한 장씩 찾아가기' };
  function realFacts(r) { // same names as facts() where the meaning is the same: the comparison joins them by name
    const f = r.final || {}, p = r.page || {}, ln = f.lane || {}, t2 = f.t2, ac = f.accuracy, tr = ac && ac.trajectory, L = f.legs_ms || {}, first = (f.first_points || {}).session, s = lastOf(r) || {}, last = r.events.filter((e) => e.buf && headOf(e).type === 'map').slice(-1)[0], ms = (v) => (v == null ? '–' : sec(v)), leg = (k) => (L[k] ? L[k].median : null), film = r.kind !== 'camera', max = isMax(r), sp = max ? speedOf(r) : null, held = heldUp(r), all = held && !held.mixed ? delays(r).map((x) => x.all).sort((a, b) => a - b) : [], n = (v) => (v == null ? '–' : v), row = (a, b, v) => [a, b, ms(v), v == null ? null : v, 1];
    return [...(max ? [...speedRows(r, sp)] : [row('촬영에서 화면까지', film ? `영상이 실제 속도로 흐른다고 보고 잼. 갱신마다 가장 새 사진, 중앙값${held ? (held.mixed ? '. 브라우저 대기가 섞여 있음' : '. 브라우저 대기는 뺌') : ''}` : '중앙값, 갱신마다 가장 새 사진', f.total_newest_frame_ms && f.total_newest_frame_ms.median), row('새 사진의 첫 점까지', '잠정 점 포함, 중앙값', p.first_ms), row('모든 사진의 촬영에서 화면까지', '모이기를 기다린 시간 포함, 중앙값', f.total_ms && f.total_ms.median),
      ...(all.length ? [row('촬영에서 화면까지, 브라우저 대기를 더하면', `중앙값. 가장 클 때 ${all[all.length - 1].toFixed(1)}초`, all[all.length >> 1] * 1000)] : []), ...(film && r.final ? [row('브라우저 대기', held ? '사진을 제때 뽑지 못해 영상을 멈추고 기다린 시간, 모두 더해' : '사진을 제때 뽑아 기다리지 않음', held ? held.s * 1000 : 0)] : []),
      ...(first ? [row('시작에서 첫 점까지', `사진 ${first.n_keyframes}장으로`, first.total_ms)] : []), ]), row('전송 왕복', '중앙값', p.rtt_median_ms), ...(max ? [] : [row('올라가는 길', '모든 사진, 중앙값', leg('uplink')), row('서버에서 차례를 기다림', '모든 사진, 중앙값', leg('server_wait')), row('서버 계산', '모든 사진, 중앙값', leg('server_process')), row('내려오는 길', '모든 사진, 중앙값', leg('downlink'))]),
      ['서버가 바쁜 정도', max ? '실제 속도로 찍었다면. 1을 넘으면 밀림' : '1을 넘으면 밀림', ln.load == null ? '–' : ln.load.toFixed(2), n(ln.load) === '–' ? null : ln.load, 1], ['건너뛴 계산', '', f.lane ? `${ln.skipped_windows || 0}번` : '–', f.lane ? ln.skipped_windows || 0 : null, 1], ['보낸 사진', p.dropped ? `회선이 느려 건너뛴 것 ${p.dropped}장` : '건너뛴 것 없음', `${num(p.sent || 0)}장`, null], ['받은 사진', ln.dropped_late_frames ? `너무 늦어 쓰지 않은 것 ${ln.dropped_late_frames}장` : '', `${num(f.n_frames == null ? s.received || 0 : f.n_frames)}장`, null],
      ['확정된 점', '', `${num(last ? headOf(last).n_total : 0)}개`, last ? headOf(last).n_total : 0], ['다듬은 구간', t2 ? `${t2.latency_median_s == null ? '' : `구간이 끝난 뒤 ${t2.latency_median_s.toFixed(1)}초, 중앙값. `}${t2.left_out ? `시간이 모자라 뺀 것 ${t2.left_out}` : ''}` : r.final ? '다듬기를 켜지 않음' : '', t2 ? `${t2.ready} / ${t2.closed}` : '–', null],
      ['실시간과 한꺼번에 계산의 차이', ac ? `경로 길이 대비. 실제 정확도가 아님${tr ? `, 회전 ${tr.are_deg.toFixed(1)}°` : ''}${ac.warning ? '. 거의 움직이지 않아 값이 부풀려짐' : ''}${ac.reference_stable === false ? '. 견줄 기준 자체가 흔들려 이 값으로 좋고 나쁨을 말할 수 없음' : ''}` : r.final ? '비교를 켜지 않음' : '', tr ? `${tr.ate_pct.toFixed(2)} %` : '–', tr ? tr.ate_pct : null, 1], ['전체 걸린 시간', film ? '사진 뽑는 시간 제외' : '', mmss(r.events.length ? r.events[r.events.length - 1].t : 0), null],
      ...(r.how && r.how.took_s != null ? [['사진 뽑는 데 걸린 시간', `${num(r.how.total)}장${r.how.skipped.size ? `, 크기가 달라 뺀 것 ${r.how.skipped.size}장` : ''}${r.how.skipped.unread ? `, 읽지 못한 것 ${r.how.skipped.unread}장` : ''}${WAY[r.how.how] && r.kind !== 'photos' ? `, 방법: ${WAY[r.how.how]}` : ''}${r.how.skipped.passed ? `, 빨리 돌리다 지나친 것 ${r.how.skipped.passed}장` : ''}${r.how.reused ? ', 앞에서 뽑아 둔 것' : ''}`, `${r.how.took_s.toFixed(1)}<small> 초</small>`, null]] : []), ['이 시험에 든 비용', '걸린 시간 × 시간당 비용, 추정', r.cost == null ? UNKNOWN : `$${r.cost.toFixed(3)}`, null]];
  }
  function facts(r) { if (r.real) return realFacts(r); // [name, note, value, number for comparing, smaller is better]
    const f = r.final || {}, d = f.total_newest_frame_ms, max = isMax(r), sp = max ? speedOf(r) : null, maps = r.events.filter((e) => e.buf).map((e) => headOf(e)), last = maps.filter((h) => h.type === 'map').slice(-1)[0], s = lastOf(r), x = (v) => (v == null ? '–' : v), t2 = f.t2, acc = f.accuracy && f.accuracy.trajectory;
    return [...(max ? [...speedRows(r, sp)] : []), ['촬영에서 화면까지', max ? '최대 속도로 돌려 재지 않음' : '중앙값, 갱신마다 가장 새 사진', max || !d ? '–' : sec(d.median), max || !d ? null : d.median, 1], ['모든 사진의 촬영에서 화면까지', '모이기를 기다린 시간 포함, 중앙값', max || !f.total_ms ? '–' : sec(f.total_ms.median), max || !f.total_ms ? null : f.total_ms.median, 1], ['그중 서버가 쓴 시간', '중앙값', max || !f.server_ms ? '–' : sec(f.server_ms), max || !f.server_ms ? null : f.server_ms, 1], ['전송 왕복', '중앙값', f.rtt_ms ? sec(f.rtt_ms) : '–', f.rtt_ms || null, 1],
      ['서버가 바쁜 정도', '1을 넘으면 밀림', f.lane ? f.lane.load.toFixed(2) : '–', f.lane ? f.lane.load : null, 1], ['건너뛴 계산', '', f.lane ? `${f.lane.skipped_windows}번` : '–', f.lane ? f.lane.skipped_windows : null, 1], ['받은 사진', '', `${num(x(f.n_frames || (s ? s.received : 0)))}장`, null], ['확정된 점', '', `${num(last ? last.n_total : 0)}개`, last ? last.n_total : 0], ['다듬은 구간', t2 ? `구간이 끝난 뒤 ${t2.latency_median_s.toFixed(1)}초, 중앙값` : r.opts.refine ? '' : '다듬기를 끔', t2 ? `${t2.ready} / ${t2.closed}` : '–', null],
      ['실시간과 한꺼번에 계산의 차이', '경로 길이 대비. 실제 정확도가 아님', acc ? `${acc.ate_pct.toFixed(2)} %` : '–', acc ? acc.ate_pct : null, 1], ['전체 걸린 시간', '올리는 시간 제외', mmss(r.events.length ? r.events[r.events.length - 1].t : 0), null], ['이 시험에 든 비용', '예상', r.cost == null ? '–' : `$${r.cost.toFixed(3)}`, null]];
  }
  function drawNumbers() { paint($('numbers').querySelector('div'), `<table>${facts(A.run).map(([a, b, v]) => `<tr><td>${a}<small>${b}</small></td><td>${v}</td></tr>`).join('')}</table><p class="note">${A.run.real ? `${A.run.server ? `계산 설정: ${esc(serverText(A.run.server))}. ` : ''}3D의 길이는 미터가 아닙니다.` : '시안의 수치는 모두 지어낸 것입니다.'}</p>`); }
  $('numbers').addEventListener('toggle', () => A.run && drawNumbers());

  // ---------------------------------------------------------------- downloads
  function cloudOf(r) { const c = new Cloud(); for (const e of r.events) if (e.buf) c.apply(e.buf); return c; }
  function ply(parts, note) { let n = 0; for (const v of parts) for (let i = 0; i < v.n; i++) if (v.col[4 * i + 3]) n++; const head = new TextEncoder().encode(`ply\nformat binary_little_endian 1.0\ncomment ${note}\nelement vertex ${n}\nproperty float x\nproperty float y\nproperty float z\nproperty uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n`), out = new Uint8Array(head.length + 15 * n), dv = new DataView(out.buffer); out.set(head); let o = head.length; for (const v of parts) for (let i = 0; i < v.n; i++) if (v.col[4 * i + 3]) { for (let d = 0; d < 3; d++) dv.setFloat32(o + 4 * d, v.pos[3 * i + d], true); out.set(v.col.subarray(4 * i, 4 * i + 3), o + 12); o += 15; } return new Blob([out], { type: 'application/octet-stream' }); }
  function save(blob, name) { const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000); toast(`내려받았습니다: ${name}`); }
  const againHtml = (r) => (SRC.has(r.id) ? '<button class="wide" data-d="again" style="margin-bottom:14px">같은 파일 다시 돌리기</button>' : r.real && r.kind !== 'camera' ? '<p class="note">다시 돌리려면 파일을 다시 고르세요. 이 화면을 열어 둔 동안만 같은 파일을 다시 돌릴 수 있습니다(서버에는 보관하지 않습니다).</p>' : '');
  function again(r) { const v = SRC.get(r.id); if (v.kind === 'video' || v.kind === 'photos') { A.kind = v.kind; if (r.real === engine.real && r.opts.pace && v.kind === 'video') A.opt.pace = r.opts.pace; } withServer(`${KIND[v.kind]} ${v.name}`, () => startRun({ name: v.name, kind: v.kind, seconds: v.seconds, files: v.files, source: madeOf(v.files, v.kind), geo: v.geo })); }
  const plyCount = (buf) => { const m = /element vertex (\d+)/.exec(new TextDecoder('latin1').decode(new Uint8Array(buf, 0, Math.min(600, buf.byteLength)))); return m ? +m[1] : 0; };
  // ---------------------------------------------------------------- the 3D model: what the server made of it. f: LiveMesh.example / PROTOCOL
  const jsonOf = (buf) => { try { return JSON.parse(new TextDecoder().decode(buf)); } catch { return {}; } };
  const WHYS = [[/closed manifold/, '구멍이나 겹친 면이 남아 닫힌 덩어리가 되지 않았습니다'], [/clean volume/, '모양이 너무 복잡해 덩어리로 정리하지 못했습니다'], [/^longer than/, '정해진 시간 안에 끝내지 못했습니다'], [/^more than .* triangles/, '모양이 너무 복잡합니다'], [/memory/, '서버의 메모리가 모자랐습니다'], [/no depth/, '이 서버의 모델은 깊이를 주지 않거나, 3D 계산이 한 번도 되지 않았습니다'], [/server stops|cancelled/, '서버가 꺼지거나 시험을 그만두었습니다'], [/surface|points|measured/, '찍힌 면이 모자랍니다. 천천히, 여러 방향에서 겹치게 찍어 보세요']];
  const whyText = (w) => { const s0 = String(w || ''), k = WHYS.find(([re]) => re.test(s0)); return k ? k[1] : s0; };
  const TRIO = (b) => [`${b}.obj`, `${b}.mtl`, `${b}_texture.png`];
  function modelOf(r) { // -> null: never asked for (or the files are not here); else { surface, print: { zip, stl, n, closed } | null, why, info }
    const F = r.bundle && r.bundle.state === 'have' ? r.bundle.files : null, asked = r.opts.mesh && r.opts.mesh !== 'off'; if (!F || (!asked && !F['mesh.json'])) return null; const i = F['mesh.json'] ? plain(jsonOf(F['mesh.json'])) : {}, said = (r.final && r.final.mesh) || {};
    const part = (b, x) => (F[`${b}_obj.zip`] || F[`${b}.obj`] || F[`${b}.stl`] ? { b, zip: F[`${b}_obj.zip`], obj: F[`${b}.obj`], stl: F[`${b}.stl`], n: x && x.triangles, closed: !!(x && x.watertight), wall: x && x.wall_mm } : null);
    return { surface: part('model', i.surface), print: part('model_print', i.print), asked: i.mode || said.mode || r.opts.mesh, why: whyText((i.print && i.print.why) || said.why || (said.print && said.print.why)), mm: i.size_mm || said.size_mm, info: i, left: (i.left_out || []).length };
  }
  function modelHtml(r) {
    const m = modelOf(r); if (!m) return ''; const no = (t) => `<div class="warnbox"><p>${t}${m.why ? ` 사유: ${esc(m.why)}.` : ''}</p></div>`, fake = !r.real || modeOf(r) === 'stand' ? '<b>예시 건물입니다. 올리거나 찍은 것이 아닙니다.</b> ' : '', print = m.asked === 'print';
    if (!m.surface && !m.print) return `<h2>3D 모델</h2>${no('이번에는 3D 모델을 만들지 못했습니다. 점 파일은 받을 수 있습니다.')}`;
    const size = (x) => (x.zip ? x.zip.byteLength : TRIO(x.b).reduce((a, k) => a + (r.bundle.files[k] ? r.bundle.files[k].byteLength : 0), 0)), tri = (x) => (x.n ? `삼각형 ${num(x.n)}개, ` : ''), btn = (k, t, x, bytes) => `<button data-d="${k}">${t}<span>${tri(x)}${mb(bytes)}</span></button>`;
    const list = (x, k, t) => (x ? `<h3>${t}</h3><div class="dl">${x.stl && k === 'print' ? btn('stl', '프린트용 STL (한 색)', x, x.stl.byteLength) : ''}${x.zip || x.obj ? `<button data-d="${k}-obj">OBJ+MTL+텍스처 (zip)<span>${mb(size(x))}</span></button>` : ''}</div>` : '');
    return `<h2>3D 모델</h2>${m.print ? '' : no(print ? '물샐틈없이 닫힌 모델을 만들지 못해 프린트용 파일이 없습니다. 겉면 모델만 받을 수 있습니다.' : '겉면만 만들어 그대로는 프린트할 수 없습니다. 프린트하려면 “프린트용”을 고르고 다시 돌리세요.')}${list(m.print, 'print', `프린트용: 닫힌 모델${m.print && m.print.wall ? `, 두께 ${(+m.print.wall).toFixed(1)} mm` : ''}`)}${list(m.surface, 'surface', '겉면: 찍힌 그대로 (프린트할 수 없음)')}${m.left ? '<p class="note">용량이 커서 일부 파일은 뺐습니다.</p>' : ''}
      <p class="note">${fake}실제 크기를 알 수 없어 가장 긴 변을 ${m.mm ? `${num(m.mm)} mm로` : '정해진 길이로'} 맞췄습니다. 프린트 프로그램(슬라이서)에서 크기를 바꾸세요. ${m.print ? '방을 훑은 스캔은 닫힌 덩어리가 아니어서, 프린트용은 구멍을 메우고 두께와 바닥판을 더한 근사입니다. ' : ''}위아래 방향도 어림한 것입니다.${r.real ? ' 텍스처에는 찍은 곳의 모습이 보이니 나눌 때 주의하세요.' : ''}</p>`;
  }
  const texts = (r) => { const m = !r.live && modelOf(r); return m ? [['print', '프린트용 보기'], ['surface', '겉면 모델 보기']].filter(([k]) => m[k] && (m[k].obj || m[k].zip)) : []; };
  async function loadModel(r, k) { // for the view only
    const kept = (r.model = r.model || {}); if (kept[k]) return kept[k]; const x = modelOf(r)[k], F = r.bundle.files, one = async (end) => F[`${x.b}${end}`] || (x.zip ? Mesh.unzip(x.zip, (n) => n.endsWith(end)) : null); let img = null;
    try { const obj = await one('.obj'), m = obj && obj.byteLength < 80e6 && Mesh.readObj(obj); if (!m) return null; const png = m.textured && await one('_texture.png'); if (png) { const url = URL.createObjectURL(new Blob([png], { type: 'image/png' })); img = new Image(); try { const w = wait(img, 'load', 15000); img.src = url; await w; } catch { img = null; } finally { URL.revokeObjectURL(url); } } return (kept[k] = { m, img, up: /z/.test((modelOf(r).info.up || {}).axis || 'z') ? 'z' : 'y' }); } catch { return null; }
  }
  function showModel(k) { const was = view.show.mesh; view.show.mesh = !!(k && view.mesh); if (was !== view.show.mesh) view.home(); document.body.classList.toggle('modelview', view.show.mesh); A.model = view.show.mesh ? k : null; drawModelBar(); if (view.show.mesh) $('viewhint').hidden = true; view.request(); }
  function drawModelBar() { const t = A.run ? texts(A.run) : []; $('modelbar').hidden = !t.length; paint($('modelbar'), t.length ? [['', '점'], ...t].map(([k, n]) => `<button data-m="${k}" aria-pressed="${(A.model || '') === k}">${n}</button>`).join('') : ''); }
  $('modelbar').onclick = async (e) => { const b = e.target.closest('[data-m]'), r = A.run; if (!b) return; const k = b.dataset.m; if (!k) return showModel(null); b.disabled = true; await new Promise((ok) => setTimeout(ok, 30)); const x = await loadModel(r, k); b.disabled = false; if (A.run !== r) return; if (!x) return toast('이 모델은 화면에서 볼 수 없습니다. 내려받아 여세요'); view.setMesh(x.m, x.img, x.up); showModel(k); };
  async function drawPut() { // the button that puts this run into the gallery
    const r = A.run, el = $('resput'); if (!r || r.live || !r.events.some((e) => e.buf)) { el.hidden = true; return; } const b = r.bundle, file = b && b.state === 'getting', wait = file || r.saved == null, s = wait ? null : await Store.scanOf(r.id); if (A.run !== r) return;
    el.hidden = false; el.disabled = !!wait; el.textContent = file ? `저장 중 ${Math.round(100 * b.p)}%` : wait ? '저장 중' : s ? '갤러리에서 보기' : '갤러리에 담기'; el.title = wait ? '결과 파일을 이 기기에 저장한 뒤 담을 수 있습니다' : '';
  }
  $('resput').onclick = () => gallery.put(A.run.id);
  function drawDownloads() {
    drawModelBar();
    const r = A.run, el = $('downloads'), b = r.bundle; drawPut(); if (r.live || !r.events.some((e) => e.buf)) { paint(el, r.live ? '<p class="note">내려받기는 끝나면 나타납니다.</p>' : `${againHtml(r)}${r.real && engine.real ? '<button class="wide" data-d="addr">서버 주소 바꾸기</button>' : ''}`); return; }
    if (b && b.state === 'getting') { paint(el, `${againHtml(r)}<h2>내려받기</h2><p class="state ok">서버에서 결과 파일을 가져오는 중입니다 (${Math.round(100 * b.p)}%)</p>`); return; }
    const F = b && b.state === 'have' && b.files['map.ply'] ? b.files : null, c = cloudOf(r), all = F ? plyCount(F['map.ply']) : 0, btn = (k, t, what, size) => `<button data-d="${k}">${t}<span>${what}, ${size}</span></button>`, one = (k, t, n, bytes) => btn(k, t, `점 ${num(n)}개`, mb(bytes));
    paint(el, `${againHtml(r)}<h2>내려받기</h2>${b && b.state === 'failed' ? `<div class="warnbox"><p>서버의 결과 파일을 받지 못했습니다: ${esc(b.why)}. 아래는 이 화면이 받은 점으로 만든 파일입니다.</p>${b.gone || Date.now() > b.until || !engine.real ? '' : '<button data-d="retry">다시 받기</button>'}</div>` : ''}${modelHtml(r)}${modelOf(r) ? '<h2>점과 수치</h2>' : r.real && r.server && !r.opts.mesh && !r.cut ? '<p class="note">이 결과는 3D 모델(OBJ, STL)을 지원하지 않는 서버에서 만들어져 점 파일만 있습니다.</p>' : r.opts.mesh === 'off' ? '<p class="note">3D 프린트용 모델이 필요하면 올리기 화면에서 “3D 모델 만들기”를 고르고 다시 돌리세요.</p>' : ''}<div class="dl">${all === c.alive ? one('all', '점 지도', all, F['map.ply'].byteLength) : one('map', all ? '점 지도 (화면과 같은 점)' : '점 지도', c.alive, 15 * c.alive) + (all ? one('all', '모든 점 (덜 확실한 점 포함)', all, F['map.ply'].byteLength) : '')}${F ? (F['refined.ply'] ? one('ref', '다듬은 점', plyCount(F['refined.ply']), F['refined.ply'].byteLength) : '') : (c.refN ? one('ref', '다듬은 점', c.refN, 15 * c.refN) : '')}<button data-d="json">수치<span>${F ? '서버와 화면이 잰 값' : '화면이 받은 값'}</span></button><button data-d="html">보고서<span>웹페이지 한 장</span></button></div>
      <p class="note">${all && all !== c.alive ? '화면은 덜 확실한 점을 숨깁니다. “모든 점”은 서버가 만든 파일이고 점마다 확실한 정도가 적혀 있습니다. 다듬은 점도 화면에는 일부만 그립니다. ' : F ? '점 파일은 서버가 만든 것입니다. ' : ''}점 파일(PLY)은 3D 프로그램에서 열립니다(예: MeshLab, CloudCompare, Blender). 수치 파일(JSON)은 개발자에게 보낼 때 씁니다. 사진은 들어 있지 않습니다.</p>${r.saved === false || (b && b.kept === false) ? `<p class="note">${Store.why === 'full' ? '저장 공간이 가득 차 저장하지 못했습니다.' : '이 브라우저가 저장을 막았습니다.'} 창을 닫으면 사라지니 필요하면 지금 내려받으세요.</p>` : ''}`); drawPut();
  }
  const plyText = (madeUp) => (madeUp ? 'made-up building, not a real place' : 'PATCHWORK-LIVE point map. The unit is NOT the metre: scale and direction are those of the first window');
  const numbersOf = (r, F) => JSON.stringify({ fake: !r.real, mode: modeOf(r), note: { draft: '시안의 지어낸 수치', stand: '시험용 모델 서버: 전송과 걸린 시간은 진짜, 3D는 예시 건물', real: '좌표는 미터가 아님', unknown: '' }[modeOf(r)], ...(r.real ? { server: r.server, page: r.page, pictures: r.how, stopped: r.why || r.note || '', capture_s: r.taken, delay_drawn: delays(r), speed: isMax(r) ? speedOf(r) : null, waited: r.wait } : {}), ...(modelOf(r) ? { model: modelOf(r).info } : {}), name: r.name, at: new Date(r.at).toISOString(), options: r.opts, final: r.final, status: r.events.filter((x) => x.msg && x.msg.type === 'status').map((x) => ({ t: x.t, ...x.msg })), ...(F && F['numbers.json'] ? { server_numbers: jsonOf(F['numbers.json']) } : {}) }, null, 1); // never a place: that is given only when asked for (gallery.js)
  const PREFIX = { draft: '가짜_', stand: '시험모델_', real: '', unknown: '' };
  $('downloads').onclick = (e) => {
    const b = e.target.closest('[data-d]'); if (!b) return; const k = b.dataset.d, r = A.run; if (k === 'again') return again(r); if (k === 'addr') return connectDialog(); if (k === 'retry') return getFiles(r);
    const m = modeOf(r), madeUp = m === 'draft' || m === 'stand', F = r.bundle && r.bundle.state === 'have' && r.bundle.files['map.ply'] ? r.bundle.files : null, c = cloudOf(r), plyNote = plyText(madeUp), base = `${PREFIX[m]}${r.name.replace(/[^\p{L}\p{N}_-]+/gu, '_')}`, bin = (x) => new Blob([x], { type: 'application/octet-stream' });
if (k === 'stl' || k === 'print-obj' || k === 'surface-obj') { const x = modelOf(r)[k === 'surface-obj' ? 'surface' : 'print'], G = r.bundle.files; if (k === 'stl') return save(bin(x.stl), `${base}_프린트용.stl`); return save(new Blob([x.zip || Mesh.zip(Object.fromEntries(TRIO(x.b).filter((n) => G[n]).map((n) => [n, G[n]])))], { type: 'application/zip' }), `${base}_${x.b === 'model' ? '겉면' : '프린트용'}_OBJ.zip`); }
    if (k === 'map') save(ply([c], plyNote), `${base}_점지도.ply`); if (k === 'all') save(bin(F['map.ply']), `${base}_모든점.ply`); if (k === 'ref') save(F ? bin(F['refined.ply']) : ply([...c.ref.values()], plyNote), `${base}_다듬은점.ply`);
    if (k === 'json') save(new Blob([numbersOf(r, F)], { type: 'application/json' }), `${base}_수치.json`);
    if (k === 'html') { view.draw(); const img = $('view').toDataURL('image/png'); save(new Blob([`<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${esc(r.name)} 보고서</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:32px auto;padding:0 16px;color:#14201d}img{width:100%;background:#12191b}table{width:100%;border-collapse:collapse}td{border-top:1px solid #cdd6d4;padding:8px 0}td+td{text-align:right;font-weight:700}small{color:#54645f}td small{display:block}td+td small{display:inline}</style><h1>${esc(r.name)}</h1><p>${noteHtml(r)}${r.real ? ' 3D의 길이는 미터가 아닙니다.' : ''}</p><p>${when(r.at)}, ${optText(r)}</p><img alt="3D 화면" src="${img}"><table>${facts(r).map(([a, n, v]) => `<tr><td>${a} <small>${n}</small></td><td>${v}</td></tr>`).join('')}</table></html>`], { type: 'text/html' }), `${base}_보고서.html`); }
  };

  // ---------------------------------------------------------------- 5 records
  const when = (t, year) => new Date(t).toLocaleString('ko-KR', { ...(year ? { year: 'numeric' } : {}), month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const paceText = (r) => (r.opts.kind === 'camera' ? '' : isMax(r) ? ', 최대 속도' : ', 실제 속도');
  const optText = (r) => ((r.real ? `${r.server ? serverText(r.server) : '서버 연결 전에 끝남'}, ${r.opts.kind === 'photos' && isMax(r) ? '' : `1초에 ${r.opts.fps}장, `}${r.opts.side} px${paceText(r)}` : `${PRESET[r.opts.preset][0]}, 다듬기 ${r.opts.refine ? '켬' : '끔'}${paceText(r)}`)) + (r.opts.mesh && r.opts.mesh !== 'off' ? `, 3D 모델 ${(MESH[r.opts.mesh] || [r.opts.mesh])[0]}` : '');
  let recs = [];
  async function drawRecords() {
    recs = await Store.all(); const kept = await Store.kept(), inGallery = new Set((await Store.scans()).map((x) => x.run)), loose = recs.filter((r) => Store.loose('records', r.id)).length; A.sel = new Set([...A.sel].filter((i) => recs.some((r) => r.id === i))); $('compare').hidden = true; $('reclist').hidden = false;
    if (!recs.length) { paint($('reclist'), '<div class="empty"><h2>저장된 기록이 없습니다</h2><p>시험이 끝나면 이 기기에 저절로 저장됩니다.</p><div class="row"><button class="main" data-go="home">시험 시작하기</button>' + (engine.real ? '' : '<button data-r="seed">예시 기록 2개 넣기</button>') + '</div></div>'); return; }
    paint($('reclist'), `${kept && loose ? `<div class="badbox"><p><b>${Store.why === 'full' ? '저장 공간이 가득 찼습니다.' : '저장하지 못한 것이 있습니다.'}</b> 기록 ${loose}개는 창을 닫으면 사라집니다. 내려받거나, 다른 기록을 지우세요.</p></div>` : ''}<p class="note">${kept ? '모든 시험의 수치와 비교입니다. 이 기기의 이 브라우저에만 저장됩니다. 간직할 3D는 갤러리에 담으세요.' : '이 브라우저가 저장을 막아 창을 닫으면 사라집니다. 필요한 결과는 내려받으세요.'}</p>${recs.map((r) => { const d = r.final && r.final.total_newest_frame_ms; return `<article class="rec"><input type="checkbox" data-c="${r.id}" aria-label="${esc(r.name)} 비교에 넣기"${A.sel.has(r.id) ? ' checked' : ''}><div><h3>${esc(r.name)}</h3><p>${modeTag(r)}${KIND[r.kind]}, ${when(r.at)}</p><p>${optText(r)}</p><p>${r.cut ? '중간에 끝남' : isMax(r) ? (speedOf(r) ? `처리 속도 ${speedText(r, speedOf(r).v)} (기다린 시간 기준), 서버 계산만 ${speedText(r, speedOf(r).server)}` : '') : d ? `화면까지 ${(d.median / 1000).toFixed(2)}초` : ''}</p>${r.memo ? `<p><b>${esc(r.memo)}</b></p>` : ''}</div><div class="acts"><button data-r="open" data-id="${r.id}">열기</button>${r.events.some((e) => e.buf) ? `<button data-r="put" data-id="${r.id}">${inGallery.has(r.id) ? '갤러리에서 보기' : '갤러리에 담기'}</button>` : ''}<button class="plain" data-r="edit" data-id="${r.id}" aria-label="${esc(r.name)} 메모와 지우기">더 보기</button></div></article>`; }).join('')}
      <div id="cmpbar"><span id="cmpn"></span><button class="main" id="cmpgo">나란히 보기</button></div>`); cmpBar();
  }
  function cmpBar() { $('cmpn').textContent = `${A.sel.size}개 고름${A.sel.size === 2 ? '' : ', 2개를 고르세요'}`; $('cmpgo').disabled = A.sel.size !== 2; }
  $('reclist').addEventListener('change', (e) => { const id = e.target.dataset.c; if (!id) return; if (e.target.checked) { if (A.sel.size === 2) { e.target.checked = false; return toast('2개까지 고를 수 있습니다'); } A.sel.add(id); } else A.sel.delete(id); cmpBar(); });
  $('reclist').addEventListener('click', async (e) => {
    if (e.target.id === 'cmpgo') return drawCompare(); const b = e.target.closest('[data-r]'); if (!b) return; const r = recs.find((x) => x.id === b.dataset.id);
    if (b.dataset.r === 'open') openRecord(r.id); if (b.dataset.r === 'put') return gallery.put(r.id); if (b.dataset.r === 'seed') { await seed(); drawRecords(); }
    if (b.dataset.r === 'edit') dialog(`<h2>${esc(r.name)}</h2><label>메모<input type="text" id="memo" maxlength="80" value="${esc(r.memo || '')}" placeholder="예: 햇빛 강함, 빠르게 걸음"></label><div class="row" style="margin-top:14px"><button class="main" data-act="save">메모 저장</button><button data-act="del" class="plain bad">기록 지우기</button></div>`, { save: async () => { r.memo = $('memo').value.trim(); await Store.memo(r.id, r.memo); drawRecords(); toast('메모를 저장했습니다'); }, del: () => dropRecord(r) });
  });
  async function dropRecord(r, again = false) { // F-006: what the question says about the gallery is looked at once more while deleting
    const all = await Store.scans(), on = all.filter((x) => x.run === r.id), sc = on[0], pl = sc && (await Store.places()).find((x) => x.id === sc.place);
    dialog(`<h2>${esc(r.name)} 기록을 지울까요?</h2>${again ? '<p class="bad">그 사이 갤러리가 바뀌어 아직 지우지 않았습니다. 다시 확인하세요.</p>' : ''}<p>${sc ? `이 목록에서만 사라집니다. 3D와 결과 파일은 갤러리의 “${esc(pl ? pl.name : '장소를 잃은 스캔')}”에 남습니다.` : '이 기기의 갤러리에 담겨 있지 않은 기록입니다. 3D, 수치, 결과 파일이 이 기기에서 모두 사라지고 되돌릴 수 없습니다.'}</p><div class="row"><button class="stop" data-act="y">지우기</button><button data-act="n">그대로 두기</button></div>`,
      { y: async () => { const o = await Store.del(r.id, on.length); if (o.changed) return dropRecord(r, true); drawRecords(); toast(o.inGallery ? '기록에서 지웠습니다. 갤러리에는 남아 있습니다' : '기록을 지웠습니다'); } });
  }
  async function openRecord(id) { if (A.run && A.run.live) return withServer(); const r = await Store.get(id); if (!r) return; A.run = { ...r, live: false, stopped: true, phase: 'done', saved: !Store.loose('records', id), status: [], conn: 'ok' }; const f = await Store.files(id); if (f) A.run.bundle = { state: 'have', files: f, kept: true }; shown = null; go('result'); }
  async function seed() { const mk = (name, preset, ago, sel) => { const o = { kind: 'video', preset, refine: true, compare: true, pace: 'real', seconds: 30 }, s = simulate(o), id = `seed-${preset}`; if (sel) A.sel.add(id); return Store.put({ id, at: Date.now() - ago, name, kind: 'sample', opts: o, events: s.events, final: s.final, cost: s.total / 3600 * 1.8, why: '', cut: false, memo: '', fake: true }); }; A.sel.clear(); await mk('예시 건물, 빠르게', 'preview', 3600e3, true); await mk('예시 건물, 균형', 'balanced', 7200e3, true); }
  const pair = [];
  function drawCompare() {
    const two = recs.filter((r) => A.sel.has(r.id)); if (two.length !== 2) return; $('reclist').hidden = true; $('compare').hidden = false; scrollTo(0, 0);
    if (!pair.length) { paint($('compare'), `<div class="row"><button id="cmpback">목록으로</button></div><div class="pair">${[0, 1].map((i) => `<div><h3></h3><p></p><div class="box"><canvas aria-label="${i ? '오른쪽' : '왼쪽'} 3D"></canvas></div></div>`).join('')}</div><p class="note">한쪽을 돌리면 다른 쪽도 같이 돌아갑니다.</p><div id="cmptable"></div>`);
      document.querySelectorAll('.pair canvas').forEach((c) => { const v = new View(c); pair.push({ v, p: new Player(v) }); }); pair[0].v.linked = [pair[1].v]; pair[1].v.linked = [pair[0].v]; $('cmpback').onclick = drawRecords; }
    document.querySelectorAll('.pair > div').forEach((d, i) => { d.querySelector('h3').textContent = `${i ? '오른쪽' : '왼쪽'}: ${two[i].name}`; paint(d.querySelector('p'), `${modeTag(two[i])}${optText(two[i])}`); pair[i].p.load(two[i].events); pair[i].p.frame(); }); for (const q of pair) q.v.show.solid = false; pair[0].v.home();
    const [a, b] = two.map(facts); paint($('cmptable'), `<table><tr><th>항목</th><th>왼쪽</th><th>오른쪽</th></tr>${[...a, ...b.filter((z) => !a.some((r) => r[0] === z[0])).map((z) => [z[0], '', '–', null, z[4]])].map((r) => { const q = b.find((z) => z[0] === r[0]) || [r[0], '', '–', null], x = r[3], y = q[3], better = r[4] && x != null && y != null && Math.abs(x - y) > 0.02 * Math.max(x, y) ? (x < y ? 0 : 1) : -1; return `<tr><td>${r[0]}<small>${r[1] && r[1] === q[1] ? r[1] : ''}</small></td><td>${r[2]}${better === 0 ? '<em>더 낮음</em>' : ''}</td><td>${q[2]}${better === 1 ? '<em>더 낮음</em>' : ''}</td></tr>`; }).join('')}</table>${two.some((r) => !r.real) ? '<p class="note">시안의 수치는 모두 지어낸 것입니다.</p>' : ''}${isMax(two[0]) !== isMax(two[1]) ? '<p class="note">한쪽은 최대 속도로 돌려 지연을 재지 않았습니다. 지연과 처리 속도는 서로 견줄 수 없습니다.</p>' : ''}`);
  }

  // ---------------------------------------------------------------- what is fake, and the switches for the states that are hard to reach
  $('fake').onclick = () => engine.real ? connectDialog() : dialog(`<h2>이 화면은 시안입니다</h2><p>3D, 수치, 서버, 비용은 모두 이 브라우저가 지어낸 것입니다. 아무것도 켜지지 않고 돈도 들지 않으며, 고른 파일은 밖으로 나가지 않습니다.</p>
    <h2>상황 바꿔 보기</h2><div class="devs">${[['nomesh', '프린트용 모델 실패'], ['off', '서버 꺼짐'], ['on', '서버 켜짐'], ['fail', '서버 켜기 실패'], ['low', '곧 꺼짐'], ['type', '형식이 안 맞는 파일'], ['long', '너무 긴 영상'], ['unread', '읽지 못한 영상'], ['ok', '정상 영상 고른 상태'], ['cut', '연결 끊김, 다시 이어짐'], ['gone', '연결 끊김, 못 돌아옴'], ['slow', '서버가 밀림'], ['error', '계산 오류'], ['seed', '예시 기록 2개 넣기'], ['places', '갤러리에 예시 장소 넣기'], ['net-ok', '온라인 정상'], ['net-offline', '온라인 끊김'], ['net-token', '온라인 토큰 만료'], ['net-rights', '온라인 쓰기 권한 없음'], ['clear', '기록 모두 비우기']].map(([k, t]) => `<button data-act="dev" data-k="${k}">${t}</button>`).join('')}</div>
    <label class="inline">4배 빠르게 흉내 내기<input type="checkbox" id="fast"${engine.speed > 1 ? ' checked' : ''}></label><button class="wide" data-act="connect" style="margin-bottom:10px">서버에 연결</button><button class="wide" data-act="no">닫기</button>`, { connect: () => setTimeout(() => connectDialog()), dev: (b) => dev(b.dataset.k) });
  $('dlg').addEventListener('change', (e) => { if (e.target.id === 'fast') engine.speed = e.target.checked ? 4 : 1; });
  const wake = () => { if (engine.server.state !== 'on') { Object.assign(engine.server, { state: 'on', step: 3, since: 60, spent: 0.03, left: 540, minutes: HOLD_MIN }); engine.emit('server', engine.server); } };
  async function dev(k) {
    const up = (p) => { A.kind = 'video'; A.pick = p; go('upload'); };
    if (k === 'nomesh') { wake(); engine.failMesh = true; startRun({ name: '예시 건물', kind: 'video', sample: true, seconds: 12 }); }
    if (k === 'off') { engine.power(false); go('home'); } if (k === 'on') { wake(); go('home'); } if (k === 'fail') { engine.power(false); engine.failNextStart = true; engine.power(true, HOLD_MIN); go('home'); } if (k === 'low') { wake(); engine.server.left = 100; go('home'); }
    if (k === 'type') up({ name: '회의록.pdf', files: 1, size: 2e5, error: 'type' }); if (k === 'long') up({ name: 'IMG_0412.MOV', files: 1, size: 8.1e8, seconds: 754, w: 1080, h: 1920, thumbs: [] }); if (k === 'unread') up({ name: 'IMG_0413.MOV', files: 1, size: 9.4e7, unread: true, seconds: null }); if (k === 'ok') up({ name: 'IMG_0414.MOV', files: 1, size: 6.2e7, seconds: 34, w: 1080, h: 1920, thumbs: [] });
    if (['cut', 'gone', 'slow', 'error'].includes(k)) { if (!engine.job) { wake(); startRun({ name: '예시 건물', kind: 'video', sample: true, seconds: 30 }); engine.job.t = -0.5; setTimeout(() => engine.fault(k), k === 'slow' ? 700 : 9000 / engine.speed); toast(k === 'slow' ? '곧 밀리기 시작합니다' : '9초쯤 뒤에 일어납니다'); } else engine.fault(k); }
    if (k.startsWith('net-')) { go('gallery'); await gallery.trouble(k === 'net-ok' ? '' : k.slice(4)); }
    if (k === 'places') { await gallery.examples(); go('gallery'); }
    if (k === 'seed') { await seed(); go('records'); } if (k === 'clear') { for (const r of await Store.all()) await Store.del(r.id); go('records'); }
  }
  // ---------------------------------------------------------------- 6 gallery (gallery.js)
  const bucket = document.querySelector('meta[name="live-bucket"]'), online = document.querySelector('meta[name="live-draft"]') ? { fake: true } : fixed && bucket && /^[\w.-]+\/[\w.-]+$/.test(bucket.content) ? { bucket: bucket.content } : null; // F-006: a token only at an address that stays the same and that no GPU server writes
  const gallery = window.LiveGallery.make({ A, go, toast, save, when, num, mb, mmss, esc, KIND, PREFIX, MODE, modeOf, noteHtml, optText, facts, cloudOf, ply, plyText, plyCount, modelOf, texts, loadModel, TRIO, numbersOf, whyText, openRecord, fixed, online, wait: () => busyFiles, live: () => !!(A.run && A.run.live), run: (id) => (A.run && A.run.id === id && !A.run.live ? A.run : null), record, isDraft: () => modeNow() === 'draft', redraw: () => { if (A.screen === 'result') drawPut(); else if (A.screen === 'records') drawRecords(); else if (A.screen === 'gallery') gallery.draw(); } });
  Store.onLoose(guard); let heardT = 0; Store.onOther(() => { clearTimeout(heardT); heardT = setTimeout(() => { if (A.screen === 'records' && $('compare').hidden && !$('dlg').open) drawRecords(); else if (A.screen === 'home') drawRecent(); else if (A.screen === 'result' && A.run && !A.run.live) drawPut(); else gallery.other(); }, 150); }); // another tab has written: this one shows it
  try { $('c-place').checked = localStorage.getItem('live-place') !== '0'; } catch { /* as it is */ } $('c-place').onchange = (e) => { try { localStorage.setItem('live-place', e.target.checked ? '1' : '0'); } catch { /* fine */ } };
  addEventListener('error', (e) => A.errors.push(e.message)); addEventListener('unhandledrejection', (e) => A.errors.push(String(e.reason)));
  boot();
})();
