"""FF-VG: VGGT (facebookresearch/vggt). Extrinsics are OpenCV world-to-camera (README)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.methods.base import Method, MethodOutput, MethodSpec, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import k_from_matrix, opencv_w2c_list_to_gl, output_from_pointmaps, to_numpy

SPEC = MethodSpec(
    code="FF-VG",
    name="VGGT",
    kind="feedforward",
    repo="https://github.com/facebookresearch/vggt",
    weights="facebook/VGGT-1B",
    alt_weights={"commercial": "facebook/VGGT-1B-Commercial (gated form)"},
    license_code="VGGT License v1 (2025-07-29; commercial use allowed except military)",
    license_weights="CC-BY-NC-4.0 (VGGT-1B); VGGT License (VGGT-1B-Commercial, gated)",
    install="pip install -r requirements.txt (torch 2.3.1 pinned upstream); pip install -e .",
    env="ff",
    phase=1,
    configs=("C-img",),
    output="points",
    metric_scale=False,
    input_long_side=518,
    notes="Own resize to 518 long side / multiples of 14 (no crop). Points from the depth head unprojected with predicted "
          "cameras (upstream recommends it over the point head); mask = depth_conf above its 50th percentile "
          "(upstream demo default conf_thres 50%).",
)


class VGGTMethod(Method):
    spec = SPEC

    def __init__(self, weights: Optional[str] = None):
        self.weights = weights or SPEC.weights

    def load(self, device: str = "cuda") -> None:
        import torch
        from vggt.models.vggt import VGGT

        self.torch = torch
        self.device = device
        self.model = VGGT.from_pretrained(self.weights).to(device).eval()
        self.dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.get_device_capability()[0] >= 8 else torch.float16

    def versions(self) -> dict:
        return {"weights": self.weights}

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        from contextlib import nullcontext

        from vggt.utils.pose_enc import pose_encoding_to_extri_intri

        from recon.eval.gaussians import backproject_depth

        if config != "C-img":
            raise ValueError("VGGT has no pose input")
        torch = self.torch
        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            prepped = [resize_to_patch_grid(f, SPEC.input_long_side, SPEC.patch) for f in files]
            imgs = torch.from_numpy(np.stack([p.array for p in prepped])).permute(0, 3, 1, 2).to(self.device)
        with st("infer"):
            with torch.no_grad(), torch.autocast("cuda", dtype=self.dtype):
                pred = self.model(imgs[None])
            extr, intr = pose_encoding_to_extri_intri(pred["pose_enc"], imgs.shape[-2:])
        with st("postprocess"):
            extr = to_numpy(extr)[0]
            ks = [k_from_matrix(K) for K in to_numpy(intr)[0]]
            depth = to_numpy(pred["depth"])[0][..., 0]
            conf = to_numpy(pred["depth_conf"])[0]
            c2w = opencv_w2c_list_to_gl(extr)
            pts = np.stack([backproject_depth(depth[i], c2w[i], **ks[i]) for i in range(len(prepped))])
            mask = (conf >= np.percentile(conf, 50)) & (depth > 0)
            out = output_from_pointmaps(prepped, pts, c2w, ks, mask, {"model_hw": list(depth.shape[1:3]), "config": config},
                                        model_input=imgs[0])
        return out
