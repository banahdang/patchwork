"""FF-DA3: Depth Anything 3 (ByteDance-Seed/Depth-Anything-3).

T-003 finding for p0_eval 4.1: ``DepthAnything3.inference`` accepts ``extrinsics`` and
``intrinsics`` (pose conditioning) for the any-view models (GIANT/LARGE/NESTED, "Pose Cond."
in the model card) -> C-pose is possible on the A path. Output extrinsics are OpenCV
world-to-camera (README), shape (N,3,4) or (N,4,4).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from recon.eval.methods.base import Method, MethodOutput, MethodSpec, Prepped, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import confidence_mask, k_from_matrix, opencv_w2c_list_to_gl, output_from_pointmaps

SPEC = MethodSpec(
    code="FF-DA3",
    name="Depth Anything 3",
    kind="feedforward",
    repo="https://github.com/ByteDance-Seed/Depth-Anything-3",
    weights="depth-anything/DA3NESTED-GIANT-LARGE-1.1",
    alt_weights={"apache_small": "depth-anything/DA3-BASE", "deprecated": "depth-anything/DA3NESTED-GIANT-LARGE"},
    license_code="Apache-2.0",
    license_weights="CC-BY-NC-4.0 (NESTED/GIANT/LARGE); Apache-2.0 (DA3-BASE, DA3-SMALL, DA3METRIC-LARGE, DA3MONO-LARGE)",
    install="pip install xformers 'torch>=2' torchvision; pip install -e . (repo); gsplat pinned commit for the GS head",
    env="da3",
    phase=1,
    configs=("C-img", "C-pose"),
    output="points",
    metric_scale=True,
    input_long_side=504,
    notes="process_res=504 (upstream default), ref_view_strategy=saddle_balanced; points from depth + predicted cameras; "
          "mask = conf >= its 40th percentile (upstream GLB export default conf_thresh_percentile=40), sky removed when given. "
          "GS head (infer_gs=True) is a later option (needs gsplat commit pinned by DA3).",
)


class DA3Method(Method):
    spec = SPEC

    def __init__(self, weights: Optional[str] = None):
        self.weights = weights or SPEC.weights

    def load(self, device: str = "cuda") -> None:
        import torch
        from depth_anything_3.api import DepthAnything3

        self.torch = torch
        self.model = DepthAnything3.from_pretrained(self.weights).to(device=torch.device(device))

    def versions(self) -> dict:
        return {"weights": self.weights}

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        from contextlib import nullcontext

        from contracts import conventions as cv
        from recon.eval.gaussians import K_matrix, backproject_depth, scale_intrinsics

        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            # resize ourselves so DA3's own resize is the identity and the mapping is exact
            prepped = [resize_to_patch_grid(f, SPEC.input_long_side, SPEC.patch) for f in files]
            tmp = Path(tempfile.mkdtemp(prefix="da3_"))
            paths = []
            for p in prepped:
                q = tmp / f"{p.frame_id:06d}.png"
                Image.fromarray((p.array * 255).round().astype(np.uint8)).save(q)
                paths.append(str(q))
            kw = {}
            if config == "C-pose":
                if not poses_in or not intr_in:
                    raise ValueError("C-pose needs device poses and intrinsics")
                kw["extrinsics"] = np.stack([np.linalg.inv(cv.gl_c2w_to_cv_c2w(poses_in[p.frame_id])) for p in prepped]).astype(np.float32)
                kw["intrinsics"] = np.stack([K_matrix(scale_intrinsics(intr_in, p.sx, p.sy)) for p in prepped]).astype(np.float32)
        with st("infer"):
            pred = self.model.inference(paths, process_res=SPEC.input_long_side, **kw)
        with st("postprocess"):
            depth = np.asarray(pred.depth, float)
            n, h, w = depth.shape
            if (h, w) != prepped[0].array.shape[:2]:
                # DA3 resized again: rescale our mapping to its processed size
                prepped = [Prepped(p.frame_id, np.asarray(pred.processed_images[i], np.float32) / 255.0,
                                   p.sx * w / p.array.shape[1], p.sy * h / p.array.shape[0], 0, 0, p.full_size)
                           for i, p in enumerate(prepped)]
            c2w = opencv_w2c_list_to_gl(np.asarray(pred.extrinsics))
            ks = [k_from_matrix(K) for K in np.asarray(pred.intrinsics)]
            pts = np.stack([backproject_depth(depth[i], c2w[i], **ks[i]) for i in range(n)])
            valid = np.isfinite(depth) & (depth > 0)
            if getattr(pred, "sky", None) is not None:
                valid &= ~(np.asarray(pred.sky) > 0.5)
            if getattr(pred, "conf", None) is not None:
                valid &= confidence_mask(np.asarray(pred.conf), percentile=40.0)
            out = output_from_pointmaps(prepped, pts, c2w, ks, valid,
                                        {"is_metric": int(getattr(pred, "is_metric", 0)), "scale_factor": getattr(pred, "scale_factor", None),
                                         "model_hw": [h, w], "config": config},
                                        model_input=(pred.processed_images[0] if getattr(pred, "processed_images", None) is not None else None))
        return out
