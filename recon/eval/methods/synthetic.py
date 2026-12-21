"""CPU stand-in methods for tests and the example page (never part of P0 results).

They read the synthetic truth file (``synth_scene.build``) and return a perturbed copy in
an arbitrary Sim3 world, so the harness's alignment, held-out rendering, point -> Gaussian
rule, JSON/CSV and report run end to end without a GPU.

* SYN-GOOD  : poses 1 cm / 0.2 deg noise, 80 % of the Gaussians.
* SYN-NOISY : poses 8 cm / 1.5 deg noise, 35 % of the Gaussians + 3 cm jitter + colour cast.
* SYN-PTS   : per-view "depth" of visible scene points (1 % noise) -> point -> Gaussian rule.
* SYN-MID / SYN-BAD : intermediate and poor levels (T-011 rehearsal spread).

PW_SYN_WORLD = fixed (default: the same arbitrary world for every call with the same number of frames) | per_call
(L-002: the world Sim3 is drawn from the input frame ids, so two calls on different frames get different worlds;
the pose / depth noise stream is unchanged).
PW_SYN_WARP = "a,b" (L-003, SYN-PTS only, default off): per call, depth is multiplied by 1 + da + gx (u - 0.5) + gy (v - 0.5) with
da ~ N(0, a), gx, gy ~ N(0, b) drawn from the input frame ids: a per-window depth scale error against the camera
baseline and a depth tilt, i.e. an error that no Sim3 can remove. PW_INPUT_LONG_SIDE scales the SYN-PTS point grid.
"""

from __future__ import annotations

import os
import zlib
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.spatial.transform import Rotation

from recon.eval.gaussians import Gaussians
from recon.eval.methods.base import Method, MethodOutput, MethodSpec, Prepped, input_long_side, list_inputs
from recon.eval.methods.common import output_from_pointmaps

LEVELS = {
    "SYN-GOOD": {"pos": 0.01, "rot": 0.2, "keep": 0.8, "jitter": 0.0, "cast": 0.0},
    "SYN-NOISY": {"pos": 0.08, "rot": 1.5, "keep": 0.35, "jitter": 0.03, "cast": 0.06},
    "SYN-PTS": {"pos": 0.02, "rot": 0.3, "keep": 1.0, "jitter": 0.0, "cast": 0.0},
    # T-011 rehearsal: two more quality levels so the comparison page has a spread (still CPU stand-ins)
    "SYN-MID": {"pos": 0.03, "rot": 0.6, "keep": 0.6, "jitter": 0.01, "cast": 0.02},
    "SYN-BAD": {"pos": 0.25, "rot": 4.0, "keep": 0.15, "jitter": 0.10, "cast": 0.12},
}


def world_mode() -> str:
    v = os.environ.get("PW_SYN_WORLD", "fixed").strip() or "fixed"
    if v not in ("fixed", "per_call"):
        raise ValueError(f"PW_SYN_WORLD must be fixed or per_call, got {v!r}")
    return v


def warp_sd() -> tuple[float, float]:
    v = os.environ.get("PW_SYN_WARP", "").strip()
    if not v:
        return 0.0, 0.0
    try:
        a, b = (float(x) for x in v.split(","))
    except ValueError:
        raise ValueError(f"PW_SYN_WARP must look like 0.03,0.05 (depth scale sd, tilt sd), got {v!r}") from None
    return a, b


def spec_for(code: str) -> MethodSpec:
    return MethodSpec(code=code, name=f"synthetic {code[4:].lower()}", kind="synthetic", repo="(this repo)", weights="-",
                      license_code="-", license_weights="-", install="none", env="core", phase=0, configs=("C-img",),
                      output="points" if code == "SYN-PTS" else "gaussians", input_long_side=0,
                      notes="CPU stand-in for tests/demo; not a reconstruction method")


class SyntheticMethod(Method):
    def __init__(self, code: str, truth: Optional[Path] = None, seed: int = 0):
        self.code = code
        self.spec = spec_for(code)
        self.truth = Path(truth or os.environ.get("PATCHWORK_SYNTH_TRUTH", ""))
        self.seed = seed

    def load(self, device: str = "cpu") -> None:
        z = np.load(self.truth)
        self.z = {k: z[k] for k in z.files}

    def run(self, input_dir: Path, config: str = "C-img", poses_in=None, intr_in=None, timer=None) -> MethodOutput:
        from contextlib import nullcontext

        st = timer.stage if timer else (lambda name: nullcontext())
        lv = LEVELS[self.code]
        rng = np.random.default_rng(self.seed + sum(map(ord, self.code)))
        z = self.z
        with st("preprocess"):
            files = list_inputs(input_dir)
            ids = [int(f.stem) for f in files]
        with st("infer"):
            T = z["c2w"][ids].copy()
            T[:, :3, 3] += rng.normal(0, lv["pos"], (len(ids), 3))
            T[:, :3, :3] = np.einsum("nij,njk->nik", T[:, :3, :3],
                                     Rotation.from_rotvec(rng.normal(0, np.radians(lv["rot"]) / np.sqrt(3), (len(ids), 3))).as_matrix())
            k = dict(zip(("fx", "fy", "cx", "cy"), map(float, z["K"])))
            # arbitrary world: x -> s R x + t
            S = Rotation.from_euler("zyx", rng.uniform(-60, 60, 3), degrees=True).as_matrix()
            s, t = float(rng.uniform(0.3, 3.0)), rng.uniform(-5, 5, 3)
            if world_mode() == "per_call":  # L-002: a different arbitrary world per call (keyed by the input frame ids)
                wr = np.random.default_rng([self.seed, sum(map(ord, self.code)), zlib.crc32(",".join(map(str, ids)).encode())])
                S = Rotation.from_euler("zyx", wr.uniform(-60, 60, 3), degrees=True).as_matrix()
                s, t = float(wr.uniform(0.3, 3.0)), wr.uniform(-5, 5, 3)
            if self.code == "SYN-PTS":
                out = self._points(files, ids, T, k, rng, lv)
            else:
                g = Gaussians(z["means"], z["log_scales"], np.tile([1.0, 0, 0, 0], (len(z["means"]), 1)), z["opacity_logit"], z["sh0"])
                keep = rng.uniform(size=len(g)) < lv["keep"]
                g = g.subset(keep)
                if lv["jitter"]:
                    g.means = g.means + rng.normal(0, lv["jitter"], g.means.shape)
                if lv["cast"]:
                    g.sh0 = g.sh0 + lv["cast"] / 0.2820947917738781 * np.array([1.0, 0.3, -0.5])
                out = MethodOutput(ids, T, [k] * len(ids), g, {"synthetic": self.code})
        with st("postprocess"):
            out.finalize()  # diagnostics / alt rule in the truth world, then moved with everything else
            out.c2w = out.c2w.copy()
            out.c2w[:, :3, :3] = np.einsum("ij,njk->nik", S, out.c2w[:, :3, :3])
            out.c2w[:, :3, 3] = s * (S @ out.c2w[:, :3, 3].T).T + t
            out.gaussians = out.gaussians.transformed(s, S, t)
            out.alt_gaussians = {k: g.transformed(s, S, t) for k, g in out.alt_gaussians.items()}
            out.diag_points = {f: ((s * (S @ np.asarray(P, float).T).T + t).astype(np.float32), c) for f, (P, c) in out.diag_points.items()}
            if out.frame_points:  # T-017: X-REF lowop init source, same world as the Gaussians
                fp = dict(out.frame_points)
                fp["points"] = (s * (S @ np.asarray(fp["points"], float).T).T + t).astype(np.float32)
                fp["radius"] = (s * np.asarray(fp["radius"], float)).astype(np.float32)
                if "grid_points" in fp:
                    fp["grid_points"] = (s * (S @ np.asarray(fp["grid_points"], float).T).T + t).astype(np.float32)
                out.frame_points = fp
            out.extra["world_sim3"] = {"s": s}
        return out

    def _points(self, files, ids, T, k, rng, lv) -> MethodOutput:
        from recon.eval.render import render_cpu
        from recon.eval.gaussians import backproject_depth

        z = self.z
        g = Gaussians(z["means"], z["log_scales"], np.tile([1.0, 0, 0, 0], (len(z["means"]), 1)), z["opacity_logit"], z["sh0"])
        w2, h2 = 120, 90
        kk = {"fx": k["fx"] / 2, "fy": k["fy"] / 2, "cx": k["cx"] / 2, "cy": k["cy"] / 2}
        sx = sy = 0.5
        L = input_long_side(518)
        extra = {"synthetic": self.code}
        if L != 518:  # L-003: a coarser point grid stands in for a lower model input resolution
            w2, h2 = max(16, round(120 * L / 518)), max(12, round(90 * L / 518))
            sx, sy = w2 / 240.0, h2 / 180.0
            kk = {"fx": k["fx"] * sx, "fy": k["fy"] * sy, "cx": k["cx"] * sx, "cy": k["cy"] * sy}
            extra["model_hw"] = [h2, w2]
        warp = 1.0
        a, b = warp_sd()
        if a or b:
            wr = np.random.default_rng([self.seed, 7, zlib.crc32(",".join(map(str, ids)).encode())])
            da, gx, gy = wr.normal(0, 1, 3) * np.array([a, b, b])
            uu, vv = np.meshgrid((np.arange(w2) + 0.5) / w2 - 0.5, (np.arange(h2) + 0.5) / h2 - 0.5)
            warp = 1.0 + da + gx * uu + gy * vv
        prepped, pts, masks = [], [], []
        for i, fid in enumerate(ids):
            rgb, alpha, owner, depth = render_cpu(g, z["c2w"][fid], kk, w2, h2, return_owner=True)
            d = depth * (1 + rng.normal(0, 0.01, depth.shape)) * warp
            pts.append(backproject_depth(d, T[i], **kk))
            masks.append(owner >= 0)
            prepped.append(Prepped(fid, rgb.astype(np.float32), sx, sy, 0, 0, (240, 180)))
        return output_from_pointmaps(prepped, np.stack(pts), T, [kk] * len(ids), np.stack(masks), extra)
