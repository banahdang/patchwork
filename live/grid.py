"""Small settings grid with ONE model load: window x stride x input resolution -> latency, load ratio, trajectory error.

    python -m live.grid --session <folder> --method FF-MA --device cuda --out <folder> --points 10:5:518,10:5:420,... [--warm-start 3]

Every point is a full ``live.run`` replay (preset ``preview`` = the sensitivity / degree of the L-003 grid, same keyframes) through the same resident worker; no timeline
pages. The one-call batch depends on the keyframes and the resolution only, so it is computed once per resolution.
``<out>/grid.json`` is rewritten after every point: an interrupted grid keeps what it has. Exit 0 if every point ran.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from live.controls import PRESETS
from live.map import ALIGN_MODES


def parse_points(text: str) -> list[tuple[int, int, int]]:
    out = []
    for part in [p for p in text.split(",") if p]:
        try:
            n, s, r = (int(x) for x in part.split(":"))
        except ValueError:
            raise ValueError(f"grid point must be window:stride:long_side, got {part!r}") from None
        out.append((n, s, r))
    if not out:
        raise ValueError("no grid points")
    return out


def row_of(point, res: dict, wall_s: float) -> dict:
    m = res["metrics"]
    t, tr, L = m["timing"], m["trajectory"] or {}, res.get("realtime_loss") or {}
    mp = (m.get("map_agreement") or {}).get("filtered") or {}
    hw = next((w["model_input"].get("model_hw") for w in res["windows"] if w.get("model_input")), None)
    return {"window": point[0], "stride": point[1], "input_long_side": point[2], "model_hw": hw, "failures": res["failures"],
            "n_keyframes": res["keyframes"]["n_keyframes"], "n_updates": res["telemetry"].get("n_updates"),
            "first_map_s": t["first_map_s"], "latency_median_s": t["latency_median_s"], "latency_p90_s": t["latency_p90_s"],
            "infer_median_s": t["infer_per_window_s"]["median_after_first"], "compute_median_s": t["compute_per_update_median_s"],
            "budget_ratio": t["budget_ratio"], "keep_up_state": t["keep_up_state"], "gpu_mem_peak_gib": t["gpu_mem_peak_gib"],
            "ate_live_pct": (tr.get("live") or {}).get("ate_pct"), "ate_batch_pct": (tr.get("batch") or {}).get("ate_pct"),
            "are_live_deg": (tr.get("live") or {}).get("are_deg"), "ate_ratio": L.get("ate_ratio_live_over_batch"),
            "map_p90_pct": mp.get("live_to_batch_p90_pct"), "map_within2_pct": mp.get("live_within_2pct"), "wall_s": wall_s}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.grid")
    ap.add_argument("--session", required=True, type=Path)
    ap.add_argument("--method", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--points", required=True, help="window:stride:input_long_side, comma separated")
    ap.add_argument("--preset", default="preview", choices=sorted(PRESETS))
    ap.add_argument("--warm-start", type=int, default=3)
    ap.add_argument("--align", default="centres+depth", choices=ALIGN_MODES)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--runner", default="resident", choices=("resident", "inproc"))
    ap.add_argument("--truth", type=Path)
    ap.add_argument("--weights")
    ap.add_argument("--call-timeout", type=float, default=300.0)
    ap.add_argument("--load-timeout", type=float, default=600.0)
    a = ap.parse_args(argv)
    points = parse_points(a.points)

    from live.run import run
    from live.window import WindowCaller
    from recon.eval.session import load_session

    a.out.mkdir(parents=True, exist_ok=True)
    sess = load_session(a.session)
    caller = WindowCaller(a.method, a.out / "_work", truth=a.truth, runner=a.runner, device=a.device, timeout_s=a.call_timeout,
                          weights=a.weights, load_timeout_s=a.load_timeout)
    doc = {"schema": "live-grid/0.1", "session_id": sess.session_id, "method": a.method, "preset": a.preset, "warm_start": a.warm_start,
           "align": a.align, "points_asked": points, "rows": []}
    batches: dict = {}
    bad = 0
    try:
        doc["startup"] = caller.open(warmup_size=sess.image_size())
        for p in points:
            name = f"n{p[0]}_s{p[1]}_r{p[2]}"
            t0 = time.perf_counter()
            try:
                r = run(a.session, a.method, a.out / name, a.preset, window=p[0], stride=p[1], input_long_side=p[2], truth=a.truth,
                        warm_start=min(a.warm_start, p[0]), align=a.align, page=False, label=name, caller=caller, batch_state=batches.get(p[2]))
                if r["batch"] is not None and r["batch"].gmap is not None:
                    batches[p[2]] = r["batch"]
                row = row_of(p, r["result"], time.perf_counter() - t0)
                bad += row["failures"] > 0
            except Exception as exc:  # noqa: BLE001 - one bad point must not lose the others
                row = {"window": p[0], "stride": p[1], "input_long_side": p[2], "error": f"{type(exc).__name__}: {exc}"}
                bad += 1
            finally:
                (a.out / name / "map_final.npz").unlink(missing_ok=True)
            doc["rows"].append(row)
            (a.out / "grid.json").write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
            f = lambda k: "-" if row.get(k) is None else f"{row[k]:.2f}"  # noqa: E731
            print(f"[grid] {name}: load ratio {f('budget_ratio')} ({row.get('keep_up_state')}), latency {f('latency_median_s')} s, "
                  f"ATE {f('ate_live_pct')} / {f('ate_batch_pct')} %, {f('wall_s')} s {row.get('error') or ''}", flush=True)
    finally:
        caller.close()
        for d in ("_stage", "_calls"):
            shutil.rmtree(a.out / "_work" / d, ignore_errors=True)
    return 0 if bad == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
