"""Results folder -> one self-contained HTML comparison page (no network needed to open it).

    python -m recon.eval report --results <results root> --out report.html [--duration 30]

Per session: metric table per method, held-out renders next to the real (blurred) frames,
and a 3D splat viewer (three.js + Spark, MIT, bundled in vendor/viewer.bundle.js) that loads
the SPZ embedded in the page. All methods are shown in one frame: method world -> reference
world (pose Sim3) -> ENU (session alignment, if any) -> y-up for three.js. Splats larger than
``--max-splat-mib`` are not embedded; the page then offers "open a local .spz/.ply file".
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from contracts import conventions as cv
from recon.eval import HARNESS_VERSION
from recon.eval.gaussians import Gaussians, read_ply, save_spz
from recon.eval.metrics.geometry import Sim3
from recon.eval.results import collect, get

HERE = Path(__file__).resolve().parent
BUNDLE = HERE / "vendor" / "viewer.bundle.js"
LICENSES = HERE / "vendor" / "LICENSES.txt"

# (label, key, unit/format, better: "low" | "high" | None)
COLUMNS = [
    ("상태", "status", "s", None),
    ("처리 시간 s", "timing_s.total_warm", ".1f", "low"),
    ("GPU GiB", "gpu_mem_peak_gib.nvml", ".1f", "low"),
    ("가우시안 수", "size.n_gaussians", ",d", None),
    ("SPZ MiB", "size.spz_mib", ".2f", "low"),
    ("ATE %", "pose.ate_pct", ".2f", "low"),
    ("ARE °", "pose.are_deg", ".2f", "low"),
    ("RPE 1s °", "pose.rpe_1s.rot_rmse_deg", ".2f", "low"),
    ("PSNR dB", "appearance.psnr_db", ".2f", "high"),
    ("SSIM", "appearance.ssim", ".3f", "high"),
    ("LPIPS", "appearance.lpips_alex", ".3f", "low"),
    ("구멍 %", "appearance.hole_pct", ".1f", "low"),
    # T-019: the three values above use the ref_sim3 placement (schema 1.1 default); interp = the old midpoint placement
    ("보조 interp PSNR", "appearance.interp_psnr_db", ".2f", "high"),
    ("보조 interp LPIPS", "appearance.interp_lpips_alex", ".3f", "low"),
    ("지면 C2C m", "geometry.ground_med_m", ".3f", "low"),
    ("완전도 %", "geometry.completeness_pct", ".1f", "high"),
]


def fmt(v, f):
    if v is None:
        return "–"
    if f == "s":
        return html.escape(str(v))
    try:
        return format(v, f)
    except (ValueError, TypeError):
        return html.escape(str(v))


# short reasons shown instead of "–" for a missing value (title = full reason)
GEO_REASONS = {"NO_GT": ("GT없음", "이 지역에 정답 LiDAR가 없음"), "NOT_IMPLEMENTED": ("미구현", "중립 점군(A 경로) 미구현 — 실패가 아님"),
               "ALIGN_FAILED": ("정렬실패", "세션 정렬 실패 → 기하 판정 불가(D 아님)"), "NO_POSE_ALIGN": ("정렬없음", "참조 자세 정렬이 없음"),
               "EMPTY_MODEL": ("빈모델", "불투명 가우시안 없음"), "FEW_GROUND_POINTS": ("점부족", "지면 후보 < 2000점")}
POSE_GIVEN_CELL = "입력 자세<br>비교 불가"
REL_NOTE = "스케일=사전값, 상대 비교만"


def is_pose_key(k: str) -> bool:
    return k.startswith("pose.")


def excluded_from_best(r: dict, k: str) -> bool:
    """Rows whose value must not be ranked or highlighted: pose metrics of a run that was handed the poses (P-07 5),
    ground metrics resting on the scale prior (R2)."""
    if is_pose_key(k) and r.get("pose_given_as_input"):
        return True
    return k.startswith("geometry.") and get(r, "geometry.judgeable") == "relative_only"


def missing_reason(r: dict, k: str) -> tuple[str, str]:
    """(abbreviation, explanation) for a None value: not measured / not judgeable are different things."""
    st = r.get("status")
    if st and st != "OK":
        return str(st), f"실행 상태 {st}"
    if is_pose_key(k):
        if get(r, "pose.error"):
            return "참조불완전", str(get(r, "pose.error"))
        if get(r, "pose.reference") is None:
            return "참조없음", "자세 참조(SfM/기기 자세)가 없음"
    if k.startswith("geometry."):
        g = r.get("geometry") or {}
        code = g.get("reason")
        if code in GEO_REASONS:
            return GEO_REASONS[code]
        if k.endswith("facade_med_m"):
            return "연결대기", str(g.get("facade_note") or "GEO-2 미연결")
    if k == "appearance.lpips_alex":
        return "LPIPS끔", str(get(r, "appearance.lpips_status") or "")
    return "미측정", "이 실행에서 측정하지 않음"


def table_cell(r: dict, k: str, f: str, b, best: dict, n_rows: int) -> str:
    v = get(r, k)
    if k == "status":
        return f"<td class='st st-{html.escape(str(v))}'>{fmt(v, f)}</td>"
    if is_pose_key(k) and r.get("pose_given_as_input"):
        return f"<td class='na' title='입력 자세 — 비교 불가 (P-07 5): 순위·강조에서 제외'>{POSE_GIVEN_CELL}</td>"
    if v is None:
        ab, why = missing_reason(r, k)
        return f"<td class='na' title='{html.escape(why, quote=True)}'>{html.escape(ab)}</td>"
    if k.startswith("geometry.") and get(r, "geometry.judgeable") == "relative_only":
        return f"<td class='rel' title='{REL_NOTE}'>{fmt(v, f)}*</td>"
    cls = " class='best'" if b and k in best and v == best[k] and n_rows > 1 else ""
    return f"<td{cls}>{fmt(v, f)}</td>"


def img_b64(path: Path, max_side: int = 360, quality: int = 85) -> str:
    im = Image.open(path).convert("RGB")
    if max(im.size) > max_side:
        s = max_side / max(im.size)
        im = im.resize((round(im.size[0] * s), round(im.size[1] * s)), Image.BOX)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def to_view_frame(g: Gaussians, cams: np.ndarray, r: dict, align: Optional[dict]) -> tuple[Gaussians, np.ndarray, str]:
    """Method world -> reference -> (ENU -> y-up) for display."""
    pa = get(r, "pose.alignment")
    frame = "method"
    if pa:
        T = Sim3(pa["scale"], np.asarray(pa["R"]), np.asarray(pa["t"]))
        frame = "reference"
        if align and align.get("accepted"):
            T = Sim3.from_dict(align["transform"]).compose(T)
            Y = np.linalg.inv(cv.YUP_TO_ZUP)[:3, :3]
            T = Sim3(1.0, Y, np.zeros(3)).compose(T)
            frame = "ENU (y-up)"
        g = g.transformed(T.s, T.R, T.t)
        cams = T.apply(cams)
    g, cams, note = fit_view_range(g, cams)
    return g, cams, frame + note


# T-014a / QA 2nd section: the fallback SPZ writer stores positions as 24-bit fixed point with 12 fractional bits
# (|x| < 2048). The SfM reference frame has an arbitrary gauge (positions up to 6033 seen), so the view frame is
# centred on the cameras and, if still too large, shrunk; Gaussians beyond the range are dropped (counted).
VIEW_RANGE = 1800.0  # < 2048 with margin


def fit_view_range(g: Gaussians, cams: np.ndarray, limit: float = VIEW_RANGE) -> tuple[Gaussians, np.ndarray, str]:
    if len(g) == 0 or np.abs(g.means).max() < limit and (len(cams) == 0 or np.abs(cams).max() < limit):
        return g, cams, ""
    c = np.median(cams, 0) if len(cams) else np.median(g.means, 0)
    g = g.transformed(1.0, np.eye(3), -c)
    cams = cams - c
    note = ", 카메라 중심 이동"
    r = np.linalg.norm(g.means, axis=1)
    ref = max(float(np.percentile(r, 99)), float(np.abs(cams).max(initial=0.0)))
    if ref > 0.5 * limit:
        k = 0.5 * limit / ref
        g = g.transformed(k, np.eye(3), np.zeros(3))
        cams = cams * k
        note += f", ×{k:.3g} 축소"
    keep = np.abs(g.means).max(1) < limit
    if not keep.all():
        g = g.subset(np.flatnonzero(keep))
        note += f", 범위 밖 {int((~keep).sum())}개 제외"
    return g, cams, note


def thin(g: Gaussians, max_n: int) -> Gaussians:
    if len(g) <= max_n:
        return g
    keep = np.argsort(-g.opacity_logit, kind="stable")[:max_n]
    return g.subset(np.sort(keep))


def build(results_root: Path, out: Path, duration: Optional[int], max_splat_mib: float, max_gaussians: int, viewer: bool) -> Path:
    results_root = Path(results_root)
    rows = collect(results_root)
    if not rows:
        raise SystemExit(f"no result JSON under {results_root}")
    sessions: dict[str, list[dict]] = {}
    for r in rows:
        sessions.setdefault(f"{r['region']}/{r['session_id']}", []).append(r)
    parts, splats = [], []
    for key, rs in sorted(sessions.items()):
        sdir = results_root / key
        sj = json.loads((sdir / "session.json").read_text()) if (sdir / "session.json").is_file() else {}
        align = sj.get("alignment")
        durs = sorted({r["duration_s"] for r in rs})
        dsel = duration if duration in durs else max(durs)
        sel = sorted([r for r in rs if r["duration_s"] == dsel], key=lambda r: (r["method"], r["config"]))
        info = sel[0]
        # ---------------- table
        best = {}
        for _, k, _, b in COLUMNS:
            vals = [get(r, k) for r in sel if r.get("status") == "OK" and isinstance(get(r, k), (int, float)) and not excluded_from_best(r, k)]
            if b and vals:
                best[k] = min(vals) if b == "low" else max(vals)
        th = "".join(f"<th>{html.escape(c[0])}</th>" for c in COLUMNS)
        trs = []
        for r in sel:
            tds = [table_cell(r, k, f, b, best, len(sel)) for _, k, f, b in COLUMNS]
            flags = r.get("flags") or []
            ftxt = f'<div class="flags">{"<br>".join(html.escape(x) for x in flags)}</div>' if flags else ""
            trs.append(f"<tr><th class='m'>{html.escape(r['method'])}<span>{html.escape(r['config'])}</span>{ftxt}</th>{''.join(tds)}</tr>")
        meta = (f"{html.escape(info['region'])} · 장면 {html.escape(str(info.get('scene')))} · {html.escape(str(info.get('mode')))} · "
                f"{html.escape(str(info.get('capture_path')))} · {dsel}초 (입력 {info.get('n_input')}장 / 보류 {info.get('n_heldout')}장)")
        ref = html.escape(str(sj.get("reference") or "–"))
        al = "–"
        if align:
            fail = ("중립 점군 미구현 → 기하 판정 불가(실패 아님)" if align.get("reason") == "NOT_IMPLEMENTED"
                    else f"정렬 불수용({html.escape(', '.join(align.get('reject_reasons') or [str(align.get('reason') or '-')]))}) → 기하 판정 불가")
            al = ("정렬 성공" if align.get("accepted") else fail) + (
                f" (적합도 {align['icp']['fitness']:.2f}, 잔차 {align['icp']['inlier_rmse_m']:.3f} m, {align['icp']['dof']}자유도)" if align.get("icp") else "")
            for fl in align.get("flags", []):
                al += f"<br><span class='warn'>{html.escape(fl)}</span>"
        renderer = html.escape(str(get(sel[0], "appearance.renderer") or "–"))
        lp = html.escape(str(get(sel[0], "appearance.lpips_status") or "–"))
        # ---------------- held-out gallery
        frames = []
        ok = [r for r in sel if r.get("status") == "OK"]
        if ok:
            rd0 = sdir / f"{ok[0]['method']}_{ok[0]['config']}_{dsel}s" / "renders"
            frames = sorted(int(p.name.split("_")[0]) for p in rd0.glob("*_gt.png"))[:4]
        gal = []
        for fid in frames:
            cells = []
            gtp = sdir / f"{ok[0]['method']}_{ok[0]['config']}_{dsel}s" / "renders" / f"{fid:06d}_gt.png"
            cells.append(f"<figure><img src='{img_b64(gtp)}'><figcaption>실제 사진 #{fid}</figcaption></figure>")
            for r in ok:
                p = sdir / f"{r['method']}_{r['config']}_{dsel}s" / "renders" / f"{fid:06d}_render.png"
                if p.is_file():
                    cells.append(f"<figure><img src='{img_b64(p)}'><figcaption>{html.escape(r['method'])}</figcaption></figure>")
            gal.append(f"<div class='strip'>{''.join(cells)}</div>")
        # ---------------- splats for the viewer
        opts = []
        if viewer:
            for r in ok:
                run = sdir / f"{r['method']}_{r['config']}_{dsel}s" / "method_out"
                if not (run / "gaussians.ply").is_file():
                    continue
                g = read_ply(run / "gaussians.ply")
                cams = np.load(run / "cameras.npz")["c2w"][:, :3, 3]
                tmp = run.parent / "_viewer.spz"
                try:
                    g, cams, frame = to_view_frame(g, cams, r, align)
                    g = thin(g, max_gaussians)
                    save_spz(tmp, g)
                except (ValueError, FloatingPointError) as exc:  # one bad splat must not stop the page (QA 2nd section)
                    tmp.unlink(missing_ok=True)
                    opts.append(f"<option disabled>{html.escape(r['method'])}: 스플랫 건너뜀 ({html.escape(str(exc)[:120])})</option>")
                    continue
                mib = tmp.stat().st_size / (1 << 20)
                sid = len(splats)
                if mib <= max_splat_mib:
                    splats.append({"id": sid, "b64": base64.b64encode(tmp.read_bytes()).decode(), "cams": np.round(cams, 3).tolist(),
                                   "center": np.median(cams, 0).round(3).tolist()})
                    opts.append(f"<option value='{sid}'>{html.escape(r['method'])} · {html.escape(frame)} · {len(g):,} splats · {mib:.1f} MiB</option>")
                else:
                    opts.append(f"<option disabled>{html.escape(r['method'])}: {mib:.0f} MiB &gt; {max_splat_mib:.0f} → 아래 '로컬 파일 열기' 사용 ({html.escape(str(run / 'splat.spz'))})</option>")
                tmp.unlink(missing_ok=True)
        vid = f"v{len(parts)}"
        viewer_html = ""
        if viewer:
            viewer_html = f"""
<div class="viewer">
  <div class="vbar"><label>스플랫 <select data-viewer="{vid}">{''.join(opts) or '<option disabled>없음</option>'}</select></label>
  <label class="file">로컬 파일 열기 (.spz/.ply) <input type="file" accept=".spz,.ply" data-viewer="{vid}"></label>
  <span class="hint">드래그 = 회전 · 휠 = 확대 · 오른쪽 드래그 = 이동 · 노란 선 = 카메라 경로</span></div>
  <div class="canvas" id="{vid}"></div>
</div>"""
        parts.append(f"""
<section>
  <h2>{html.escape(key)}</h2>
  <p class="meta">{meta}</p>
  <p class="meta">자세 기준: {ref} · 정답 정렬: {al} · 렌더러: {renderer} · LPIPS: {lp} · 보류 프레임 자세 = 이웃 입력 자세 보간, TTPO 끔</p>
  <p class="meta legend">* {REL_NOTE}(강조 제외) · "입력 자세 — 비교 불가" = 자세를 입력으로 준 실행(C-pose), 순위·강조 제외 · 빈 칸 약어: 미측정 / 미구현 / GT없음 / 정렬실패 / 연결대기 / OOM 등(마우스를 올리면 이유)</p>
  <div class="tablewrap"><table><thead><tr><th>방법</th>{th}</tr></thead><tbody>{''.join(trs)}</tbody></table></div>
  <h3>보류 프레임: 실제 사진 대 렌더</h3>
  {''.join(gal) or '<p class="meta">렌더 없음</p>'}
  <h3>3D 보기</h3>
  {viewer_html}
</section>""")
    synthetic = any(r["method"].startswith("SYN-") for r in rows)
    banner = ("<div class='banner'>합성 장면 예시입니다. SYN-* 는 하네스 점검용 가짜 방법이고 실제 모델 결과가 아닙니다. "
              "렌더러가 cpu-zbuffer이면 수치는 gsplat 결과와 비교할 수 없습니다.</div>") if synthetic else ""
    bundle = BUNDLE.read_text(encoding="utf-8").replace("</script", "<\\/script") if viewer else ""
    lic = html.escape(LICENSES.read_text(encoding="utf-8")) if LICENSES.is_file() else ""
    data = json.dumps({str(s["id"]): {"b64": s["b64"], "cams": s["cams"], "center": s["center"]} for s in splats})
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PATCHWORK P0 복원 비교</title>
<style>
:root {{ --bg:#f6f5f2; --ink:#1d1f23; --mut:#6b6f76; --line:#dcdad4; --acc:#1f6f5c; --bad:#b3261e; --card:#fff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:14px/1.5 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); }}
header {{ padding:22px 28px 10px; border-bottom:1px solid var(--line); background:var(--card); }}
header h1 {{ margin:0 0 4px; font-size:20px; letter-spacing:-.01em; }}
header p {{ margin:0; color:var(--mut); }}
.banner {{ margin:14px 28px 0; padding:10px 14px; background:#fff4d6; border:1px solid #ecd28c; border-radius:6px; }}
section {{ margin:18px 28px; padding:18px 20px; background:var(--card); border:1px solid var(--line); border-radius:8px; }}
h2 {{ margin:0 0 4px; font-size:17px; }} h3 {{ margin:18px 0 8px; font-size:14px; color:var(--mut); font-weight:600; }}
.meta {{ margin:2px 0; color:var(--mut); font-size:13px; }} .warn {{ color:var(--bad); }}
.tablewrap {{ overflow-x:auto; margin-top:10px; }}
table {{ border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }}
th, td {{ padding:6px 8px; border-bottom:1px solid var(--line); text-align:right; white-space:nowrap; font-size:13px; }}
thead th {{ color:var(--mut); font-weight:600; font-size:12px; position:sticky; top:0; background:var(--card); }}
th.m {{ text-align:left; font-weight:600; }} th.m span {{ margin-left:6px; color:var(--mut); font-weight:400; font-size:12px; }}
td.best {{ color:var(--acc); font-weight:700; }}
td.na {{ color:var(--mut); font-size:11px; white-space:normal; text-align:center; }} td.rel {{ color:var(--mut); font-style:italic; }}
.legend {{ font-size:12px; }}
td.st {{ text-align:center; font-weight:600; }} td.st-OK {{ color:var(--acc); }} td.st-OOM, td.st-CRASH, td.st-TIMEOUT, td.st-EMPTY {{ color:var(--bad); }}
.flags {{ white-space:normal; max-width:340px; color:var(--bad); font-weight:400; font-size:11px; }}
.strip {{ display:flex; gap:8px; overflow-x:auto; padding-bottom:6px; margin-bottom:6px; }}
figure {{ margin:0; flex:0 0 auto; }} figure img {{ display:block; height:150px; border-radius:4px; border:1px solid var(--line); }}
figcaption {{ font-size:12px; color:var(--mut); margin-top:2px; }}
.viewer .vbar {{ display:flex; flex-wrap:wrap; gap:14px; align-items:center; margin-bottom:8px; font-size:13px; }}
.viewer select {{ font:inherit; padding:3px 6px; max-width:560px; }} .hint {{ color:var(--mut); font-size:12px; }}
.canvas {{ width:100%; height:440px; background:#15181d; border-radius:6px; overflow:hidden; }}
footer {{ margin:10px 28px 30px; color:var(--mut); font-size:12px; }} footer pre {{ white-space:pre-wrap; max-height:120px; overflow:auto; }}
</style></head><body>
<header><h1>PATCHWORK P0 복원 비교</h1>
<p>생성 {now} · 하네스 {HARNESS_VERSION} · 세션 {len(sessions)}개 · 실행 {len(rows)}건 · 표시 길이 {duration or '최장'}초 · 초록 굵은 값 = 열에서 가장 좋은 값</p></header>
{banner}
{''.join(parts)}
<footer>지표 정의: research/protocols/p0_eval.md 5장 · 보류 프레임 규칙 k mod 8 = 4 · 3D 보기: three.js + Spark (MIT)
<details><summary>라이선스</summary><pre>{lic}</pre></details></footer>
<script id="splat-data" type="application/json">{data}</script>
<script type="module">
{bundle}
</script>
<script type="module">
const DATA = JSON.parse(document.getElementById("splat-data").textContent);
const handles = {{}};
function b64bytes(b64) {{ const s = atob(b64); const u = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i); return u; }}
function show(vid, bytes, type, d) {{
  if (!window.PatchworkViewer) return;
  if (handles[vid]) handles[vid].dispose();
  const el = document.getElementById(vid);
  const c = (d && d.center) || [0, 0, 0];
  handles[vid] = window.PatchworkViewer.mount(el, {{ bytes, type, cameras: d && d.cams, center: c,
    start: d && d.cams ? [d.cams[0][0], d.cams[0][1] + 6, d.cams[0][2]] : undefined }});
}}
function boot() {{
  document.querySelectorAll("select[data-viewer]").forEach((sel) => {{
    const go = () => {{ const d = DATA[sel.value]; if (d) show(sel.dataset.viewer, b64bytes(d.b64), "spz", d); }};
    sel.addEventListener("change", go); go();
  }});
  document.querySelectorAll("input[type=file][data-viewer]").forEach((inp) => {{
    inp.addEventListener("change", async () => {{
      const f = inp.files[0]; if (!f) return;
      show(inp.dataset.viewer, new Uint8Array(await f.arrayBuffer()), f.name.toLowerCase().endsWith(".ply") ? "ply" : "spz", null);
    }});
  }});
}}
if (window.PatchworkViewer) boot(); else window.addEventListener("load", boot);
</script>
</body></html>"""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.eval report")
    ap.add_argument("--results", required=True, type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--duration", type=int, default=30, help="which duration to show (default 30 s, else the longest)")
    ap.add_argument("--max-splat-mib", type=float, default=20.0)
    ap.add_argument("--max-gaussians", type=int, default=400_000)
    ap.add_argument("--no-viewer", action="store_true")
    a = ap.parse_args(argv)
    out = build(a.results, a.out or a.results / "report.html", a.duration, a.max_splat_mib, a.max_gaussians, not a.no_viewer)
    print(f"report: {out} ({out.stat().st_size / (1 << 20):.1f} MiB)")
    return 0
