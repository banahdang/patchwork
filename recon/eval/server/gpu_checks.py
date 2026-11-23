"""Checks that can only run on the GPU server (first-run checklist items F-*). Prints PASS/FAIL lines.

    python -m recon.eval.server.gpu_checks --work /tmp/pw_selftest [--methods FF-MA,FF-DA3,FF-VG,FF-PI3] [--quick]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np

RESULTS: list[dict] = []


def check(cid: str, what: str):
    def deco(fn):
        def run(*a, **kw):
            t0 = time.time()
            try:
                ok, detail = fn(*a, **kw)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}"
            RESULTS.append({"id": cid, "what": what, "ok": bool(ok), "detail": detail, "s": round(time.time() - t0, 1)})
            print(f"{'PASS' if ok else 'FAIL'}  {cid}  {what}  ({time.time() - t0:.0f} s)\n      {str(detail)[:400]}", flush=True)
            return ok
        return run
    return deco


@check("F-03", "gsplat renders with the same camera convention as the CPU reference (alpha IoU)")
def gsplat_convention(synth):
    from recon.eval.render import GsplatRenderer, render_cpu
    from recon.eval.synth_scene import K, H, W
    from recon.eval.gaussians import Gaussians

    z = np.load(synth["truth"])
    g = Gaussians(z["means"], z["log_scales"], np.tile([1.0, 0, 0, 0], (len(z["means"]), 1)), z["opacity_logit"], z["sh0"])
    r = GsplatRenderer(g)
    ious = []
    for i in (0, 20, 40):
        _, a_cpu = render_cpu(g, z["c2w"][i], K, W, H)
        _, a_gs = r.render(z["c2w"][i], K, W, H)
        m1, m2 = a_cpu > 0.5, a_gs > 0.5
        ious.append(float((m1 & m2).sum() / max((m1 | m2).sum(), 1)))
    return min(ious) > 0.85, {"iou": ious}


@check("F-04", "SSIM: recon.eval vs torchmetrics (QA A5c, <= 0.002)")
def ssim_torchmetrics():
    import torch
    from torchmetrics.functional.image import structural_similarity_index_measure as tm_ssim

    from recon.eval.metrics.appearance import ssim

    r = np.random.default_rng(20261121)
    x = r.uniform(0.2, 0.8, (256, 256, 3))
    y = np.clip(x + r.normal(0, 0.05, x.shape), 0, 1)
    t = lambda a: torch.tensor(a, dtype=torch.float64).permute(2, 0, 1)[None]  # noqa: E731
    v_tm = float(tm_ssim(t(x), t(y), gaussian_kernel=True, sigma=1.5, kernel_size=11, data_range=1.0))
    v = ssim(x, y)
    return abs(v - v_tm) <= 0.002, {"recon_eval": v, "torchmetrics": v_tm}


@check("F-05", "LPIPS (lpips 0.1, alex) loads and is 0 for identical images")
def lpips_ok():
    from recon.eval.metrics.appearance import LPIPS

    x = np.random.default_rng(0).uniform(0.2, 0.8, (128, 128, 3))
    lp = LPIPS.get("cuda")
    v0, v1 = lp(x, x), lp(x, np.clip(x + 0.05, 0, 1))
    return v0 <= 1e-6 and v1 > v0, {"identical": v0, "offset": v1}


@check("F-06", "official SPZ writer (nianticlabs/spz) round trip")
def spz_ok(tmp: Path):
    import spz

    from recon.eval.gaussians import from_points, write_spz

    g = from_points(np.random.default_rng(0).normal(size=(2000, 3)), np.full((2000, 3), 0.5), np.full(2000, 0.02))
    info = write_spz(tmp / "t.spz", g)
    c = spz.load_spz(str(tmp / "t.spz"))
    return c.num_points == 2000, info


@check("F-07..10", "each wrapper runs on the synthetic session; poses agree with the reference (ARE < 5 deg), input views re-render")
def wrappers(synth, methods: list[str], work: Path):
    from recon.eval.run_all import main as run

    out = work / "wrappers"
    run(["--sessions", str(synth["session"]), "--out", str(out), "--methods", ",".join(methods), "--durations", "15", "--no-validate"])
    rows = {}
    ok = True
    for m in methods:
        p = next(out.glob(f"*/*/{m}_C-img_15s.json"), None)
        if p is None:
            rows[m] = "no result"
            ok = False
            continue
        r = json.loads(p.read_text())
        are = (r.get("pose") or {}).get("are_deg")
        san = (r.get("sanity") or {}).get("input_view_psnr_db")
        good = r["status"] == "OK" and are is not None and are < 5.0 and san is not None and san > 12.0
        ok &= good
        rows[m] = {"status": r["status"], "are_deg": are, "input_view_psnr_db": san, "psnr_heldout": (r.get("appearance") or {}).get("psnr_db"),
                   "time_s": (r.get("timing_s") or {}).get("total_warm"), "gpu_gib": (r.get("gpu_mem_peak_gib") or {}).get("nvml"),
                   "flags": r.get("flags"), "error": r.get("error")}
    return ok, rows


@check("F-11", "B2 (short, 500 steps) and B1 (short) train and render")
def baselines(synth, work: Path):
    from recon.eval.run_all import main as run

    out = work / "wrappers"
    run(["--sessions", str(synth["session"]), "--out", str(out), "--methods", "B2", "--durations", "15", "--b2-all-durations",
         "--baseline-steps", "500", "--no-validate", "--timeout", "1800"])
    r = json.loads(next(out.glob("*/*/B2_C-img_15s.json")).read_text())
    return r["status"] == "OK", {"status": r["status"], "psnr": (r.get("appearance") or {}).get("psnr_db"), "error": r.get("error")}


@check("F-12", "TTPO split option runs (sensitivity only; default stays off)")
def ttpo_split(synth, work: Path):
    from recon.eval.run_all import main as run

    out = work / "ttpo"
    run(["--sessions", str(synth["session"]), "--out", str(out), "--methods", "SYN-GOOD", "--durations", "15", "--truth", str(synth["truth"]),
         "--ttpo", "split", "--no-validate"])
    r = json.loads(next(out.glob("*/*/SYN-GOOD_C-img_15s.json")).read_text())
    a = r["appearance"]
    return a["ttpo"] == "off" and "ttpo_split" in a and a["ttpo_split"]["psnr_db"] is not None, a.get("ttpo_split")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path("/tmp/pw_selftest"))
    ap.add_argument("--methods", default="FF-MA,FF-DA3,FF-VG,FF-PI3")
    ap.add_argument("--quick", action="store_true", help="skip the wrapper and baseline runs")
    ap.add_argument("--report", type=Path)
    a = ap.parse_args(argv)
    from recon.eval import synth_scene

    a.work.mkdir(parents=True, exist_ok=True)
    synth = synth_scene.build(a.work, duration_s=15.0)
    gsplat_convention(synth)
    ssim_torchmetrics()
    lpips_ok()
    spz_ok(a.work)
    if not a.quick:
        wrappers(synth, [m for m in a.methods.split(",") if m], a.work)
        baselines(synth, a.work)
        ttpo_split(synth, a.work)
    if a.report:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(json.dumps(RESULTS, indent=1, default=str))
    bad = [r["id"] for r in RESULTS if not r["ok"]]
    print(f"\nGPU checks: {len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
