"""FF-MA: MapAnything (facebookresearch/map-anything). Supports C-img and C-pose (A path)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

import numpy as np

from recon.eval.methods import accel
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
        self.cache = accel.FrameCache()
        self.switches = None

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

        asked = accel.from_env()  # L-008: () unless PW_MA_ACCEL is set
        if self.switches is None:
            self.switches = accel.ModelSwitches(self.torch, self.model)
        on, _ = self.switches.usable(asked)
        from contracts import conventions as cv
        from recon.eval.gaussians import K_matrix, scale_intrinsics

        st = timer.stage if timer else (lambda name: nullcontext())
        with st("preprocess"):
            files = list_inputs(input_dir)
            long_side = input_long_side(SPEC.input_long_side, SPEC.patch)  # L-003: per-call resolution, default = spec
            cached = "prep" in on and config == "C-img"
            prep_error = None
            if cached:
                def view_of(p):
                    a = p.array
                    return preprocess_inputs([{"img": self.torch.from_numpy((a * 255).round().astype(np.uint8))}],
                                             resize_mode="fixed_size", size=(a.shape[1], a.shape[0]))[0]

                try:
                    prepped, views = self.cache.get(files, long_side, SPEC.patch, view_of)
                except Exception as exc:  # noqa: BLE001 - the plain path decides whether the pictures are at fault
                    cached, prep_error, self.cache = False, accel.reason(exc), accel.FrameCache()
            if not cached:
                prepped = [resize_to_patch_grid(f, long_side, SPEC.patch) for f in files]
                views = []
            h, w = prepped[0].array.shape[:2]
            for p in [] if cached else prepped:
                v = {"img": self.torch.from_numpy((p.array * 255).round().astype(np.uint8))}
                if config == "C-pose":
                    if not poses_in or not intr_in:
                        raise ValueError("C-pose needs device poses and intrinsics")
                    k = scale_intrinsics(intr_in, p.sx, p.sy)
                    v["intrinsics"] = self.torch.tensor(K_matrix(k), dtype=self.torch.float32)
                    v["camera_poses"] = self.torch.tensor(cv.gl_c2w_to_cv_c2w(poses_in[p.frame_id]), dtype=self.torch.float32)
                    v["is_metric_scale"] = self.torch.tensor([True])
                views.append(v)
            if not cached:
                views = preprocess_inputs(views, resize_mode="fixed_size", size=(w, h))
            if prep_error:
                self.switches.drop("prep", prep_error)
        split = {}
        with st("infer"), accel.timed_forward(self.torch, self.model, accel.split_wanted(), split):
            preds = self._infer_or_fall_back(views, on, split)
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
        if split or asked:
            now, why = self.switches.usable(asked)
            out.extra["infer_split_s"] = split
            out.extra["accel"] = {"asked": list(asked), "on": list(now), "dropped": why, "frames_reused": self.cache.hits, "frames_decoded": self.cache.misses,
                                  "threads": accel.n_threads()}
        return out

    def reset_accel(self) -> None:
        """Try switches again that failed before (the warm-up of a new run)."""
        if self.switches is not None:
            self.switches.dropped = {}

    def _infer_or_fall_back(self, views, on: tuple, split: dict):
        """A failing switch must not cost the window: off with it, the same frames again, at the end the plain path."""
        failed = []
        while True:
            try:
                self.switches.set(on)
                preds = self._infer([dict(v) for v in views] if on else views, on, split)  # infer() writes into the dicts
                break
            except Exception as exc:
                bad = exc.switch if isinstance(exc, accel.SwitchError) else next((s for s in accel.FALL_ORDER if s in on), None)
                if bad is None:
                    raise  # the plain path fails too: not the switches' fault
                failed.append((bad, accel.reason(exc)))
            on = tuple(s for s in on if s != bad)
            split.pop("mask", None)
            self.switches.free()
        for s, why in failed:
            self.switches.drop(s, why)
        return preds

    def _infer(self, views, on: tuple, split: dict):
        """``model.infer`` with the settings of the spec; L-008 switches change how, not what is asked for."""
        own_mask = "mask_threads" in on or "mask_gpu" in on
        preds = self.model.infer(views, memory_efficient_inference="direct" not in on, use_amp=True, amp_dtype="fp16" if "fp16" in on else "bf16",
                                 apply_mask=not own_mask, mask_edges=not own_mask, apply_confidence_mask=False, confidence_percentile=10)
        if own_mask:  # upstream computes this one after the other on the CPU, inside infer()
            try:
                t = time.perf_counter()
                self._own_mask(preds, "mask_gpu" in on)
                split["mask"] = time.perf_counter() - t
            except Exception as exc:
                raise accel.SwitchError("mask_gpu" if "mask_gpu" in on else "mask_threads", exc) from None
        return preds

    def _own_mask(self, preds, gpu: bool) -> None:
        torch = self.torch
        valid = torch.cat([p["non_ambiguous_mask"] for p in preds]).bool()
        pts, depth = torch.cat([p["pts3d"] for p in preds]), torch.cat([p["depth_z"] for p in preds])[..., 0]
        if gpu:
            m = accel.edge_masks_torch(torch, pts, depth, valid).cpu()
        else:
            m = torch.from_numpy(np.stack(accel.edge_masks_threads(list(pts.cpu().numpy()), list(depth.cpu().numpy()), list(valid.cpu().numpy()))))
        for p, one in zip(preds, m):
            p["mask"] = one[None, ..., None]
