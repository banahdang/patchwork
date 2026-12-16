"""Run one method on one staged input folder, in that method's Python environment.

    python -m recon.eval.worker --method FF-VG --input <stage>/input --out <run>/method_out [--repeats 3]

Writes ``<out>/status.json`` (status, timings, GPU memory, versions), ``cameras.npz``,
``gaussians.ply``, ``splat.spz``. The orchestrator handles TIMEOUT (it owns the clock);
OOM and CRASH are classified here. Timings follow p0_eval 5.1/5.2:

* ``load_cold``   : weights -> ready (SPD-3)
* warm-up         : one run on the first 4 inputs, not timed (CUDA kernels)
* per repeat      : preprocess / infer / postprocess / spz, total_warm = their sum (SPD-1/2)
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path


def classify(exc: BaseException) -> str:
    name = type(exc).__name__
    msg = str(exc).lower()
    if "outofmemory" in name.lower() or "out of memory" in msg or "cuda error: out of memory" in msg:
        return "OOM"
    return "CRASH"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.eval.worker")
    ap.add_argument("--method", required=True)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--config", default="C-img")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--weights")
    ap.add_argument("--truth", type=Path, help="synthetic methods only")
    ap.add_argument("--init-dir", type=Path, help="B1: run folder of the selected model (method_out)")
    ap.add_argument("--sfm-dir", type=Path, help="B2: reference SfM folder")
    ap.add_argument("--steps", type=int)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--poses-json", type=Path, help="C-pose: {frame_id: 4x4 canonical c2w} + intrinsics")
    ap.add_argument("--no-warmup", action="store_true")
    a = ap.parse_args(argv)

    from recon.eval import gaussians as gs
    from recon.eval.methods import make
    from recon.eval.metrics.resources import GpuMemSampler, StageTimer, env_info

    a.out.mkdir(parents=True, exist_ok=True)
    status = {"method": a.method, "config": a.config, "status": "CRASH", "env": env_info(), "argv": sys.argv[1:]}
    try:
        import random

        import numpy as np

        random.seed(0)
        np.random.seed(0)
        try:
            import torch

            torch.manual_seed(0)
        except Exception:
            pass
        m = make(a.method, weights=a.weights, truth=a.truth, init_dir=a.init_dir, sfm_dir=a.sfm_dir, steps=a.steps)
        poses_in = intr_in = None
        if a.poses_json:
            pj = json.loads(a.poses_json.read_text())
            poses_in = {int(k): np.asarray(v) for k, v in pj["c2w"].items()}
            intr_in = pj["intrinsics"]
        t0 = time.perf_counter()
        m.load(a.device)
        status["timing_s"] = {"load_cold": time.perf_counter() - t0}
        status["versions"] = m.versions()
        status["spec"] = m.spec.as_dict()
        if not a.no_warmup and m.spec.kind == "feedforward":
            tmp = Path(tempfile.mkdtemp(prefix="warm_"))
            for p in sorted(a.input.iterdir())[:4]:
                shutil.copy(p, tmp / p.name)
            m.run(tmp, a.config, poses_in, intr_in)
            shutil.rmtree(tmp, ignore_errors=True)
        reps = []
        out = None
        for r in range(max(1, a.repeats)):
            timer = StageTimer()
            with GpuMemSampler() as mem:
                out = m.run(a.input, a.config, poses_in, intr_in, timer=timer)
                with timer.stage("spz"):
                    spz_info = gs.save_spz(a.out / "splat.spz", out.gaussians)
            reps.append({"stages": timer.stages, "total_warm": timer.total(["preprocess", "infer", "postprocess", "spz"]),
                         "gpu_mem_peak_gib": mem.result()})
        info = out.save(a.out)
        tw = sorted(x["total_warm"] for x in reps)
        status.update({
            "status": "OK",
            "repeats": reps,
            "timing_s": {**status["timing_s"], **reps[-1]["stages"], "total_warm": tw[len(tw) // 2], "repeats": [x["total_warm"] for x in reps]},
            "gpu_mem_peak_gib": {k: max((x["gpu_mem_peak_gib"][k] or 0) for x in reps) or None for k in ("nvml", "torch")},
            "spz": spz_info,
            **info,
            # T-016: resolutions / intrinsics / point-map consistency / point -> Gaussian rule numbers of this wrapper
            "diagnostics": {**(out.extra.get("diagnostics") or {}), "point_to_gaussian": out.extra.get("point_to_gaussian")},
        })
    except BaseException as exc:  # noqa: BLE001 - every failure must be recorded
        status["status"] = classify(exc)
        status["error"] = f"{type(exc).__name__}: {exc}"
        status["traceback"] = traceback.format_exc()[-4000:]
    (a.out / "status.json").write_text(json.dumps(status, indent=1, default=str), encoding="utf-8")
    return 0 if status["status"] == "OK" else 3


if __name__ == "__main__":
    sys.exit(main())
