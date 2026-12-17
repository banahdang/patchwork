"""T-017: one-page comparison of direct fusion (FF-*), A = X-REF sweep (FF + short gsplat, exploratory) and B = FF-AS.

    python -m tools.open_data.compare_page --results <eval_reports> --out compare.html [--duration 30] [--report3d report_3d.html]

* compare.html: per session one table (held-out PSNR / SSIM / LPIPS, input-view PSNR, optimisation loop time and ms per
  step, Gaussians before/after, pose change against the source model, ATE) and one held-out frame per run. Small: no splats.
* report_3d.html (optional): the standard report page (recon/eval/report) for a few runs only, so the embedded splats
  stay small: every direct-fusion run, FF-AS, and per X-REF source the run with the best held-out PSNR.

X-REF is an exploratory configuration: p0_eval B1 (3,000 steps) is not changed by it; the page says so.
"""

from __future__ import annotations

import argparse
import html
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from recon.eval.results import collect, get

TARGET_LOOP_S = 60.0  # "tens of seconds" budget for the optimisation loop (T-017)

COLS = [  # (label, key, format)
    ("상태", "status", "s"),
    # T-019: 1차 = ref_sim3 배치(기준 자세를 입력 프레임 Sim3로 옮김), 보조 = interp(이웃 중간값). 옛 결과(스키마 1.0)는 1차가 interp
    ("보류 배치(1차)", "appearance.heldout_pose_primary", "s"),
    ("1차 PSNR dB", "appearance.psnr_db", ".2f"),
    ("1차 SSIM", "appearance.ssim", ".3f"),
    ("1차 LPIPS", "appearance.lpips_alex", ".3f"),
    ("1차 구멍 %", "appearance.hole_pct", ".1f"),
    ("보조 interp PSNR dB", "appearance.interp_psnr_db", ".2f"),
    ("보조 interp LPIPS", "appearance.interp_lpips_alex", ".3f"),
    ("ΔPSNR 1차 (원천 대비)", "_dpsnr", "+.2f"),
    ("입력뷰 PSNR dB", "sanity.input_view_psnr_db", ".2f"),
    ("시간 합 s (추론+최적화)", "_time_total", ".1f"),
    ("이 실행 처리 s", "timing_s.total_warm", ".1f"),
    ("루프 s", "refine.loop_s", ".1f"),
    ("ms/스텝", "refine.ms_per_step", ".1f"),
    ("가우시안 (시작)", "refine.n_gaussians_init", ",d"),
    ("가우시안 (끝)", "size.n_gaussians", ",d"),
    ("자세 변화 회전 RMS °", "refine.pose_delta_rot_rms_deg", ".3f"),
    ("자세 변화 이동 RMS %", "_dtrans_pct", ".3f"),
    ("ATE %", "pose.ate_pct", ".3f"),
    ("1차 상태", "appearance.heldout_pose_status", "s"),
    # T-018 (diagnostic, only with HELDOUT_POSE): same Gaussians from other held-out poses
    ("진단: 기준자세 PSNR", "appearance.heldout_pose_diag.ref_sim3.psnr_db", ".2f"),
    ("진단: 기준자세 LPIPS", "appearance.heldout_pose_diag.ref_sim3.lpips_alex", ".3f"),
    ("진단: TTPO PSNR", "appearance.heldout_pose_diag.ttpo.psnr_db", ".2f"),
    ("진단: 2D정합 상한", "appearance.heldout_pose_diag.interp_reg2d_psnr_db", ".2f"),
    ("진단: 보간 어긋남 px", "appearance.heldout_pose_diag.pose_shift_px_median", ".1f"),
    ("진단: 판정", "appearance.heldout_pose_diag.verdict", "s"),
]


def _fmt(v, f: str) -> str:
    if v is None or v == "":
        return "–"
    if f == "s":
        return html.escape(str(v))
    try:
        return format(int(v) if f.endswith("d") else float(v), f)
    except (TypeError, ValueError):
        return html.escape(str(v))


def group(r: dict) -> tuple:
    """Sort key: direct fusion first, then X-REF by source / init / steps, then FF-AS, then anything else."""
    m = r.get("method", "")
    if m == "X-REF":
        rf = r.get("refine") or {}
        return (1, rf.get("from") or "", rf.get("init") or "", int(rf.get("steps") or 0))
    if m == "FF-AS":
        return (2, m, "", 0)
    if m.startswith("FF-"):
        return (0, m, r.get("config", ""), 0)
    return (3, m, r.get("config", ""), 0)


def label(r: dict) -> str:
    m = r.get("method", "")
    if m == "X-REF":
        return f"A · X-REF {r.get('config')}"
    if m == "FF-AS":
        return "B · FF-AS (AnySplat)"
    if m.startswith("FF-"):
        return f"직접 융합 · {m}"
    return f"{m} {r.get('config', '')}"


def derived(rows: list[dict]) -> None:
    """_dpsnr = X-REF primary held-out PSNR minus its source's direct-fusion PSNR (same session, duration); _dtrans_pct;
    _time_total = inference + optimisation: an X-REF run adds its source's processing time (T-019), other runs = their own."""
    src = {(r["session_id"], r["duration_s"], r["method"]): get(r, "appearance.psnr_db") for r in rows
           if r.get("method", "").startswith("FF-") and r.get("config") == "C-img"}
    src_t = {(r["session_id"], r["duration_s"], r["method"]): get(r, "timing_s.total_warm") for r in rows
             if r.get("method", "").startswith("FF-") and r.get("config") == "C-img"}
    for r in rows:
        r["_dpsnr"] = None
        r["_dtrans_pct"] = None
        own = get(r, "timing_s.total_warm")
        r["_time_total"] = own if isinstance(own, (int, float)) else None
        if r.get("method") != "X-REF":
            continue
        key = (r["session_id"], r["duration_s"], (r.get("refine") or {}).get("from"))
        st = src_t.get(key)
        r["_time_total"] = (own + st) if isinstance(own, (int, float)) and isinstance(st, (int, float)) else None
        base = src.get(key)
        mine = get(r, "appearance.psnr_db")
        if isinstance(base, (int, float)) and isinstance(mine, (int, float)):
            r["_dpsnr"] = mine - base
        t = get(r, "refine.pose_delta_trans_rms_rel")
        if isinstance(t, (int, float)):
            r["_dtrans_pct"] = 100.0 * t


def thumb(results: Path, r: dict, fid: int) -> Optional[str]:
    from recon.eval.report.build import img_b64

    p = results / r["region"] / r["session_id"] / f"{r['method']}_{r['config']}_{r['duration_s']}s" / "renders" / f"{fid:06d}_render.png"
    return img_b64(p, 300, 80) if p.is_file() else None


def build(results: Path, out: Path, duration: int = 30) -> Path:
    from recon.eval.report.build import img_b64

    rows = collect(results)
    derived(rows)
    sessions: dict[str, list[dict]] = {}
    for r in rows:
        sessions.setdefault(f"{r['region']}/{r['session_id']}", []).append(r)
    parts = []
    for key, rs in sorted(sessions.items()):
        durs = sorted({r["duration_s"] for r in rs})
        dsel = duration if duration in durs else max(durs)
        sel = sorted([r for r in rs if r["duration_s"] == dsel], key=group)
        th = "".join(f"<th>{html.escape(c[0])}</th>" for c in COLS)
        trs = []
        for r in sel:
            tds = []
            for _, k, f in COLS:
                v = r.get(k) if k.startswith("_") else get(r, k)
                cls = ""
                if k == "refine.loop_s" and isinstance(v, (int, float)):
                    cls = " class='ok'" if v <= TARGET_LOOP_S else " class='warn'"
                tds.append(f"<td{cls}>{_fmt(v, f)}</td>")
            err = r.get("error") or ""
            note = f"<div class='err'>{html.escape(str(err)[:200])}</div>" if err and r.get("status") != "OK" else ""
            trs.append(f"<tr><th>{html.escape(label(r))}{note}</th>{''.join(tds)}</tr>")
        ok = [r for r in sel if r.get("status") == "OK"]
        gal = ""
        if ok:
            rd = results / key / f"{ok[0]['method']}_{ok[0]['config']}_{dsel}s" / "renders"
            fids = sorted(int(p.name.split("_")[0]) for p in rd.glob("*_gt.png"))
            if fids:
                fid = fids[len(fids) // 2]
                cells = [f"<figure><img src='{img_b64(rd / f'{fid:06d}_gt.png', 300, 80)}'><figcaption>실제 사진 #{fid}</figcaption></figure>"]
                for r in ok:
                    t = thumb(results, r, fid)
                    if t:
                        cells.append(f"<figure><img src='{t}'><figcaption>{html.escape(label(r))}</figcaption></figure>")
                gal = f"<div class='strip'>{''.join(cells)}</div>"
        hp = ""
        for r in ok:
            pics = (get(r, "appearance.heldout_pose_diag.pictures") or [])
            run = results / key / f"{r['method']}_{r['config']}_{dsel}s"
            cells = [f"<figure><img src='{img_b64(run / pth, 1280, 80)}'><figcaption>{html.escape(label(r))} · {html.escape(pth)}</figcaption></figure>"
                     for pth in pics if (run / pth).is_file()]
            if cells:
                hp += f"<div class='strip'>{''.join(cells)}</div>"
        if hp:
            gal += ("<h3>T-018 보류 자세 진단: 실제 | 보간 | 기준자세 Sim3 | TTPO</h3>"
                    "<p class='note'>진단용. 채점 값은 표의 '보류 배치(1차)' 열의 배치로 계산한다(T-019 기본 ref_sim3).</p>" + hp)
        fps = next((r.get("extraction_fps") for r in sel if r.get("extraction_fps")), None)
        fps_txt = f" · 추출 {float(fps):.2f} fps" if isinstance(fps, (int, float)) else ""
        parts.append(f"<section><h2>{html.escape(key)} · {dsel}초{fps_txt}</h2><div class='wrap'><table><thead><tr><th>실행</th>{th}</tr></thead>"
                     f"<tbody>{''.join(trs)}</tbody></table></div><h3>보류 프레임 하나: 실제 대 렌더</h3>{gal or '<p>렌더 없음</p>'}</section>")
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>T-017 비교: 직접 융합 · A(짧은 최적화) · B(AnySplat)</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 20px; color:#222; }} table {{ border-collapse: collapse; font-size: 13px; }}
th, td {{ border: 1px solid #ccc; padding: 3px 6px; text-align: right; white-space: nowrap; }} tbody th {{ text-align: left; }}
.wrap {{ overflow-x: auto; }} .ok {{ background:#e6f4ea; }} .warn {{ background:#fdecea; }} .err {{ color:#a00; font-weight:normal; font-size:11px; white-space:normal; max-width:420px; }}
.strip {{ display:flex; flex-wrap:wrap; gap:6px; }} figure {{ margin:0; }} figcaption {{ font-size:11px; color:#555; max-width:300px; }}
.note {{ background:#fff8e1; padding:8px 12px; border-left:4px solid #f0b400; font-size:13px; }}
</style></head><body>
<h1>T-017/T-019 비교: 직접 융합 · A(피드포워드 + 짧은 gsplat 최적화) · B(AnySplat)</h1>
<p class="note"><b>보류 프레임 지표(T-019)</b>: 1차 = <b>ref_sim3</b> 배치(기준 자세를 입력 프레임만으로 맞춘 Sim3로 각 모델 좌표계에 옮겨 보류 카메라를 놓음). 보조 = interp(이웃 입력 프레임 자세의 중간값, 옛 1차).
1차 값이 비어 있으면 '1차 상태' 열의 이유(SIM3_DEGENERATE, HELDOUT_REF_MISSING 등)를 보라; 그 실행의 값은 프로토콜의 실패 처리로 정한다.
시간 합 = 추론 + 최적화: X-REF는 원천 모델의 처리 시간과 자기 처리 시간의 합, 나머지는 자기 처리 시간.</p>
<p class="note">A(X-REF)는 <b>탐색용 구성</b>이다. 프로토콜 p0_eval의 B1(3,000스텝) 정의는 바뀌지 않았고, X-REF 결과는 방법 코드가 달라 분석(research/analysis)에 섞이지 않는다.
구성 이름 = 원천-R스텝-초기화. fused = 원천의 직접 융합 v1 가우시안, lowop = 프레임별 점(병합 없음, 불투명도 0.3, 가지치기 강화).
루프 s = 최적화 루프만의 벽시계(CUDA 동기화 포함, 평가·저장 없음); 초록 = 목표 {TARGET_LOOP_S:.0f} 초 이하. 총 처리 s = 이미지 읽기·초기화·루프·내보내기 합.
ΔPSNR = 같은 원천의 직접 융합 대비. FF-AS는 가운데 448×448만 입력으로 보므로 보류 프레임 좌우가 구멍으로 남는다(구멍 % 참고). 자세 변화 = 원천 자세 대비 최적화 후 카메라 회전·중심 이동 RMS(이동은 장면 크기 대비 %).</p>
{''.join(parts) or '<p>결과 없음</p>'}
</body></html>"""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def pick_3d(rows: list[dict], duration: int) -> list[dict]:
    """Runs whose splats go into report_3d.html: direct fusion, FF-AS, and the best X-REF (primary held-out PSNR) per source."""
    ok = [r for r in rows if r.get("status") == "OK" and r["duration_s"] == duration]
    keep = [r for r in ok if r["method"].startswith("FF-")]
    best: dict = {}
    for r in ok:
        if r["method"] != "X-REF":
            continue
        k = (r["session_id"], (r.get("refine") or {}).get("from"))
        v = get(r, "appearance.psnr_db")
        if isinstance(v, (int, float)) and (k not in best or v > get(best[k], "appearance.psnr_db")):
            best[k] = r
    return keep + list(best.values())


def build_3d(results: Path, out: Path, duration: int = 30) -> Path:
    """Standard report page over a temporary results root that holds only the picked runs (links, nothing copied)."""
    from recon.eval.report.build import build as build_report

    rows = collect(results)
    picked = pick_3d(rows, duration)
    tmp = Path(tempfile.mkdtemp(prefix="cmp3d_"))
    try:
        for r in picked:
            sdir = results / r["region"] / r["session_id"]
            d = tmp / r["region"] / r["session_id"]
            d.mkdir(parents=True, exist_ok=True)
            if (sdir / "session.json").is_file() and not (d / "session.json").exists():
                os.symlink(sdir / "session.json", d / "session.json")
            name = f"{r['method']}_{r['config']}_{r['duration_s']}s"
            os.symlink(sdir / f"{name}.json", d / f"{name}.json")
            if (sdir / name).is_dir():
                os.symlink(sdir / name, d / name)
        return build_report(tmp, out, duration, 20.0, 300_000, True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.compare_page")
    ap.add_argument("--results", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--duration", type=int, default=30)
    ap.add_argument("--report3d", type=Path, help="also write the standard report for the picked runs (with the 3D viewer)")
    a = ap.parse_args(argv)
    p = build(a.results, a.out, a.duration)
    print(f"compare: {p} ({p.stat().st_size / 2**20:.1f} MiB)")
    if a.report3d:
        try:
            q = build_3d(a.results, a.report3d, a.duration)
            print(f"report_3d: {q} ({q.stat().st_size / 2**20:.1f} MiB)")
        except Exception as exc:  # noqa: BLE001 - the 3D page is optional; compare.html is already written
            print(f"report_3d skipped: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
