"""All scenes of the latency grid on one page (L-008): ``lat_compare.json``, ``.html`` and ``.md``.

    python -m live.lat_page --lat <folder with <scene>/lat_grid.json> --out <folder> [--scenes <folder with <scene>/scene.json>]

First table: every setting, averaged over the scenes it ran on, against the two targets (server share of the newest frame <= 1.2 s,
trajectory error at most 1.2 x the baseline, mean over the scenes). A setting only meets them if it ran on every scene without a failed
window, with its own speed switches, next to a baseline; otherwise the table says why not. Then where the time goes, every scene, and the inference curve.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path

import numpy as np

from live.breakdown import KO, PARTS
from live.compare_page import CSS, _table, fmt

TARGET_SERVER_S, TARGET_ATE_RATIO = 1.2, 1.2
MEAN = ("server_newest_s", "server_newest_p90_s", "server_all_s", "first_points_newest_s", "first_points_all_s", "first_map_s", "budget_ratio", "lane_load",
        "ate_live_pct", "are_live_deg", "ate_ratio_batch", "ate_ratio_base", "map_p90_pct", "map_within2_pct", "message_kb", "message_points", "preview_jump_pct_scene",
        "accel_warmup_s", "kf_dropped")
PART_COLOURS = {"queue_wait": "#8a8f98", "preprocess": "#c98500", "infer": "#2a78d6", "postprocess": "#7a5cc7", "map": "#eb6834", "other": "#b0a89a", "publish": "#1b9e77"}


def load(lat: Path, scenes: Path | None = None) -> list:
    out = []
    for p in sorted(Path(lat).glob("*/lat_grid.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        meta = {}
        f = Path(scenes or lat) / p.parent.name / "scene.json"
        try:
            meta = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
        except ValueError:
            pass
        out.append({"scene": p.parent.name, "label": meta.get("label") or p.parent.name, "n": meta.get("n", 99), **d})
    return sorted(out, key=lambda x: (x["n"], x["scene"]))


def combine(scenes: list) -> list:
    """One row per setting: means over the scenes; the maximum for GPU memory and p90; targets met or not."""
    names = list(dict.fromkeys(n for s in scenes for n in s["points_asked"]))
    rows = []
    for name in names:
        rs = [r for s in scenes for r in s["rows"] if r["point"] == name]
        ok = [r for r in rs if not r.get("error") and r.get("server_newest_s") is not None]
        asked = sum(name in s["points_asked"] for s in scenes)
        row = {"point": name, "n_scenes": f"{len(ok)}/{asked}", "problems": "; ".join(dict.fromkeys(str(r.get("error") or r.get("accel_dropped"))[:160] for r in rs
                                                                                         if r.get("error") or r.get("accel_dropped"))) or None}
        for k in MEAN:
            v = [r[k] for r in ok if r.get(k) is not None]
            row[k] = float(np.mean(v)) if v else None
        if any(r.get("ate_ratio_base") is None for r in ok):
            row["ate_ratio_base"] = None  # a mean over some of the scenes only would not be comparable
        delay = [r["window_delay_max_s"] for r in ok if r.get("window_delay_max_s") is not None]
        row["window_delay_max_s"] = max(delay) if delay else None
        mem = [r["gpu_mem_peak_gib"] for r in ok if r.get("gpu_mem_peak_gib") is not None]
        row["gpu_mem_peak_gib"] = max(mem) if mem else None
        states = [r.get("keep_up_state") for r in ok]
        row["keep_up_state"] = next((s for s in ("behind", "marginal", "yes") if s in states), None)
        row["failures"] = sum(r.get("failures") or 0 for r in ok)
        row["same_as_base"] = None if not ok or any(r.get("same_as_base") is None for r in ok) else all(r["same_as_base"] for r in ok)
        row["parts_mean_s"] = {k: float(np.mean([(r["parts"].get(k) or {}).get("mean", 0.0) for r in ok])) for k in PARTS} if ok else {}
        row["meets_server"] = row["server_newest_s"] <= TARGET_SERVER_S if ok else None
        row["meets_first_points"] = row["first_points_newest_s"] <= TARGET_SERVER_S if ok else None
        row["meets_ate"] = row["ate_ratio_base"] <= TARGET_ATE_RATIO if row["ate_ratio_base"] is not None else None
        no_base = [r for r in ok if r.get("ate_ratio_base") is None]
        why = [f"장면 {len(ok)}/{asked}만 성공" if len(ok) < asked else None, f"실패한 창 {row['failures']}개" if row["failures"] else None,
               "기준 없음" if no_base or not ok else None, "가속 되돌아감" if any(r.get("accel_dropped") for r in ok) else None,
               "창이 밀림" if row["keep_up_state"] == "behind" and "+drop" not in name else None]  # a queue that grows looks better in a short stream than it is
        why = [w for w in why if w]
        bad_pv = sum(r.get("preview_failed") or 0 for r in ok)
        row["meets_both"] = bool(not why and row["meets_server"] and row["meets_ate"])
        row["meets_first"] = bool(not why and not bad_pv and row["meets_first_points"] and row["meets_ate"])
        why += [f"실패한 미리보기 {bad_pv}개"] if bad_pv else []
        why += ["서버 구간 초과"] if row["meets_server"] is False else []
        why += ["ATE 초과"] if row["meets_ate"] is False else []
        row["not_met_because"] = ", ".join(why) or None
        rows.append(row)
    return rows


YES = {True: "예", False: "아니오", None: "–"}
MAIN = [("point", "설정", "s"), ("both", "목표 둘 다", "s"), ("not_met_because", "만족이 아닌 이유", "s"), ("server_newest_s", "서버 구간, 가장 새 프레임 (s)", "f2"), ("server_newest_p90_s", "같은 값 p90 (s)", "f2"),
        ("first_points_newest_s", "첫 점, 가장 새 프레임 (s)", "f2"), ("server_all_s", "서버 구간, 모든 키프레임 (s)", "f2"), ("first_points_all_s", "첫 점, 모든 키프레임 (s)", "f2"),
        ("budget_ratio", "부하율", "f2"), ("lane_load", "처리기 사용률(미리보기 포함)", "f2"), ("keep_up_state", "입력 따라감", "k"), ("base", "ATE ÷ 기준 설정", "s"),
        ("ate_ratio_batch", "ATE ÷ 배치", "f2"), ("ate_live_pct", "ATE 라이브 (길이 %)", "f3"), ("are_live_deg", "ARE (°)", "f2"), ("map_p90_pct", "지도 일치 p90 (장면 %)", "f2"),
        ("map_within2_pct", "지도 2 % 이내 (%)", "f1"), ("first_map_s", "첫 지도 (s)", "f2"), ("gpu_mem_peak_gib", "GPU 메모리 최대 (GiB)", "f1"), ("message_kb", "갱신 메시지 (KB)", "f0"),
        ("preview_jump_pct_scene", "확정 때 카메라 이동 (장면 %)", "f2"), ("kf_dropped", "버린 키프레임", "f1"), ("window_delay_max_s", "미리보기가 창을 늦춘 최대 (s)", "f2"), ("accel_warmup_s", "추가 워밍업 (s)", "f1"), ("same", "기준과 결과 동일", "s"),
        ("n_scenes", "장면", "s"), ("problems", "문제", "s")]
SCENE = [("point", "설정", "s"), ("server_newest_s", "서버 구간, 가장 새 프레임 (s)", "f2"), ("server_newest_p90_s", "p90 (s)", "f2"), ("first_points_newest_s", "첫 점, 가장 새 (s)", "f2"),
         ("first_points_all_s", "첫 점, 모든 키프레임 (s)", "f2"), ("budget_ratio", "부하율", "f2"), ("keep_up_state", "입력 따라감", "k"), ("ate_live_pct", "ATE 라이브 (길이 %)", "f3"),
         ("ate_batch_pct", "ATE 배치 (길이 %)", "f3"), ("base", "ATE ÷ 기준 설정", "s"), ("ate_ratio_batch", "ATE ÷ 배치", "f2"), ("are_live_deg", "ARE (°)", "f2"),
         ("map_p90_pct", "지도 일치 p90 (장면 %)", "f2"), ("gpu_mem_peak_gib", "GPU 메모리 (GiB)", "f1"), ("n_keyframes", "키프레임", "d"), ("n_updates", "갱신", "d"), ("previews", "미리보기", "d"), ("error", "오류", "s")]
CURVE = [("accel", "가속", "s"), ("n", "장수", "d"), ("wall_s", "호출 전체 (s)", "f3"), ("infer_s", "추론 (s)", "f3"), ("forward_s", "그중 신경망 (s)", "f3"), ("mask_s", "가장자리 마스크 (s)", "f3"),
         ("preprocess_s", "전처리 (s)", "f3"), ("postprocess_s", "후처리 (s)", "f3"), ("first_call_s", "첫 호출 (s)", "f2"), ("gpu_mem_peak_gib", "GPU 메모리 (GiB)", "f1"), ("accel_dropped", "꺼진 가속", "s"), ("error", "오류", "s")]


def _base(r: dict) -> dict:
    """"No baseline" is a finding, not an empty cell."""
    v = r.get("ate_ratio_base")
    return {**r, "base": f"{v:.2f}" if v is not None else None if r.get("error") else "기준 없음"}


def _show(rows: list) -> list:
    return [_base({**r, "both": YES[r["meets_both"]], "same": YES[r["same_as_base"]]}) for r in rows]


def bars_html(rows: list) -> str:
    """Mean seconds of every part, one bar per setting, on one scale; means add up, medians do not."""
    e = html.escape
    keys = [k for k in PART_COLOURS]
    top = max([sum(r["parts_mean_s"].get(k, 0.0) for k in keys) for r in rows if r["parts_mean_s"]] + [TARGET_SERVER_S]) or 1.0
    legend = " ".join(f"<span><i style='background:{c}'></i>{KO[k]}</span>" for k, c in PART_COLOURS.items())
    out = [f"<div class='leg'>{legend}<span><i class='goal'></i>목표 {TARGET_SERVER_S} s</span></div><div class='bars'>"]
    for r in rows:
        if not r["parts_mean_s"]:
            continue
        v = r["parts_mean_s"]
        seg = "".join(f"<b style='width:{100 * v[k] / top:.2f}%;background:{PART_COLOURS[k]}' title='{KO[k]} {v[k]:.2f} s'></b>" for k in keys if v.get(k))
        out.append(f"<div class='bl'>{e(r['point'])}</div><div class='bt'>{seg}<u style='left:{100 * TARGET_SERVER_S / top:.2f}%'></u></div><div class='bv'>{sum(v[k] for k in keys):.2f} s</div>")
    return "".join(out) + "</div>"


MORE_CSS = """.leg{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:.85rem;margin:.4em 0}.leg i{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.leg i.goal{width:0;border-left:2px dashed currentColor;border-radius:0}.bars{display:grid;grid-template-columns:max-content 1fr max-content;gap:6px 10px;align-items:center;font-size:.85rem}
.bt{position:relative;display:flex;height:20px}.bt b{display:block;height:100%;border-right:1px solid #fafaf8;box-sizing:border-box}.bt u{position:absolute;top:-3px;bottom:-3px;border-left:2px dashed currentColor}
@media (max-width:600px){.bars{grid-template-columns:1fr max-content}.bl{grid-column:1/-1;margin-bottom:-4px}}"""

NOTES = """<h2>읽는 법</h2><ul class='note'>
<li><b>서버 구간, 가장 새 프레임</b>: 창을 채운 마지막 키프레임이 서버에 온 때부터 확정된 점을 담은 갱신 메시지가 만들어질 때까지(대기열 + 전처리 + 추론 + 후처리 + 정렬·지도 + 기록 + 내보내기). 폰 시험의 server 값과 같은 구간이다. 폰이 앞의 것을 그리기를 기다리는 시간은 재생에 없다.</li>
<li><b>첫 점</b>: 미리보기든 확정이든 그 프레임의 점이 처음 나가는 때까지. 미리보기가 없으면 서버 구간과 같다. 잠정 점은 다음 창이 끝나면 확정된 점으로 바뀐다.</li>
<li><b>모든 키프레임</b>: 창이 찰 때까지 기다린 시간이 들어간다.</li>
<li><b>ATE ÷ 기준 설정</b>: 첫 번째 설정과 둘 다 지도에 넣은 키프레임에서 비교한 궤적 오차의 비. 목표는 장면 평균 1.2 이하. 표의 장면 평균은 비의 평균이다. 첫 번째 설정이 실패했거나 창을 잃었으면 "기준 없음"이고 목표도 판정하지 않는다.</li>
<li><b>만족이 아닌 이유</b>: 장면이나 창이 하나라도 실패했거나, 이름에 적힌 가속이 오류로 꺼졌으면 수치가 좋아도 만족으로 치지 않는다.</li>
<li><b>부하율</b>이 1을 넘으면 wait 정책에서는 줄이 계속 길어진다. 짧은 스트림에서 잰 지연은 긴 촬영에서 더 나빠진다. drop은 키프레임을 버려서 따라가므로 부하율이 1을 넘어도 밀리지 않는다.</li>
<li>설정마다 한 번씩 돌렸다. 작은 차이는 효과로 읽지 않는다. 막대는 평균이라 표의 중앙값과 조금 다르다.</li>
<li><b>설정 이름</b>: 창:보폭. fast = 프레임 재사용 + 가장자리 마스크 GPU 계산 + 헤드 직접 실행, safe = 프레임 재사용 + 마스크 병렬 계산(결과가 같아야 한다), pvK = K장 미리보기, 이름에 가속이 없으면 가속 없이 돌린 것이다. drop = 늦으면 최신으로 건너뛰기, compact/capN = 메시지 형식/점 수 상한.</li></ul>"""


def build_html(scenes: list, rows: list) -> str:
    e = html.escape
    syn = any(str(s["method"]).startswith("SYN-") for s in scenes)
    parts = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>PATCHWORK-LIVE 지연 비교</title>"
             f"<style>{CSS}{MORE_CSS}</style></head><body><main><h1>PATCHWORK-LIVE 지연 비교</h1>"]
    if syn:
        parts.append("<p class='warn'><b>예시(합성)</b>: CPU 합성 장면과 가짜 방법(SYN-PTS)의 값이다. 실제 모델·GPU 값이 아니다."
                     + (" 창 호출 시간은 정해 둔 모형 값이다." if any(s.get("modelled_s") for s in scenes) else "") + "</p>")
    if not rows:
        return "".join(parts) + "<p class='bad'>결과가 없다. 로그는 logs/ 폴더.</p></main></body></html>"
    good = [r for r in rows if r["meets_both"]]
    base = scenes[0]["baseline"]
    say = (f"목표를 둘 다 만족한 설정 {len(good)}개: {e(', '.join(r['point'] for r in sorted(good, key=lambda r: r['server_newest_s'])))}." if good else "확정된 점 기준으로 목표를 둘 다 만족한 설정이 없다.")
    fp = [r["point"] for r in rows if r["meets_first"] and not r["meets_both"] and r["previews_on"]]
    if fp:
        say += f" 잠정 점까지 치면 만족: {e(', '.join(fp))}."
    parts.append(f"<p><b>{say}</b> 목표: 가장 새 프레임의 서버 구간 중앙값 {TARGET_SERVER_S} s 이하, 궤적 오차가 기준({e(base)})의 {TARGET_ATE_RATIO}배 이하(장면 평균). "
                 f"입력: 장면 {len(scenes)}개, 키프레임 간격 {fmt(scenes[0].get('kf_interval_s'), 'f1')} s.</p>")
    miss = [f"{s['label']}: {', '.join(s['not_started'])}" for s in scenes if s.get("not_started")]
    if miss:
        parts.append(f"<p class='bad'>시간이 모자라 시작하지 않은 설정: {e('; '.join(miss))}</p>")
    parts += ["<h2>서버 구간이 어디에 쓰이나 (가장 새 프레임, 평균)</h2>", bars_html(rows), "<h2>설정별 (장면 평균)</h2>", _table(MAIN, _show(rows))]
    for s in scenes:
        parts += [f"<h2>장면: {e(s['label'])}</h2>", _table(SCENE, [_base(r) for r in s["rows"]])]
        sp = [{"point": r["point"], **{k: (r["infer_split"][k] or {}).get("median") for k in ("forward", "mask", "rest")}} for r in s["rows"] if r.get("infer_split")]
        if sp:
            parts += ["<h3>추론 단계 안 (중앙값, s)</h3>", _table([("point", "설정", "s"), ("forward", "신경망", "f3"), ("mask", "가장자리 마스크(옮긴 경우)", "f3"), ("rest", "나머지(업로드, 모델 쪽 후처리)", "f3")], sp)]
    curve = [(s, s["curve"]) for s in scenes if s.get("curve")]
    for s, c in curve:
        parts += [f"<h2>입력 장수와 추론 시간 ({e(s['label'])})</h2>", _table(CURVE, [{**r, "accel": r["accel"] or "없음(기본)"} for r in c])]
    return "".join(parts) + NOTES + "</main></body></html>"


def build_md(scenes: list, rows: list) -> str:
    line = lambda cols, r: "| " + " | ".join(fmt(r.get(k), kind).replace("|", "/") for k, _, kind in cols) + " |"  # noqa: E731
    out = ["# PATCHWORK-LIVE 지연 비교", "", f"목표: 가장 새 프레임의 서버 구간 중앙값 {TARGET_SERVER_S} s 이하, ATE가 기준 설정의 {TARGET_ATE_RATIO}배 이하(장면 평균).", ""]
    if any(str(s["method"]).startswith("SYN-") for s in scenes):
        out += ["**예시(합성)**: 실제 모델·GPU 값이 아니다.", ""]
    head = lambda cols: ["| " + " | ".join(h for _, h, _ in cols) + " |", "|" + "---|" * len(cols)]  # noqa: E731
    out += ["## 설정별 (장면 평균)", "", *head(MAIN), *[line(MAIN, r) for r in _show(rows)], "", "## 서버 구간 분해 (가장 새 프레임, 평균, s)", ""]
    pc = [("point", "설정", "s")] + [(k, KO[k], "f2") for k in PART_COLOURS]
    out += [*head(pc), *[line(pc, {"point": r["point"], **r["parts_mean_s"]}) for r in rows]]
    for s in scenes:
        out += ["", f"## 장면: {s['label']}", "", *head(SCENE), *[line(SCENE, _base(r)) for r in s["rows"]]]
        if s.get("curve"):
            out += ["", "입력 장수와 추론 시간", "", *head(CURVE), *[line(CURVE, {**r, "accel": r["accel"] or "없음(기본)"}) for r in s["curve"]]]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.lat_page")
    ap.add_argument("--lat", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--scenes", type=Path)
    a = ap.parse_args(argv)
    scenes = load(a.lat, a.scenes)
    rows = combine(scenes)
    for r in rows:
        r["previews_on"] = "+pv" in r["point"]
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "lat_compare.json").write_text(json.dumps({"schema": "live-lat-compare/0.1", "targets": {"server_newest_s": TARGET_SERVER_S, "ate_ratio_base": TARGET_ATE_RATIO},
                                                        "settings": rows, "scenes": scenes}, indent=1, ensure_ascii=False), encoding="utf-8")
    (a.out / "lat_compare.html").write_text(build_html(scenes, rows), encoding="utf-8")
    (a.out / "lat_compare.md").write_text(build_md(scenes, rows), encoding="utf-8")
    print(f"[lat] {len(scenes)} scenes, {len(rows)} settings -> {a.out}/lat_compare.html; both targets met by: {', '.join(r['point'] for r in rows if r['meets_both']) or 'none'}")
    return 0 if rows else 3


if __name__ == "__main__":
    sys.exit(main())
