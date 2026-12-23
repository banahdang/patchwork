"""Self-contained timeline page (no CDN) + a 4-panel PNG of the growing map.

The page shows the map after every update (play / slider), the keyframe trajectory,
colour by RGB or by confidence, a sensitivity slider that only changes the *display*
threshold (same mapping as ``live.controls``: conf_min = 0.8 -> 0.1 as sensitivity 0 -> 1),
the latency per update (stacked by stage) and the summary numbers. Korean labels, large
type, works on a phone. Points are thinned so the file stays under ``MAX_BYTES``
(the final map gets a quarter of the point budget, the page is rebuilt with fewer points if it is still too large).
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path

import numpy as np

MAX_BYTES = 2 ** 20  # L-003: 1 MiB (the L-002 page was 1.7 MB)
MAX_BYTES_T2 = 1_200_000  # L-005: with the pictures of the refined segments
MAX_PICTURES = 560_000  # of these, base64 characters of pictures
TOTAL_POINTS = 60_000  # over all snapshots, about 13.4 bytes each in the page


KEEP_UP_KO = {"yes": "예", "marginal": "한계", "behind": "아니오"}


def display_frame(cam_c2w: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Rotation (rows = display x, y, z-up), centre and scale from the keyframe cameras (canonical c2w: +y = camera up)."""
    up = cam_c2w[:, :3, 1].mean(0)
    up /= np.linalg.norm(up) or 1.0
    c = cam_c2w[:, :3, 3]
    d = c[-1] - c[0] if len(c) > 1 else -cam_c2w[0, :3, 2]
    d = d - up * (d @ up)
    if np.linalg.norm(d) < 1e-9:
        d = np.cross(up, [1.0, 0, 0]) if abs(up[0]) < 0.9 else np.cross(up, [0, 1.0, 0])
    x = d / np.linalg.norm(d)
    y = np.cross(up, x)
    R = np.stack([x, y, up])
    centre = c.mean(0)
    return R, centre, 1.0


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()


def fit_views(views: list, limit: int = MAX_PICTURES) -> list:
    """Leave out keyframe views first (every second one), then held-out ones, until the pictures fit."""
    size = lambda v: sum(len(v.get(k) or "") for k in ("photo", "points", "refined"))  # noqa: E731
    out = list(views)
    while out and sum(map(size, out)) > limit:
        kf = [v for v in out if v["kind"] == "keyframe"] or out
        out.remove(kf[len(kf) // 2])
    return out


def page_data(res: dict, st, total_points: int = TOTAL_POINTS, views: list = ()) -> dict:
    snaps = st.snapshots
    R, centre, _ = display_frame(snaps[-1]["cam_c2w"].astype(float))
    last = total_points // 4
    per = max(200, (total_points - last) // max(1, len(snaps) - 1))
    allp = []
    sub = []
    for s in snaps:
        step = max(1, int(np.ceil(len(s["points"]) / (last if s is snaps[-1] else per))))
        P = (s["points"][::step].astype(float) - centre) @ R.T
        sub.append((P, s["colors"][::step], s["conf"][::step], s))
        allp.append(P)
    allp = np.concatenate(allp) if allp else np.zeros((1, 3))
    lo, hi = np.percentile(allp, 0.5, 0), np.percentile(allp, 99.5, 0)
    ext = np.maximum(hi - lo, 1e-6)
    wins = {w["index"]: w for w in res["windows"]}
    out_snaps = []
    for P, C, conf, s in sub:
        inside = np.all((P >= lo) & (P <= hi), 1)
        q = np.round((P[inside] - lo) / ext * 65535 - 32768).clip(-32768, 32767).astype("<i2")
        tel = wins[s["update"]]["telemetry"]
        out_snaps.append({"update": int(s["update"]), "t": round(tel["ready_v"], 3), "n_map": int(s["n_points"]), "n_shown": int(inside.sum()),
                          "pos": _b64(q), "rgb": _b64(C[inside].astype(np.uint8)), "conf": _b64(np.round(conf[inside] * 255).astype(np.uint8)),
                          "n_cams": len(s["cam_ids"])})
    final = snaps[-1]
    cams = (final["cam_c2w"][:, :3, 3].astype(float) - centre) @ R.T
    fwd = (-final["cam_c2w"][:, :3, 2].astype(float)) @ R.T
    upd = []
    for w in res["windows"]:
        t = w["telemetry"]
        s = t["stages_s"]
        upd.append({"i": w["index"], "t": round(t["ready_v"], 3), "lat": round(t["latency_s"], 4), "wait": round(t["queue_wait_s"], 4),
                    "call": round(sum(s[k] for k in ("stage", "load", "preprocess", "infer", "postprocess", "overhead")), 4),
                    "load": round(s["load"] + s["overhead"], 4), "infer": round(s["preprocess"] + s["infer"] + s["postprocess"], 4),
                    "align": round(s["align"], 4), "map": round(s["map"], 4), "kf": round(s["keyframe"], 4),
                    "n": t["n_points"], "cov": t["coverage_cells"], "status": w["status"]})
    t2 = res.get("t2_segments")
    more = {} if not t2 else {"views": views, "lane": t2["lane"], "stream_s": t2["load"].get("stream_s"), "segs": [
        {"i": s["index"], "closed": s["closed_v"], "ready": s["ready_v"], "n": len(s["new_ids"])} for s in t2["segments"]]}
    return {**more, "lo": lo.tolist(), "ext": ext.tolist(), "snaps": out_snaps, "cams": np.round(cams, 4).tolist(), "fwd": np.round(fwd, 4).tolist(),
            "updates": upd, "conf_min": res["settings"]["map"]["conf_min"], "sensitivity": res["settings"]["sensitivity"]}


def summary_rows(res: dict) -> list[tuple[str, str]]:
    t = res["telemetry"]
    f = lambda v, n=2, u="": "–" if v is None else f"{v:.{n}f}{u}"  # noqa: E731
    rows = [("세션", f"{res['session']['session_id']} ({res['session']['n_frames_emitted']}/{res['session']['n_frames_session']} 프레임 수신)"),
            ("방법 · 호출 경로", f"{res['method']['code']} · {res['method']['runner']}"),
            ("프리셋 · 감도 · 정도", f"{res['settings']['preset']} · {res['settings']['sensitivity']:.2f} · {res['settings']['degree']:.2f}"),
            ("창 N · 보폭 S", f"{res['settings']['window']['window']} · {res['settings']['window']['stride']}"),
            ("키프레임", f"{res['keyframes']['n_keyframes']} / {res['keyframes']['n_seen']}"),
            ("갱신 횟수", str(t.get("n_updates", 0))),
            ("첫 지도까지 (가상 시계)", f(t.get("first_map_s", {}).get("virtual"), 2, " 초")),
            ("지연 중앙값 · p90", f"{f(t.get('latency_s', {}).get('median'), 2)} · {f(t.get('latency_s', {}).get('p90'), 2)} 초"),
            ("갱신 간격 중앙값", f(t.get("update_interval_s", {}).get("median"), 2, " 초")),
            ("실시간 따라가기", KEEP_UP_KO.get(((res.get("metrics") or {}).get("timing") or {}).get("keep_up_state"), "–")),
            ("지도 점(복셀) · 표시 기준 통과", f"{res['map']['n_points']:,} · {res['map']['n_exported']:,}" if res.get("map") else "–"),
            ("최대 메모리 (본 프로세스 · worker)", f"{t['memory']['max_rss_mib']['self']:.0f} · {t['memory']['max_rss_mib']['children']:.0f} MiB" if t.get("memory") else "–")]
    t2 = res.get("t2_segments")
    if t2:
        d, sg = t2["t1_delay"], [s for s in t2["segments"] if s["t2_latency_s"] is not None]
        rows.append(("구간 정제(T2)", f"{len(sg)}/{len(t2['segments'])}개 구간, {t2['settings']['steps']}스텝, {t2['settings']['chunk'] or '끝까지'}스텝마다 양보"))
        if sg:
            rows.append(("구간 닫힘 → 정제본 (구간별)", " · ".join(f"{s['t2_latency_s']:.1f}" for s in sg) + " 초"))
        rows.append(("정제 때문에 늘어난 T1 지연 (중앙 · 최대)", f"{f(d['median_s'])} · {f(d['max_s'])} 초"))
        rows.append(("처리기 요구량 ÷ 스트림 시간 (T1 · T2)", f"{f(t2['load'].get('asked_t1'))} · {f(t2['load'].get('asked_t2'))}"))
        for w in t2.get("whole", []):
            if w["source"] == "live" and w.get("heldout"):
                rows.append((f"보류 화면 PSNR, {'실시간 점' if w['what'] == 'points' else '정제본'}", f"{w['heldout']['psnr_db']:.1f} dB ({w['heldout']['n_frames']}장)"))
    L = res.get("realtime_loss") or {}
    if "ate_pct_live" in L:
        rows.append(("궤적 ATE, 궤적 길이의 % (라이브 · 배치)", f"{L['ate_pct_live']:.2f} · {L['ate_pct_batch']:.2f}"))
    if "accuracy_median_m_filtered_live" in L:
        rows.append(("점 정확도 중앙값 m (라이브 · 배치)", f"{L['accuracy_median_m_filtered_live']:.3f} · {L['accuracy_median_m_filtered_batch']:.3f}"))
        rows.append(("완성도 0.10 m 차이 (라이브 − 배치)", f"{L['completeness_0.10m_pct_filtered_delta_pp']:+.1f} %p"))
    return rows


CSS = """
:root{--bg:#f6f5f1;--fg:#1d1d1b;--mut:#6b6a66;--card:#fff;--line:#dcdad3;--acc:#2a6f97}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--fg:#ecebe6;--mut:#a3a19b;--card:#1e1e1e;--line:#333;--acc:#7fb8d8}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:18px/1.5 system-ui,-apple-system,"Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}h1{font-size:1.5em;margin:.2em 0}h2{font-size:1.15em;margin:0 0 .5em}
.note{color:var(--mut);font-size:.85em}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin:14px 0}
.grid{display:grid;grid-template-columns:2fr 1fr;gap:14px}@media (max-width:820px){.grid{grid-template-columns:1fr}}
canvas{width:100%;display:block;border-radius:8px;background:#0e1116;touch-action:none}#lat{background:transparent;touch-action:auto}
.ctl{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:10px 0}.ctl label{display:flex;gap:8px;align-items:center}
input[type=range]{width:100%;min-width:180px;height:32px}button{font:inherit;padding:8px 16px;border-radius:8px;border:1px solid var(--line);background:var(--acc);color:#fff}
table{width:100%;border-collapse:collapse}td{padding:6px 4px;border-bottom:1px solid var(--line);vertical-align:top}td:first-child{color:var(--mut);width:52%}
.views{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}.v{border:1px solid var(--line);border-radius:8px;overflow:hidden}
.v .im{position:relative;background:#0e1116;aspect-ratio:var(--ar,16/9)}.v img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;display:block}
.v .b{padding:6px 10px;font-size:.85em}.v b{font-size:1.05em}.v.t2{outline:3px solid var(--t2)}
:root{--t1:#2a78d6;--t2:#eb6834}@media (prefers-color-scheme:dark){:root{--t1:#3987e5;--t2:#d95926}}
#lane{width:100%;display:block}#lane text{fill:var(--mut);font-size:13px}.seg button{background:transparent;color:var(--fg)}.seg button[aria-pressed=true]{background:var(--acc);color:#fff}
.sg td,.sg td:first-child{width:auto;white-space:nowrap;padding-right:14px}
.big{font-size:1.25em;font-weight:600}.leg span{display:inline-block;width:14px;height:14px;border-radius:3px;margin:0 4px 0 10px;vertical-align:middle}
"""

JS = r"""
const D=JSON.parse(document.getElementById('data').textContent);
const dec=(b,T)=>{const s=atob(b),u=new Uint8Array(s.length);for(let i=0;i<s.length;i++)u[i]=s.charCodeAt(i);return new T(u.buffer)};
const S=D.snaps.map(s=>{const q=dec(s.pos,Int16Array),n=q.length/3,p=new Float32Array(n*3);
 for(let i=0;i<n;i++)for(let k=0;k<3;k++)p[3*i+k]=D.lo[k]+(q[3*i+k]+32768)/65535*D.ext[k];
 return {...s,p,rgb:dec(s.rgb,Uint8Array),cf:dec(s.conf,Uint8Array),n}});
const cv=document.getElementById('view'),cx=cv.getContext('2d');
const V=D.views||[],EV=[...S.map(s=>s.t),...V.filter(v=>v.t_refined!=null).map(v=>v.t_refined)].filter((t,i,a)=>a.indexOf(t)==i).sort((a,b)=>a-b);
let ei=EV.length-1,si=S.length-1,now=EV[ei],vmode='auto',yaw=-0.6,pitch=0.9,dist=1.0,useConf=false,thr=D.conf_min,playing=null;
const R=Math.max(...D.ext)*0.9;
function confCol(c){const t=c/255;return [Math.round(255*Math.min(1,2-2*t)),Math.round(255*Math.min(1,2*t)),60]}
function size(){const w=cv.clientWidth;cv.width=w*devicePixelRatio;cv.height=Math.round(w*0.66)*devicePixelRatio;draw()}
function proj(x,y,z){const cy=Math.cos(yaw),sy=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
 const X=cy*x-sy*y,Y0=sy*x+cy*y;const Y=cp*Y0-sp*z,Z=sp*Y0+cp*z;const Dc=R*2.2*dist,d=Dc-Y,F=cv.width*1.1;
 return [cv.width/2+X*F/Math.max(d,1e-3),cv.height/2-Z*F/Math.max(d,1e-3),d]}
function draw(){const s=S[si];cx.fillStyle='#0e1116';cx.fillRect(0,0,cv.width,cv.height);
 const n=s.n,idx=[],xs=new Float32Array(n),ys=new Float32Array(n),ds=new Float32Array(n);let shown=0;
 for(let i=0;i<n;i++){if(s.cf[i]/255<thr)continue;const r=proj(s.p[3*i],s.p[3*i+1],s.p[3*i+2]);if(r[2]<=0)continue;xs[i]=r[0];ys[i]=r[1];ds[i]=r[2];idx.push(i)}
 idx.sort((a,b)=>ds[b]-ds[a]);const ps=Math.max(1.5,2*devicePixelRatio);
 for(const i of idx){const c=useConf?confCol(s.cf[i]):[s.rgb[3*i],s.rgb[3*i+1],s.rgb[3*i+2]];cx.fillStyle=`rgb(${c[0]},${c[1]},${c[2]})`;cx.fillRect(xs[i]-ps/2,ys[i]-ps/2,ps,ps);shown++}
 cx.strokeStyle='#ff4d6d';cx.lineWidth=2*devicePixelRatio;cx.beginPath();
 for(let k=0;k<s.n_cams;k++){const c=D.cams[k],r=proj(c[0],c[1],c[2]);k?cx.lineTo(r[0],r[1]):cx.moveTo(r[0],r[1])}cx.stroke();
 for(let k=0;k<s.n_cams;k++){const c=D.cams[k],r=proj(c[0],c[1],c[2]);cx.fillStyle=k==s.n_cams-1?'#ffd166':'#ff4d6d';cx.beginPath();cx.arc(r[0],r[1],(k==s.n_cams-1?6:3)*devicePixelRatio,0,7);cx.fill()}
 document.getElementById('st').innerHTML=`갱신 <b>${s.update+1}</b>/${S.length} · 가상 시각 <b>${now.toFixed(2)} 초</b> · 지도 점 <b>${s.n_map.toLocaleString()}</b> · 화면 표시 <b>${shown.toLocaleString()}</b> · 키프레임 <b>${s.n_cams}</b>`;
 drawLat()}
function drawLat(){const c=document.getElementById('lat'),g=c.getContext('2d');const w=c.clientWidth;c.width=w*devicePixelRatio;c.height=Math.round(Math.min(260,w*0.5))*devicePixelRatio;
 const U=D.updates,pad=40*devicePixelRatio,H=c.height-pad*1.4,W=c.width-pad*1.3;const mx=Math.max(...U.map(u=>u.wait+u.call+u.align+u.map+u.kf))*1.1||1;
 g.clearRect(0,0,c.width,c.height);g.fillStyle=getComputedStyle(document.body).color;g.font=`${12*devicePixelRatio}px system-ui`;
 const cols=[['wait','#9aa5b1'],['load','#e9c46a'],['infer','#2a9d8f'],['align','#e76f51'],['map','#264653'],['kf','#8d99ae']];
 const bw=W/U.length*0.7;U.forEach((u,i)=>{let y=H+pad*0.3;const x=pad+i*W/U.length;
  for(const [k,col] of cols){const v=k=='load'?u.call-u.infer:u[k];const h=v/mx*H;g.fillStyle=col;g.fillRect(x,y-h,bw,h);y-=h}
  if(i==si){g.strokeStyle='#ff4d6d';g.lineWidth=2*devicePixelRatio;g.strokeRect(x-2,pad*0.3,bw+4,H)}});
 g.fillStyle=getComputedStyle(document.body).color;g.fillText(`최대 ${mx.toFixed(2)} 초`,pad,pad*0.25+8);g.fillText('갱신 →',c.width-pad*2.2,c.height-6)}
const sl=document.getElementById('snap');sl.max=EV.length-1;sl.value=ei;
function go(i){ei=i;now=EV[i];si=0;for(let k=0;k<S.length;k++)if(S[k].t<=now+1e-6)si=k;sl.value=i;draw();showViews()}
const s2=document.getElementById('snap2');if(s2){s2.max=EV.length-1;s2.oninput=()=>go(+s2.value)}
sl.oninput=()=>go(+sl.value);
const KO={keyframe:'키프레임 시점',heldout:'스트림에 넣지 않은 시점'};
V.forEach((v,i)=>{const d=document.createElement('div');d.className='v';d.innerHTML=`<div class="im"><img alt=""></div><div class="b"></div>`;document.getElementById('views').append(d);v.el=d;
 const im=new Image();im.onload=()=>d.style.setProperty('--ar',im.width+'/'+im.height);im.src='data:image/jpeg;base64,'+v.photo});
function showViews(){if(!D.segs)return;s2.value=ei;document.getElementById('snapt').textContent='가상 시각 '+now.toFixed(1)+' 초';for(const v of V){const auto=v.t_refined!=null&&now>=v.t_refined-1e-3?'refined':(now>=v.t_points-1e-3?'points':null);
  let m=vmode=='auto'?auto:vmode;if(m=='refined'&&!v.refined)m=null;const img=v.el.querySelector('img');
  if(m){const s='data:image/jpeg;base64,'+v[m];if(img.src!==s)img.src=s;img.style.display=''}else img.style.display='none';
  v.el.classList.toggle('t2',m=='refined');const nm={refined:'정제본 (T2)',points:'실시간 점 (T1)',photo:'실제 사진'}[m]||(vmode=='refined'?'정제 실패':'아직 지도에 없음');img.alt=nm;
  v.el.querySelector('.b').innerHTML=`<b>${nm}</b><br>구간 ${v.segment+1} · ${KO[v.kind]} (${v.frame}번)<br>점 ${v.t_points.toFixed(1)}초 → 정제본 ${v.t_refined==null?'없음':v.t_refined.toFixed(1)+'초'}`}
 lane()}
function lane(){const L=D.lane,el=document.getElementById('lane');if(!L||!el)return;const w=el.clientWidth||600,T=Math.max(D.stream_s,...L.t1.map(x=>x[1]),...L.t2.map(x=>x[1]))*1.01,x=t=>64+t/T*(w-76);
 const bar=(a,b,y,c,n)=>`<rect x="${x(a)}" y="${y}" width="${Math.max(1.5,x(b)-x(a)-1)}" height="22" rx="2" fill="var(${c})" data-n="${n} · ${a.toFixed(2)}~${b.toFixed(2)}초"><title>${n} · ${a.toFixed(2)}~${b.toFixed(2)}초</title></rect>`;
 let h=`<text x="0" y="26">T1 창</text><text x="0" y="56">T2 정제</text>`;
 h+=L.t1.map(r=>bar(r[0],r[1],10,'--t1','창 '+(r[2]+1))).join('')+L.t2.map(r=>bar(r[0],r[1],40,'--t2','구간 '+(r[2]+1)+' 정제')).join('');
 for(const s of D.segs){h+=`<path d="M${x(s.closed)} 66l-5 9h10z" fill="var(--mut)"/>`;if(s.ready!=null)h+=`<path d="M${x(s.ready)} 66l-5 9h10z" fill="var(--t2)"/>`}
 h+=`<line x1="${x(D.stream_s)}" x2="${x(D.stream_s)}" y1="4" y2="66" stroke="var(--mut)" stroke-dasharray="4 3"/><line x1="${x(now)}" x2="${x(now)}" y1="0" y2="78" stroke="var(--fg)" stroke-width="2"/>`;
 const st=T>40?10:5;for(let t=0;t<=T;t+=st)h+=`<text x="${x(t)}" y="96" text-anchor="middle">${t}초</text>`;
 el.setAttribute('viewBox',`0 0 ${w} 102`);el.setAttribute('height',102);el.innerHTML=h;
 el.onclick=e=>{const n=e.target.dataset&&e.target.dataset.n;if(n)document.getElementById('lanet').textContent=n}}
document.querySelectorAll('[data-vm]').forEach(b=>b.onclick=()=>{vmode=b.dataset.vm;document.querySelectorAll('[data-vm]').forEach(c=>c.setAttribute('aria-pressed',c==b));showViews()});
const se=document.getElementById('sens'),sv=document.getElementById('sensv');
function sens(){const s=+se.value;thr=0.8+(0.1-0.8)*s;sv.textContent=`${s.toFixed(2)} → 신뢰도 문턱 ${thr.toFixed(2)}`;draw()}
se.value=D.sensitivity;se.oninput=sens;
document.getElementById('cc').onchange=e=>{useConf=e.target.checked;draw()};
document.getElementById('play').onclick=()=>{if(playing){clearInterval(playing);playing=null;return}let i=0;playing=setInterval(()=>{go(i);i++;if(i>=EV.length){clearInterval(playing);playing=null}},700)};
let drag=null,pinch=null;cv.onpointerdown=e=>{drag=[e.clientX,e.clientY];cv.setPointerCapture(e.pointerId)};
cv.onpointermove=e=>{if(!drag)return;yaw+=(e.clientX-drag[0])*0.01;pitch=Math.max(0.05,Math.min(1.55,pitch+(e.clientY-drag[1])*0.01));drag=[e.clientX,e.clientY];draw()};
cv.onpointerup=()=>drag=null;cv.onwheel=e=>{e.preventDefault();dist=Math.max(0.3,Math.min(3,dist*(e.deltaY>0?1.1:0.9)));draw()};
document.getElementById('zin').onclick=()=>{dist=Math.max(0.3,dist*0.8);draw()};document.getElementById('zout').onclick=()=>{dist=Math.min(3,dist*1.25);draw()};
window.addEventListener('resize',()=>{size();showViews()});sens();size();showViews();
"""


T2_HTML = """<section class="card"><h2>구간 화면: 실시간 점 → 정제본</h2>{stub}
<p class="note">고정된 시점마다 위 "갱신 시점"에 맞는 그림이 나온다. 구간이 닫히고 정제가 끝나면 점(T1)이 정제본(T2, 주황 테두리)으로 바뀐다.</p>
<div class="ctl seg"><button data-vm="auto" aria-pressed="true">시간에 따라</button><button data-vm="points">점</button><button data-vm="refined">정제본</button><button data-vm="photo">사진</button></div>
<label class="ctl" style="display:block"><span id="snapt"></span><input type="range" id="snap2" min="0" step="1" aria-label="시각"></label>
<div id="views" class="views"></div></section>
<section class="card"><h2>처리기 한 줄을 나눠 쓴 모습</h2><svg id="lane" role="img" aria-label="T1 창 호출과 T2 정제가 처리기를 쓴 시간"></svg><div id="lanet" class="note"></div>
<p class="note leg"><span style="background:var(--t1)"></span>T1 창 호출<span style="background:var(--t2)"></span>T2 정제. 회색 세모 = 구간 닫힘, 주황 세모 = 정제본 준비, 점선 = 스트림 끝, 세로선 = 지금 보는 시각.
창 호출이 항상 먼저다. 정제는 {chunk} 막대를 누르면 시각이 나온다.</p>
<div style="overflow-x:auto"><table class="sg"><tr><td>구간</td><td>키프레임</td><td>닫힘</td><td>정제본 준비</td><td>T2 지연</td><td>그중 정제 작업</td><td>가장 긴 한 조각</td></tr>{rows}</table></div></section>"""


def t2_html(t2: dict) -> str:
    f = lambda v: "–" if v is None else f"{v:.1f}초"  # noqa: E731
    c = t2["settings"]["chunk"]
    rows = "".join(f"<tr><td>{s['index'] + 1}</td><td>{len(s['new_ids'])}+{len(s['overlap_ids'])}</td><td>{f(s['closed_v'])}</td><td>{f(s['ready_v'])}</td>"
                   f"<td>{f(s['t2_latency_s'])}</td><td>{f(s['work_s'])}</td><td>{s['longest_piece_s']:.2f}초</td></tr>" for s in t2["segments"])
    stub = ("<p class='note'><b>스텁</b>: 정제를 하지 않았다. '정제본' 자리에는 복셀로 합치기 전의 처음 점이 그려져 있고, 정제 시간은 정해 둔 모형 값이다. 화면이 바뀌는 동작만 보인다.</p>"
            if t2.get("stub") else "")
    return T2_HTML.format(stub=stub, rows=rows, chunk=f"창 사이 빈 시간에 {c}스텝씩 돈다." if c else "한 번 시작하면 끝까지 돈다.")


def breakdown_html(res: dict) -> str:
    from live import breakdown

    b = res.get("server_breakdown")
    if not b or not b.get("newest_frame"):
        return ""
    f = lambda v, k: "–" if v is None else f"{v:.{k}f}"  # noqa: E731
    fp, m, q = b.get("first_points") or {}, b.get("message") or {}, res.get("preview_quality")
    a, e = fp.get("newest_frame") or {}, fp.get("all_keyframes") or {}
    more = ""
    if q:
        more = (f"<p>미리보기 {q['n_previews']}번(실패 {q['n_failed']}). 점이 처음 나가기까지 중앙값: 가장 새 프레임 <b>{f(a.get('median'), 2)}초</b>, 모든 키프레임 "
                f"<b>{f(e.get('median'), 2)}초</b>. 확정될 때 카메라가 움직인 거리 중앙값 {f(q['centre_jump_median_pct_scene'], 2)} %(장면 크기 대비).</p>")
    size = f" 갱신 한 번에 보내는 점 {f(m['points']['median'], 0)}개, {m['bytes']['median'] / 1000:.0f} KB(중앙값, 바뀐 점만)." if m.get("points") else ""
    return (f"<section class='card'><h2>서버 구간 분해 (중앙값 / p90, 초)</h2>{breakdown.table_html(b)}{more}"
            f"<p class='note'>프레임이 서버에 온 때부터 갱신 메시지가 나갈 때까지(재생에서는 메시지가 만들어질 때까지). 중앙값끼리는 더해도 합과 같지 않다. 스트림 끝의 마지막 호출은 뺐다.{size}</p></section>")


def build_page(res: dict, st, path: Path, total_points: int = TOTAL_POINTS, views: list = ()) -> Path:
    t2, limit = res.get("t2_segments"), MAX_BYTES_T2 if res.get("t2_segments") else MAX_BYTES
    views = fit_views(list(views))
    data = page_data(res, st, total_points, views)
    rows = "".join(f"<tr><td>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>" for k, v in summary_rows(res))
    modelled = (res.get("args") or {}).get("t1_model_s") is not None
    syn = res["method"]["code"].startswith("SYN-")
    warn = ("<p class='note'><b>합성 장면 · 가짜 방법(SYN-*) 결과</b>: 파이프라인 동작 확인용이며 실제 모델 성능이 아니다. "
            "" + ("시간은 정해 둔 모형 값이다(잰 값이 아님)." if modelled else "시간은 이 컴퓨터(CPU)에서 잰 값이다.") + "</p>") if syn else "<p class='note'>시간은 이 실행 컴퓨터에서 잰 값이다.</p>"
    doc = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PATCHWORK-LIVE 타임라인 — {html.escape(res['session']['session_id'])}</title><style>{CSS}</style></head><body><main>
<h1>PATCHWORK-LIVE 타임라인</h1>
<p class="note">녹화 세션을 실시간 속도로 한 프레임씩 흘려보내며(가상 시계) 창 단위로 복원하고 지도를 키운 과정. 스키마 {html.escape(res['schema'])}.</p>
{warn}
<div class="grid"><section class="card"><h2>지도가 자라는 과정</h2>
<canvas id="view" aria-label="3D 점 지도"></canvas>
<div id="st" class="note"></div>
<div class="ctl"><button id="play">▶ 재생 / 멈춤</button><button id="zin">＋</button><button id="zout">－</button>
<label><input type="checkbox" id="cc"> 신뢰도 색</label></div>
<label class="ctl" style="display:block">갱신 시점<input type="range" id="snap" min="0" step="1"></label>
<label class="ctl" style="display:block">감도(표시만): <span id="sensv"></span><input type="range" id="sens" min="0" max="1" step="0.01"></label>
<p class="note">끌어서 돌리기, 휠·＋／－로 확대. 빨간 선 = 키프레임 궤적, 노란 점 = 가장 최근 키프레임. 신뢰도 색: 빨강(낮음) → 초록(높음).
감도 슬라이더는 이미 만든 지도의 <b>표시 문턱만</b> 바꾼다(키프레임·창 호출은 다시 하지 않음).</p></section>
<section class="card"><h2>요약</h2><table>{rows}</table></section></div>
{t2_html(t2) if t2 else ""}
<section class="card"><h2>갱신별 지연 (가상 시계, 초)</h2><canvas id="lat" aria-label="지연 그래프"></canvas>
<p class="note leg"><span style="background:#9aa5b1"></span>대기<span style="background:#e9c46a"></span>모델 적재·프로세스<span style="background:#2a9d8f"></span>추론(전처리·추론·후처리)
<span style="background:#e76f51"></span>정렬<span style="background:#264653"></span>지도 갱신<span style="background:#8d99ae"></span>키프레임 선택</p>
<p class="note">지연 = 창의 마지막 키프레임이 도착한 때부터 지도 갱신이 끝날 때까지. 처리기 1개(직렬) 가정.
runner가 worker면 호출마다 프로세스를 새로 띄우므로 "모델 적재·프로세스"가 매번 들고, resident면 들지 않는다.</p></section>
{breakdown_html(res)}
<script type="application/json" id="data">{json.dumps(data, separators=(',', ':'))}</script>
<script>{JS}</script></main></body></html>"""
    path = Path(path)
    path.write_text(doc, encoding="utf-8")
    if path.stat().st_size > limit:
        if total_points < 4000:
            raise RuntimeError(f"timeline page {path.stat().st_size} B > {limit} B with {total_points} points")
        return build_page(res, st, path, total_points // 2 if not t2 else int(total_points * 0.75), views)
    return path


def build_png(res: dict, st, path: Path, n_panels: int = 4, size: int = 420) -> Path:
    """Top-down views of the map at ``n_panels`` evenly spaced updates (RGB points, red keyframe track)."""
    from PIL import Image, ImageDraw, ImageFont

    snaps = st.snapshots
    pick = sorted(set(np.linspace(0, len(snaps) - 1, min(n_panels, len(snaps))).round().astype(int).tolist()))
    R, centre, _ = display_frame(snaps[-1]["cam_c2w"].astype(float))
    fin = (snaps[-1]["points"].astype(float) - centre) @ R.T
    lo, hi = np.percentile(fin[:, :2], 1, 0), np.percentile(fin[:, :2], 99, 0)
    span = float(max(hi - lo)) * 1.05 or 1.0
    mid = (lo + hi) / 2
    head = 56
    img = Image.new("RGB", (size * len(pick), size + head), (246, 245, 241))
    try:
        font = ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 17)
    except OSError:
        font = ImageFont.load_default()
    wins = {w["index"]: w for w in res["windows"]}
    for j, k in enumerate(pick):
        s = snaps[k]
        P = (s["points"].astype(float) - centre) @ R.T
        order = np.argsort(P[:, 2])
        uv = ((P[order, :2] - mid) / span + 0.5) * (size - 20) + 10
        panel = Image.new("RGB", (size, size), (14, 17, 22))
        px = panel.load()
        for (u, v), c in zip(uv.astype(int), s["colors"][order]):
            if 0 <= u < size and 0 <= v < size:
                px[int(u), size - 1 - int(v)] = tuple(int(x) for x in c)
        d = ImageDraw.Draw(panel)
        C = ((s["cam_c2w"][:, :3, 3].astype(float) - centre) @ R.T)[:, :2]
        cuv = ((C - mid) / span + 0.5) * (size - 20) + 10
        pts = [(float(u), float(size - 1 - v)) for u, v in cuv]
        if len(pts) > 1:
            d.line(pts, fill=(255, 77, 109), width=2)
        if pts:
            d.ellipse([pts[-1][0] - 5, pts[-1][1] - 5, pts[-1][0] + 5, pts[-1][1] + 5], fill=(255, 209, 102))
        img.paste(panel, (j * size, head))
        t = wins[s["update"]]["telemetry"]["ready_v"]
        ImageDraw.Draw(img).text((j * size + 10, 6), f"갱신 {s['update'] + 1}/{len(snaps)} · {t:.1f}초\n지도 점 {s['n_points']:,} · 키프레임 {len(s['cam_ids'])}",
                                 fill=(29, 29, 27), font=font)
    img.save(path)
    return Path(path)
