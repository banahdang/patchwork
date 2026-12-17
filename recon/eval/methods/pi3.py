"""FF-PI3: pi3 (yyfz/Pi3). Outputs OpenCV camera-to-world poses and point maps; no intrinsics,
so the focal length is fitted to the local point map (principal point at the centre)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.methods.base import Method, MethodOutput, MethodSpec, focal_from_local_points, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import opencv_c2w_list_to_gl, output_from_pointmaps, to_numpy

SPEC = MethodSpec(
    code="FF-PI3",
    name="pi3",
    kind="feedforward",
    repo="https://github.com/yyfz/Pi3",
    weights="yyfz233/Pi3",
    alt_weights={"pi3x": "yyfz233/Pi3X (CC-BY-NC-4.0; pose/intrinsics conditioning, approx. metric)"},
    license_code="BSD-3-Clause style (repo LICENSE, 'the authors')",
    license_weights="BSD-2-Clause (yyfz233/Pi3); CC-BY-NC-4.0 (yyfz233/Pi3X)",
    install="pip install -r requirements.txt (torch 2.5.1 pinned upstream); repo on PYTHONPATH",
    env="ff",
    phase=1,
    configs=("C-img",),
    output="points",
    metric_scale=False,
    input_long_side=518,
    notes="Input [0,1] (B,N,3,H,W); conf = sigmoid(logits) > 0.1 (upstream example threshold) and non-edge.",
)


class Pi3Method(Method):
    spec = SPEC

    def __init__(self, weights: Optional[str] = None):
        self.weights = weights or SPEC.weights

    def load(self, device: str = "cuda") -> None:
        import torch

        self.torch = torch
        self.device = device
        if "Pi3X" in self.weights:
            from pi3.models.pi3x import Pi3X as Model
        else:
            from pi3.models.pi3 import Pi3 as Model
        self.model = Model.from_pretrained(self.weights).to(device).eval()
        self.dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.get_device_capability()[0] >= 8 else torch.float16

    def versions(self) -> dict:
        return {"weights": self.weights}

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        from contextlib import nullcontext

        if config != "C-img":
            raise ValueError("pi3 (base) has no pose input; Pi3X conditioning is not wired yet")
        torch = self.torch
        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            prepped = [resize_to_patch_grid(f, SPEC.input_long_side, SPEC.patch) for f in files]
            imgs = torch.from_numpy(np.stack([p.array for p in prepped])).permute(0, 3, 1, 2).to(self.device)
        with st("infer"):
            with torch.no_grad(), torch.amp.autocast("cuda", dtype=self.dtype):
                res = self.model(imgs[None])
        with st("postprocess"):
            pts = to_numpy(res["points"])[0]
            local = to_numpy(res["local_points"])[0]
            conf = 1.0 / (1.0 + np.exp(-to_numpy(res["conf"])[0][..., 0]))
            c2w = opencv_c2w_list_to_gl(to_numpy(res["camera_poses"])[0])
            h, w = pts.shape[1:3]
            mask = conf > 0.1
            ks = [focal_from_local_points(local[i], w, h, mask[i]) for i in range(len(prepped))]
            out = output_from_pointmaps(prepped, pts, c2w, ks, mask, {"model_hw": [h, w], "intrinsics": "fitted from local points", "config": config},
                                        model_input=imgs[0])
        return out
