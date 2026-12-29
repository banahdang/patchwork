// Five screens on top of an engine object: the real one (engine-real.js) or the stand-in (fake-engine.js), same interface. Plain script, no external code, works from file://.
// r.real: this run went through a real server. Only what the protocol says is shown as known; the rest reads "아직 알 수 없음".
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id), { FakeEngine, simulate, building, camera } = window.LiveFake, { View, Player, Cloud, unpack } = window.Live3D, Store = window.LiveStore, { RealEngine, parseAddress } = window.LiveReal, Frames = window.LiveFrames;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
  const num = (n) => Math.round(n).toLocaleString('ko-KR'), mmss = (s) => `${Math.floor(Math.max(0, s) / 60)}:${String(Math.floor(Math.max(0, s) % 60)).padStart(2, '0')}`;
  const sec = (ms) => (ms == null ? '–' : `${(ms / 1000).toFixed(ms < 9950 ? 2 : 1)}<small> 초</small>`), usd = (v) => `$${v.toFixed(2)}`;
  const HOLD_MIN = 10, UNKNOWN = '아직 알 수 없음', LIMIT_S = 300, LIMIT_GB = 1; // HOLD_MIN: how long a server stays on by default (decision of 12-28). // 300 s: the session limit of the server today. 1 GB: a proposal
  const PRESET = { preview: ['빠른 미리보기', '약 1초 만에 화면에 보입니다. 폰에서 실제로 재 본 설정입니다'], balanced: ['균형', '사진 15장씩 함께 계산해 화면에 더 늦게 나옵니다. 폰에서는 재 보지 않았습니다'], precise: ['정밀', '사진 20장씩 함께 계산합니다. 아직 한 번도 재 보지 않았습니다'] };
  const KIND = { video: '영상', photos: '사진 묶음', camera: '촬영', sample: '예시' };
  let engine = null; const SRC = new Map(); // run id -> { files, source }: what was chosen, kept while this page is open
  const A = { screen: 'home', kind: 'video', pick: null, opt: { preset: 'preview', refine: true, pace: 'real', fps: 2, side: 640 }, run: null, pending: null, warned: false, sel: new Set(), follow: true, playing: false, errors: [] };
  window.LIVE = { A, get engine() { return engine; }, SRC }; // for the test
  try { Object.assign(A.opt, JSON.parse(localStorage.getItem('live-opt') || '{}')); if (!PRESET[A.opt.preset]) A.opt.preset = 'preview'; } catch { /* default */ }

  // ---------------------------------------------------------------- small parts
  let toastT; function toast(t) { $('toast').textContent = t; $('toast').className = 'on'; clearTimeout(toastT); toastT = setTimeout(() => { $('toast').className = ''; }, 4500); }
  function dialog(html, acts = {}) { $('dlgbody').innerHTML = html; if (!$('dlg').open) $('dlg').showModal(); $('dlgbody').onclick = (e) => { const b = e.target.closest('[data-act]'); if (!b) return; if (!b.dataset.keep) $('dlg').close(); if (acts[b.dataset.act]) acts[b.dataset.act](b); }; }
  $('dlg').addEventListener('click', (e) => { if (e.target === $('dlg')) $('dlg').close(); });
  const TITLE = { home: '시작', upload: '올리기', capture: '촬영', result: '결과', records: '기록' };
  function go(s) {
    if (A.run && A.run.live && A.run.kind === 'camera' && !A.run.stopped && s !== 'capture') return dialog('<h2>촬영을 끝낼까요?</h2><p>지금까지 찍은 것으로 결과를 만듭니다.</p><div class="row"><button class="main" data-act="end">끝내고 결과 보기</button><button data-act="no">계속 찍기</button></div>', { end: stopCapture });
    A.screen = s; $('title').textContent = TITLE[s]; for (const k in TITLE) $(k).hidden = k !== s;
    document.querySelectorAll('nav [data-go]').forEach((b) => (b.dataset.go === s ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current')));
    if (s !== 'result') pause(); scrollTo(0, 0);
    ({ home: drawHome, upload: drawUpload, capture: drawCapture, result: drawResult, records: drawRecords })[s]();
  }
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-go]'); if (!b) return; if (b.dataset.kind && b.dataset.kind !== A.kind) { A.kind = b.dataset.kind; A.pick = null; } go(b.dataset.go); });

  // ---------------------------------------------------------------- 1 start
  const MARK = { on: ['●', '켜짐'], preparing: ['◐', '준비 중'], off: ['○', '꺼짐'], failed: ['✕', '켜지 못함'] };
  const RMARK = { checking: ['preparing', '◐', '서버 확인 중'], on: ['on', '●', '서버 켜짐'], reachable: ['on', '●', '서버에 닿음'], busy: ['preparing', '◐', '다른 시험 처리 중'], preparing: ['preparing', '◐', '서버 준비 중'], closing: ['preparing', '◐', '서버가 곧 꺼짐'], off: ['off', '○', '서버에 닿지 않음'], failed: ['failed', '✕', '모델을 불러오지 못함'] };
  const rmark = (s) => `<span class="mark ${RMARK[s][0]}" aria-hidden="true">${RMARK[s][1]}</span>${RMARK[s][2]}`;
  const mark = (s) => `<span class="mark ${s}" aria-hidden="true">${MARK[s][0]}</span>`;
  function chip() { const s = engine.server; if (engine.real) $('srvchip').innerHTML = rmark(A.run && A.run.live && A.run.server ? 'on' : s.state); else $('srvchip').innerHTML = `${mark(s.state)}서버 ${MARK[s.state][1]}${s.state === 'on' ? ` ${mmss(s.left)}` : ''}`; $('livedot').hidden = !(A.run && A.run.live); }
  function drawHome() { drawServer(); drawRecent(); }
  function drawServer() {
    if (engine.real) return drawRealServer();
    const s = engine.server, el = $('server'), facts = (rows) => `<dl class="facts">${rows.map(([a, b, id]) => `<div><dt>${a}</dt><dd${id ? ` id="${id}"` : ''}>${b}</dd></div>`).join('')}</dl>`;
    const head = `<h1>${mark(s.state)}서버 ${MARK[s.state][1]}</h1>`, pend = A.pending ? `<div class="warnbox"><p>켜지면 바로 이어집니다: ${esc(A.pending.what)}</p><button data-s="nopend">이어 가지 않기</button></div>` : '';
    if (s.state === 'off' || s.state === 'failed') el.innerHTML = `${head}${s.state === 'failed' ? '<div class="badbox"><p>계산용 컴퓨터를 빌리지 못했습니다. 잠시 뒤 다시 켜 보세요.</p></div>' : '<p>시험하려면 먼저 켜야 합니다. 꺼져 있는 동안에는 돈이 들지 않습니다.</p>'}
      <label class="inline">켜 두는 시간<select id="minutes"><option value="10" selected>10분</option><option value="20">20분</option><option value="30">30분</option><option value="60">1시간</option></select></label>${facts([['예상 비용', usd(HOLD_MIN / 60 * engine.price), 'est'], ['시간당', usd(engine.price)]])}
      <p class="note">시간이 지나면 저절로 꺼집니다. 실제로 켜지는 데 걸리는 시간과 꺼졌을 때의 비용은 아직 확인 전입니다. 시안에서는 몇 초면 켜집니다.</p><button class="main wide" data-s="on">서버 켜기</button><button class="plain wide" data-s="connect" style="margin-top:10px">진짜 서버에 연결</button>`;
    else if (s.state === 'preparing') el.innerHTML = `${head}<p>다 되면 알려 드립니다. 다른 화면을 봐도 됩니다.</p>${pend}<ol class="prep">${['계산용 컴퓨터 빌리기', '3D 모델 불러오기', '스스로 점검하기'].map((t, k) => `<li class="${k < s.step ? 'did' : k === s.step ? 'now' : ''}">${k < s.step ? '✓' : k === s.step ? '◐' : '○'} ${t}${k === s.step ? ' (하는 중)' : ''}</li>`).join('')}</ol>${facts([['지난 시간', '', 'since'], ['지금까지 비용', '', 'spent']])}<button class="plain wide" data-s="off">켜기 그만두기</button>`;
    else el.innerHTML = `${head}<p>${A.run && A.run.live ? '시험을 처리하고 있습니다.' : '바로 시험할 수 있습니다.'}</p><div id="leftwarn"></div>${facts([['저절로 꺼질 때까지', '', 'left'], ['지금까지 비용', '', 'spent'], ['끝까지 켜 두면', '', 'willspend']])}<div class="row"><button data-s="more">10분 더</button><button class="stop" data-s="off">서버 끄기</button></div>`;
    tickServer();
  }
  function drawRealServer() {
    const s = engine.server, mine = A.run && A.run.live, T0 = { checking: '서버에 묻고 있습니다.', on: '바로 시험할 수 있습니다.', reachable: '서버가 답합니다. 준비가 끝났는지는 시작할 때 알 수 있습니다.', busy: '한 번에 하나만 처리합니다. 지금 시작하면 앞의 시험이 끝날 때까지 기다립니다.', preparing: '3D 모델을 불러오고 있습니다. 끝나면 저절로 바뀝니다.', closing: '새 시험을 받지 않습니다.', off: '서버가 꺼졌거나 주소가 바뀌었을 수 있습니다. 새 주소를 받았으면 아래에서 바꾸세요.', failed: '서버 쪽 문제입니다. 서버를 다시 켜야 합니다.' };
    const key = s.needsKey && !engine.key ? '<div class="badbox"><p><b>접속 열쇠가 없습니다.</b> 주소가 잘렸을 수 있습니다. 받은 주소를 # 뒤까지 그대로 넣으세요.</p></div>' : '';
    const rows = [['주소', esc(engine.host)], ['지금 하는 일', mine ? '내 시험' : { on: '없음', busy: '다른 시험' }[s.state] || UNKNOWN], ['저절로 꺼질 때까지', s.left == null ? UNKNOWN : mmss(s.left)], ['지금까지 비용', s.spent == null ? UNKNOWN : usd(s.spent)], ['켜 두는 시간(기본)', `${HOLD_MIN}분`]];
    $('server').innerHTML = `<h1>${rmark(mine ? 'on' : s.state)}</h1><p>${mine ? '시험을 처리하고 있습니다.' : T0[s.state]}</p>${key}<dl class="facts">${rows.map(([a, b]) => `<div><dt>${a}</dt><dd>${b}</dd></div>`).join('')}</dl><p class="note">켜기와 끄기는 아직 이 화면에서 할 수 없습니다.</p><div class="row"><button data-s="check">다시 확인</button><button data-s="connect">주소 바꾸기</button></div>`;
  }
  function tickServer() {
    if (engine.real) return;
    const s = engine.server, set = (id, v) => { const e = $(id); if (e && e.textContent !== v) e.textContent = v; };
    set('since', mmss(s.since)); set('spent', usd(s.spent)); set('left', mmss(s.left)); set('willspend', usd(s.spent + Math.max(0, s.left) / 3600 * engine.price));
    const w = $('leftwarn'); if (w) { const low = s.left < 120; if (low !== !!w.innerHTML) w.innerHTML = low ? '<div class="warnbox"><p>2분 안에 꺼집니다. 더 쓰려면 시간을 늘리세요.</p></div>' : ''; }
  }
  $('server').addEventListener('change', (e) => { if (e.target.id === 'minutes') $('est').textContent = usd(e.target.value / 60 * engine.price); });
  $('server').addEventListener('click', (e) => { const b = e.target.closest('[data-s]'); if (!b) return;
    if (b.dataset.s === 'connect') return connectDialog(); if (b.dataset.s === 'check') { b.disabled = true; return engine.check().then(drawServer); }
    if (b.dataset.s === 'on') engine.power(true, +$('minutes').value);
    if (b.dataset.s === 'more') { engine.extend(10); A.warned = false; toast('10분 늘렸습니다'); }
    if (b.dataset.s === 'nopend') { A.pending = null; drawServer(); }
    if (b.dataset.s === 'off') { if (A.run && A.run.live) dialog('<h2>처리 중인 시험이 있습니다</h2><p>지금 끄면 여기까지의 결과만 남습니다.</p><div class="row"><button data-act="off" class="stop">그래도 끄기</button><button data-act="no">켜 두기</button></div>', { off: () => engine.power(false) }); else { A.pending = null; engine.power(false); } } });
  async function drawRecent() { const r = (await Store.all()).slice(0, 3); $('recent').innerHTML = r.length ? `<h2>최근 결과</h2>${r.map((x) => `<button class="reclink" data-rec="${x.id}"><b>${esc(x.name)}</b><span>${when(x.at)}</span></button>`).join('')}` : ''; }
  $('recent').addEventListener('click', (e) => { const b = e.target.closest('[data-rec]'); if (b) openRecord(b.dataset.rec); });
  $('sample').onclick = () => withServer('예시 자료로 시험', () => startRun({ name: '예시 건물', kind: 'video', sample: true, seconds: 30 }));
  // what: words for the start screen while the server wakes up
  async function withServer(what, fn) {
    if (A.run && A.run.live) return dialog('<h2>다른 시험을 처리하고 있습니다</h2><p>한 번에 하나만 처리할 수 있습니다.</p><div class="row"><button class="main" data-act="see">그 시험 보기</button><button data-act="no">닫기</button></div>', { see: () => go(A.run.kind === 'camera' && !A.run.stopped ? 'capture' : 'result') });
    if (engine.real) {
      if (A.asking) return; A.asking = true; const wait = setTimeout(() => toast('서버를 확인하는 중입니다'), 700), st = await engine.check(); clearTimeout(wait); A.asking = false; const bad = engine.server.needsKey && !engine.key ? ['접속 열쇠가 없습니다', '받은 주소를 # 뒤까지 그대로 넣으세요.'] : { off: ['서버에 닿지 않습니다', '인터넷 연결을 확인하세요. 서버가 꺼졌거나 주소가 바뀌었을 수 있습니다.'], closing: ['서버가 곧 꺼집니다', '새로 시작할 수 없습니다.'], failed: ['서버가 모델을 불러오지 못했습니다', '서버를 다시 켜야 합니다.'] }[st];
      return bad ? dialog(`<h2>${bad[0]}</h2><p>${bad[1]}</p><div class="row"><button class="main" data-act="addr">주소 바꾸기</button><button data-act="no">닫기</button></div>`, { addr: () => setTimeout(connectDialog) }) : fn();
    }
    if (engine.server.state === 'on') return fn();
    if (engine.server.state === 'preparing') { A.pending = { what, fn }; go('home'); return toast('서버가 켜지면 바로 시작합니다'); }
    dialog(`<h2>서버가 꺼져 있습니다</h2><p>${HOLD_MIN}분 동안 켜면 약 ${usd(engine.price * HOLD_MIN / 60)}입니다. 켜지는 대로 바로 시작합니다.</p><div class="row"><button class="main" data-act="on">켜고 시작</button><button data-act="no">닫기</button></div>`, { on: () => { A.pending = { what, fn }; engine.power(true, HOLD_MIN); go('home'); } });
  }

  // ---------------------------------------------------------------- which engine
  function useEngine(e) {
    if (engine) engine.close(); engine = e; A.pending = null; engine.on(heard); if (e.real) engine.isDrawn = drawnNow;
    document.body.classList.toggle('real', !!e.real); $('fake').textContent = e.real ? '서버 연결됨' : '시안: 가짜 자료'; $('sample').hidden = !!e.real; $('capsetnote').hidden = !!e.real; $('capsend').textContent = e.real ? '사진은 서버로 전송됩니다. 사람, 화면, 서류가 보이지 않게 하세요.' : '사람, 화면, 서류가 보이지 않게 하세요. 이 시안에서는 사진을 보내지 않습니다.'; label();
  }
  function label() { if (engine.real) $('fake').textContent = A.run && A.run.real && A.run.server ? (A.run.server.stand_in ? '연결 시험용 서버' : '진짜 서버') : '서버 연결'; }
  const SAVED = 'live-server'; // address and key, for this tab only
  const remember = (v) => { try { if (v) sessionStorage.setItem(SAVED, JSON.stringify(v)); else sessionStorage.removeItem(SAVED); } catch { /* fine */ } };
  const recall = () => { try { return JSON.parse(sessionStorage.getItem(SAVED)); } catch { return null; } };
  function connectDialog(given = '') {
    if (A.run && A.run.live) return toast('처리 중인 시험이 끝난 뒤에 바꿀 수 있습니다');
    dialog(`<h2>진짜 서버에 연결</h2><p>받은 주소를 # 뒤까지 그대로 붙여 넣으세요. 연결하면 고른 영상에서 뽑은 사진이 그 서버로 전송됩니다.</p><label>서버 주소<input type="text" id="addr" inputmode="url" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" value="${esc(given)}" placeholder="https://.../#t=..."></label><p class="bad" id="addrbad" role="alert"></p><div class="row" style="margin-top:14px"><button class="main" data-act="go" data-keep="1">연결</button><button data-act="no">닫기</button></div>${engine.real ? '<button class="plain wide" data-act="draft" style="margin-top:10px">시안(가짜 자료)으로 보기</button>' : ''}`, {
      go: () => { const v = parseAddress($('addr').value); if (v.error) { $('addrbad').textContent = v.error; return; } $('dlg').close(); remember(v); useEngine(new RealEngine(v)); chip(); go('home'); },
      draft: () => { remember(null); useEngine(new FakeEngine()); chip(); go('home'); } });
  }
  async function boot() {
    const h = new URLSearchParams(location.hash.slice(1)), key = h.get('t') || h.get('k') || '', web = /^https?:$/.test(location.protocol) && !document.querySelector('meta[name="live-draft"]'), given = new URLSearchParams(location.search).get('server'), kept = recall(); let e = null, ask = '';
    if (given) { const v = parseAddress(given); if (!v.error) { if (kept && kept.base === v.base) e = new RealEngine({ base: v.base, key: key || kept.key }); else if (v.base === location.origin) e = new RealEngine({ base: v.base, key }); else ask = `${v.base}/${key ? `#t=${key}` : ''}`; } } // another address out of a link: the person says yes first, pictures would go there
    else if (kept) e = new RealEngine(kept);
    else if (web) { e = new RealEngine({ base: location.origin, key }); if (!key) { const h0 = await Promise.race([e.health(), new Promise((ok) => setTimeout(ok, 2500))]); if (!h0 || h0.instance == null) { e.close(); e = null; } } } // this page came from an engine server
    useEngine(e || new FakeEngine()); $('nojs').hidden = true; $('app').hidden = false; chip(); go('home'); if (ask) connectDialog(ask);
  }
  addEventListener('hashchange', () => { if (!(A.run && A.run.live)) location.reload(); });

  // ---------------------------------------------------------------- 2 upload
  function drawUpload() {
    document.querySelectorAll('.seg [data-kind]').forEach((b) => b.setAttribute('aria-checked', b.dataset.kind === A.kind));
    const v = A.kind === 'video'; $('file').accept = v ? 'video/*,.mov,.mp4,.m4v,.webm' : 'image/*,.jpg,.jpeg,.png,.heic'; $('file').multiple = !v;
    $('dropt').textContent = A.pick ? (v ? '다른 영상 고르기' : '다른 사진 고르기') : v ? '영상 고르기' : '사진 여러 장 고르기'; $('droph').textContent = v ? `MP4, MOV. ${LIMIT_S / 60}분까지. 책상에서는 끌어다 놓아도 됩니다` : 'JPG, PNG. 이름 순서대로 처리합니다. 20장 이상이 좋습니다';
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
    const p = video ? await readVideo(good[0]) : await readPhotos(good.sort((a, b) => a.name.localeCompare(b.name, 'ko', { numeric: true })));
    if (id !== taking) return; A.pick = { ...base, ...p }; drawUpload();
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
    return { n: files.length, seconds: files.length / 2, dim: top && top[0], mixed: sizes.size > 1, bad, unread: !top, thumbs, few: files.length < 10 };
  }
  const usable = () => { const p = A.pick; return p && !p.error && !p.reading && !(p.seconds > LIMIT_S && !p.cut) && (engine.real || !(p.size > LIMIT_GB * 1e9)); };
  const mb = (b) => (b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b > 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`);
  function drawPicked() {
    const p = A.pick, el = $('picked'), v = A.kind === 'video'; if (!p) { el.innerHTML = ''; return; }
    if (p.reading) { el.innerHTML = '<p class="state" style="margin-top:14px">파일을 읽는 중입니다</p>'; return; }
    if (p.error === 'type') { el.innerHTML = `<div class="badbox"><p><b>${esc(p.name)}</b></p><p>${v ? '영상 파일이 아닙니다. MP4나 MOV 파일을 고르세요.' : '사진 파일이 아닙니다. JPG나 PNG 파일을 고르세요.'}</p></div>`; return; }
    const fps = engine.real ? A.opt.fps : 2, rows = [], use = Math.min(p.seconds || 0, LIMIT_S), long = p.seconds > LIMIT_S;
    if (v) rows.push(['길이', p.seconds ? mmss(p.seconds) : '읽지 못함'], ['화면 크기', p.w ? `${p.w} × ${p.h}` : '읽지 못함'], [engine.real ? '뽑아 보낼 사진' : '서버가 뽑아 쓸 사진', p.seconds ? `약 ${num(use * fps)}장 (1초에 ${fps}장)` : engine.real ? '시작하면 확인' : '서버에서 확인']);
    else rows.push(['장수', `${num(p.n)}장`], ['사진 크기', p.dim || '읽지 못함'], ['재생 길이', `${mmss(p.n / fps)} (1초에 ${fps}장으로 봄)`]);
    rows.push(['파일 크기', mb(p.size)]);
    el.innerHTML = `<div class="thumbs"></div><dl class="facts">${rows.map(([a, b]) => `<div><dt>${a}</dt><dd>${b}</dd></div>`).join('')}</dl>
      ${long && !p.cut ? `<div class="badbox"><p><b>영상이 너무 깁니다.</b> 한 번에 ${LIMIT_S / 60}분까지 처리할 수 있습니다.</p><button data-p="cut">앞 ${LIMIT_S / 60}분만 쓰기</button></div>` : ''}${long && p.cut ? `<div class="warnbox"><p>앞 ${LIMIT_S / 60}분만 씁니다.</p></div>` : ''}
      ${!engine.real && p.size > LIMIT_GB * 1e9 ? `<div class="badbox"><p><b>파일이 너무 큽니다.</b> ${LIMIT_GB} GB보다 작은 파일을 고르거나 짧게 잘라 주세요.</p></div>` : ''}
      ${p.unread ? `<div class="warnbox"><p>이 브라우저가 파일 내용을 읽지 못했습니다. 아이폰의 고효율 형식일 수 있습니다. ${engine.real ? '사파리에서 열면 읽힐 수 있습니다.' : '그대로 올리면 서버에서 다시 확인합니다.'}</p></div>` : ''}
      ${p.mixed ? '<div class="warnbox"><p>크기가 다른 사진이 섞여 있습니다. 가장 많은 크기의 사진만 쓰입니다.</p></div>' : ''}${p.few ? '<div class="warnbox"><p>사진이 적습니다. 20장 넘게 넣어야 3D가 잘 나옵니다.</p></div>' : ''}
      <p class="note">파일 이름: ${esc(p.name)}${p.files > 1 ? ` 외 ${p.files - 1}개` : ''}. ${engine.real ? `파일은 이 기기에 남고, 여기서 뽑은 사진만 <b>${esc(engine.host)}</b>로 전송됩니다.` : '<b>시안에서는 이 파일을 처리하지 않습니다.</b> 어디로도 보내지 않고, 결과 화면에는 예시 건물이 나옵니다.'}</p>`;
    for (const t of p.thumbs || []) el.querySelector('.thumbs').append(t);
  }
  $('picked').addEventListener('click', (e) => { if (e.target.closest('[data-p=cut]')) { A.pick.cut = true; drawUpload(); } });
  function drawOpts() {
    if (engine.real) {
      const o = A.opt, len = A.pick && A.pick.seconds ? Math.min(A.pick.seconds, LIMIT_S) : null, sel = (id, t, list, u) => `<label class="inline">${t}<select id="${id}">${list.map((v) => `<option value="${v}"${o[id.slice(2)] === v ? ' selected' : ''}>${v}${u}</option>`).join('')}</select></label>`, last = A.run && A.run.real && A.run.server;
      $('opts').innerHTML = `<fieldset><legend>사진 뽑기</legend>${sel('o-fps', '1초에', [1, 2, 3, 4, 5], '장')}${sel('o-side', '사진 긴 변', [518, 640, 960], ' px')}<p class="note">2장, 640 px가 폰 촬영과 같은 값입니다.</p></fieldset>
        <fieldset><legend>계산 설정</legend><p class="note">창 크기와 정제는 서버를 켤 때 정해지고 이 화면에서는 아직 바꿀 수 없습니다. ${last ? `이 서버: ${serverText(last)}` : '시작하면 결과 화면에 표시합니다.'}</p><p class="note">처리 속도는 실제 속도 하나입니다. 찍는 것처럼 흘려보내 지연을 잽니다.</p></fieldset>
        <p class="note" id="esttime">${len == null ? '' : `사진을 뽑고 ${mmss(len)} 동안 보낸 뒤 마무리합니다. 끝날 때까지 이 화면을 켜 두세요.`}</p><button class="main wide" id="upgo"${usable() ? '' : ' disabled'}>${usable() ? '시작' : A.pick ? '파일을 먼저 바꿔 주세요' : '파일을 먼저 고르세요'}</button>`; return;
    }
    const o = A.opt, radio = (name, val, t, s) => `<label class="opt"><input type="radio" name="${name}" value="${val}"${o[name] === val ? ' checked' : ''}><b>${t}</b><small>${s}</small></label>`;
    const len = A.pick && A.pick.seconds ? Math.min(A.pick.seconds, LIMIT_S) : null, m = len == null ? '' : `계산은 대략 ${mmss(o.pace === 'real' ? len + 15 : len * 0.6 + 15)} 걸립니다(추정, 올리는 시간 제외).`;
    $('opts').innerHTML = `<fieldset><legend>어떻게 계산할까요</legend>${Object.entries(PRESET).map(([k, [t, s]]) => radio('preset', k, t, s)).join('')}</fieldset>
      <fieldset><legend>화질 정제</legend><label class="opt"><input type="checkbox" id="refine"${o.refine ? ' checked' : ''}><b>구간마다 한 번 더 다듬기</b><small>먼저 점을 보여 주고, 몇 초 뒤 다듬은 점을 덧그립니다</small></label></fieldset>
      <fieldset><legend>처리 속도</legend>${radio('pace', 'real', '실제 속도', '지금 찍는 것처럼 흘려보내 지연을 봅니다')}${radio('pace', 'max', '최대 속도', '결과만 빨리 봅니다. 지연 수치는 나오지 않습니다')}</fieldset>
      <p class="note" id="esttime">${m}</p><button class="main wide" id="upgo"${usable() ? '' : ' disabled'}>${usable() ? '올리고 시작' : A.pick ? '파일을 먼저 바꿔 주세요' : '파일을 먼저 고르세요'}</button>`;
  }
  $('opts').addEventListener('submit', (e) => e.preventDefault());
  $('opts').addEventListener('change', (e) => { const t = e.target; if (t.id === 'o-fps' || t.id === 'o-side') { A.opt[t.id.slice(2)] = +t.value; drawPicked(); } else if (t.id === 'refine') A.opt.refine = t.checked; else A.opt[t.name] = t.value; try { localStorage.setItem('live-opt', JSON.stringify(A.opt)); } catch { /* fine */ } const id = t.id, v = t.value; drawOpts(); const f = id ? $(id) : document.querySelector(`#opts [value="${v}"]`); if (f) f.focus(); });
  $('opts').addEventListener('click', (e) => { if (e.target.id !== 'upgo') return; const p = A.pick, k = A.kind; withServer(`${KIND[k]} ${p.name}`, () => startRun({ name: p.name.replace(/\.[^.]+$/, ''), kind: k, seconds: Math.min(p.seconds || 30, LIMIT_S), files: p.list })); });

  // ---------------------------------------------------------------- one run
  function startRun({ name, kind, seconds, sample, files, source, cam }) {
    const id = `r${Date.now()}`; for (const v of SRC.values()) if (v.source !== source) v.source = null; // the pictures of one file at a time; the file itself stays with the page
    if (files) SRC.set(id, { name, kind, seconds, files, source: null });
    if (engine.real) {
      const capture = cam ? { fps: +$('c-fps').value, side: +$('c-side').value, gps: $('c-gps').checked } : { fps: A.opt.fps, side: A.opt.side };
      const r = A.run = { id, at: Date.now(), name, kind, real: true, opts: { kind, pace: 'real', refine: true, ...capture }, events: [], status: [], live: true, phase: kind === 'camera' ? 'connect' : 'extract', final: null, conn: 'connecting', stopped: kind !== 'camera', done: 0, server: null };
      r.job = engine.start({ kind, files, source, capture, video: $('video'), ...cam }); if (files) SRC.get(id).source = r.job.src; A.follow = true; shown = null; chip(); label(); if (kind !== 'camera') go('result'); return;
    }
    const o = { ...A.opt, kind, seconds: Math.max(6, Math.min(40, seconds)) };
    if (kind === 'camera') o.pace = 'real';
    A.run = { id, at: Date.now(), name, kind: sample ? 'sample' : kind, opts: o, shortened: seconds > 40, events: [], status: [], live: true, phase: 'upload', final: null, spent0: engine.server.spent, conn: 'ok', stopped: kind !== 'camera', done: 0 };
    A.run.kind = kind === 'camera' ? 'camera' : A.run.kind; engine.start(o); A.follow = true; shown = null; chip(); if (kind !== 'camera') go('result');
  }
  const headOf = (e) => e.head || (e.head = e.buf ? unpack(e.buf)[0] : null);
  const drawnNow = (ev) => { const p = document.hidden ? null : A.screen === 'capture' ? capPlayer : A.screen === 'result' ? player : null, r = A.run; if (!p || !r || p.events !== r.events) return false; const k = r.events.indexOf(ev); return k >= 0 && k < p.i; };
  function heard(type, d) {
    const r = A.run;
    if (type === 'server') { chip(); if (A.screen === 'home') drawServer(); if (engine.real) return; if (d.state === 'on') { A.warned = false; if (A.pending) { const p = A.pending; A.pending = null; p.fn(); } else if (d.since < 60 && A.screen !== 'home') toast('서버가 켜졌습니다'); } if (d.state === 'failed') { A.pending = null; if (A.screen !== 'home') toast('서버를 켜지 못했습니다. 시작 화면에서 다시 켜 보세요'); } }
    else if (type === 'tick') { if (engine.real) { if (r && r.live) drawLive(); return; } const k = Math.floor(d.left); if (k !== A.lastSec) { A.lastSec = k; chip(); if (d.state === 'on' && d.left < 120 && !A.warned && !A.pending) { A.warned = true; if (A.screen !== 'home') toast('서버가 2분 안에 꺼집니다. 시작 화면에서 늘릴 수 있습니다'); } } if (A.screen === 'home') tickServer(); }
    else if (type === 'autooff') toast('정한 시간이 지나 서버를 껐습니다');
    else if (!r) return;
    else if (type === 'phase') { r.phase = d.phase; r.done = 0; if (A.screen === 'result') drawRun(); }
    else if (type === 'progress') { r.done = d.done; r.n = d.n; r.of = d.of; if (A.screen === 'result') drawSteps(); }
    else if (type === 'conn') { r.conn = d.state; r.connWhy = d.message; if (d.welcome) { r.server = d.welcome; if (d.state === 'ok') { chip(); label(); } } if (d.state === 'gone') endRun('연결이 끊어진 채 돌아오지 않아 여기까지의 결과만 남겼습니다'); else { if (d.state === 'back') { toast('다시 연결됐습니다'); r.conn = 'ok'; } drawLive(); } }
    else if (type === 'cancelled') endRun(d.message ? `${d.message}` : d.why === 'server' ? '서버가 꺼져 여기까지의 결과만 남겼습니다' : '그만두어 여기까지의 결과만 남겼습니다');
    else if (type === 'message') { r.events.push(engine.real ? d : d.msg ? { t: d.t, msg: d.msg } : { t: d.t, buf: d.buf }); if (d.msg && d.msg.type === 'final') { r.final = d.msg; return endRun(d.msg.error); } if (d.msg) r.status.push(d); drawLive(); }
  }
  async function endRun(why) {
    const r = A.run; if (!r || !r.live) return; r.live = false; r.why = why || ''; r.cost = r.real ? null : engine.server.spent - r.spent0; if (r.real) { const j = r.job; r.taken = Array.from(j.taken, (t) => (t - j.t0) / 1000); r.page = r.final ? r.final.page : j.page(); r.how = j.src ? { how: j.src.how, took_s: j.src.took, skipped: j.src.skipped, total: j.src.total } : null; r.short = j.short; if (!why && j.why) r.note = j.why; r.job = null; r.stopped = true; label(); trim(r); } if (r.kind === 'camera') closeCamera(); chip();
    r.cut = !r.final || !!r.final.error; r.phase = 'done'; const has = r.events.some((e) => e.buf);
    if (has) { r.saved = await Store.put(record(r)); if (!r.saved) toast('이 브라우저는 저장을 막아 두어, 창을 닫으면 기록이 사라집니다'); }
    A.follow = false; if (A.screen === 'capture' || A.screen === 'result') { shown = null; go('result'); } else toast('시험이 끝났습니다. 결과 화면에서 볼 수 있습니다');
  }
  const record = (r) => ({ id: r.id, at: r.at, name: r.name, kind: r.kind, opts: r.opts, events: r.events.map((e) => (e.msg ? { t: e.t, msg: e.msg } : { t: e.t, buf: e.buf, ...(e.s == null ? {} : { s: e.s }) })), final: r.final, cost: r.cost, why: r.why, cut: r.cut, memo: r.memo || '', shortened: r.shortened, fake: !r.real, ...(r.real ? { real: true, server: r.server, taken: r.taken, page: r.page, how: r.how, short: r.short, note: r.note } : {}) });
  // after a reconnect the server sends the whole map again: a very long record drops what came before the last such point
  function trim(r) { const size = r.events.reduce((a, e) => a + (e.buf ? e.buf.byteLength : 0), 0); if (size < 60e6) return; let k = -1; r.events.forEach((e, i) => { if (e.buf && headOf(e).type === 'map' && headOf(e).reset) k = i; }); if (k > 0) r.events = r.events.filter((e, i) => i >= k || e.msg); }

  // ---------------------------------------------------------------- 3 capture
  let capView, capPlayer, fakeCam, stream = null, camGen = 0;
  function drawCapture() { const live = A.run && A.run.live && A.run.kind === 'camera' && !A.run.stopped; $('capintro').hidden = live; $('caplive').hidden = !live; }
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
  function stopCapture() { const r = A.run; if (!r || r.stopped) return; r.stopped = true; r.name = `촬영 ${mmss(engine.job.t)}`; engine.stop(); closeCamera(); go('result'); }
  $('capstop').onclick = stopCapture;
  addEventListener('pagehide', closeCamera);
  const lastOf = (r, t = Infinity) => { let s = null; for (const e of r.events) { if (e.t > t) break; if (e.msg && e.msg.type === 'status') s = e.msg; } return s; };
  const capAt = (r, f, rate = 1) => (!r.real ? f / 2 / rate : r.taken ? r.taken[f] : r.job && r.job.taken[f] != null ? (r.job.taken[f] - r.job.t0) / 1000 : null);
  function delays(r) { if (r.real) { let seen = -1; const out = []; for (const e of r.events) { if (e.s == null || headOf(e).type !== 'map' || headOf(e).covers !== headOf(e).update) continue; const f = headOf(e).tracking.newest_frame, c = capAt(r, f); if (f > seen && c != null) { seen = f; out.push({ t: e.s, v: e.s - c }); } } return out; } // only what was really drawn
    const fps = 2, rate = r.opts.pace === 'max' && r.opts.kind !== 'camera' ? null : 1; if (!rate) return []; return r.events.filter((e) => e.buf && headOf(e).type === 'map').map((e) => ({ t: e.t, v: e.t - headOf(e).tracking.newest_frame / fps })); }
  const statsHtml = (a) => a.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
  function drawCapLive() {
    const r = A.run; if (A.screen !== 'capture' || !r || !engine.job) return; const t = engine.job.t, s = lastOf(r), d = delays(r).slice(-1)[0], c = capView.cloud;
    capPlayer.events = r.events; capPlayer.seek(t);
    $('camtag').textContent = `${stream ? '카메라' : '가짜 카메라'} ${mmss(t)} / 5:00`; $('camnote').textContent = r.camNote || ''; $('camnote').hidden = !r.camNote; $('maptag').textContent = c.n || c.provN ? `점 ${num(c.n)}개${c.provN ? `, 노랑은 잠정 ${num(c.provN)}개` : ''}${c.refN ? `, 초록은 다듬은 곳 ${c.ref.size}군데` : ''}` : '첫 점을 기다리는 중입니다';
    const [text, cls] = stateText(r, s); $('capstate').textContent = text; $('capstate').className = `state ${cls}`;
    if (r.real) { const j = engine.job, p = j.page(), last = j.first[j.first.length - 1], lost = s ? s.lost + s.late + Object.values(s.rejected).reduce((a, b) => a + b, 0) : 0; if (r.server && r.server.stand_in) $('maptag').textContent = `연결 시험용 가짜 3D (찍은 장소가 아님). ${$('maptag').textContent}`; $('capstats').innerHTML = statsHtml([['촬영→화면', sec(last)], ['전송 왕복', sec(p.rtt_ms)], ['보낸 사진', num(p.sent)], ['버린 사진', num(p.dropped + lost)]]); return; }
    $('capstats').innerHTML = statsHtml([['촬영→화면', d ? sec(d.v * 1000) : '–'], ['전송 왕복', s ? sec(s.rtt_ms) : '–'], ['보낸 사진', num(s ? s.received : 0)], ['서버 부하', s ? s.load.toFixed(2) : '–']]);
  }
  const ENDED = { limit_time: '한 번에 처리할 수 있는 시간이 지나 마쳤습니다', limit_frames: '한 번에 처리할 수 있는 장수를 채워 마쳤습니다', limit_bytes: '한 번에 보낼 수 있는 양을 채워 마쳤습니다', limit_disk: '서버 저장 공간이 부족해 마쳤습니다', no_frames: '사진이 1분 동안 오지 않아 마쳤습니다', resume_timeout: '연결이 오래 끊겨 그때까지 받은 것으로 마쳤습니다', server: '서버가 꺼지면서 마쳤습니다' };
  function realState(r, s) {
    if (!r.live) { const f = r.final || {}, drop = (r.page || {}).dropped; if (r.cut) return [r.why || '중간에 끝났습니다', 'bad']; if (!f.n_keyframes) return ['사진이 적어 3D를 만들지 못했습니다. 20초 넘는 영상으로 해 보세요', 'bad']; const t = r.note || ENDED[f.stopped_by] || (r.short ? '서버의 시간 제한까지만 보냈습니다' : '끝났습니다'); return [drop ? `${t}. 회선이 느려 사진 ${num(drop)}장을 건너뛰었습니다` : t, drop ? 'warn' : 'ok']; }
    if (r.phase === 'extract') return [r.of ? `${r.kind === 'photos' ? '사진을 읽는' : '영상에서 사진을 뽑는'} 중입니다 (${num(r.n || 0)} / ${num(r.of)}장)` : '파일을 여는 중입니다', 'ok'];
    if (r.conn === 'lost') return ['연결이 끊겨 다시 잇는 중입니다. 30초 안에 이으면 그대로 이어집니다', 'warn']; if (r.conn === 'waiting') return [`${r.connWhy}. 자리가 나면 저절로 시작합니다`, 'warn'];
    if (r.conn === 'connecting' || r.phase === 'connect') return ['서버에 연결하는 중입니다', 'ok'];
    if (r.phase === 'accuracy') return ['라이브 결과를 한꺼번에 계산한 것과 비교하는 중입니다', 'ok']; if (r.phase === 'save') return ['결과를 정리하는 중입니다', 'ok'];
    if (r.phase !== 'map') return [s && s.segments > s.refined ? `다듬는 중입니다 (${s.refined} / ${s.segments} 구간)` : '마지막 부분을 계산하는 중입니다', 'ok'];
    const j = engine.job, turned = j && j.rejected.size_changed; if (turned && turned !== r.turned) { r.turned = turned; return ['폰을 돌리면 이어 찍을 수 없습니다. 처음 방향으로 되돌리세요', 'warn']; }
    if (s && s.tracking === 'failed') return ['서버에서 3D 계산이 실패하고 있습니다', 'bad']; if (s && s.tracking === 'degraded') return [r.kind === 'camera' ? '정렬이 불안정합니다. 옆으로 조금 움직이세요' : '정렬이 불안정한 구간입니다', 'warn'];
    if (j && j.linkLate) return ['전송이 막혀 사진이 늦게 가고 있습니다', 'warn']; if (s && s.late_cause === 'link') return ['늦게 도착한 사진을 따라잡는 중입니다', 'warn']; if (s && s.behind_s > 3) return [`서버가 약 ${Math.round(s.behind_s)}초 밀리고 있습니다`, 'warn'];
    if (!s || s.tracking === 'waiting') return ['첫 점을 만드는 중입니다', 'ok']; return [r.kind === 'camera' ? '찍는 중입니다. 천천히 옆으로 움직이세요' : `실제 속도로 보내며 3D를 계산하는 중입니다 (${num(r.n || 0)} / ${num(r.of || 0)}장)`, 'ok'];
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
    const key = `${r.id}${r.live}`; if (shown !== key) { shown = key; player.load(r.events); if (!r.live) { player.frame(); A.t = Infinity; } drawDownloads(); $('stats').innerHTML = ''; }
    player.events = r.events; timeFacts(r);
    if (r.live && A.follow) A.t = engine.job ? Math.max(0, engine.job.t) : T.end;
    A.t = Math.min(A.t == null ? T.end : A.t, T.end); drawAt();
    $('resname').textContent = r.name; $('rescancel').hidden = !r.live; drawSteps();
    lineChart('chart1', T.delay, { top: 0, unit: '초', digits: 1, empty: r.opts.pace === 'max' && r.opts.kind !== 'camera' ? '최대 속도로 돌려 지연을 재지 않습니다' : '첫 점이 나오면 그려집니다' }); $('cap1').innerHTML = '촬영에서 화면까지 <span>초, 갱신마다 가장 새 사진</span>';
    lineChart('chart2', T.load, { top: 1.2, ref: 1, refText: '1을 넘으면 밀림', unit: '', digits: 2, empty: '계산이 시작되면 그려집니다' }); $('cap2').innerHTML = '서버 부하 <span>1 = 쉴 틈 없음</span>';
    cursor('chart1', A.t); cursor('chart2', A.t); if ($('numbers').open || !r.live) drawNumbers();
  }
  function timeFacts(r) { // for every photo that became a keyframe: when provisional, confirmed, refined
    const kf = new Map(), rate = r.real ? 1 : r.opts.pace === 'max' && r.opts.kind !== 'camera' ? 0.9 / window.LiveFake.PRESETS[r.opts.preset].load : 1; let nf = -1;
    for (const e of r.events) { const h = headOf(e); if (!h) continue;
      if (h.type === 'preview') for (const [f] of h.frames) { const k = kf.get(f) || {}; if (k.p == null) k.p = e.t; kf.set(f, k); }
      if (h.type === 'map') { for (const c of h.cams) { const k = kf.get(c[0]) || {}; k.c = e.t; kf.set(c[0], k); } nf = Math.max(nf, h.tracking.newest_frame); }
      if (h.type === 'refined') for (const [f, k] of kf) if (f >= h.frame_range[0] && f <= h.frame_range[1]) k.r = e.t; }
    const last = r.events.length ? r.events[r.events.length - 1].t : 0, now = r.live && engine.job ? Math.max(0, engine.job.t) : last;
    T = { rate, kf, end: Math.max(now, 0.1), delay: delays(r), load: r.events.filter((e) => e.msg && e.msg.type === 'status' && e.msg.load > 0).map((e) => ({ t: e.t, v: e.msg.load })), film: (nf + 1) / 2 / rate };
  }
  const noteText = (r) => (r.real ? (r.server && r.server.stand_in ? `연결 시험용 서버입니다. 사진은 진짜로 오갔지만 아래 3D는 ${r.kind === 'camera' ? '찍은 장소' : '올린 자료'}가 아니라 시험용 가짜 건물입니다.` : '') : r.kind === 'sample' ? '' : `시안이라 ${r.kind === 'camera' ? '찍은 화면' : '올린 파일'}은 처리하지 않았습니다. 아래 3D는 예시 건물입니다. 진짜 3D는 서버에 연결한 뒤부터 나옵니다.`);
  function drawAt() { // everything that follows the time cursor
    const r = A.run, t = A.t; player.seek(t, !r.live); { const txt = noteText(r), mn = $('mocknote'); mn.hidden = !txt; if (mn.textContent !== txt) mn.textContent = txt; } if (!r.live && !view.center) player.frame(); const c = view.cloud, any = c.n || c.provN;
    $('viewhint').hidden = !!any; if (!any) $('viewhint').textContent = r.live ? (r.real && r.phase === 'extract' ? '사진을 뽑고 있습니다. 조금 뒤 첫 점이 나옵니다' : '첫 점을 기다리는 중입니다') : r.events.some((e) => e.buf) ? '이 시각에는 아직 점이 없습니다' : '점이 만들어지기 전에 끝났습니다';
    const lay = [['prov', '잠정', c.provN, '<circle cx="6" cy="8" r="4.5" fill="#f0b23e"/>'], ['map', '확정', c.n, '<path d="M2 4h8v8H2z" fill="#cfd8d6"/>'], ['ref', '다듬음', c.refN, '<path d="M6 1.5l5 6-5 6-5-6z" fill="#2fb67c"/>']];
    if ($('layers').children.length !== 3) $('layers').innerHTML = lay.map(([k]) => `<button data-l="${k}"></button>`).join('');
    lay.forEach(([k, n, v, ic], i) => { const b = $('layers').children[i], html = `<svg viewBox="0 0 12 15" aria-hidden="true">${ic}</svg>${n}<b>${num(v)}개</b>`; if (b.dataset.h !== html) { b.innerHTML = html; b.dataset.h = html; } b.setAttribute('aria-pressed', view.show[k]); });
    const s = lastOf(r, t), max = !T.delay.length && r.opts.pace === 'max', d = T.delay.filter((x) => x.t <= t).slice(-1)[0], past = T.delay.filter((x) => x.t <= t).map((x) => x.v).sort((a, b) => a - b), med = past[past.length >> 1];
    $('stats').innerHTML = statsHtml([max ? ['처리 속도 (찍은 길이의 몇 배)', `${T.rate.toFixed(1)}<small> 배</small>`] : ['촬영→화면, 이 시각까지 중앙값', med == null ? '–' : sec(med * 1000)], max ? ['계산에 걸린 시간', mmss(t)] : ['촬영→화면, 가장 최근', d ? sec(d.v * 1000) : '–'], ['서버 부하', s ? (s.load || (T.load.filter((x) => x.t <= t).slice(-1)[0] || { v: 0 }).v).toFixed(2) : '–'], [r.real ? '서버가 받은 사진' : '쓴 사진', `${num(s ? s.received : 0)}<small> 장</small>`]]);
    const [text, cls] = stateText(r, s); const full = !r.live && !r.cut && r.shortened ? '끝났습니다. 시안이라 앞 40초만 흉내 냈습니다' : text; if ($('resstate').textContent !== full) $('resstate').textContent = full; $('resstate').className = `state ${cls}`;
    $('clock').textContent = `${mmss(t)} / ${mmss(T.end)}`; $('seek').max = T.end; $('seek').value = t; $('seek').setAttribute('aria-valuetext', `${Math.round(t)}초`);
    $('play').innerHTML = A.playing ? '<svg viewBox="0 0 20 20"><path d="M4 3h4v14H4zM12 3h4v14h-4z"/></svg>' : '<svg viewBox="0 0 20 20"><path d="M5 2l12 8-12 8z"/></svg>'; $('play').setAttribute('aria-label', A.playing ? '멈춤' : '재생'); $('play').disabled = r.live;
    drawStrip(t); cursor('chart1', t); cursor('chart2', t);
  }
  // the time band: one column per photo, at the time it was taken; height AND colour say how far it has come at the cursor
  function drawStrip(t) {
    const w = $('strip').clientWidth || 300, x = (v) => (v / T.end) * w, ks = [...T.kf].sort((a, b) => a[0] - b[0]); let g = `<rect x="0" y="31" width="${w}" height="1" fill="#52656b"/>`;
    ks.forEach(([f, k], i) => { const a = capAt(A.run, f, T.rate), b = (ks[i + 1] && capAt(A.run, ks[i + 1][0], T.rate)) || Math.min(T.end, a + 0.5 / T.rate); if (a == null || a > t) return; const st = k.r <= t ? ['#2fb67c', 32] : k.c <= t ? ['#cfd8d6', 21] : k.p <= t ? ['#f0b23e', 11] : ['#52656b', 4], ww = Math.max(1, x(b) - x(a) - (x(b) - x(a) > 4 ? 1 : 0)); g += `<rect x="${x(a).toFixed(1)}" y="${32 - st[1]}" width="${ww.toFixed(1)}" height="${st[1]}" fill="${st[0]}"/>`; });
    const c = Math.max(6, Math.min(w - 6, x(t))); $('stripsvg').innerHTML = `${g}<path d="M${c} 0v32" stroke="#fff" stroke-width="2"/><circle cx="${c}" cy="38" r="7" fill="#fff"/>`; $('stripsvg').setAttribute('style', 'overflow:visible');
  }
  const seekTo = (t) => { A.follow = A.run.live && t >= T.end - 0.4; A.t = t; drawAt(); };
  $('seek').oninput = () => { pause(); seekTo(+$('seek').value); };
  let raf = 0; function pause() { A.playing = false; cancelAnimationFrame(raf); }
  $('play').onclick = () => { if (A.playing) { pause(); return drawAt(); } if (A.t >= T.end - 0.1) A.t = 0; A.playing = true; let p = performance.now(); const f = (n) => { if (!A.playing) return; A.t = Math.min(T.end, A.t + (n - p) / 1000 * 4); p = n; if (A.t >= T.end) A.playing = false; drawAt(); if (A.playing) raf = requestAnimationFrame(f); }; raf = requestAnimationFrame(f); drawAt(); }; // four times faster than it happened
  $('layers').onclick = (e) => { const b = e.target.closest('[data-l]'); if (b) { view.show[b.dataset.l] = !view.show[b.dataset.l]; view.request(); drawAt(); } };
  document.querySelector('.zoom').onclick = (e) => { const z = e.target.dataset.z; if (z) z === 'home' ? view.home() : view.turn(0, 0, +z); };
  $('solid').onclick = () => { view.show.solid = !view.show.solid; $('solid').setAttribute('aria-pressed', view.show.solid); $('solid').textContent = view.show.solid ? '사진 색으로 보기' : '상태 색으로 보기'; view.request(); };
  $('rescancel').onclick = () => engine.real ? dialog('<h2>시험을 그만둘까요?</h2><p>마무리를 기다리면 끝 수치까지 남습니다. 바로 그만두면 여기까지 받은 3D만 남습니다.</p><div class="row"><button class="main" data-act="end">여기까지로 마무리</button><button class="stop" data-act="y">바로 그만두기</button></div><button class="plain wide" data-act="n" style="margin-top:10px">계속하기</button>', { end: () => { const j = engine.job; if (j && !j.running) engine.cancel('user'); else engine.stop('그만두기를 눌러 여기까지로 마쳤습니다'); }, y: () => engine.cancel('user') }) : dialog('<h2>시험을 그만둘까요?</h2><p>여기까지의 결과는 기록에 남습니다.</p><div class="row"><button class="stop" data-act="y">그만두기</button><button data-act="n">계속하기</button></div>', { y: () => engine.cancel('user') });
  addEventListener('resize', () => { if (A.screen === 'result' && A.run) drawRun(); });
  function drawSteps() {
    if (A.run.real) {
      const r = A.run, use = r.kind === 'camera' ? ['map', 'refine', 'save'] : ['extract', 'map', 'refine', 'save'], N = { extract: r.kind === 'photos' ? '사진 읽기' : '사진 뽑기', map: '보내며 3D 계산', refine: '남은 계산', save: '정리' }, at = use.indexOf({ connect: 'map', accuracy: 'save' }[r.phase] || r.phase), s = lastOf(r), done = r.phase === 'refine' ? (s && s.segments ? s.refined / s.segments : 0) : r.done || 0;
      $('steps').hidden = !r.live; if (!r.live) return; $('steps').innerHTML = use.map((k, i) => `<li class="${i < at ? 'did' : i === at ? 'now' : ''}"><i style="${i === at ? `width:${Math.round(100 * done)}%` : ''}"></i>${N[k]}</li>`).join('');
      if (r.phase === 'extract' || r.phase === 'map') { const [x, c] = stateText(r, s); if ($('resstate').textContent !== x) $('resstate').textContent = x; $('resstate').className = `state ${c}`; } return;
    }
    const r = A.run, all = r.kind === 'camera' ? ['map', 'refine', 'save'] : ['upload', 'extract', 'map', 'refine', 'save'], N = { upload: '올리기', extract: r.kind === 'photos' ? '사진 정리' : '사진 뽑기', map: '3D 계산', refine: '다듬기', save: '정리' }, use = all.filter((k) => k !== 'refine' || r.opts.refine), at = use.indexOf(r.phase);
    $('steps').hidden = !r.live; if (!r.live) return;
    const j = engine.job, done = r.phase === 'map' && r.opts.kind !== 'camera' && j ? Math.min(1, j.t / j.sim.span) : r.phase === 'refine' ? (lastOf(r) || { refined: 0 }).refined / Math.max(1, (lastOf(r) || { segments: 1 }).segments) : r.done || 0;
    $('steps').innerHTML = use.map((k, i) => `<li class="${i < at ? 'did' : i === at ? 'now' : ''}"><i style="${i === at ? `width:${Math.round(100 * done)}%` : ''}"></i>${N[k]}</li>`).join('');
    if (r.phase === 'upload' || r.phase === 'extract') { const [x] = stateText(r); if ($('resstate').textContent !== x) $('resstate').textContent = x; }
  }
  const charts = {};
  function lineChart(id, pts, o) {
    const el = $(id), w = el.clientWidth || 340, h = el.clientHeight || 120, L = 30, R = 10, B = 20, Tp = 8, hi = Math.max(o.top, ...pts.map((p) => p.v)) * 1.12 || 1, x = (t) => L + (t / T.end) * (w - L - R), y = (v) => h - B - (v / hi) * (h - B - Tp);
    if (!pts.length) { el.innerHTML = `<p class="note">${o.empty}</p>`; delete charts[id]; return; }
    const step = [0.2, 0.5, 1, 2, 5].find((s) => hi / s <= 4) || 10, xs = [5, 10, 15, 30, 60, 120].find((s) => T.end / s <= 6) || 300; let g = '';
    for (let v = 0; v <= hi; v += step) g += `<path d="M${L} ${y(v)}H${w - R}" stroke="#2f3c41"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${+v.toFixed(1)}</text>`;
    for (let t = 0; t <= T.end; t += xs) g += `<text x="${x(t)}" y="${h - 4}" text-anchor="middle">${mmss(t)}</text>`;
    if (o.ref) g += `<path d="M${L} ${y(o.ref)}H${w - R}" stroke="#f0b23e" stroke-dasharray="5 4"/><text x="${w - R}" y="${y(o.ref) - 5}" text-anchor="end">${o.refText}</text>`;
    el.innerHTML = `<svg role="img" aria-label="${$(id === 'chart1' ? 'cap1' : 'cap2').textContent}">${g}<path d="M${pts.map((p) => `${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join('L')}" fill="none" stroke="#3a9fd0" stroke-width="2" stroke-linejoin="round"/><g class="cur"></g></svg><div class="tip" hidden></div>`;
    charts[id] = { pts, x, y, w, h, L, R, B, o };
    const at = (e) => Math.max(0, Math.min(T.end, (e.clientX - el.getBoundingClientRect().left - L) / (w - L - R) * T.end));
    el.onpointermove = (e) => { const t = at(e), p = pts.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a)), tip = el.querySelector('.tip'); if (!tip) return; tip.hidden = false; tip.textContent = `${mmss(p.t)}에 ${p.v.toFixed(o.digits)}${o.unit}`; tip.style.left = `${Math.min(w - tip.offsetWidth, Math.max(0, x(p.t) - tip.offsetWidth / 2))}px`; };
    el.onpointerleave = () => { const tip = el.querySelector('.tip'); if (tip) tip.hidden = true; }; el.onclick = (e) => { pause(); seekTo(at(e)); };
  }
  function cursor(id, t) { const c = charts[id], g = document.querySelector(`#${id} .cur`); if (!c || !g) return; const p = c.pts.filter((q) => q.t <= t).slice(-1)[0]; g.innerHTML = `<path d="M${c.x(t)} 8V${c.h - c.B}" stroke="#fff" stroke-opacity=".6"/>${p ? `<circle cx="${c.x(p.t)}" cy="${c.y(p.v)}" r="5" fill="#3a9fd0" stroke="#0f1416" stroke-width="2"/>` : ''}`; }
  const serverText = (w) => `${w.stand_in ? '연결 시험용 가짜 모델' : w.method || '모델 모름'}, ${(PRESET[w.preset] || [w.preset || '설정 모름'])[0]} (사진 ${w.window}장씩, ${w.stride}장마다)`;
  function realFacts(r) { // same names as facts() where the meaning is the same: the comparison joins them by name
    const f = r.final || {}, p = r.page || {}, ln = f.lane || {}, t2 = f.t2, ac = f.accuracy, tr = ac && ac.trajectory, L = f.legs_ms || {}, first = (f.first_points || {}).session, s = lastOf(r) || {}, last = r.events.filter((e) => e.buf && headOf(e).type === 'map').slice(-1)[0], ms = (v) => (v == null ? '–' : sec(v)), leg = (k) => (L[k] ? L[k].median : null), film = r.kind !== 'camera', n = (v) => (v == null ? '–' : v), row = (a, b, v) => [a, b, ms(v), v == null ? null : v, 1];
    return [row('촬영에서 화면까지', film ? '영상이 실제 속도로 흐른다고 보고 잼. 갱신마다 가장 새 사진, 중앙값' : '중앙값, 갱신마다 가장 새 사진', f.total_newest_frame_ms && f.total_newest_frame_ms.median), row('새 사진의 첫 점까지', '잠정 점 포함, 중앙값', p.first_ms), row('모든 사진의 촬영에서 화면까지', '모이기를 기다린 시간 포함, 중앙값', f.total_ms && f.total_ms.median),
      ...(first ? [row('시작에서 첫 점까지', `사진 ${first.n_keyframes}장으로`, first.total_ms)] : []), row('전송 왕복', '중앙값', p.rtt_median_ms), row('올라가는 길', '모든 사진, 중앙값', leg('uplink')), row('서버에서 차례를 기다림', '모든 사진, 중앙값', leg('server_wait')), row('서버 계산', '모든 사진, 중앙값', leg('server_process')), row('내려오는 길', '모든 사진, 중앙값', leg('downlink')),
      ['서버 부하', '1을 넘으면 밀림', ln.load == null ? '–' : ln.load.toFixed(2), n(ln.load) === '–' ? null : ln.load, 1], ['건너뛴 계산', '', f.lane ? `${ln.skipped_windows || 0}번` : '–', f.lane ? ln.skipped_windows || 0 : null, 1], ['보낸 사진', p.dropped ? `회선이 느려 건너뛴 것 ${p.dropped}장` : '건너뛴 것 없음', `${num(p.sent || 0)}장`, null], ['받은 사진', ln.dropped_late_frames ? `너무 늦어 쓰지 않은 것 ${ln.dropped_late_frames}장` : '', `${num(f.n_frames == null ? s.received || 0 : f.n_frames)}장`, null],
      ['확정된 점', '', `${num(last ? headOf(last).n_total : 0)}개`, last ? headOf(last).n_total : 0], ['다듬은 구간', t2 ? `${t2.latency_median_s == null ? '' : `구간이 끝난 뒤 ${t2.latency_median_s.toFixed(1)}초, 중앙값. `}${t2.left_out ? `시간이 모자라 뺀 것 ${t2.left_out}` : ''}` : r.final ? '서버에서 정제를 켜지 않음' : '', t2 ? `${t2.ready} / ${t2.closed}` : '–', null],
      ['라이브와 한꺼번에 계산의 차이', ac ? `경로 길이 대비. 실제 정확도가 아님${tr ? `, 회전 ${tr.are_deg.toFixed(1)}°` : ''}${ac.warning ? '. 거의 움직이지 않아 값이 부풀려짐' : ''}` : r.final ? '서버에서 비교를 켜지 않음' : '', tr ? `${tr.ate_pct.toFixed(2)} %` : '–', tr ? tr.ate_pct : null, 1], ['전체 걸린 시간', film ? '사진 뽑는 시간 제외' : '', mmss(r.events.length ? r.events[r.events.length - 1].t : 0), null],
      ...(r.how && r.how.took_s != null ? [['사진 뽑는 데 걸린 시간', `${num(r.how.total)}장${r.how.skipped.size ? `, 크기가 달라 뺀 것 ${r.how.skipped.size}장` : ''}${r.how.skipped.unread ? `, 읽지 못한 것 ${r.how.skipped.unread}장` : ''}`, `${r.how.took_s.toFixed(1)}<small> 초</small>`, null]] : []), ['이 시험에 든 비용', '', UNKNOWN, null]];
  }
  function facts(r) { if (r.real) return realFacts(r); // [name, note, value, number for comparing, smaller is better]
    const f = r.final || {}, d = f.total_newest_frame_ms, max = r.opts.pace === 'max' && r.opts.kind !== 'camera', maps = r.events.filter((e) => e.buf).map((e) => headOf(e)), last = maps.filter((h) => h.type === 'map').slice(-1)[0], s = lastOf(r), x = (v) => (v == null ? '–' : v), t2 = f.t2, acc = f.accuracy && f.accuracy.trajectory;
    return [['촬영에서 화면까지', max ? '최대 속도로 돌려 재지 않음' : '중앙값, 갱신마다 가장 새 사진', max || !d ? '–' : sec(d.median), max || !d ? null : d.median, 1], ['모든 사진의 촬영에서 화면까지', '모이기를 기다린 시간 포함, 중앙값', max || !f.total_ms ? '–' : sec(f.total_ms.median), max || !f.total_ms ? null : f.total_ms.median, 1], ['그중 서버가 쓴 시간', '중앙값', max || !f.server_ms ? '–' : sec(f.server_ms), max || !f.server_ms ? null : f.server_ms, 1], ['전송 왕복', '중앙값', f.rtt_ms ? sec(f.rtt_ms) : '–', f.rtt_ms || null, 1],
      ['서버 부하', '1을 넘으면 밀림', f.lane ? f.lane.load.toFixed(2) : '–', f.lane ? f.lane.load : null, 1], ['건너뛴 계산', '', f.lane ? `${f.lane.skipped_windows}번` : '–', f.lane ? f.lane.skipped_windows : null, 1], ['받은 사진', '', `${num(x(f.n_frames || (s ? s.received : 0)))}장`, null], ['확정된 점', '', `${num(last ? last.n_total : 0)}개`, last ? last.n_total : 0], ['다듬은 구간', t2 ? `구간이 끝난 뒤 ${t2.latency_median_s.toFixed(1)}초, 중앙값` : r.opts.refine ? '' : '정제를 끔', t2 ? `${t2.ready} / ${t2.closed}` : '–', null],
      ['라이브와 한꺼번에 계산의 차이', '경로 길이 대비. 실제 정확도가 아님', acc ? `${acc.ate_pct.toFixed(2)} %` : '–', acc ? acc.ate_pct : null, 1], ['전체 걸린 시간', '올리는 시간 제외', mmss(r.events.length ? r.events[r.events.length - 1].t : 0), null], ['이 시험에 든 비용', '예상', r.cost == null ? '–' : `$${r.cost.toFixed(3)}`, null]];
  }
  function drawNumbers() { $('numbers').querySelector('div').innerHTML = `<table>${facts(A.run).map(([a, b, v]) => `<tr><td>${a}<small>${b}</small></td><td>${v}</td></tr>`).join('')}</table><p class="note">${A.run.real ? `${A.run.server ? `서버: ${esc(serverText(A.run.server))}. ` : ''}3D의 길이는 미터가 아닙니다.` : '시안의 수치는 모두 지어낸 것입니다.'}</p>`; }
  $('numbers').addEventListener('toggle', () => A.run && drawNumbers());

  // ---------------------------------------------------------------- downloads
  function cloudOf(r) { const c = new Cloud(); for (const e of r.events) if (e.buf) c.apply(e.buf); return c; }
  function ply(parts, note) { let n = 0; for (const v of parts) for (let i = 0; i < v.n; i++) if (v.col[4 * i + 3]) n++; const head = new TextEncoder().encode(`ply\nformat binary_little_endian 1.0\ncomment ${note}\nelement vertex ${n}\nproperty float x\nproperty float y\nproperty float z\nproperty uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n`), out = new Uint8Array(head.length + 15 * n), dv = new DataView(out.buffer); out.set(head); let o = head.length; for (const v of parts) for (let i = 0; i < v.n; i++) if (v.col[4 * i + 3]) { for (let d = 0; d < 3; d++) dv.setFloat32(o + 4 * d, v.pos[3 * i + d], true); out.set(v.col.subarray(4 * i, 4 * i + 3), o + 12); o += 15; } return new Blob([out], { type: 'application/octet-stream' }); }
  function save(blob, name) { const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000); toast(`내려받았습니다: ${name}`); }
  const againHtml = (r) => (SRC.has(r.id) ? '<button class="wide" data-d="again" style="margin-bottom:14px">같은 파일 다시 돌리기</button>' : r.real && r.kind !== 'camera' ? '<p class="note">다시 돌리려면 파일을 다시 고르세요. 고른 파일은 화면을 연 동안만 기억합니다.</p>' : '');
  function again(r) { const v = SRC.get(r.id); withServer(`${KIND[v.kind]} ${v.name}`, () => { const src = v.source, same = src && src.done && src.o.fps === A.opt.fps && src.o.side === A.opt.side; startRun({ name: v.name, kind: v.kind, seconds: v.seconds, files: v.files, source: same ? src : undefined }); }); }
  function drawDownloads() { const r = A.run, el = $('downloads'); if (r.live || !r.events.some((e) => e.buf)) { el.innerHTML = r.live ? '<p class="note">내려받기는 끝나면 나타납니다.</p>' : `${againHtml(r)}${r.real && engine.real ? '<button class="wide" data-d="addr">서버 주소 바꾸기</button>' : ''}`; return; } const c = cloudOf(r);
    el.innerHTML = `${againHtml(r)}<h2>내려받기</h2><div class="dl"><button data-d="map">점 지도<span>PLY, ${mb(15 * c.n)}</span></button>${c.refN ? `<button data-d="ref">다듬은 점<span>PLY, ${mb(15 * c.refN)}</span></button>` : ''}<button data-d="json">수치<span>JSON</span></button><button data-d="html">보고서<span>HTML 한 장</span></button></div>${r.saved === false ? '<p class="note">이 브라우저가 저장을 막아 창을 닫으면 사라집니다. 필요하면 내려받으세요.</p>' : ''}`; }
  $('downloads').onclick = (e) => { const b = e.target.closest('[data-d]'); if (!b) return; if (b.dataset.d === 'again') return again(A.run); if (b.dataset.d === 'addr') return connectDialog(); const r = A.run, c = cloudOf(r), madeUp = !r.real || (r.server && r.server.stand_in), plyNote = madeUp ? 'made-up building, not a real place' : 'PATCHWORK-LIVE point map. The unit is NOT the metre: scale and direction are those of the first window', base = `${!r.real ? '가짜_' : madeUp ? '연결시험_' : ''}${r.name.replace(/[^\p{L}\p{N}_-]+/gu, '_')}`, k = b.dataset.d;
    if (k === 'map') save(ply([c], plyNote), `${base}_점지도.ply`); if (k === 'ref') save(ply([...c.ref.values()], plyNote), `${base}_다듬은점.ply`);
    if (k === 'json') save(new Blob([JSON.stringify({ fake: !r.real, note: !r.real ? '시안의 지어낸 수치' : madeUp ? '연결 시험용 서버: 전송과 지연은 진짜, 3D는 가짜 건물' : '좌표는 미터가 아님', ...(r.real ? { server: r.server, page: r.page, pictures: r.how, stopped: r.why || r.note || '', capture_s: r.taken, delay_drawn: delays(r) } : {}), name: r.name, at: new Date(r.at).toISOString(), options: r.opts, final: r.final, status: r.events.filter((x) => x.msg && x.msg.type === 'status').map((x) => ({ t: x.t, ...x.msg })) }, null, 1)], { type: 'application/json' }), `${base}_수치.json`);
    if (k === 'html') { view.draw(); const img = $('view').toDataURL('image/png'); save(new Blob([`<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${esc(r.name)} 보고서</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:32px auto;padding:0 16px;color:#14201d}img{width:100%;background:#12191b}table{width:100%;border-collapse:collapse}td{border-top:1px solid #cdd6d4;padding:8px 0}td+td{text-align:right;font-weight:700}small{color:#54645f}td small{display:block}td+td small{display:inline}</style><h1>${esc(r.name)}</h1><p>${!r.real ? '<b>시안이 만든 가짜 자료입니다.</b>' : madeUp ? '<b>연결 시험용 서버의 결과입니다. 3D는 시험용 가짜 건물입니다.</b>' : '3D의 길이는 미터가 아닙니다.'} ${when(r.at)}, ${optText(r)}</p><img alt="3D 화면" src="${img}"><table>${facts(r).map(([a, n, v]) => `<tr><td>${a} <small>${n}</small></td><td>${v}</td></tr>`).join('')}</table></html>`], { type: 'text/html' }), `${base}_보고서.html`); } };

  // ---------------------------------------------------------------- 5 records
  const when = (t) => new Date(t).toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const optText = (r) => r.real ? `${r.server ? serverText(r.server) : '서버 연결 전에 끝남'}, 1초에 ${r.opts.fps}장, ${r.opts.side} px` : `${PRESET[r.opts.preset][0]}, 정제 ${r.opts.refine ? '켬' : '끔'}${r.opts.kind === 'camera' ? '' : r.opts.pace === 'max' ? ', 최대 속도' : ', 실제 속도'}`;
  let recs = [];
  async function drawRecords() {
    recs = await Store.all(); const kept = await Store.kept(); A.sel = new Set([...A.sel].filter((i) => recs.some((r) => r.id === i))); $('compare').hidden = true; $('reclist').hidden = false;
    if (!recs.length) { $('reclist').innerHTML = '<div class="empty"><h2>저장된 기록이 없습니다</h2><p>시험이 끝나면 이 기기에 저절로 저장됩니다.</p><div class="row"><button class="main" data-go="home">시험 시작하기</button>' + (engine.real ? '' : '<button data-r="seed">예시 기록 2개 넣기</button>') + '</div></div>'; return; }
    $('reclist').innerHTML = `<p class="note">${kept ? '이 기기의 이 브라우저에만 저장됩니다. 오래 둘 결과는 내려받아 두세요.' : '이 브라우저가 저장을 막아 창을 닫으면 사라집니다. 필요한 결과는 내려받으세요.'}</p>${recs.map((r) => { const d = r.final && r.final.total_newest_frame_ms; return `<article class="rec"><input type="checkbox" data-c="${r.id}" aria-label="${esc(r.name)} 비교에 넣기"${A.sel.has(r.id) ? ' checked' : ''}><div><h3>${esc(r.name)}</h3><p>${r.real ? '' : '가짜 자료, '}${KIND[r.kind]}, ${when(r.at)}</p><p>${optText(r)}</p><p>${r.cut ? '중간에 끝남' : r.opts.pace === 'max' && r.opts.kind !== 'camera' ? '지연 재지 않음' : d ? `화면까지 ${(d.median / 1000).toFixed(2)}초` : ''}</p>${r.memo ? `<p><b>${esc(r.memo)}</b></p>` : ''}</div><div class="acts"><button data-r="open" data-id="${r.id}">열기</button><button class="plain" data-r="edit" data-id="${r.id}" aria-label="${esc(r.name)} 메모와 지우기">더 보기</button></div></article>`; }).join('')}
      <div id="cmpbar"><span id="cmpn"></span><button class="main" id="cmpgo">나란히 보기</button></div>`; cmpBar();
  }
  function cmpBar() { $('cmpn').textContent = `${A.sel.size}개 고름${A.sel.size === 2 ? '' : ', 2개를 고르세요'}`; $('cmpgo').disabled = A.sel.size !== 2; }
  $('reclist').addEventListener('change', (e) => { const id = e.target.dataset.c; if (!id) return; if (e.target.checked) { if (A.sel.size === 2) { e.target.checked = false; return toast('2개까지 고를 수 있습니다'); } A.sel.add(id); } else A.sel.delete(id); cmpBar(); });
  $('reclist').addEventListener('click', async (e) => {
    if (e.target.id === 'cmpgo') return drawCompare(); const b = e.target.closest('[data-r]'); if (!b) return; const r = recs.find((x) => x.id === b.dataset.id);
    if (b.dataset.r === 'open') openRecord(r.id); if (b.dataset.r === 'seed') { await seed(); drawRecords(); }
    if (b.dataset.r === 'edit') dialog(`<h2>${esc(r.name)}</h2><label>메모<input type="text" id="memo" maxlength="80" value="${esc(r.memo || '')}" placeholder="예: 햇빛 강함, 빠르게 걸음"></label><div class="row" style="margin-top:14px"><button class="main" data-act="save">메모 저장</button><button data-act="del" class="plain bad">기록 지우기</button></div>`, { save: async () => { r.memo = $('memo').value.trim(); await Store.put(r); drawRecords(); toast('메모를 저장했습니다'); }, del: () => setTimeout(() => dialog(`<h2>${esc(r.name)} 기록을 지울까요?</h2><p>되돌릴 수 없습니다.</p><div class="row"><button class="stop" data-act="y">지우기</button><button data-act="n">그대로 두기</button></div>`, { y: async () => { await Store.del(r.id); drawRecords(); toast('기록을 지웠습니다'); } })) });
  });
  async function openRecord(id) { if (A.run && A.run.live) return withServer(); const r = (await Store.all()).find((x) => x.id === id); if (!r) return; A.run = { ...r, live: false, stopped: true, phase: 'done', saved: true, status: [], conn: 'ok' }; shown = null; go('result'); }
  async function seed() { const mk = (name, preset, ago, sel) => { const o = { kind: 'video', preset, refine: true, pace: 'real', seconds: 30 }, s = simulate(o), id = `seed-${preset}`; if (sel) A.sel.add(id); return Store.put({ id, at: Date.now() - ago, name, kind: 'sample', opts: o, events: s.events, final: s.final, cost: s.total / 3600 * 1.8, why: '', cut: false, memo: '', fake: true }); }; A.sel.clear(); await mk('예시 건물, 빠르게', 'preview', 3600e3, true); await mk('예시 건물, 균형', 'balanced', 7200e3, true); }
  const pair = [];
  function drawCompare() {
    const two = recs.filter((r) => A.sel.has(r.id)); if (two.length !== 2) return; $('reclist').hidden = true; $('compare').hidden = false; scrollTo(0, 0);
    if (!pair.length) { $('compare').innerHTML = `<div class="row"><button id="cmpback">목록으로</button></div><div class="pair">${[0, 1].map((i) => `<div><h3></h3><p></p><div class="box"><canvas aria-label="${i ? '오른쪽' : '왼쪽'} 3D"></canvas></div></div>`).join('')}</div><p class="note">한쪽을 돌리면 다른 쪽도 같이 돌아갑니다.</p><div id="cmptable"></div>`;
      document.querySelectorAll('.pair canvas').forEach((c) => { const v = new View(c); pair.push({ v, p: new Player(v) }); }); pair[0].v.linked = [pair[1].v]; pair[1].v.linked = [pair[0].v]; $('cmpback').onclick = drawRecords; }
    document.querySelectorAll('.pair > div').forEach((d, i) => { d.querySelector('h3').textContent = `${i ? '오른쪽' : '왼쪽'}: ${two[i].name}`; d.querySelector('p').textContent = optText(two[i]); pair[i].p.load(two[i].events); pair[i].p.frame(); }); for (const q of pair) q.v.show.solid = false; pair[0].v.home();
    const [a, b] = two.map(facts); $('cmptable').innerHTML = `<table><tr><th>항목</th><th>왼쪽</th><th>오른쪽</th></tr>${a.map((r) => { const q = b.find((z) => z[0] === r[0]) || [r[0], '', '–', null], x = r[3], y = q[3], better = r[4] && x != null && y != null && Math.abs(x - y) > 0.02 * Math.max(x, y) ? (x < y ? 0 : 1) : -1; return `<tr><td>${r[0]}<small>${r[1] && r[1] === q[1] ? r[1] : ''}</small></td><td>${r[2]}${better === 0 ? '<em>더 낮음</em>' : ''}</td><td>${q[2]}${better === 1 ? '<em>더 낮음</em>' : ''}</td></tr>`; }).join('')}</table>${two.some((r) => !r.real) ? '<p class="note">시안의 수치는 모두 지어낸 것입니다.</p>' : ''}`;
  }

  // ---------------------------------------------------------------- what is fake, and the switches for the states that are hard to reach
  $('fake').onclick = () => engine.real ? connectDialog(engine.key ? `${engine.base}/#t=${engine.key}` : engine.base) : dialog(`<h2>이 화면은 시안입니다</h2><p>3D, 수치, 서버, 비용은 모두 이 브라우저가 지어낸 것입니다. 아무것도 켜지지 않고 돈도 들지 않으며, 고른 파일은 밖으로 나가지 않습니다.</p>
    <h2>상황 바꿔 보기</h2><div class="devs">${[['off', '서버 꺼짐'], ['on', '서버 켜짐'], ['fail', '서버 켜기 실패'], ['low', '곧 꺼짐'], ['type', '형식이 안 맞는 파일'], ['long', '너무 긴 영상'], ['unread', '읽지 못한 영상'], ['ok', '정상 영상 고른 상태'], ['cut', '연결 끊김, 다시 이어짐'], ['gone', '연결 끊김, 못 돌아옴'], ['slow', '서버가 밀림'], ['error', '계산 오류'], ['seed', '예시 기록 2개 넣기'], ['clear', '기록 모두 비우기']].map(([k, t]) => `<button data-act="dev" data-k="${k}">${t}</button>`).join('')}</div>
    <label class="inline">4배 빠르게 흉내 내기<input type="checkbox" id="fast"${engine.speed > 1 ? ' checked' : ''}></label><button class="wide" data-act="connect" style="margin-bottom:10px">진짜 서버에 연결</button><button class="wide" data-act="no">닫기</button>`, { connect: () => setTimeout(connectDialog), dev: (b) => dev(b.dataset.k) });
  $('dlg').addEventListener('change', (e) => { if (e.target.id === 'fast') engine.speed = e.target.checked ? 4 : 1; });
  const wake = () => { if (engine.server.state !== 'on') { Object.assign(engine.server, { state: 'on', step: 3, since: 60, spent: 0.03, left: 540, minutes: HOLD_MIN }); engine.emit('server', engine.server); } };
  async function dev(k) {
    const up = (p) => { A.kind = 'video'; A.pick = p; go('upload'); };
    if (k === 'off') { engine.power(false); go('home'); } if (k === 'on') { wake(); go('home'); } if (k === 'fail') { engine.power(false); engine.failNextStart = true; engine.power(true, HOLD_MIN); go('home'); } if (k === 'low') { wake(); engine.server.left = 100; go('home'); }
    if (k === 'type') up({ name: '회의록.pdf', files: 1, size: 2e5, error: 'type' }); if (k === 'long') up({ name: 'IMG_0412.MOV', files: 1, size: 8.1e8, seconds: 754, w: 1080, h: 1920, thumbs: [] }); if (k === 'unread') up({ name: 'IMG_0413.MOV', files: 1, size: 9.4e7, unread: true, seconds: null }); if (k === 'ok') up({ name: 'IMG_0414.MOV', files: 1, size: 6.2e7, seconds: 34, w: 1080, h: 1920, thumbs: [] });
    if (['cut', 'gone', 'slow', 'error'].includes(k)) { if (!engine.job) { wake(); startRun({ name: '예시 건물', kind: 'video', sample: true, seconds: 30 }); engine.job.t = -0.5; setTimeout(() => engine.fault(k), k === 'slow' ? 700 : 9000 / engine.speed); toast(k === 'slow' ? '곧 밀리기 시작합니다' : '9초쯤 뒤에 일어납니다'); } else engine.fault(k); }
    if (k === 'seed') { await seed(); go('records'); } if (k === 'clear') { for (const r of await Store.all()) await Store.del(r.id); go('records'); }
  }
  addEventListener('error', (e) => A.errors.push(e.message)); addEventListener('unhandledrejection', (e) => A.errors.push(String(e.reason)));
  boot();
})();
