"""FF-MA: MapAnything (facebookresearch/map-anything). Supports C-img and C-pose (A path)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.methods.base import Method, MethodOutput, MethodSpec, input_long_side, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import frame_grid_max, k_from_matrix, opencv_c2w_list_to_gl, output_from_pointmaps, to_numpy

SPEC = MethodSpec(
    code="FF-MA",
    name="MapAnything",
    kind="feedforward",
    repo="https://github.com/facebookresearch/map-anything",
    weights="facebook/map-anything",
    alt_weights={"apache": "facebook/map-anything-apache"},
    license_code="Apache-2.0",
    license_weights="CC-BY-NC-4.0 (facebook/map-anything); Apache-2.0 (facebook/map-anything-apache)",
    install="conda/uv python 3.12; pip install -e . (repo); torch per system",
    env="ff",
    phase=1,
    configs=("C-img", "C-pose"),
    output="points",
    metric_scale=True,
    input_long_side=518,
    notes="infer(memory_efficient_inference=True, use_amp=True, amp_dtype=bf16, apply_mask=True, mask_edges=True, "
          "apply_confidence_mask=False) = upstream defaults; points kept where pred['mask'].",
)


class MapAnythingMethod(Method):
    spec = SPEC

    def __init__(self, weights: Optional[str] = None):
        self.weights = weights or SPEC.weights

    def load(self, device: str = "cuda") -> None:
        import torch
        from mapanything.models import MapAnything

        self.torch = torch
        self.device = device
        self.model = MapAnything.from_pretrained(self.weights).to(device).eval()

    def versions(self) -> dict:
        import mapanything

        return {"package": getattr(mapanything, "__version__", "git"), "weights": self.weights}

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        from contextlib import nullcontext

        from mapanything.utils.image import preprocess_inputs

        from contracts import conventions as cv
        from recon.eval.gaussians import K_matrix, scale_intrinsics

        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            long_side = input_long_side(SPEC.input_long_side, SPEC.patch)  # L-003: per-call resolution, default = spec
            prepped = [resize_to_patch_grid(f, long_side, SPEC.patch) for f in files]
            h, w = prepped[0].array.shape[:2]
            views = []
            for p in prepped:
                v = {"img": self.torch.from_numpy((p.array * 255).round().astype(np.uint8))}
                if config == "C-pose":
                    if not poses_in or not intr_in:
                        raise ValueError("C-pose needs device poses and intrinsics")
                    k = scale_intrinsics(intr_in, p.sx, p.sy)
                    v["intrinsics"] = self.torch.tensor(K_matrix(k), dtype=self.torch.float32)
                    v["camera_poses"] = self.torch.tensor(cv.gl_c2w_to_cv_c2w(poses_in[p.frame_id]), dtype=self.torch.float32)
                    v["is_metric_scale"] = self.torch.tensor([True])
                views.append(v)
            views = preprocess_inputs(views, resize_mode="fixed_size", size=(w, h))
        with st("infer"):
            preds = self.model.infer(views, memory_efficient_inference=True, use_amp=True, amp_dtype="bf16",
                                     apply_mask=True, mask_edges=True, apply_confidence_mask=False, confidence_percentile=10)
        with st("postprocess"):
            pts = np.stack([to_numpy(p["pts3d"])[0] for p in preds])
            c2w_cv = np.stack([to_numpy(p["camera_poses"])[0] for p in preds])
            ks = [k_from_matrix(to_numpy(p["intrinsics"])[0]) for p in preds]
            mask = np.stack([to_numpy(p["mask"])[0].reshape(pts.shape[1:3]) > 0.5 for p in preds])
            if pts.shape[1:3] != (h, w):
                raise RuntimeError(f"MapAnything returned {pts.shape[1:3]}, expected {(h, w)} (preprocessing changed the size)")
            scale = to_numpy(preds[0].get("metric_scaling_factor", np.array([np.nan]))).reshape(-1)[0]
            conf = None
            if frame_grid_max() > 0 and all("conf" in p for p in preds):  # L-003: only for the live pixel-lattice points
                conf = np.stack([to_numpy(p["conf"])[0] for p in preds])
                conf = conf.reshape(mask.shape) if conf.size == mask.size else None
            out = output_from_pointmaps(prepped, pts, opencv_c2w_list_to_gl(c2w_cv), ks, mask,
                                        {"metric_scaling_factor": float(scale), "model_hw": [h, w], "config": config},
                                        model_input=views[0].get("img"), conf=conf)
        return out
