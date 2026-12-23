"""Summary of several live runs: ``live_summary.md``, ``live_summary.csv`` and a one-page ``live_compare.html``.

    python -m live.compare_page --runs <folder> --out <folder> [--order main,preview,...] [--main main] [--title ...]

``--runs`` holds one sub-folder per run (``<run>/live_run.json``) or, L-003, one sub-folder per scene with the runs below
(``<scene>/<run>/live_run.json``; optional ``<scene>/scene.json`` = {"label", "hash", "runs": [expected names]}), and
optionally ``grid/grid.json`` (``live.grid``). The page shows one section per scene, then the grid.

The page is Korean, self-contained (no CDN, no script), readable on a phone; it links the main run's timeline
(``<main>/timeline.html``, relative). Runs whose method is a CPU stand-in (SYN-*) are marked as such.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import sys
from pathlib import Path
from typing import Optional

from live.breakdown import KO, PARTS

COLUMNS = [  # key, Korean header, formatter
    ("scene", "장면", "s"), ("run", "실행", "s"), ("window", "창/보폭", "s"), ("kf_interval_s", "키프레임 간격 (s)", "f2"), ("update_wait_s", "점이 붙기까지 최대 (s)", "f1"), ("input_px", "입력 긴 변 (px)", "s"), ("align", "정렬", "s"), ("preset", "프리셋", "s"), ("warm_start", "첫 창(키프레임)", "s"), ("drop", "프레임 탈락", "pct0"),
    ("late_policy", "늦은 프레임", "s"), ("status", "창 성공/전체", "s"), ("keyframes", "키프레임", "d"), ("updates", "지도 갱신", "d"),
    ("first_map_s", "첫 지도 (s)", "f2"), ("latency_median_s", "지연 중앙 (s)", "f2"), ("latency_p90_s", "지연 p90 (s)", "f2"),
    ("infer_first_s", "첫 창 추론 (s)", "f2"), ("infer_median_s", "이후 창 추론 중앙 (s)", "f2"), ("budget_ratio", "부하율", "f2"),
    ("keep_up_state", "입력 따라감", "k"), ("ate_live_pct", "ATE 라이브 (길이 %)", "f3"), ("ate_batch_pct", "ATE 배치 (길이 %)", "f3"),
    ("ate_spread_live_pct", "ATE 라이브 (폭 %, L-002 정의)", "f2"), ("ate_spread_batch_pct", "ATE 배치 (폭 %, L-002 정의)", "f2"),
    ("ate_ratio", "ATE 라이브/배치", "f2"), ("are_live_deg", "ARE 라이브 (°)", "f2"), ("are_batch_deg", "ARE 배치 (°)", "f2"),
    ("map_median_pct", "지도 일치 중앙 (장면 %)", "f2"), ("map_p90_pct", "지도 일치 p90 (장면 %)", "f2"),
    ("map_p99_pct", "지도 일치 p99 (장면 %)", "f2"), ("map_within2_pct", "지도 2% 이내 (%)", "f1"), ("n_points", "지도 점", "d"),
    ("gpu_mem_gib", "GPU 메모리 (GiB)", "f1"), ("load_s", "모델 적재 (s)", "f1"), ("warmup_s", "워밍업 (s)", "f2"),
    ("anchors", "닻(옛 키프레임)", "s"), ("t2_latency_s", "구간 T2 지연 중앙 (s)", "f1"), ("t2_t1_delay_max_s", "정제로 늘어난 T1 지연 최대 (s)", "f2"),
    ("t2_asked", "T1+T2 요구량 ÷ 스트림", "f2"), ("t2_heldout_db", "정제본 보류 PSNR (dB)", "f1"),
    ("kf_dropped", "버린 키프레임", "d"), ("frames_dropped_late", "버린 늦은 프레임", "d"),
    ("server_newest_s", "서버 구간, 가장 새 프레임 (s)", "f2"), ("first_points_s", "첫 점, 가장 새 프레임 (s)", "f2"), ("accel", "추론 가속", "s"), ("previews", "미리보기", "d"),
]
CORE = ("run", "window", "input_px", "kf_interval_s", "update_wait_s", "first_map_s", "latency_median_s", "budget_ratio", "keep_up_state", "ate_live_pct", "ate_batch_pct",
        "ate_ratio", "are_live_deg", "map_p90_pct", "n_points", "anchors", "t2_latency_s", "t2_t1_delay_max_s", "t2_heldout_db")
KEEP_UP_KO = {"yes": "예", "marginal": "한계", "behind": "아니오"}


PART_COLS = [("run", "실행", "s"), ("server_newest_s", "서버 구간", "f2"), *[(f"part_{k}", KO[k], "f2") for k in PARTS if k not in ("fill_wait", "send_wait")],
             ("split_forward", "추론 중 신경망", "f2"), ("split_mask", "추론 중 가장자리 마스크", "f2"), ("split_rest", "추론 중 나머지", "f2"), ("message_points", "보낸 점", "d"), ("message_kb", "메시지 (KB)", "f0")]


def _g(d, *path):
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _t2_cols(t: dict) -> dict:
    lat = sorted(s["t2_latency_s"] for s in t.get("segments", []) if s.get("t2_latency_s") is not None)
    ref = next((w for w in t.get("whole", []) if w["source"] == "live" and w["what"] == "refined"), {})
    return {"t2_latency_s": lat[len(lat) // 2] if lat else None, "t2_t1_delay_max_s": _g(t, "t1_delay", "max_s"), "t2_asked": _g(t, "load", "asked_total"),
            "t2_heldout_db": _g(ref, "heldout", "psnr_db")}


def row_of(name: str, r: dict, scene: str = "") -> dict:
    m = r.get("metrics") or {}
    tm = m.get("timing") or {}
    tr = m.get("trajectory") or {}
    mg = (m.get("map_agreement") or {}).get("filtered") or {}
    ok = sum(1 for w in r.get("windows", []) if w.get("status") == "OK")
    res = r.get("resident") or {}
    w = _g(r, "settings", "window") or {}
    hw = next((x["model_input"].get("model_hw") for x in r.get("windows", []) if x.get("model_input")), None)
    side = w.get("input_long_side")
    need, lat = tm.get("time_budget_per_update_s"), tm.get("latency_median_s")
    return {
        "kf_interval_s": tm.get("keyframe_interval_median_s"), "update_wait_s": need + lat if need and lat else None,
        "scene": scene, "run": name, "window": f"{w.get('window')}/{w.get('stride')}", "align": _g(r, "settings", "map", "align"),
        "input_px": str(max(hw)) if hw else (f"{side} (요청)" if side else "기본"), "diagnosis": r.get("diagnosis"), "method": _g(r, "method", "code"), "runner": _g(r, "method", "runner"), "preset": _g(r, "settings", "preset"),
        "warm_start": _g(r, "settings", "window", "warm_start") or "끔", "drop": _g(r, "session", "drop"),
        "late_policy": _g(r, "settings", "window", "late_policy") or "wait",
        "status": f"{ok}/{len(r.get('windows', []))}", "keyframes": _g(r, "keyframes", "n_keyframes"),
        "updates": _g(r, "telemetry", "n_updates"), "first_map_s": tm.get("first_map_s"),
        "latency_median_s": tm.get("latency_median_s"), "latency_p90_s": tm.get("latency_p90_s"),
        "infer_first_s": _g(tm, "infer_per_window_s", "first"), "infer_median_s": _g(tm, "infer_per_window_s", "median_after_first"),
        "budget_ratio": tm.get("budget_ratio"), "keep_up_state": tm.get("keep_up_state"), "keeps_up_legacy": tm.get("keeps_up"),
        "ate_live_pct": _g(tr, "live", "ate_pct"), "ate_batch_pct": _g(tr, "batch", "ate_pct"),
        "ate_spread_live_pct": _g(tr, "live", "ate_spread_pct"), "ate_spread_batch_pct": _g(tr, "batch", "ate_spread_pct"),
        "ate_ratio": _g(r, "realtime_loss", "ate_ratio_live_over_batch"),
        "are_live_deg": _g(tr, "live", "are_deg"), "are_batch_deg": _g(tr, "batch", "are_deg"),
        "map_median_pct": mg.get("live_to_batch_median_pct"), "map_p90_pct": mg.get("live_to_batch_p90_pct"), "map_p99_pct": mg.get("live_to_batch_p99_pct"), "map_within2_pct": mg.get("live_within_2pct"),
        "n_points": _g(r, "map", "n_points"), "gpu_mem_gib": tm.get("gpu_mem_peak_gib") or res.get("gpu_mem_peak_gib"),
        "load_s": res.get("load_s"), "warmup_s": res.get("warmup_s"),
        "anchors": w.get("anchors") or "끔", **_t2_cols(r.get("t2_segments") or {}),
        "kf_dropped": _g(r, "late", "n_keyframes_dropped"), "frames_dropped_late": _g(r, "late", "n_frames_dropped_late"),
        "server_newest_s": _g(r, "server_breakdown", "newest_frame", "server", "median"), "first_points_s": _g(r, "server_breakdown", "first_points", "newest_frame", "median"),
        "accel": (w.get("accel") or "끔") + (" (되돌아감: " + ", ".join(d) + ")" if (d := _g(r, "accel", "dropped")) else ""), "previews": len(r.get("previews") or []),
        **{f"part_{k}": _g(r, "server_breakdown", "newest_frame", k, "median") for k in PARTS}, **{f"split_{k}": _g(r, "server_breakdown", "infer_split", k, "median") for k in ("forward", "mask", "rest")},
        "message_kb": (_g(r, "server_breakdown", "message", "bytes", "median") or 0) / 1000 or None, "message_points": _g(r, "server_breakdown", "message", "points", "median"),
        "reference_poses": tr.get("reference_poses"), "failures": r.get("failures"),
        "timeline": (Path(scene) / name / "timeline.html").as_posix(),
    }


def fmt(v, kind: str) -> str:
    if v is None or v == "":
        return "–"
    if kind == "k":
        return KEEP_UP_KO.get(v, str(v))
    if kind == "d":
        return f"{int(v):,}"
    if kind == "pct0":
        return f"{100 * float(v):.0f} %"
    if kind.startswith("f"):
        return f"{float(v):.{int(kind[1:])}f}"
    return str(v)


def collect(runs: Path, order: Optional[list] = None, scene: str = "") -> tuple[list, dict]:
    found = {p.parent.name: p for p in sorted(Path(runs).glob("*/live_run.json"))}
    names = [n for n in (order or []) if n in found] + [n for n in sorted(found) if n not in (order or [])]
    rows, missing = [], [n for n in (order or []) if n not in found]
    for n in names:
        try:
            rows.append(row_of(n, json.loads(found[n].read_text(encoding="utf-8")), scene))
            tj = found[n].with_name("t2.json")
            rows[-1]["t2"] = json.loads(tj.read_text(encoding="utf-8")) if tj.is_file() else None
            sj = found[n].with_name("t2_segments.json")
            rows[-1]["t2seg"] = json.loads(sj.read_text(encoding="utf-8")) if sj.is_file() else None
            rows[-1]["t2_picture"] = str(tj.with_name("t2_compare.png")) if tj.with_name("t2_compare.png").is_file() else None
            rows[-1]["has_timeline"] = found[n].with_name("timeline.html").is_file()
        except Exception as exc:  # noqa: BLE001 - one broken JSON must not hide the others
            rows.append({"scene": scene, "run": n, "status": f"읽기 실패: {exc}"})
    return rows, {"missing": missing}


def collect_scenes(runs: Path, order: Optional[list] = None) -> list:
    """[{scene, label, rows, missing}]; a flat folder of runs is one scene with an empty name."""
    runs = Path(runs)
    dirs = sorted({p.parent.parent for p in runs.glob("*/*/live_run.json")} | {p.parent for p in runs.glob("*/scene.json")})
    dirs = [d for d in dirs if d.name != "grid"]
    if not dirs:
        rows, info = collect(runs, order)
        return [{"scene": "", "label": "", "rows": rows, "missing": info["missing"]}]
    out = []
    for d in dirs:
        f = d / "scene.json"
        try:
            meta = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
        except ValueError:  # a broken label file must not lose the page
            meta = {}
        rows, info = collect(d, meta.get("runs") or order, d.name)
        out.append({"scene": d.name, "label": meta.get("label") or d.name, "rows": rows, "missing": info["missing"], "n": meta.get("n", 99)})
    return sorted(out, key=lambda x: (x["n"], x["scene"]))


def write_md_csv(rows: list, out: Path, info: dict) -> None:
    keys = [c[0] for c in COLUMNS] + ["method", "runner", "reference_poses", "failures", "keeps_up_legacy"]
    with open(out / "live_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in keys})
    lines = ["# PATCHWORK-LIVE 실행 요약", ""]
    if info.get("missing"):
        lines += [f"결과가 없는 실행(실패 또는 건너뜀): {', '.join(info['missing'])}", ""]
    lines += ["ATE % = 위치 오차 RMSE ÷ 기준 궤적 길이(하네스 pose_metrics와 같은 정의). L-002까지의 live 수치는 기준 분포 폭으로 나눈 값(폭 %)이다.", ""]
    lines.append("| " + " | ".join(h for _, h, _ in COLUMNS) + " |")
    lines.append("|" + "---|" * len(COLUMNS))
    for r in rows:
        lines.append("| " + " | ".join(fmt(r.get(k), kind) for k, _, kind in COLUMNS) + " |")
    lines += ["", "부하율 = 갱신 1회 계산 시간 중앙값 ÷ (보폭 × 키프레임 촬영 간격 중앙값). 1보다 작으면 평균적으로 입력을 따라간다.",
              "지도 일치 = 라이브 지도와 같은 키프레임을 한 번에 처리한 배치 지도의 최근접 거리(장면 크기 대비 %). 정확도가 아니다(기하 정답 없음)."]
    (out / "live_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


CSS = """
body{font-family:-apple-system,"Apple SD Gothic Neo","Noto Sans KR",sans-serif;margin:0;background:#fafaf8;color:#1d1d1b;line-height:1.5}
main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:1.35rem;margin:.2em 0}h2{font-size:1.15rem;margin:1.8em 0 .4em;padding-top:.6em;border-top:1px solid #ccc}h3{font-size:1rem;margin:1.2em 0 .4em}
summary{cursor:pointer;margin:.8em 0 .4em}
.note{color:#555;font-size:.92rem}.warn{background:#fff4d6;border:1px solid #e6c46a;padding:8px 12px;border-radius:6px}
.bad{background:#fde8e8;border:1px solid #e0a0a0;padding:8px 12px;border-radius:6px}
.wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;border:1px solid #ddd;border-radius:6px;background:#fff}
table{border-collapse:collapse;font-size:.85rem;white-space:nowrap}th,td{padding:6px 9px;border-bottom:1px solid #eee;text-align:right}
th{background:#f1f1ec;position:sticky;top:0;text-align:center}td:first-child,th:first-child{position:sticky;left:0;background:#fff;text-align:left}
th:first-child{background:#f1f1ec}a{color:#1a5fb4}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}
.card{background:#fff;border:1px solid #ddd;border-radius:6px;padding:8px 10px}.card b{display:block;font-size:1.25rem}
@media (prefers-color-scheme:dark){body{background:#151514;color:#e8e8e4}.wrap,.card,td:first-child{background:#1f1f1d}
th,th:first-child{background:#2a2a27}td,th{border-color:#333}.note{color:#aaa}a{color:#8ab4f8}.warn{background:#3a3220;border-color:#6b5a2a}
.bad{background:#3a2020;border-color:#6b2a2a}}
"""


def _table(cols: list, rows: list, link: bool = False) -> str:
    """cols = [(key, header, kind)]; the ``run`` cell links its timeline when there is one."""
    e = html.escape
    out = ["<div class='wrap'><table><thead><tr>" + "".join(f"<th>{e(h)}</th>" for _, h, _ in cols) + "</tr></thead><tbody>"]
    for r in rows:
        cells = []
        for k, _, kind in cols:
            v = e(fmt(r.get(k), kind))
            if k == "run" and link and r.get("has_timeline"):
                v = f"<a href='{e(r.get('timeline', ''))}'>{v}</a>"
            cells.append(f"<td>{v}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    return "".join(out) + "</tbody></table></div>"


ALIGN_KO = {"centres": "카메라 중심만", "centres+depth": "중심 + 깊이 비", "points": "같은 화소의 점", "pose": "중심 축척과 깊이 비의 평균", "auto": "오차가 작은 축척 자동 선택",
            "ref_scale": "이 실행의 방식, 축척만 기준값", "ref_rotation": "이 실행의 방식, 회전만 기준값"}


def _diagnosis_html(d: dict) -> str:
    e = html.escape
    if d.get("error"):
        return f"<p class='bad'>진단 실패: {e(str(d['error']))}</p>"
    ls = d.get("loss_split") or {}
    he = d.get("harness_equivalent") or {}
    rows = [{"k": "라이브(실제 결과)", "v": _g(d, "live", "ate_pct"), "t": "연쇄 정렬 + 작은 창"},
            {"k": "오라클 정렬", "v": _g(d, "oracle", "ate_pct"), "t": "창마다 기준 자세에 직접 맞춤(창 사이 연쇄 오차 없음)"},
            {"k": "배치", "v": _g(d, "batch", "ate_pct"), "t": "같은 키프레임을 한 번에"},
            {"k": "배치, 오라클과 같은 구간별 정렬", "v": _g(d, "batch_piecewise", "ate_pct"), "t": "오라클과 공정하게 비교하는 값"},
            {"k": "하네스와 같은 입력", "v": _g(he, "trajectory", "ate_pct"),
             "t": f"하네스 분할의 입력 {he.get('n_input', '–')}장, 래퍼 기본 해상도, 한 번에"}]
    parts = ["<h3>라이브 오차 분해</h3>", _table([("k", "경우", "s"), ("v", "ATE (길이 %)", "f3"), ("t", "뜻", "s")], rows),
             f"<p class='note'>연쇄 정렬 손실(라이브 − 오라클) <b>{fmt(ls.get('chain_alignment_pp'), 'f3')} %p</b>, 작은 창의 모델 손실"
             f"(오라클 − 같은 구간별 정렬의 배치) <b>{fmt(ls.get('small_window_same_partition_pp'), 'f3')} %p</b>. "
             "오라클은 창마다 기준에 맞추는 자유도가 있어 배치보다 작을 수 있다.</p>"]
    rep = [{"k": ALIGN_KO.get(k, k) + (" (이 실행)" if v.get("is_run_mode") else ""), "v": v.get("ate_pct"), "a": v.get("are_deg"),
            "n": _g(v, "points", "median_pairs"), "s": v.get("skipped") or ""} for k, v in (d.get("align_replay") or {}).items()]
    parts += ["<h3>정렬 방식 비교 (같은 창 결과를 다시 이어 붙임, 모델 재호출 없음)</h3>",
              _table([("k", "정렬 방식", "s"), ("v", "ATE (길이 %)", "f3"), ("a", "ARE (°)", "f2"), ("n", "점 쌍 중앙", "d"), ("s", "비고", "s")], rep)]
    if d.get("windows"):
        parts += ["<details><summary>창별 오차 (표류가 쌓이는 곳)</summary>",
                  _table([("index", "창", "d"), ("n_frames", "프레임", "d"), ("n_shared", "겹침", "d"), ("own_ate_pct_session_path", "창 자체 ATE (길이 %)", "f3"),
                          ("own_are_deg", "창 자체 ARE (°)", "f2"), ("map_scale_vs_ref", "지도 축척/기준", "f3"), ("scale_ratio_to_prev", "축척 비(이전 창)", "f3"),
                          ("rotation_change_deg", "회전 변화 (°)", "f2"), ("align_rmse_centres_pct_scene", "정렬 잔차 (장면 %)", "f2"),
                          ("new_frames_error_pct_session_path", "새 프레임 오차 (길이 %)", "f3")], d["windows"]), "</details>"]
    return "".join(parts)


T2_COLS = [("name", "경우", "s"), ("lat", "T2 지연 (s)", "f1"), ("opt", "그중 최적화 (s)", "f1"), ("n", "가우시안", "d"), ("hp", "보류 PSNR (dB)", "f2"),
           ("hs", "보류 SSIM", "f3"), ("hl", "보류 LPIPS", "f3"), ("ip", "입력 PSNR (dB)", "f2"), ("is", "입력 SSIM", "f3"), ("il", "입력 LPIPS", "f3"),
           ("mem", "GPU 메모리 (GiB)", "f1"), ("error", "오류", "s")]


def _picture_uri(path: Optional[str], max_w: int = 1500) -> Optional[str]:
    """The picture as an embedded JPEG: the page is passed around as one file."""
    if not path:
        return None
    import base64
    import io

    from PIL import Image

    im = Image.open(path).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _segments_html(run: str, d: dict) -> str:
    e = html.escape
    st, dl, ld = d.get("settings") or {}, d.get("t1_delay") or {}, d.get("load") or {}
    parts = [f"<h3>스트림 도중의 구간 정제: {e(run)}</h3>"]
    if d.get("stub"):
        parts.append("<p class='warn'><b>스텁</b>: 정제를 하지 않았고 정제 시간은 정해 둔 모형 값이다. 화질도 시간도 의미가 없다.</p>")
    if d.get("error"):
        parts.append(f"<p class='bad'>채점 실패: {e(str(d['error']))}</p>")
    by = {(r["source"], r["segment"], r["what"]): r for r in d.get("rows", [])}
    pq = lambda src, i, what, k="heldout": _g(by.get((src, i, what)) or {}, k, "psnr_db")  # noqa: E731
    rows = [{"i": s["index"] + 1, "n": f"{len(s['new_ids'])}+{len(s['overlap_ids'])}", "c": s["closed_v"], "r": s["ready_v"], "l": s["t2_latency_s"], "w": s["work_s"],
             "p": s["longest_piece_s"], "g": s.get("n_gaussians"), "a": pq("live", s["index"], "points"), "b": pq("live", s["index"], "refined"),
             "o": pq("live", s["index"], "refined", "heldout_own_sim3"), "f": pq("offline", s["index"], "refined"), "error": s.get("error")} for s in d.get("segments", [])]
    parts.append(_table([("i", "구간", "d"), ("n", "키프레임+겹침", "s"), ("c", "닫힘 (s)", "f1"), ("r", "정제본 준비 (s)", "f1"), ("l", "T2 지연 (s)", "f1"), ("w", "그중 정제 작업 (s)", "f1"),
                         ("p", "가장 긴 조각 (s)", "f2"), ("g", "가우시안", "d"), ("a", "점, 보류 PSNR (dB)", "f1"), ("b", "정제, 보류 PSNR (dB)", "f1"),
                         ("o", "정제, 구간만 맞춤 (dB)", "f1"), ("f", "오프라인 정제 (dB)", "f1"), ("error", "오류", "s")], rows))
    k = ld.get("keep_up") or {}
    parts.append(f"<p class='note'>{st.get('steps')}스텝, {('창 사이에 ' + str(st.get('chunk')) + '스텝씩') if st.get('chunk') else '중간에 멈추지 않음'}. 정제 때문에 늘어난 T1 지연: 중앙 {fmt(dl.get('median_s'), 'f2')} s, "
                 f"최대 {fmt(dl.get('max_s'), 'f2')} s. 요구량 ÷ 스트림 시간: T1 {fmt(ld.get('asked_t1'), 'f2')} + T2 {fmt(ld.get('asked_t2'), 'f2')}. "
                 f"끝없는 스트림에서 밀리지 않으려면 구간이 키프레임 {fmt(k.get('keyframes_needed_per_segment'), 'f1')}장 이상이어야 한다(이 실행의 시간으로 계산).</p>")
    src = {"live": "라이브", "offline": "오프라인"}
    if d.get("seams"):
        parts.append(_table([("n", "이웃한 구간의 경계", "s"), ("a", "두 정제본 사이 PSNR (dB)", "f1"), ("b", "앞 구간과 사진", "f1"), ("c", "뒤 구간과 사진", "f1")],
                            [{"n": f"{src[s['source']]} {s['segments'][0] + 1}–{s['segments'][1] + 1}", "a": s["psnr_between_db"], "b": s["psnr_first_vs_photo_db"], "c": s["psnr_second_vs_photo_db"]} for s in d["seams"]]))
    return "".join(parts)


def _t2_html(d: dict, picture: Optional[str]) -> str:
    e = html.escape
    src = {"live": "라이브", "offline": "오프라인"}
    rows = []
    for r in d.get("rows", []):
        n = int(r.get("steps") or 0)
        rows.append({"name": f"{src.get(r.get('source'), r.get('source'))} " + (f"정제 {n}스텝" if n else "점 지도(정제 전)"), "lat": r.get("t2_latency_s"),
                     "opt": r.get("optimise_s"), "n": r.get("n_gaussians"), "mem": r.get("gpu_mem_peak_gib"), "error": r.get("error"),
                     **{a + b: _g(r, k, m) for a, k in (("h", "heldout"), ("i", "input")) for b, m in (("p", "psnr_db"), ("s", "ssim"), ("l", "lpips_alex"))}})
    parts = ["<h3>T2: 스트림이 끝난 뒤 짧은 스플랫 정제</h3>"]
    if d.get("stub"):
        parts.append("<p class='warn'><b>스텁</b>: 정제를 하지 않았다(CPU). 처음 점을 그대로 그린 값이라 화질도 시간도 의미가 없다. 표와 그림의 모양만 보인다.</p>")
    parts += [_table(T2_COLS, rows),
              f"<p class='note'>T2 지연 = 스트림 끝 → 마지막 지도 갱신 → 점 넘겨주기 → 최적화 → 정제본. 정제기를 처음 켜는 시간({fmt(d.get('prewarm_s'), 'f1')} s)과 "
              "프로세스 시작은 뺐다. 오프라인은 같은 프레임을 한 번에 추론하고 같은 스텝을 돌린 값이다. 정제는 스트림과 동시에 돌리지 않았다(같은 GPU). "
              f"보류 = 스트림에 넣지 않은 프레임 {len(d.get('held_out') or [])}장, 입력 = 학습에 쓴 키프레임 중 {len(d.get('input_views_scored') or [])}장.</p>"]
    uri = _picture_uri(picture)
    if uri:
        kind = "스트림에 넣지 않은 프레임" if _g(d, "picture", "kind") == "held-out" else "입력 프레임"
        parts.append(f"<p>왼쪽부터 실제 사진, 라이브 점(T1), T2 정제. {kind} {e(', '.join(map(str, _g(d, 'picture', 'frames') or [])))}번.</p>"
                     f"<div class='wrap'><img src='{uri}' alt='실제 사진, 라이브 점, T2 정제 비교' style='width:100%;min-width:700px;display:block'></div>")
    return "".join(parts)


GRID_COLS = [("window", "창", "d"), ("stride", "보폭", "d"), ("input_long_side", "입력 긴 변", "d"), ("latency_median_s", "지연 중앙 (s)", "f2"),
             ("budget_ratio", "부하율", "f2"), ("keep_up_state", "입력 따라감", "k"), ("infer_median_s", "창당 추론 (s)", "f2"),
             ("ate_live_pct", "ATE 라이브 (길이 %)", "f3"), ("ate_batch_pct", "ATE 배치 (길이 %)", "f3"), ("are_live_deg", "ARE (°)", "f2"),
             ("map_p90_pct", "지도 일치 p90 (장면 %)", "f2"), ("gpu_mem_peak_gib", "GPU 메모리 (GiB)", "f1"), ("error", "오류", "s")]


def build_html(scenes: list, main: str, title: str, probe: Optional[dict] = None, synthetic_note: Optional[str] = None,
               grid: Optional[dict] = None) -> str:
    e = html.escape
    syn = any(str(r.get("method", "")).startswith("SYN-") for sc in scenes for r in sc["rows"])
    parts = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>", f"<h1>{e(title)}</h1>"]
    if syn or synthetic_note:
        parts.append(f"<p class='warn'><b>예시(합성)</b> — {e(synthetic_note or '이 페이지의 수치는 CPU 합성 장면과 가짜 방법(SYN-PTS)으로 만든 것이다. 실제 모델·GPU 값이 아니다.')}</p>")
    if probe is not None and not probe.get("ok"):
        parts.append(f"<p class='bad'>사전 점검(probe) 실패: {e(str(probe.get('problems') or probe.get('error')))}</p>")
    core = [c for k in CORE for c in COLUMNS if c[0] == k]
    for sc in scenes:
        rows = sc["rows"]
        if sc["label"]:
            parts.append(f"<h2>장면: {e(sc['label'])}</h2>")
        if sc["missing"]:
            parts.append(f"<p class='bad'>결과가 없는 실행(실패 또는 건너뜀): {e(', '.join(sc['missing']))}. 로그는 logs/ 폴더.</p>")
        mrow = next((r for r in rows if r.get("run") == main), rows[0] if rows else None)
        if not mrow:
            continue
        cards = [("첫 지도", fmt(mrow.get("first_map_s"), "f2") + " s"), ("지연 중앙", fmt(mrow.get("latency_median_s"), "f2") + " s"),
                 ("부하율", fmt(mrow.get("budget_ratio"), "f2")), ("입력 따라감", fmt(mrow.get("keep_up_state"), "k")),
                 ("ATE 라이브/배치", f"{fmt(mrow.get('ate_live_pct'), 'f2')} / {fmt(mrow.get('ate_batch_pct'), 'f2')} %"),
                 ("창당 추론", fmt(mrow.get("infer_median_s"), "f2") + " s")]
        link = f"<p><a href='{e(mrow['timeline'])}'>주 실행 타임라인 열기</a></p>" if mrow.get("has_timeline") else ""
        parts.append(f"<h3>주 실행: {e(str(mrow.get('run')))} · {e(str(mrow.get('method')))} ({e(str(mrow.get('runner')))})</h3>"
                     "<div class='cards'>" + "".join(f"<div class='card'>{e(k)}<b>{e(v)}</b></div>" for k, v in cards) + f"</div>{link}")
        parts += ["<h3>실행별 핵심 수치</h3>", _table(core, rows, link=True), "<details><summary>전체 수치</summary>",
                  _table([c for c in COLUMNS if c[0] != "scene"], rows, link=True), "</details>"]
        if any(r.get("server_newest_s") is not None for r in rows):
            parts += ["<h3>서버 구간 분해 (가장 새 프레임, 중앙값, s)</h3>", _table(PART_COLS, rows)]
        parts += [_segments_html(str(r["run"]), r["t2seg"]) for r in rows if r.get("t2seg")]
        parts += [_t2_html(r["t2"], r.get("t2_picture")) for r in rows if r.get("t2")]
        parts += [f"<h3>진단: {e(str(r['run']))} (창 {e(str(r['window']))})</h3>" + _diagnosis_html(r["diagnosis"]) for r in rows if r.get("diagnosis")]
    if grid and grid.get("rows"):
        parts += [f"<h2>설정 격자 (장면 {e(str(grid.get('session_id')))}, {e(str(grid.get('preset')))})</h2>",
                  "<p class='note'>창 길이 × 보폭 × 입력 해상도. 모델은 한 번만 적재하고 같은 키프레임을 다시 흘렸다.</p>", _table(GRID_COLS, grid["rows"])]
    parts.append("""<h2>읽는 법</h2><ul class='note'>
<li><b>첫 지도</b>: 첫 프레임을 받은 때부터 첫 지도가 나올 때까지(가상 시계 = 재생 일정 + 이 기계에서 잰 계산 시간, 처리기 1개). 모델 적재·워밍업은 넣지 않았다(별도 열).</li>
<li><b>지연</b>: 창의 마지막 키프레임이 도착한 때부터 지도 갱신이 끝날 때까지.</li>
<li><b>점이 붙기까지 최대</b>: 보폭 × 키프레임 간격 + 지연 중앙. 갱신 직후에 찍힌 프레임이 다음 갱신에 실릴 때까지의 시간이다(줄 서지 않을 때). 지연은 가장 새로운 프레임만 본 값이라 이보다 짧다.</li>
<li>t2 실행은 평가용 프레임을 스트림에서 뺐으므로 다른 실행과 키프레임이 다르다.</li>
<li><b>부하율</b>: 갱신 1회 계산 시간 중앙값 ÷ (보폭 × 키프레임 촬영 간격). <b>입력 따라감</b>: 0.9 미만이고 한 번도 갱신 예산보다 오래 줄 서지 않으면 예, 0.9~1.0이거나 줄이 길었으면 한계, 1.0 초과면 아니오. 스트림 끝의 자투리 창은 판정에서 뺀다.</li>
<li><b>ATE</b>: 키프레임 자세를 기준 자세(DL3DV 제공)에 Sim3로 맞춘 뒤 위치 오차 RMSE ÷ <b>기준 궤적 길이</b>. P0 하네스와 같은 함수다. L-002의 수치는 분포 폭으로 나눈 값이라 여기 값보다 크다("폭 %" 열이 예전 정의).</li>
<li><b>ARE</b>: 회전 오차. 배치 = 라이브와 같은 키프레임을 한 번에 넣은 것.</li>
<li><b>지도 일치</b>: 라이브 지도를 배치 지도에 맞춘 뒤 최근접 거리(장면 크기 = 배치의 카메라–점 거리 중앙값 대비 %). <b>정확도가 아니다</b>(DL3DV에는 기하 정답이 없다). 중앙값과 2 % 안 비율은 부분적·작은 어긋남에 둔하고 중앙값의 바닥은 복셀 크기의 절반 안팎이다. 2 % 안 비율의 1~2 %p 차이는 차이로 읽지 않는다. 일부만 어긋난 지도는 p90·p99에서 먼저 드러난다.</li>
<li><b>서버 구간</b>: 지연 + 기록(커버리지, 페이지용 스냅숏) + 갱신 메시지 만들기. 폰 시험의 server 값과 같은 범위다. 스트림 끝의 마지막 호출은 뺐다.</li>
<li>모든 시간은 이 실행이 돈 기계의 측정값이고, 실행마다 조금씩 달라진다.</li></ul>""")
    parts.append("</main></body></html>")
    return "\n".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.compare_page")
    ap.add_argument("--runs", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--order", default="main,seg,anchor,seg10,seg600,seg10x600,balseg")
    ap.add_argument("--main", default="main")
    ap.add_argument("--title", default="PATCHWORK-LIVE 실행 비교")
    ap.add_argument("--synthetic-note", help="banner text (example pages made with stand-ins)")
    a = ap.parse_args(argv)
    order = [x for x in a.order.split(",") if x]
    scenes = collect_scenes(a.runs, order)
    rows = [r for sc in scenes for r in sc["rows"]]
    info = {"missing": [f"{sc['scene']}/{n}" if sc["scene"] else n for sc in scenes for n in sc["missing"]]}
    a.out.mkdir(parents=True, exist_ok=True)
    write_md_csv(rows, a.out, info)
    pj = a.runs / "probe.json"
    probe = json.loads(pj.read_text(encoding="utf-8")) if pj.is_file() else None
    gj = a.runs / "grid" / "grid.json"
    grid = json.loads(gj.read_text(encoding="utf-8")) if gj.is_file() else None
    (a.out / "live_compare.html").write_text(build_html(scenes, a.main, a.title, probe, a.synthetic_note, grid), encoding="utf-8")
    print(f"[live] summary of {len(rows)} runs -> {a.out}/live_compare.html (missing: {info['missing'] or 'none'})")
    return 0 if (rows or grid or probe is not None) else 3  # a page that only says "the probe failed" is still worth uploading


if __name__ == "__main__":
    sys.exit(main())
