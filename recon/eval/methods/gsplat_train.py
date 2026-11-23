"""Baselines B1 / B2: 3DGS optimisation with gsplat (nerfstudio-project/gsplat, Apache-2.0).

* B1 (p0_eval 4.1, rc3): start from the **selected feed-forward model's** Gaussians and poses
  (its run folder), optimise 3,000 steps with **joint pose refinement** (pose lr frozen here:
  rotation 1e-4, translation 1e-4 x scene size). No reference SfM poses (W-7).
  SA10 (sensitivity): ``--b1-fixed-sfm`` starts from the reference SfM poses and keeps them fixed.
* B2: reference SfM poses and sparse points, 30,000 steps, poses fixed; 60 s condition only.

Loss 0.8 L1 + 0.2 (1 - SSIM), gsplat ``DefaultStrategy`` densification, SH degree 3,
seed 0. Only the input frames are used (the worker's staging folder).
"""

from __future__ import annotations

import json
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
        self.which = which
        self.spec = SPEC_B1 if which == "B1" else SPEC_B2
        self.init_dir = Path(init_dir) if init_dir else None
        self.sfm_dir = Path(sfm_dir) if sfm_dir else None
        self.steps = steps or B_PARAMS[which]["steps"]
        self.train_long_side = train_long_side

    def load(self, device: str = "cuda") -> None:
        import torch

        self.torch = torch
        self.device = device
        torch.manual_seed(0)
        np.random.seed(0)

    def versions(self) -> dict:
        import gsplat

        return {"gsplat": getattr(gsplat, "__version__", "?"), "steps": self.steps}

    def _init(self, ids):
        from recon.eval.session import load_sfm

        if self.which == "B1":
            if not self.init_dir:
                raise ValueError("B1 needs --b1-init <run folder of the selected model>")
            mo = MethodOutput.load(self.init_dir)
            pos = {i: T for i, T in zip(mo.frame_ids, mo.c2w)}
            ks = {i: k for i, k in zip(mo.frame_ids, mo.intrinsics)}
            return mo.gaussians, np.stack([pos[i] for i in ids]), [ks[i] for i in ids]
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
        with st("preprocess"):
            files = list_inputs(input_dir)
            ids = [int(f.stem) for f in files]
            g0, c2w0, ks = self._init(ids)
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
            strategy = DefaultStrategy(verbose=False)
            strategy.check_sanity(params, opts)
            sstate = strategy.initialize_state(scene_scale=scene)
            pose_opt = self.which == "B1"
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

        with st("infer"):
            gen = torch.Generator(device="cpu").manual_seed(0)
            for step in range(self.steps):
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
        return MethodOutput(ids, c2w, list(ks), g, {"steps": self.steps, "pose_opt": pose_opt, "train_hw": [H, W], "which": self.which})
