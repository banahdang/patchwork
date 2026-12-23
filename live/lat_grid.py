"""Latency grid (L-008): one scene, many settings, one model load -> server share in parts, trajectory error against the first setting.

    python -m live.lat_grid --session <folder> --method FF-MA --device cuda --out <folder> --points 10:5,10:5+fast,8:4+fast+pv4,... \
        [--kf-interval 0.5] [--curve 3,4,6,8,10] [--deadline-s 840]

A point is ``window:stride[:long_side]`` and switches joined with ``+``:

* speed switches of the wrapper (``recon.eval.methods.accel``): fast, safe, prep, mask_threads, mask_gpu, direct, fp16, channels_last, compile
* ``pvK`` / ``pvK.A``: quick preview with K frames, A of them (default 2) from the map
* ``drop``: when behind, jump to the newest keyframes (late policy); ``compact`` / ``capN``: message format / points per message

The FIRST point is the baseline: every trajectory error is also given relative to it, on the keyframes both have. ``--kf-interval 0.5``
replays at the pace of the phone test (2 fps, a keyframe every 0.5 s). The one-call batch is computed once per scene and resolution
with the plain model. ``<out>/lat_grid.json`` is rewritten after every point. Exit 0 if every point ran without a failed window.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.methods.accel import GROUPS, SWITCHES, canonical

SCHEMA = "live-lat-grid/0.1"
CURVE_ACCELS = ("", "safe", "fast", "fast+fp16", "fast+channels_last")


def parse_point(text: str) -> dict:
    head, *sw = text.strip().split("+")
    m = re.fullmatch(r"(\d+):(\d+)(?::(\d+))?", head)
    if not m:
        raise ValueError(f"grid point must start with window:stride[:long_side], got {text!r}")
    kw = {"window": int(m[1]), "stride": int(m[2]), "input_long_side": int(m[3] or 0)}
    accel = []
    for s in sw:
        if s in SWITCHES or s in GROUPS:
            accel.append(s)
        elif p := re.fullmatch(r"pv(\d+)(?:\.(\d+))?", s):
            kw.update(preview=int(p[1]), preview_anchors=int(p[2] or 2))
        elif s == "drop":
            kw["late_policy"] = "drop"
        elif s == "compact":
            kw["send_format"] = "compact"
        elif p := re.fullmatch(r"cap(\d+)", s):
            kw["send_max_points"] = int(p[1])
        else:
            raise ValueError(f"unknown switch {s!r} in grid point {text!r}")
    if accel:
        kw["accel"] = canonical("+".join(accel))
    from live.controls import from_preset  # fail before the model is loaded

    from_preset("preview", **{k: v for k, v in kw.items() if not k.startswith("send_")})
    if kw.get("send_max_points", 1) < 1:
        raise ValueError(f"capN needs N >= 1 in {text!r}")
    return {"name": text.strip(), "folder": re.sub(r"[^A-Za-z0-9]+", "_", text.strip()), "kw": kw}


def parse_points(text: str) -> list:
    out = [parse_point(p) for p in text.split(",") if p.strip()]
    if not out:
        raise ValueError("no grid points")
    if len({p["folder"] for p in out}) != len(out):
        raise ValueError("a grid point is given twice")
    return out


def _med(d: Optional[dict], key: str = "median"):
    return None if not d else d[key]


def row_of(point: dict, r: dict, st, batch, base_c2w: Optional[dict], sess, wall_s: float) -> dict:
    """The numbers of one run. ``base_c2w`` None = this is the baseline."""
    from live.evaluate import min_spread_of, reference_poses, session_path_length, trajectory_metrics

    b, t = r["server_breakdown"], r["metrics"]["timing"]
    ref_name, ref = reference_poses(sess)
    path = session_path_length(sess, ref) if ref else None

    def ate(poses, ids):
        ids = sorted(set(ids) & set(poses))
        return trajectory_metrics({f: poses[f] for f in ids}, ref, min_spread_of(sess, ref_name, ref, ids), path) if ref else None

    ids = set(st.glob_c2w)
    live, bat = ate(st.glob_c2w, ids), ate(batch.glob_c2w, ids) if batch is not None else None
    common = ids & set(base_c2w or st.glob_c2w)
    on_common, base = ate(st.glob_c2w, common), ate(base_c2w or st.glob_c2w, common)
    ratio = lambda a, c: a["ate_sim3"] / c["ate_sim3"] if a and c and c["ate_sim3"] > 0 else None  # noqa: E731
    mp = (r["metrics"].get("map_agreement") or {}).get("filtered") or {}
    lane = sum(u["compute_s"] for u in st.telemetry.updates) + sum(p["compute_s"] for p in st.previews)
    dur = r["telemetry"].get("stream_duration_s")
    q = r.get("preview_quality") or {}
    new, every, first = b.get("newest_frame") or {}, b.get("all_keyframes") or {}, b["first_points"]
    n_kf = r["keyframes"]["n_keyframes"]
    return {
        "point": point["name"], "accel": r["settings"]["window"]["accel"], "failures": r["failures"], "n_keyframes": n_kf, "n_updates": r["telemetry"].get("n_updates"),
        "keyframe_interval_s": t["keyframe_interval_median_s"], "kf_dropped": r["late"]["n_keyframes_dropped"], "first_map_s": t["first_map_s"],
        "latency_median_s": t["latency_median_s"], "latency_p90_s": t["latency_p90_s"],
        "server_newest_s": _med(new.get("server")), "server_newest_p90_s": _med(new.get("server"), "p90"),
        "server_all_s": _med(every.get("server")), "server_all_p90_s": _med(every.get("server"), "p90"),
        "first_points_newest_s": _med(first["newest_frame"]), "first_points_newest_p90_s": _med(first["newest_frame"], "p90"),
        "first_points_all_s": _med(first["all_keyframes"]), "first_points_all_p90_s": _med(first["all_keyframes"], "p90"),
        "parts": {k: {"median": v["median"], "p90": v["p90"], "mean": v["mean"]} for k, v in new.items() if v}, "infer_split": b.get("infer_split"),
        "budget_ratio": t["budget_ratio"], "keep_up_state": t["keep_up_state"], "lane_load": lane / dur if dur else None,
        "ate_live_pct": live and live["ate_pct"], "are_live_deg": live and live["are_deg"], "ate_batch_pct": bat and bat["ate_pct"], "ate_ratio_batch": ratio(live, bat),
        "ate_ratio_base": ratio(on_common, base), "n_common": len(common), "are_delta_base_deg": on_common["are_deg"] - base["are_deg"] if on_common and base else None,
        "map_p90_pct": mp.get("live_to_batch_p90_pct"), "map_within2_pct": mp.get("live_within_2pct"), "gpu_mem_peak_gib": t["gpu_mem_peak_gib"],
        "message_points": _med(b["message"]["points"]), "message_kb": b["message"]["bytes"] and b["message"]["bytes"]["median"] / 1000.0,
        "previews": q.get("n_previews"), "preview_failed": q.get("n_failed"), "preview_jump_pct_scene": q.get("centre_jump_median_pct_scene"),
        "ate_first_shown_pct": (q.get("trajectory_first_shown") or {}).get("ate_pct"),
        "accel_warmup_s": ((r.get("resident") or {}).get("accel_warmup") or {}).get("total_s") if point["kw"].get("accel") else None,
        "compile_error": next((e for w in r["windows"] if (e := ((w.get("worker") or {}).get("accel") or {}).get("compile_error"))), None),
        "digest": r["determinism"]["digest"], "wall_s": wall_s}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.lat_grid")
    ap.add_argument("--session", required=True, type=Path)
    ap.add_argument("--method", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--points", required=True)
    ap.add_argument("--kf-interval", type=float, default=0.5, help="a keyframe every so many seconds; 0 = the preset's rule (picture change)")
    ap.add_argument("--curve", default="", help="frames per call for the inference time curve, e.g. 3,4,6,8,10; empty = none")
    ap.add_argument("--curve-accel", default=",".join(CURVE_ACCELS), help="sets of speed switches for the curve, comma separated")
    ap.add_argument("--warm-start", type=int, default=3)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--runner", default="resident", choices=("resident", "inproc"))
    ap.add_argument("--truth", type=Path)
    ap.add_argument("--weights")
    ap.add_argument("--call-timeout", type=float, default=300.0)
    ap.add_argument("--load-timeout", type=float, default=600.0)
    ap.add_argument("--deadline-s", type=float, default=0.0, help="start no further point after this many seconds; 0 = off")
    ap.add_argument("--t1-model-s", type=float, help="tests and examples: modelled seconds of a full window")
    a = ap.parse_args(argv)
    t_start = time.monotonic()
    points = parse_points(a.points)
    ns = [int(n) for n in a.curve.split(",") if n]
    curve_accels = [canonical(x) for x in a.curve_accel.split(",")]

    from live.probe import infer_curve
    from live.run import _clean, run
    from live.source import ReplaySource
    from live.window import WindowCaller
    from recon.eval.session import load_session

    a.out.mkdir(parents=True, exist_ok=True)
    sess = load_session(a.session)
    caller = WindowCaller(a.method, a.out / "_work", truth=a.truth, runner=a.runner, device=a.device, timeout_s=a.call_timeout,
                          weights=a.weights, load_timeout_s=a.load_timeout)
    doc = {"schema": SCHEMA, "session_id": sess.session_id, "method": a.method, "kf_interval_s": a.kf_interval, "warm_start": a.warm_start,
           "modelled_s": a.t1_model_s, "baseline": points[0]["name"], "points_asked": [p["name"] for p in points], "rows": [], "curve": []}

    def save() -> None:
        (a.out / "lat_grid.json").write_text(json.dumps(_clean(doc), indent=1, default=str), encoding="utf-8")

    late = lambda: bool(a.deadline_s) and time.monotonic() - t_start > a.deadline_s  # noqa: E731
    batches, base_c2w, bad = {}, None, 0
    f = lambda v, k=2: "-" if v is None else f"{v:.{k}f}"  # noqa: E731
    try:
        doc["startup"] = caller.open(warmup_size=sess.image_size())
        for p in points:
            if late():
                doc.setdefault("not_started", []).append(p["name"])
                bad += 1
                continue
            t0, side = time.perf_counter(), p["kw"]["input_long_side"]
            try:
                r = run(a.session, a.method, a.out / p["folder"], "preview", truth=a.truth, warm_start=min(a.warm_start, p["kw"]["window"]), page=False,
                        label=p["name"], caller=caller, batch_state=batches.get(side), kf_interval_s=a.kf_interval, t1_model_s=a.t1_model_s, **p["kw"])
                if side not in batches and r["batch"] is not None and r["batch"].gmap is not None and not r["state"].late["n_keyframes_dropped"]:
                    batches[side] = r["batch"]
                row = row_of(p, r["result"], r["state"], r["batch"] if r["batch"] is not None and r["batch"].gmap is not None else None, base_c2w, sess, time.perf_counter() - t0)
                if p is points[0]:
                    base_c2w, base_digest = r["state"].glob_c2w, row["digest"]
                row["same_as_base"] = row["digest"] == base_digest if base_c2w else None
                bad += row["failures"] > 0
            except Exception as exc:  # noqa: BLE001 - one bad point must not lose the others
                row = {"point": p["name"], "error": f"{type(exc).__name__}: {exc}"}
                bad += 1
            finally:
                (a.out / p["folder"] / "map_final.npz").unlink(missing_ok=True)
            doc["rows"].append(row)
            save()
            print(f"[lat] {p['name']}: server newest {f(row.get('server_newest_s'))} s (first points {f(row.get('first_points_newest_s'))} s), load {f(row.get('budget_ratio'))} "
                  f"({row.get('keep_up_state')}), ATE x{f(row.get('ate_ratio_base'))} of baseline, x{f(row.get('ate_ratio_batch'))} of batch, {f(row.get('wall_s'), 0)} s {row.get('error') or ''}", flush=True)
        if ns and not late():
            frames = list(ReplaySource(sess))[: max(ns)]
            doc["curve"] = infer_curve(caller, frames, ns, curve_accels)
            bad += any(c["error"] for c in doc["curve"])
            for c in doc["curve"]:
                print(f"[lat] curve {c['accel'] or 'plain'} n={c['n']}: infer {f(c['infer_s'], 3)} s (network {f(c['forward_s'], 3)}, mask {f(c['mask_s'], 3)}), call {f(c['wall_s'], 3)} s {c['error'] or ''}", flush=True)
        elif ns:
            doc.setdefault("not_started", []).append("curve")
    finally:
        save()
        caller.close()
        for d in ("_stage", "_calls"):
            shutil.rmtree(a.out / "_work" / d, ignore_errors=True)
    return 0 if bad == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
