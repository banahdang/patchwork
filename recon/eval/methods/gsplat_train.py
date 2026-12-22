"""Baselines B1 / B2: 3DGS optimisation with gsplat (nerfstudio-project/gsplat, Apache-2.0).

* B1 (p0_eval 4.1, rc3): start from the **selected feed-forward model's** Gaussians and poses
  (its run folder), optimise 3,000 steps with **joint pose refinement** (pose lr frozen here:
  rotation 1e-4, translation 1e-4 x scene size). No reference SfM poses (W-7).
  SA10 (sensitivity): ``--b1-fixed-sfm`` starts from the reference SfM poses and keeps them fixed.
* B2: reference SfM poses and sparse points, 30,000 steps, poses fixed; 60 s condition only.
* X-REF (T-017, **exploratory, not a p0_eval configuration**): "feed-forward output + short gsplat optimisation".
  Same loop as B1 (pose refinement on), but the source model, the step count and the initialisation come from the
  config name ``<FROM>-R<steps>-<init>`` (e.g. ``MA-R300-fused``, ``PI3-R1000-lowop``), and the densification
  schedule is scaled to the step count (B1's defaults would never refine in 300 steps). B1 (3,000 steps,
  DefaultStrategy defaults) is unchanged; results of X-REF never carry method code B1, so the protocol analysis
  (research/analysis, which selects ``method == "B1"``) does not see them.
  init ``fused``: the source model's scored Gaussians (frozen v1 point -> Gaussian rule, voxel merged).
  init ``lowop``: the source model's per-frame points without the voxel merge (``frame_points.npz``, written by
  point-map wrappers when PW_FRAME_POINTS_MAX > 0), each at opacity 0.3, pruned more eagerly, so the ghost layers that
  the 5 % cross-frame depth disagreement makes (HD-39) can fade and be pruned during the optimisation.

Loss 0.8 L1 + 0.2 (1 - SSIM), gsplat ``DefaultStrategy`` densification, SH degree 3,
seed 0. Only the input frames are used (the worker's staging folder).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from contracts import conventions as cv
from recon.eval.gaussians import Gaussians, K_matrix, from_points
from recon.eval.methods.base import Method, MethodOutput, MethodSpec, list_inputs

B_PARAMS = {
    "B1": {"steps": 3000, "pose_opt": True, "lr_pose_rot": 1e-4, "lr_pose_trans": "1e-4 x scene size", "init": "selected model output"},
    "B2": {"steps": 30000, "pose_opt": False, "init": "reference SfM sparse points"},
    "common": {"loss": "0.8 L1 + 0.2 (1-SSIM)", "strategy": "gsplat DefaultStrategy", "sh_degree": 3, "seed": 0,
               "lr": {"means": "1.6e-4 x scene size", "scales": 5e-3, "quats": 1e-3, "opacities": 5e-2, "sh0": 2.5e-3, "shN": 2.5e-3 / 20}},
}

# --------------------------------------------------------------------------- X-REF (T-017, exploratory)
REFINE_INITS = ("fused", "lowop")
REFINE_LOWOP_OPACITY = 0.3
REFINE_PARAMS = {
    "exploratory": True,
    "note": "T-017 exploration of 'feed-forward + short optimisation'; NOT p0_eval B1 (B1 = 3,000 steps, DefaultStrategy defaults)",
    "config": "<FROM>-R<steps>-<init>; FROM = feed-forward code without 'FF-'; init fused | lowop",
    "pose_opt": True, "lr_pose_rot": 1e-4, "lr_pose_trans": "1e-4 x scene size",
    "schedule": "refine_start = min(500, max(50, steps // 6)); refine_every = min(100, max(25, steps // 12)); "
                "refine_stop = 0.9 x steps; reset_every > steps (no opacity reset); SH degree +1 every 1000 steps (as B1)",
    "init": {"fused": "source run's gaussians.ply (frozen v1 rule)",
             "lowop": f"source run's frame_points.npz (per-frame points, no voxel merge), opacity {REFINE_LOWOP_OPACITY}, prune_opa 0.02"},
    "prune_opa": {"fused": 0.005, "lowop": 0.02},
    "timing": "infer stage = optimisation loop only (no evaluation or saving inside); CUDA / gsplat JIT warmed in load()",
}


def refine_config(source: str, steps: int, init: str = "fused") -> str:
    """Config name of one X-REF run: FF-MA, 300, fused -> MA-R300-fused."""
    if not source.startswith("FF-") or len(source) <= 3:
        raise ValueError(f"X-REF source must be a feed-forward code FF-*, got {source!r}")
    if init not in REFINE_INITS:
        raise ValueError(f"X-REF init must be one of {REFINE_INITS}, got {init!r}")
    if int(steps) < 1 or int(steps) > 30000:
        raise ValueError(f"X-REF steps must be 1..30000, got {steps}")
    return f"{source[3:]}-R{int(steps)}-{init}"


def parse_refine_config(config: str) -> tuple[str, int, str]:
    """MA-R300-fused -> ("FF-MA", 300, "fused"). Raises ValueError for anything else."""
    parts = str(config).split("-")
    if len(parts) != 3 or not parts[0] or not parts[0].isalnum() or not parts[1].startswith("R") or not parts[1][1:].isdigit():
        raise ValueError(f"not an X-REF config (<FROM>-R<steps>-<init>): {config!r}")
    source, steps, init = "FF-" + parts[0], int(parts[1][1:]), parts[2]
    if refine_config(source, steps, init) != config:
        raise ValueError(f"not a canonical X-REF config: {config!r}")
    return source, steps, init


def expand_refine_configs(sources, steps, inits=("fused",)) -> list[str]:
    """REFINE_FROM x REFINE_STEPS x REFINE_INIT -> config names, source-major (all runs of one source together),
    duplicates removed, order kept."""
    out = []
    for src in sources:
        for init in inits:
            for n in steps:
                c = refine_config(str(src).strip(), int(n), str(init).strip())
                if c not in out:
                    out.append(c)
    return out


def refine_schedule(steps: int, init: str = "fused") -> dict:
    """DefaultStrategy arguments of one X-REF run (see REFINE_PARAMS['schedule'])."""
    steps = int(steps)
    return {"refine_start_iter": min(500, max(50, steps // 6)), "refine_every": min(100, max(25, steps // 12)),
            "refine_stop_iter": max(1, int(0.9 * steps)), "reset_every": 10 * steps + 1,
            "prune_opa": REFINE_PARAMS["prune_opa"][init]}


def pose_delta(c2w0: np.ndarray, c2w1: np.ndarray, scene: float) -> dict:
    """RMS rotation (deg) and camera-centre shift between the initial and the optimised poses (same world)."""
    c2w0, c2w1 = np.asarray(c2w0, float), np.asarray(c2w1, float)
    R = np.einsum("nji,njk->nik", c2w0[:, :3, :3], c2w1[:, :3, :3])
    ang = np.degrees(np.arccos(np.clip((np.trace(R, axis1=1, axis2=2) - 1.0) / 2.0, -1.0, 1.0)))
    dt = np.linalg.norm(c2w1[:, :3, 3] - c2w0[:, :3, 3], axis=1)
    rms_t = float(np.sqrt(np.mean(dt ** 2)))
    return {"rot_rms_deg": float(np.sqrt(np.mean(ang ** 2))), "rot_max_deg": float(ang.max()), "trans_rms": rms_t,
            "trans_rms_rel_scene": rms_t / max(float(scene), 1e-12), "trans_max": float(dt.max()), "scene_size": float(scene),
            "note": "initial (source model) vs optimised camera-to-world, method world; trans relative to the median camera-to-Gaussian distance"}


def lowop_gaussians(init_dir: Path):
    """Per-frame points of the source run (frame_points.npz) as Gaussians at opacity REFINE_LOWOP_OPACITY."""
    fp = Path(init_dir) / "frame_points.npz"
    if not fp.is_file():
        raise FileNotFoundError(f"X-REF init lowop needs {fp} (run the source model with PW_FRAME_POINTS_MAX > 0; "
                                "native-Gaussian models have no per-frame points)")
    z = np.load(fp)
    g = from_points(z["points"].astype(np.float64), z["colors"].astype(np.float64) / 255.0, z["radius"].astype(np.float64),
                    opacity=REFINE_LOWOP_OPACITY)
    return g, {"n_points": int(len(z["points"])), "n_frames": int(len(np.unique(z["frame"]))),
               "stride_max": int(z["stride"].max()) if "stride" in z.files else None}


SPEC_XREF = MethodSpec(
    code="X-REF", name="FF + short gsplat (exploratory)", kind="explore",
    repo="https://github.com/nerfstudio-project/gsplat", weights="-", license_code="Apache-2.0", license_weights="-",
    install="as B1", env="ff", phase=1, configs=(), output="gaussians", input_long_side=0, notes=json.dumps(REFINE_PARAMS))

SPEC_B1 = MethodSpec(
    code="B1", name="gsplat short 3DGS (3k, pose refine)", kind="baseline",
    repo="https://github.com/nerfstudio-project/gsplat", weights="-", license_code="Apache-2.0", license_weights="-",
    install="pip install gsplat (prebuilt wheel matching torch/CUDA) or from source", env="ff", phase=1,
    configs=("C-img",), output="gaussians", input_long_side=0, notes=json.dumps(B_PARAMS["B1"]))
SPEC_B2 = MethodSpec(
    code="B2", name="SfM + 3DGS full (30k)", kind="baseline",
    repo="https://github.com/nerfstudio-project/gsplat", weights="-", license_code="Apache-2.0", license_weights="-",
    install="as B1", env="ff", phase=1, configs=("C-img",), output="gaussians", input_long_side=0, notes=json.dumps(B_PARAMS["B2"]))


def _load_images(files, long_side: int = 0):
    out = []
    for f in files:
        im = Image.open(f).convert("RGB")
        if long_side and max(im.size) > long_side:
            s = long_side / max(im.size)
            im = im.resize((round(im.size[0] * s), round(im.size[1] * s)), Image.BOX)
        out.append(np.asarray(im, np.float32) / 255.0)
    return out


class GsplatTrainer(Method):
    def __init__(self, which: str = "B1", init_dir: Optional[Path] = None, sfm_dir: Optional[Path] = None,
                 steps: Optional[int] = None, train_long_side: int = 1024):
        if which not in ("B1", "B2", "X-REF"):
            raise ValueError(f"unknown gsplat method {which}")
        self.which = which
        self.spec = {"B1": SPEC_B1, "B2": SPEC_B2, "X-REF": SPEC_XREF}[which]
        self.init_dir = Path(init_dir) if init_dir else None
        self.sfm_dir = Path(sfm_dir) if sfm_dir else None
        self.steps = steps or (B_PARAMS[which]["steps"] if which in B_PARAMS else None)
        self.train_long_side = train_long_side
        self.step_hook = None  # L-005: called with the step index before every step (live.refiner hands the GPU back there); None = off

    def load(self, device: str = "cuda") -> None:
        import torch

        self.torch = torch
        self.device = device
        torch.manual_seed(0)
        np.random.seed(0)
        if self.which == "X-REF" and device != "cpu":
            # T-017: CUDA context + gsplat kernels (JIT-built on first use from the PyPI wheel) before the timed loop
            from gsplat import rasterization

            dev = torch.device(device)
            o = lambda *s_: torch.ones(*s_, device=dev)  # noqa: E731
            K = torch.tensor([[[8.0, 0, 8], [0, 8.0, 8], [0, 0, 1]]], device=dev)
            V = torch.eye(4, device=dev)[None]
            V[0, 2, 3] = 2.0
            rasterization(torch.zeros(1, 3, device=dev), o(1, 4) * torch.tensor([1.0, 0, 0, 0], device=dev), o(1, 3) * 0.1,
                          o(1) * 0.5, o(1, 1, 3) * 0.5, V, K, 16, 16, sh_degree=0, packed=False)
            torch.cuda.synchronize()

    def versions(self) -> dict:
        import gsplat

        return {"gsplat": getattr(gsplat, "__version__", "?"), "steps": self.steps}

    def _init(self, ids, init: str = "fused"):
        from recon.eval.session import load_sfm

        if self.which in ("B1", "X-REF"):
            if not self.init_dir:
                raise ValueError("B1 needs --b1-init <run folder of the selected model>")
            mo = MethodOutput.load(self.init_dir)
            pos = {i: T for i, T in zip(mo.frame_ids, mo.c2w)}
            ks = {i: k for i, k in zip(mo.frame_ids, mo.intrinsics)}
            missing = [i for i in ids if i not in pos]
            if missing:
                raise ValueError(f"{self.which}: source run has no pose for input frames {missing[:5]} (was it run on the same split?)")
            g = mo.gaussians
            if init == "lowop":
                g, self.init_info = lowop_gaussians(self.init_dir)
            return g, np.stack([pos[i] for i in ids]), [ks[i] for i in ids]
        ref = load_sfm(self.sfm_dir)
        pos = ref.pose_of()
        if ref.points is None or len(ref.points) == 0:
            raise ValueError("B2 needs reference sparse points (points3d.npy in the sfm folder)")
        intr = json.loads((self.sfm_dir / "intrinsics.json").read_text())
        k = {key: intr[key] for key in ("fx", "fy", "cx", "cy")}
        cols = np.load(self.sfm_dir / "points3d_rgb.npy") / 255.0 if (self.sfm_dir / "points3d_rgb.npy").is_file() else np.full((len(ref.points), 3), 0.5)
        from scipy.spatial import cKDTree

        d = cKDTree(ref.points).query(ref.points, k=4)[0][:, 1:].mean(1)
        return from_points(ref.points, cols, np.maximum(d, 1e-4), opacity=0.1), np.stack([pos[i] for i in ids]), [k] * len(ids)

    def run(self, input_dir: Path, config: str = "C-img", poses_in=None, intr_in=None, timer=None) -> MethodOutput:
        from contextlib import nullcontext

        import torch
        import torch.nn.functional as F
        from gsplat import rasterization
        from gsplat.strategy import DefaultStrategy

        st = timer.stage if timer else (lambda name: nullcontext())
        dev = torch.device(self.device)
        steps, init, source, sched = self.steps, "fused", None, None
        self.init_info = {}
        if self.which == "X-REF":
            source, steps, init = parse_refine_config(config)
            sched = refine_schedule(steps, init)
        with st("preprocess"):
            files = list_inputs(input_dir)
            ids = [int(f.stem) for f in files]
            g0, c2w0, ks = self._init(ids, init)
            imgs = _load_images(files, self.train_long_side)
            H, W = imgs[0].shape[:2]
            full_w, full_h = Image.open(files[0]).size
            sx, sy = W / full_w, H / full_h
            Ks = torch.tensor(np.stack([K_matrix({"fx": k["fx"] * sx, "fy": k["fy"] * sy, "cx": k["cx"] * sx, "cy": k["cy"] * sy}) for k in ks]),
                              dtype=torch.float32, device=dev)
            V0 = torch.tensor(np.stack([np.linalg.inv(cv.gl_c2w_to_cv_c2w(T)) for T in c2w0]), dtype=torch.float32, device=dev)
            gt = torch.tensor(np.stack(imgs), dtype=torch.float32, device=dev)
            scene = float(np.median(np.linalg.norm(g0.means - c2w0[:, None, :3, 3].mean(0), axis=1)))
            sh_deg = 3
            nsh = (sh_deg + 1) ** 2
            f32 = lambda a: torch.nn.Parameter(torch.tensor(np.asarray(a), dtype=torch.float32, device=dev))  # noqa: E731
            params = torch.nn.ParameterDict({
                "means": f32(g0.means), "scales": f32(g0.log_scales), "quats": f32(g0.quats_wxyz),
                "opacities": f32(g0.opacity_logit), "sh0": f32(g0.sh0[:, None, :]),
                "shN": f32(np.zeros((len(g0), nsh - 1, 3))),
            })
            lrs = {"means": 1.6e-4 * scene, "scales": 5e-3, "quats": 1e-3, "opacities": 5e-2, "sh0": 2.5e-3, "shN": 2.5e-3 / 20}
            opts = {k: torch.optim.Adam([{"params": params[k], "lr": lr, "name": k}], eps=1e-15) for k, lr in lrs.items()}
            strategy = DefaultStrategy(verbose=False, **(sched or {}))
            strategy.check_sanity(params, opts)
            sstate = strategy.initialize_state(scene_scale=scene)
            pose_opt = self.which in ("B1", "X-REF")
            dpose = torch.nn.Parameter(torch.zeros(len(ids), 6, device=dev))
            popt = torch.optim.Adam([{"params": [dpose], "lr": 1e-4}]) if pose_opt else None

        def views(idx):
            if not pose_opt:
                return V0[idx]
            w, t = dpose[idx, :3], dpose[idx, 3:] * scene
            z = torch.zeros_like(w[:, 0])
            Wx = torch.stack([torch.stack([z, -w[:, 2], w[:, 1]], -1), torch.stack([w[:, 2], z, -w[:, 0]], -1),
                              torch.stack([-w[:, 1], w[:, 0], z], -1)], 1)
            D = torch.eye(4, device=dev).repeat(len(idx), 1, 1)
            D[:, :3, :3] = torch.linalg.matrix_exp(Wx)
            D[:, :3, 3] = t
            return D @ V0[idx]

        def ssim_loss(a, b):
            x, y = a.permute(0, 3, 1, 2), b.permute(0, 3, 1, 2)
            g1 = torch.exp(-((torch.arange(11, device=dev) - 5.0) ** 2) / 4.5)
            g1 = g1 / g1.sum()
            win = (g1[:, None] @ g1[None])[None, None].repeat(3, 1, 1, 1)
            f = lambda z: F.conv2d(z, win, padding=5, groups=3)  # noqa: E731
            mx, my = f(x), f(y)
            vx, vy, cxy = f(x * x) - mx ** 2, f(y * y) - my ** 2, f(x * y) - mx * my
            s = ((2 * mx * my + 1e-4) * (2 * cxy + 9e-4)) / ((mx ** 2 + my ** 2 + 1e-4) * (vx + vy + 9e-4))
            return 1 - s.mean()

        marks = sorted({m for m in (100, 300, 1000, 3000, 10000) if m < steps} | {steps})
        mark_s = {}
        with st("infer"):
            t_loop = time.perf_counter()
            gen = torch.Generator(device="cpu").manual_seed(0)
            for step in range(steps):
                if self.step_hook is not None:
                    self.step_hook(step)
                i = int(torch.randint(len(ids), (1,), generator=gen))
                idx = torch.tensor([i], device=dev)
                colors = torch.cat([params["sh0"], params["shN"]], 1)
                rgb, alpha, info = rasterization(params["means"], params["quats"], torch.exp(params["scales"]),
                                                 torch.sigmoid(params["opacities"]), colors, views(idx), Ks[idx], W, H,
                                                 sh_degree=min(step // 1000, sh_deg), packed=False)
                strategy.step_pre_backward(params, opts, sstate, step, info)
                loss = 0.8 * (rgb - gt[idx]).abs().mean() + 0.2 * ssim_loss(rgb.clamp(0, 1), gt[idx])
                loss.backward()
                for o in opts.values():
                    o.step()
                    o.zero_grad(set_to_none=True)
                if popt:
                    popt.step()
                    popt.zero_grad(set_to_none=True)
                strategy.step_post_backward(params, opts, sstate, step, info, packed=False)
                if self.which == "X-REF" and step + 1 in marks:  # a handful of syncs per run, nothing else in the loop
                    if dev.type == "cuda":
                        torch.cuda.synchronize()
                    mark_s[str(step + 1)] = time.perf_counter() - t_loop
            loop_s = time.perf_counter() - t_loop
        with st("postprocess"):
            with torch.no_grad():
                Vf = views(torch.arange(len(ids), device=dev)).cpu().numpy().astype(np.float64)
                c2w = np.stack([cv.cv_c2w_to_gl_c2w(np.linalg.inv(V)) for V in Vf])
                q = params["quats"].detach().cpu().numpy().astype(np.float64)
                g = Gaussians(params["means"].detach().cpu().numpy().astype(np.float64),
                              params["scales"].detach().cpu().numpy().astype(np.float64),
                              q / np.linalg.norm(q, axis=1, keepdims=True),
                              params["opacities"].detach().cpu().numpy().astype(np.float64),
                              params["sh0"].detach().cpu().numpy()[:, 0].astype(np.float64),
                              params["shN"].detach().cpu().numpy().astype(np.float64))
        extra = {"steps": steps, "pose_opt": pose_opt, "train_hw": [H, W], "which": self.which}
        if self.which == "X-REF":
            extra["refine"] = {"exploratory": True, "from": source, "steps": steps, "init": init, "config": config,
                               "schedule": sched, "n_gaussians_init": int(len(g0)), "n_gaussians_final": int(len(g)),
                               "init_info": self.init_info, "loop_s": float(loop_s), "loop_s_at_step": mark_s,
                               "ms_per_step": 1000.0 * float(loop_s) / max(steps, 1), "train_hw": [H, W],
                               "pose_delta": pose_delta(c2w0, c2w, scene), "params": REFINE_PARAMS}
        return MethodOutput(ids, c2w, list(ks), g, extra)
