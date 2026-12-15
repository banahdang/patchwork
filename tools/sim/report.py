"""One-page Korean HTML report of a rehearsal run (no external resources).

    python3 -m tools.sim.report --run <rehearsal out dir> --out <html> [--shot /home/claude/shot.py]
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import subprocess
import sys
from pathlib import Path

from tools.sim.errors import CATALOG

MAC_BLUR_S = 3.40  # HD-29

# Defects found by the rehearsal (T-011). status: 고침 / 남김(CR) / 남김
DEFECTS = [
    ("D1", "높음", "변환", "같은 촬영 파일을 다른 이름으로 두 번 넣으면 같은 실행 안에서 세션 2개가 생김(E13). sha 중복 검사가 이전 실행 결과만 봄",
     "고침", "recon/io/ingest.py: 실행 안 sha256 중복 → FAILED [E_DUPLICATE_SOURCE]; 시험 recon/tests/test_t011_fixes.py::test_duplicate_source_in_one_run"),
    ("D2", "높음", "블러·전송", "블러 뒤 rgb를 바꿔치기한(또는 손으로 만든) 세션이 블러 확인·export·push_guard를 모두 통과(E16). 세 단계 모두 meta 표시와 블러 보고 프레임 수만 봄",
     "고침", "변환기가 블러 뒤 쓴 프레임의 sha256을 blur_report per_frame에 기록, export.check_blurred(=블러 확인·push_guard 공용)가 대조; 시험 test_frames_replaced_after_blur_refused"),
    ("D3", "중간", "하네스", "정답 영역을 `<지역>/`에서만 읽음 → 룬드(area=lund, HD-31)처럼 check-coverage가 만들라고 한 `se-malmo-*` 영역을 하네스가 안 씀(E27)",
     "고침", "recon/eval/geo_align.load_gt_for_session: 시작 GPS가 든 영역 선택, session.json gt_area 기록; 시험 test_gt_area_by_start_point"),
    ("D4", "중간", "하네스", "정답은 있는데 세션 GPS가 없으면 geometry_for가 None.get으로 세션 전체가 실패",
     "고침", "reason=NO_GPS로 판정 불가 표시; 시험 test_geometry_without_gps_alignment"),
    ("D5", "낮음", "하네스", "--truth가 파일 하나만 받아 여러 세션 합성 평가가 안 됨",
     "고침", "--truth 폴더(<session_id>.npz) 허용; 시험 test_truth_folder"),
    ("D6", "중간", "변환", "len=60인데 41초에서 멈춘 영상이 아무 표시 없이 통과(E12). 60초 분석이 조용히 빠짐",
     "고침", "W_SHORT_CAPTURE 경고(중단 아님)를 출력·meta에 기록; 시험 test_short_capture_warns"),
    ("D7", "높음", "변환", "영상 픽셀과 회전 메타데이터가 서로 반대면(E10) 뒤집힌 프레임이 그대로 저장. 회전 점검은 ffmpeg 해석과 우리 해석만 비교",
     "남김", "자동 판별 근거가 없음(내용 분석 필요). 블러 확인 때 미리보기를 눈으로 보는 단계가 유일한 관문 → 확인 절차에 '똑바로 섰는가' 항목 명시 권고"),
    ("D8", "높음", "변환", "GPX 시계가 1시간 밀리면 1시간 뒤 다른 장소의 점이 세션에 붙어 조용히 통과(E08b: 세션 위치가 실제 장소에서 약 1.5 km 떨어진 곳으로 기록)",
     "남김(CR)", "R_GPS_NO_FIX는 점이 없을 때만 걸림. 영상 시각과 GPX 사이 정합(속도·궤적) 검사가 필요 → CR-T011-2"),
    ("D9", "중간", "하네스", "B2 입력으로는 누출을 거부하지만(E20 잡힘), 같은 SfM 폴더를 자세 기준(ATE)으로 쓰는 실행은 경고 없이 진행",
     "남김", "자세 기준에는 누출 영향이 작으나 기록 필요 → session.json에 플래그 추가 권고"),
    ("D10", "낮음", "inbox", "inbox 검사기가 같은 내용 파일(중복)을 모르고, 메모 줄 없는 촬영 파일(E04)은 경고만 → 변환기가 조용히 건너뜀(계약 문구는 '줄이 있어야 한다')",
     "남김(CR)", "CR-T011-1"),
    ("D11", "중간", "하네스", "실내 세션(S10 역 대합실)이 바로 옆 실외 정답 영역에 정렬돼 C2C 대상이 됨",
     "고침", "run_all.session_gt: environment=indoor면 정답 없음(INDOOR); 시험 test_indoor_session_gets_no_gt"),
    ("D12", "높음", "하네스", "스케일을 카메라 높이 사전값으로 고정한 6자유도 재정렬(scale_observable=None)이 '절대' 판정으로 표시(E22). `is False`만 검사",
     "고침", "None·scale_fixed도 relative_only; 시험 test_scale_fixed_to_prior_is_relative_only"),
    ("D14", "중간", "하네스", "합성 장면에서 세션 정렬(geo_align) 수용률이 낮음: 지면 법선 부호·스케일 사전값이 크게 틀려 범위 오류(수만 km)나 ICP 적합도 0으로 끝나는 세션이 있음. 하네스는 '판정 불가'로 안전하게 처리",
     "고침(T-014a)", "원인: 카메라 +y 평균이 피치만큼 기운 위쪽 → 정면을 지면으로 잡고, 수용은 적합도만 봄. 위쪽=카메라 x축 영공간, 지면 35°·없으면 NO_GROUND_PLANE, 수용=스케일·기울기·카메라 높이·지면 적합도·GPS 경로비, 합성 오라클 ALIGN_IMPLAUSIBLE; 시험 test_t014a_align"),
    ("D15", "높음", "블러·전송", "검출기가 놓친 얼굴·번호판(표지 대역: 겹친 얼굴, 높이 5–6 px 먼 번호판)은 블러 확인·export·push_guard를 모두 통과해 서버까지 감. 자동 관문은 '보고서와 파일이 맞는가'만 보고 '빠진 검출'은 모름",
     "남김", "블러 확인 때 미리보기 육안 검사가 유일한 관문(HD-12). 깔때기의 '블러 누락 0'은 계획 67건 중 59건. 실제 EgoBlur 재현율은 selftest·첫 실데이터로 확인 필요"),
    ("D13", "정보", "블러", "opencv 대체 백엔드(YuNet·YOLO)는 색 표지 대역을 얼굴·번호판으로 보지 않음 → 대역으로는 실제 검출기 재현율을 잴 수 없음",
     "남김", "실제 얼굴 재현율은 selftest(EgoBlur 데모 이미지)와 첫 실데이터 미리보기 육안 확인으로만 판단"),
]
CRS = [
    ("CR-T011-1", "contracts/inbox.py", "날 폴더 안 촬영 파일의 sha256 중복을 W_INBOX_DUPLICATE로 경고(변환기는 이미 E_DUPLICATE_SOURCE로 막음)."),
    ("CR-T011-2", "contracts/inbox.md 3-5 / 변환기 규칙", "GPX 시계 오프셋 검사: 세션 ±5분 GPX 점의 이동 거리·속도가 영상 길이·방식과 맞는지, 또는 하루 GPX 전체의 다른 시점과 최근접 정합 → R_GPX_CLOCK 위험 경고 신설."),
    ("CR-T011-3", "contracts/blur_report.schema.json", "per_frame[].sha256(블러 뒤 쓴 바이트)을 선택 → 1.3에서 필수로. 지금은 additionalProperties로 들어가 있다."),
    ("CR-T011-4", "research/protocols/p0_eval.md 3.4", "W_SHORT_CAPTURE 세션의 처리(짧은 길이 셀만 확증에 넣는지)를 명시."),
]


def b64img(path: Path, max_w: int = 1100) -> str:
    from PIL import Image

    im = Image.open(path).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def scene_mosaic(run: Path, out_png: Path) -> Path | None:
    import numpy as np
    from PIL import Image, ImageDraw

    R = json.loads((run / "rehearsal.json").read_text())
    shots = R["maps"]["shots"]
    tiles = []
    for sc in [f"S{i}" for i in range(1, 12)]:
        f = next((f for f, s in shots.items() if s["scene"] == sc and s["kind"] == "video" and s["block"] != "err"), None)
        if not f:
            continue
        p = run / "PATCHWORK_data" / "_truth" / "previews" / shots[f]["day"] / (f + ".png")
        if p.is_file():
            im = Image.open(p).convert("RGB").resize((180, 320))
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, 60, 16], fill=(0, 0, 0))
            d.text((3, 2), f"{sc} {shots[f]['method']}", fill=(255, 255, 255))
            tiles.append(np.asarray(im))
    if not tiles:
        return None
    Image.fromarray(np.concatenate(tiles, 1)).save(out_png)
    return out_png


def blur_preview(run: Path) -> Path | None:
    best = None
    for p in sorted((run / "PATCHWORK_data" / "sessions" / "se-malmo").glob("*/derived/preview_*/preview.png")):
        rep = p.parents[2] / "privacy" / "blur_report.json"
        n = sum(len(r.get("boxes", [])) for r in json.loads(rep.read_text()).get("per_frame", [])) if rep.is_file() else 0
        if best is None or n > best[0]:
            best = (n, p)
    return best[1] if best else None


def esc(x) -> str:
    return html.escape(str(x))


def build(run: Path, out: Path, shot: Path | None) -> Path:
    run, out = Path(run), Path(out)
    S = json.loads((run / "summary.json").read_text())
    R = json.loads((run / "rehearsal.json").read_text())
    assets = out.parent / "_assets"
    assets.mkdir(parents=True, exist_ok=True)
    mosaic = scene_mosaic(run, assets / "scenes.png")
    bp = blur_preview(run)
    cmp_png = None
    rep_html = run / "server" / "eval_reports" / "report.html"
    if shot and rep_html.is_file():
        cmp_png = assets / "comparison.png"
        subprocess.run([sys.executable, str(shot), str(rep_html), str(cmp_png), "1200"], capture_output=True, timeout=180)
        if not cmp_png.is_file():
            cmp_png = None
        else:  # keep the first screen only (the page is long)
            from PIL import Image

            im = Image.open(cmp_png)
            im.crop((0, 0, im.width, min(im.height, 1500))).save(cmp_png)

    vc = S["verdict_counts"]
    funnel = S["funnel"]
    nmax = max(f["n"] for f in funnel) or 1
    fun_rows = "".join(
        f'<div class="fr"><div class="fl">{esc(f["stage"])}</div><div class="fb"><div class="bar" style="width:{100 * f["n"] / nmax:.1f}%" '
        f'title="{esc(f["stage"])}: {f["n"]}/{nmax}"></div></div><div class="fn">{f["n"]}</div></div>' for f in funnel)
    blk_rows = "".join(f"<tr><td>{esc(b)}</td>" + "".join(f"<td>{v[k]}</td>" for k in ("n", "converted", "exported", "sfm_or_device", "harness_ok", "geo_abs")) + "</tr>"
                       for b, v in S["blocks"].items())
    badge = {"기대 단계에서 잡힘": ("good", "✓"), "정상 처리(기대대로)": ("good", "✓"), "다른 단계에서 잡힘": ("warn", "△"),
             "부분": ("warn", "△"), "안 잡힘": ("crit", "✕")}
    err_rows = ""
    for eid, name, how, stage, code in CATALOG:
        v = S["errors"].get(eid, {})
        cls, ic = badge.get(v.get("verdict"), ("warn", "?"))
        notes = "; ".join((S["observations"].get(eid) or {}).get("notes", []))
        err_rows += (f'<tr><td>{eid}</td><td>{esc(name)}</td><td>{esc(how)}</td><td>{esc(stage)}<br><span class="mut">{esc(code)}</span></td>'
                     f'<td>{esc(v.get("caught_stage") or "-")}<br><span class="mut">{esc(str(v.get("how", ""))[:180])}{(" — " + esc(notes[:200])) if notes else ""}</span></td>'
                     f'<td><span class="st {cls}">{ic} {esc(v.get("verdict", "?"))}</span></td></tr>')
    # timings + extrapolation
    tim = R["timings"]
    total = sum(t["seconds"] for t in tim)
    t_rows = "".join(f"<tr><td>{esc(t['stage'])}</td><td class='num'>{t['seconds']:.1f}</td></tr>" for t in tim)
    n_plan = R["plan"]["n"]
    blocks = R["plan"]["blocks"]
    n_nc = sum(1 for s in R["maps"]["shots"].values() if s["block"] != "err" and s["kind"] == "nerfcapture")
    n_v = n_plan - n_nc
    frames_real_v = 60 * 2  # 60 s recording at 2 fps (HD-29)
    mac_blur_h = (n_v * frames_real_v + n_nc * 40) * MAC_BLUR_S / 3600
    ext_rows = (f"<tr><td>블러(맥 M1 Pro CPU, 3.4 s/프레임, HD-29)</td><td>D1-V {n_v}건 × 60초 × 2fps = {n_v * frames_real_v}장 + D1-N {n_nc}건 × 약 40장</td>"
                f"<td class='num'>약 {mac_blur_h:.1f} 시간</td><td>실측 단가 × 장수. 밤새 실행</td></tr>"
                f"<tr><td>변환 나머지(디코딩·쓰기·검증)</td><td>작업 공간 리허설에서 블러 외 시간 비율로 추정</td><td class='num'>블러의 5 % 안팎</td><td>표지 백엔드 변환 {next((t['seconds'] for t in tim if t['stage'].startswith('3 ')), 0):.0f} s (저해상도)</td></tr>"
                "<tr><td>참조 SfM(GPU 서버 CPU, 1080×1920, 60초 120장)</td><td>특징 수가 화소 수에 비례한다고 보면 리허설(180×320, 32장)의 약 36×4배</td><td class='num'>측정 필요(F-14)</td>"
                "<td>합성 장면 SfM 시간은 실제 특징 밀도와 달라 환산 근거로 약함</td></tr>"
                "<tr><td>모델 추론(GPU, FF 4종 × 15/30/60초)</td><td>SYN 대역 시간은 GPU 모델 시간과 무관</td><td class='num'>측정 필요(F-13)</td><td>환산하지 않음</td></tr>")
    d_rows = "".join(f'<tr><td>{a}</td><td><span class="st {"crit" if sev == "높음" else ("warn" if sev == "중간" else "low")}">{sev}</span></td><td>{esc(st)}</td>'
                     f'<td>{esc(desc)}</td><td><b>{esc(stat)}</b><br><span class="mut">{esc(fix)}</span></td></tr>' for a, sev, st, desc, stat, fix in DEFECTS)
    cr_rows = "".join(f"<tr><td>{a}</td><td>{esc(b)}</td><td>{esc(c)}</td></tr>" for a, b, c in CRS)
    fid = R["fidelity"]
    not_caught = [eid for eid, v in S["errors"].items() if v["verdict"] == "안 잡힘"]
    fixed = [d for d in DEFECTS if d[4] == "고침"]
    imgs = ""
    if mosaic:
        imgs += f'<figure><img src="{b64img(mosaic, 1180)}" alt="가상 장소 프레임"><figcaption>가상 장소 S1–S11의 영상 프레임(합성, 똑바로 세운 180×320). 분홍·노랑 표지 = 얼굴 대역, 하늘색 = 번호판 대역</figcaption></figure>'
    if bp:
        imgs += f'<figure><img src="{b64img(bp, 1100)}" alt="블러 미리보기"><figcaption>변환기 미리보기(derived/preview): 빨간 상자 = 블러한 곳 ({esc(bp.parents[2].name)})</figcaption></figure>'
    if cmp_png:
        imgs += f'<figure><img src="{b64img(cmp_png, 1100)}" alt="비교 페이지"><figcaption>하네스 비교 페이지(recon/eval/report) 첫 화면 — SYN-* 대역 5종, 수치는 합성 대역의 것</figcaption></figure>'
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>T-011 가상 P0 리허설 보고서</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{{--bg:#fff;--fg:#191919;--mut:#666;--line:#e3e3e3;--s1:#257de0;--good:#0aac23;--warn:#fbb315;--crit:#dc3c3d;--card:#f7f7f8}}
@media (prefers-color-scheme:dark){{:root{{--bg:#191919;--fg:#efefef;--mut:#9c9c9c;--line:#333;--s1:#338ced;--card:#222}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,"Apple SD Gothic Neo","Noto Sans KR",sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:24px}} h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:18px;margin:28px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}}
.mut{{color:var(--mut);font-size:12px}} .warnbox{{background:var(--card);border-left:4px solid var(--warn);padding:10px 14px;margin:12px 0}}
.kpi{{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:14px 0}} .k{{background:var(--card);border-radius:8px;padding:10px 12px}} .k b{{font-size:22px;display:block}}
table{{border-collapse:collapse;width:100%;font-size:13px}} td,th{{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top}} th{{color:var(--mut);font-weight:600}}
.num{{text-align:right;font-variant-numeric:tabular-nums}}
.fr{{display:grid;grid-template-columns:260px 1fr 50px;align-items:center;gap:8px;margin:3px 0}} .fb{{background:var(--card);height:16px;border-radius:4px}}
.bar{{background:var(--s1);height:16px;border-radius:0 4px 4px 0}} .fn{{text-align:right;font-variant-numeric:tabular-nums}}
.st{{display:inline-block;padding:1px 7px;border-radius:10px;font-size:12px;white-space:nowrap;border:1px solid}}
.st.good{{border-color:var(--good)}} .st.warn{{border-color:var(--warn)}} .st.crit{{border-color:var(--crit);font-weight:600}} .st.low{{border-color:var(--line)}}
figure{{margin:14px 0}} figure img{{max-width:100%;border:1px solid var(--line);border-radius:6px}} figcaption{{color:var(--mut);font-size:12px}}
ul{{margin:6px 0 6px 18px;padding:0}}
</style></head><body><main>
<h1>T-011 가상 P0 리허설 보고서</h1>
<div class="mut">S2 RECON + S5 ONLINE · 실행 {esc(R['created_utc'])} · 규모 {esc(R['scale'])} · 씨앗 {R['seed']} · 재현: <code>python3 -m tools.sim.rehearsal --out &lt;dir&gt; --scale {esc(R['scale'])}</code></div>
<div class="warnbox"><b>모두 합성 데이터다.</b> 영상 {fid['video_upright_px'][0]}×{fid['video_upright_px'][1]}(세로), 촬영 {fid['capture_s']:.0f}초, 추출 {fid['extract_fps']:.0f} fps, NeRFCapture {fid['nerfcapture_frames']}장, 평가 길이 15초만, 모델은 품질을 조절한 CPU 대역(SYN-* 5종). 얼굴·번호판은 색 표지 대역이다. 아래 수치는 <b>파이프라인이 끝까지 도는지와 오류가 어디서 잡히는지</b>를 본 것이며, 복원 품질·속도의 실제 성능이 아니다.</div>
<div class="kpi"><div class="k"><b>{n_plan}</b>표본 계획 촬영(p0_eval 3.2 단일 지역)</div><div class="k"><b>{funnel[-2]['n']}</b>하네스 결과 OK 세션(계획)</div>
<div class="k"><b>{len(CATALOG)}</b>주입한 오류 종류</div><div class="k"><b>{len(not_caught)} <span style="font-size:14px">+ 부분 {sum(1 for v in S['errors'].values() if v['verdict'] == '부분')}</span></b>안 잡힌 오류 ({', '.join(not_caught)})</div><div class="k"><b>{len(fixed)}/{len(DEFECTS)}</b>결함 고침/발견</div></div>

<h2>1. 단계별 깔때기 (계획 촬영 {n_plan}건)</h2>
<div class="mut">각 줄은 그 조건을 만족한 계획 촬영 수(오류 주입용 촬영 제외). '블러 누락 0'에서 빠진 세션도 export·push는 통과했다(D15): 자동 관문은 놓친 검출을 모른다. 블록 구성: {esc(blocks)}</div>
{fun_rows}
<table style="margin-top:10px"><tr><th>블록</th><th>촬영</th><th>변환</th><th>export</th><th>참조 자세</th><th>하네스 OK</th><th>기하 비교 가능</th></tr>{blk_rows}</table>
<p class="mut">실외 D1-V 계획 세션의 기하 판정(SYN-GOOD 기준): {esc(S.get('geo_reasons_outdoor_dv'))}. ALIGN_FAILED = 세션 정렬(지면·카메라 높이·GPS 진행 방향 → ICP)이 합성 장면에서 받아들여지지 않은 것. 표지 대역 블러(참값 대조): 추출 프레임에 보이는 표지 {S['blur_markers']['drawn']}개 중 블러 상자로 덮인 것 {S['blur_markers']['covered']}개, 놓친 것 {S['blur_markers']['missed']}개(장면별 {esc(S['blur_markers']['by_scene'])}). 디스크 질감 재검사에서 걸린 프레임 {S['blur_markers']['leak_frames_on_disk']}개(보조 지표).</p>
<p class="mut">기하 비교 가능 = 실외 세션 중 정답 정렬이 받아들여진 것(스케일 사전값이면 '상대 비교만'). 실내(S9–S11)와 D1-N은 정답이 없어 원래 제외된다. 절대 판정(스케일 관측)은 0세션이었다(D12·D14).</p>

<h2>2. 오류 주입 대조표 ({len(CATALOG)}종)</h2>
<div class="mut">기대값은 실행 전에 진행메모에 적었다. 판정: {esc(vc)}</div>
<table><tr><th>ID</th><th>오류</th><th>넣는 방법</th><th>기대 단계 / 코드</th><th>실제</th><th>판정</th></tr>{err_rows}</table>

<h2>3. 발견한 결함</h2>
<table><tr><th>ID</th><th>심각도</th><th>단계</th><th>내용</th><th>처리</th></tr>{d_rows}</table>
<h3 style="font-size:15px">변경 요청 (contracts/, research/는 고치지 않음)</h3>
<table><tr><th>ID</th><th>대상</th><th>내용</th></tr>{cr_rows}</table>

<h2>4. 소요 시간</h2>
<div class="mut">작업 공간(CPU 2코어, GPU 없음), 위 충실도. 합계 {total / 60:.1f}분.</div>
<table><tr><th>단계</th><th class="num">초</th></tr>{t_rows}</table>
<h3 style="font-size:15px">실제 규모 환산 (가정 명시)</h3>
<table><tr><th>항목</th><th>근거</th><th class="num">예상</th><th>비고</th></tr>{ext_rows}</table>

<h2>5. 그림</h2>{imgs}
</main></body></html>"""
    out.write_text(page, encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--shot", type=Path, default=Path("/home/claude/shot.py"))
    a = ap.parse_args(argv)
    print(build(a.run, a.out, a.shot if a.shot.is_file() else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
