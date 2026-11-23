"""FF-AS: AnySplat (InternRobotics/AnySplat). Native Gaussians; separate environment (torch 2.2, cu121, py3.10).

Read from the upstream code (2025, commit recorded at bootstrap):
* ``model.inference(images in [0,1], (1,V,3,448,448))`` -> (gaussians, pred_context_pose)
* ``pred_context_pose['extrinsic']`` = inverse of VGGT world-to-camera -> **OpenCV camera-to-world**
* ``pred_context_pose['intrinsic']`` = rows normalised by width / height
* ``gaussians.rotations`` are x, y, z, w (upstream ``export_ply`` converts with scipy),
  ``gaussians.scales`` are activated (positive), ``gaussians.opacities`` are in [0, 1]
  (upstream ``export_ply`` writes them without inverse sigmoid, so we build the PLY ourselves).
* Images: short side -> 448 and centre crop 448 x 448 (``src.utils.image.process_image``); the
  harness renders held-out frames at full frame size, so areas outside the crop show as holes.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.gaussians import Gaussians, logit
from recon.eval.methods.base import Method, MethodOutput, MethodSpec, center_crop_square, list_inputs
from recon.eval.methods.common import opencv_c2w_list_to_gl, to_numpy

SPEC = MethodSpec(
    code="FF-AS",
    name="AnySplat",
    kind="feedforward",
    repo="https://github.com/InternRobotics/AnySplat",
    weights="lhjiang/anysplat",
    license_code="MIT",
    license_weights="MIT",
    install="python 3.10; torch 2.2.0 cu121; pip install -r requirements.txt (pytorch3d from git, gsplat 1.4.0 wheel)",
    env="anysplat",
    phase=2,
    configs=("C-img",),
    output="gaussians",
    metric_scale=False,
    input_long_side=448,
    notes="Heavy install (pytorch3d build). Phase 2: added after the first three models run.",
)


class AnySplatMethod(Method):
    spec = SPEC

    def __init__(self, weights: Optional[str] = None):
        self.weights = weights or SPEC.weights

    def load(self, device: str = "cuda") -> None:
        import torch

        root = os.environ.get("ANYSPLAT_ROOT")
        if root and root not in sys.path:
            sys.path.insert(0, root)
        from src.model.model.anysplat import AnySplat

        self.torch = torch
        self.device = device
        self.model = AnySplat.from_pretrained(self.weights).to(device).eval()
        for p in self.model.parameters():
            p.requires_grad = False

    def versions(self) -> dict:
        return {"weights": self.weights, "root": os.environ.get("ANYSPLAT_ROOT")}

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        from contextlib import nullcontext

        if config != "C-img":
            raise ValueError("AnySplat has no pose input")
        torch = self.torch
        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            prepped = [center_crop_square(f, SPEC.input_long_side) for f in files]
            imgs = torch.from_numpy(np.stack([p.array for p in prepped])).permute(0, 3, 1, 2)[None].to(self.device)
        with st("infer"):
            with torch.no_grad():
                gs, pose = self.model.inference(imgs)
        with st("postprocess"):
            side = SPEC.input_long_side
            c2w = opencv_c2w_list_to_gl(to_numpy(pose["extrinsic"])[0])
            kn = to_numpy(pose["intrinsic"])[0]
            ks = [{"fx": float(K[0, 0] * side), "fy": float(K[1, 1] * side), "cx": float(K[0, 2] * side), "cy": float(K[1, 2] * side)} for K in kn]
            q = to_numpy(gs.rotations)[0]
            q = q / np.linalg.norm(q, axis=1, keepdims=True)
            harm = to_numpy(gs.harmonics)[0]  # (N, 3, d_sh)
            g = Gaussians(
                means=to_numpy(gs.means)[0].astype(np.float64),
                log_scales=np.log(np.maximum(to_numpy(gs.scales)[0], 1e-12)).astype(np.float64),
                quats_wxyz=np.c_[q[:, 3:], q[:, :3]].astype(np.float64),
                opacity_logit=logit(to_numpy(gs.opacities)[0]),
                sh0=harm[..., 0].astype(np.float64),
                shN=np.transpose(harm[..., 1:], (0, 2, 1)).astype(np.float64) if harm.shape[-1] > 1 else None,
            )
            out = MethodOutput([p.frame_id for p in prepped], c2w, [p.to_full(k) for p, k in zip(prepped, ks)], g,
                               {"model_hw": [side, side], "crop": "center 448", "config": config})
        return out
