"""Summary of several live runs: ``live_summary.md``, ``live_summary.csv`` and a one-page ``live_compare.html``.

    python -m live.compare_page --runs <folder with one sub-folder per run (live_run.json)> --out <folder> \
        [--order main,preview,precise,nowarm,drop30] [--main main] [--title ...]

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

COLUMNS = [  # key, Korean header, formatter
    ("run", "실행", "s"), ("preset", "프리셋", "s"), ("warm_start", "첫 창(키프레임)", "s"), ("drop", "프레임 탈락", "pct0"),
    ("late_policy", "늦은 프레임", "s"), ("status", "창 성공/전체", "s"), ("keyframes", "키프레임", "d"), ("updates", "지도 갱신", "d"),
    ("first_map_s", "첫 지도 (s)", "f2"), ("latency_median_s", "지연 중앙 (s)", "f2"), ("latency_p90_s", "지연 p90 (s)", "f2"),
    ("infer_first_s", "첫 창 추론 (s)", "f2"), ("infer_median_s", "이후 창 추론 중앙 (s)", "f2"), ("budget_ratio", "부하율", "f2"),
    ("keeps_up", "입력 따라감", "b"), ("ate_live_pct", "ATE 라이브 (%)", "f2"), ("ate_batch_pct", "ATE 배치 (%)", "f2"),
    ("ate_ratio", "ATE 라이브/배치", "f2"), ("are_live_deg", "ARE 라이브 (°)", "f2"), ("are_batch_deg", "ARE 배치 (°)", "f2"),
    ("map_median_pct", "지도 일치 중앙 (장면 %)", "f2"), ("map_within2_pct", "지도 2% 이내 (%)", "f1"), ("n_points", "지도 점", "d"),
    ("gpu_mem_gib", "GPU 메모리 (GiB)", "f1"), ("load_s", "모델 적재 (s)", "f1"), ("warmup_s", "워밍업 (s)", "f2"),
    ("kf_dropped", "버린 키프레임", "d"), ("frames_dropped_late", "버린 늦은 프레임", "d"),
]


def _g(d, *path):
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def row_of(name: str, r: dict) -> dict:
    m = r.get("metrics") or {}
    tm = m.get("timing") or {}
    tr = m.get("trajectory") or {}
    mg = (m.get("map_agreement") or {}).get("filtered") or {}
    ok = sum(1 for w in r.get("windows", []) if w.get("status") == "OK")
    res = r.get("resident") or {}
    return {
        "run": name, "method": _g(r, "method", "code"), "runner": _g(r, "method", "runner"), "preset": _g(r, "settings", "preset"),
        "warm_start": _g(r, "settings", "window", "warm_start") or "끔", "drop": _g(r, "session", "drop"),
        "late_policy": _g(r, "settings", "window", "late_policy") or "wait",
        "status": f"{ok}/{len(r.get('windows', []))}", "keyframes": _g(r, "keyframes", "n_keyframes"),
        "updates": _g(r, "telemetry", "n_updates"), "first_map_s": tm.get("first_map_s"),
        "latency_median_s": tm.get("latency_median_s"), "latency_p90_s": tm.get("latency_p90_s"),
        "infer_first_s": _g(tm, "infer_per_window_s", "first"), "infer_median_s": _g(tm, "infer_per_window_s", "median_after_first"),
        "budget_ratio": tm.get("budget_ratio"), "keeps_up": tm.get("keeps_up"),
        "ate_live_pct": _g(tr, "live", "ate_pct"), "ate_batch_pct": _g(tr, "batch", "ate_pct"),
        "ate_ratio": _g(r, "realtime_loss", "ate_ratio_live_over_batch"),
        "are_live_deg": _g(tr, "live", "are_deg"), "are_batch_deg": _g(tr, "batch", "are_deg"),
        "map_median_pct": mg.get("live_to_batch_median_pct"), "map_within2_pct": mg.get("live_within_2pct"),
        "n_points": _g(r, "map", "n_points"), "gpu_mem_gib": tm.get("gpu_mem_peak_gib") or res.get("gpu_mem_peak_gib"),
        "load_s": res.get("load_s"), "warmup_s": res.get("warmup_s"),
        "kf_dropped": _g(r, "late", "n_keyframes_dropped"), "frames_dropped_late": _g(r, "late", "n_frames_dropped_late"),
        "reference_poses": tr.get("reference_poses"), "failures": r.get("failures"),
        "timeline": (Path(name) / "timeline.html").as_posix(),
    }


def fmt(v, kind: str) -> str:
    if v is None or v == "":
        return "–"
    if kind == "b":
        return "예" if v else "아니오"
    if kind == "d":
        return f"{int(v):,}"
    if kind == "pct0":
        return f"{100 * float(v):.0f} %"
    if kind.startswith("f"):
        return f"{float(v):.{int(kind[1:])}f}"
    return str(v)


def collect(runs: Path, order: Optional[list] = None) -> tuple[list, dict]:
    found = {p.parent.name: p for p in sorted(Path(runs).glob("*/live_run.json"))}
    names = [n for n in (order or []) if n in found] + [n for n in sorted(found) if n not in (order or [])]
    rows, missing = [], [n for n in (order or []) if n not in found]
    for n in names:
        try:
            rows.append(row_of(n, json.loads(found[n].read_text(encoding="utf-8"))))
        except Exception as exc:  # noqa: BLE001 - one broken JSON must not hide the others
            rows.append({"run": n, "status": f"읽기 실패: {exc}"})
    return rows, {"missing": missing}


def write_md_csv(rows: list, out: Path, info: dict) -> None:
    keys = [c[0] for c in COLUMNS] + ["method", "runner", "reference_poses", "failures"]
    with open(out / "live_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in keys})
    lines = ["# PATCHWORK-LIVE 실행 요약", ""]
    if info.get("missing"):
        lines += [f"결과가 없는 실행(실패 또는 건너뜀): {', '.join(info['missing'])}", ""]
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
h1{font-size:1.35rem;margin:.2em 0}h2{font-size:1.1rem;margin:1.4em 0 .4em}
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


def build_html(rows: list, info: dict, main: str, title: str, probe: Optional[dict] = None, synthetic_note: Optional[str] = None) -> str:
    e = html.escape
    mrow = next((r for r in rows if r.get("run") == main), rows[0] if rows else {})
    syn = any(str(r.get("method", "")).startswith("SYN-") for r in rows)
    parts = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>", f"<h1>{e(title)}</h1>"]
    if syn or synthetic_note:
        parts.append(f"<p class='warn'><b>예시(합성)</b> — {e(synthetic_note or '이 페이지의 수치는 CPU 합성 장면과 가짜 방법(SYN-PTS)으로 만든 것이다. 실제 모델·GPU 값이 아니다.')}</p>")
    if info.get("missing"):
        parts.append(f"<p class='bad'>결과가 없는 실행(실패 또는 건너뜀): {e(', '.join(info['missing']))}. 로그는 logs/ 폴더.</p>")
    if probe is not None and not probe.get("ok"):
        parts.append(f"<p class='bad'>사전 점검(probe) 실패: {e(str(probe.get('problems') or probe.get('error')))}</p>")
    if mrow:
        cards = [("첫 지도", fmt(mrow.get("first_map_s"), "f2") + " s"), ("지연 중앙", fmt(mrow.get("latency_median_s"), "f2") + " s"),
                 ("지연 p90", fmt(mrow.get("latency_p90_s"), "f2") + " s"), ("창당 추론", fmt(mrow.get("infer_median_s"), "f2") + " s"),
                 ("ATE 라이브/배치", f"{fmt(mrow.get('ate_live_pct'), 'f2')} / {fmt(mrow.get('ate_batch_pct'), 'f2')} %"),
                 ("입력 따라감", fmt(mrow.get("keeps_up"), "b"))]
        link = f"<a href='{e(mrow.get('timeline', ''))}'>주 실행 타임라인 열기</a>"
        parts.append(f"<h2>주 실행: {e(str(mrow.get('run')))} · {e(str(mrow.get('method')))} ({e(str(mrow.get('runner')))})</h2>"
                     "<div class='cards'>" + "".join(f"<div class='card'>{e(k)}<b>{e(v)}</b></div>" for k, v in cards) + f"</div><p>{link}</p>")
    parts.append("<h2>실행별 핵심 수치</h2><div class='wrap'><table><thead><tr>" + "".join(f"<th>{e(h)}</th>" for _, h, _ in COLUMNS) + "</tr></thead><tbody>")
    for r in rows:
        cells = []
        for k, _, kind in COLUMNS:
            v = fmt(r.get(k), kind)
            if k == "run":
                v = f"<a href='{e(r.get('timeline', ''))}'>{e(v)}</a>"
            else:
                v = e(v)
            cells.append(f"<td>{v}</td>")
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</tbody></table></div>")
    parts.append("""<h2>읽는 법</h2><ul class='note'>
<li><b>첫 지도</b>: 첫 프레임을 받은 때부터 첫 지도가 나올 때까지(가상 시계 = 재생 일정 + 이 기계에서 잰 계산 시간, 처리기 1개). 모델 적재·워밍업은 스트림 전에 끝난 것으로 보고 넣지 않았다(별도 열).</li>
<li><b>지연</b>: 창의 마지막 키프레임이 도착한 때부터 지도 갱신이 끝날 때까지.</li>
<li><b>부하율</b>: 갱신 1회 계산 시간 중앙값 ÷ (보폭 × 키프레임 촬영 간격). 1보다 작으면 평균적으로 입력(2 fps)을 따라간다.</li>
<li><b>ATE·ARE</b>: 키프레임 자세를 세션의 기준 자세(DL3DV 제공)에 Sim3로 맞춘 뒤의 위치 오차(궤적 범위 대비 %)와 회전 오차. 라이브와 같은 키프레임을 한 번에 넣은 배치를 나란히 둔다.</li>
<li><b>지도 일치</b>: 라이브 지도를 배치 지도에 맞춘 뒤 최근접 거리 중앙값(장면 크기 = 배치의 카메라–점 거리 중앙값 대비 %)과 2 % 안 비율. <b>정확도가 아니다</b>: DL3DV에는 기하 정답(라이다 등)이 없어서 배치와 얼마나 같은지만 본다.</li>
<li>모든 시간은 이 실행이 돈 기계의 측정값이고, 실행마다 조금씩 달라진다.</li></ul>""")
    parts.append("</main></body></html>")
    return "\n".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.compare_page")
    ap.add_argument("--runs", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--order", default="main,preview,precise,nowarm,drop30")
    ap.add_argument("--main", default="main")
    ap.add_argument("--title", default="PATCHWORK-LIVE 실행 비교")
    ap.add_argument("--synthetic-note", help="banner text (example pages made with stand-ins)")
    a = ap.parse_args(argv)
    order = [x for x in a.order.split(",") if x]
    rows, info = collect(a.runs, order)
    a.out.mkdir(parents=True, exist_ok=True)
    write_md_csv(rows, a.out, info)
    pj = a.runs / "probe.json"
    probe = json.loads(pj.read_text(encoding="utf-8")) if pj.is_file() else None
    (a.out / "live_compare.html").write_text(build_html(rows, info, a.main, a.title, probe, a.synthetic_note), encoding="utf-8")
    print(f"[live] summary of {len(rows)} runs -> {a.out}/live_compare.html (missing: {info['missing'] or 'none'})")
    return 0 if (rows or probe is not None) else 3  # a page that only says "the probe failed" is still worth uploading


if __name__ == "__main__":
    sys.exit(main())
