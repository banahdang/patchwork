"""Pre-flight check of the resident path before the live runs (GPU stage ``STAGE=live``, step ``live_probe``).

    python -m live.probe --method FF-MA --device cuda --session <session folder> --out probe.json

Starts the resident worker exactly as ``live.run --runner resident`` does (``run_all.python_for_env`` -> e.g.
``PATCHWORK_PY_FF``), loads the model, runs one warm-up on grey frames of the session's image size and one real call on
the session's first 3 frames, and writes what it saw: interpreter, HF_HOME, versions, load / warm-up / call seconds,
GPU memory, the number of per-frame points. Exit 0 = the live runs can start; otherwise the JSON and
``<out dir>/_probe/resident_worker.log`` say why (uploaded with the logs).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path


def infer_curve(caller, frames: list, ns, accels, repeats: int = 3, per_frame: int = 11_250) -> list:
    """L-008: seconds of one call against the number of frames, for every set of speed switches; medians over ``repeats`` calls after
    one that is not counted (with ``compile`` that one holds the compilation). Real frames of the session, same model."""
    import numpy as np

    rows = []
    old = caller.accel, caller.frame_points_max
    try:
        for accel in accels:
            for n in ns:
                if n > len(frames):
                    continue
                caller.use_accel(accel)
                caller.frame_points_max = per_frame * n
                t, err, info = [], None, {}
                for k in range(repeats + 1):
                    r = caller.call(frames[:n], 200_000 + len(rows))
                    if r.status != "OK":
                        err = f"{r.status}: {r.error}"
                        break
                    t.append(r.timing)
                    info = r.info
                med = lambda key: float(np.median([x.get(key, 0.0) for x in t[1:]])) if len(t) > 1 else None  # noqa: E731
                rows.append({"accel": accel, "n": n, "first_call_s": t[0]["wall"] if t else None, "wall_s": med("wall"), "infer_s": med("infer"),
                             "forward_s": med("infer_forward") if t and "infer_forward" in t[0] else None, "mask_s": med("infer_mask") if t and "infer_mask" in t[0] else None,
                             "preprocess_s": med("preprocess"), "postprocess_s": med("postprocess"), "gpu_mem_peak_gib": (info.get("gpu_mem_peak_gib") or {}).get("torch"),
                             "accel_dropped": (info.get("accel") or {}).get("dropped") or (accel and caller.accel_off) or None, "error": err})
    finally:
        caller.accel, caller.frame_points_max = old
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.probe")
    ap.add_argument("--method", required=True)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--session", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--truth", type=Path)
    ap.add_argument("--weights")
    ap.add_argument("--load-timeout", type=float, default=1800.0)
    ap.add_argument("--call-timeout", type=float, default=600.0)
    a = ap.parse_args(argv)

    from recon.eval.run_all import python_for_env
    from recon.eval.session import load_session
    from live.source import ReplaySource
    from live.window import WindowCaller

    a.out.parent.mkdir(parents=True, exist_ok=True)
    rep = {"method": a.method, "device": a.device, "ok": False, "env": {k: os.environ.get(k) for k in
           ("PATCHWORK_PY_FF", "PATCHWORK_VENVS", "HF_HOME", "PYTHONPATH", "CUDA_HOME", "PYTORCH_CUDA_ALLOC_CONF")},
           "this_python": sys.executable}
    caller = None
    t0 = time.perf_counter()
    try:
        sess = load_session(a.session)
        rep["session"] = {"id": sess.session_id, "n_frames": len(sess.frame_ids), "image_size": list(sess.image_size())}
        caller = WindowCaller(a.method, a.out.parent / "_probe", truth=a.truth, runner="resident", device=a.device,
                              frame_points_max=3 * 10_000, timeout_s=a.call_timeout, weights=a.weights, load_timeout_s=a.load_timeout)
        rep["expected_python"] = python_for_env(caller.spec.env)
        rep["startup"] = caller.open(warmup_size=sess.image_size())
        rep["server_python"] = caller.resident.hello.get("python")
        rep["server_hf_home"] = caller.resident.hello.get("hf_home")
        rep["python_matches"] = os.path.realpath(rep["server_python"] or "") == os.path.realpath(rep["expected_python"])
        frames = list(ReplaySource(sess))[:3]
        res = caller.call(frames, 0)
        rep["call"] = {"status": res.status, "error": res.error, "timing_s": res.timing, "points_source": res.points_source,
                       "n_points": int(len(res.points)), "frame_ids": res.frame_ids, "worker": res.info,
                       "points_per_frame": {int(f): int((res.frame == f).sum()) for f in res.frame_ids}}
        problems = []
        if not rep["python_matches"]:
            problems.append(f"resident python {rep['server_python']} != {rep['expected_python']}")
        if rep["startup"].get("warmup_error"):
            problems.append(f"warm-up failed: {rep['startup']['warmup_error']}")
        if res.status != "OK":
            problems.append(f"first call {res.status}: {res.error}")
        elif res.points_source != "frame_points" or not all(rep["call"]["points_per_frame"].values()):
            problems.append(f"per-frame points missing ({res.points_source}, {rep['call']['points_per_frame']})")
        rep["problems"] = problems
        rep["ok"] = not problems
    except BaseException as exc:  # noqa: BLE001 - the probe exists to explain failures
        rep["error"] = f"{type(exc).__name__}: {exc}"
        rep["traceback"] = traceback.format_exc()[-4000:]
    finally:
        if caller is not None:
            caller.close()
    rep["wall_s"] = time.perf_counter() - t0
    a.out.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: rep.get(k) for k in ("ok", "problems", "error", "server_python", "python_matches", "startup", "call")}, default=str,
                     indent=1)[:6000])
    return 0 if rep["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
