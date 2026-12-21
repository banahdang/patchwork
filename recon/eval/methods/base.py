"""Method wrapper interface.

A wrapper turns the **input frames only** (a staging folder that holds nothing else)
into a :class:`MethodOutput` in the method's own world frame:

* camera-to-world poses of the input frames in the session convention
  (OpenGL camera axes; conversions via ``contracts.conventions`` only),
* intrinsics per input frame in **full-frame pixels** of the session images
  (the wrapper undoes its own resize / crop),
* Gaussians (native, or built with the frozen point -> Gaussian rule).

The worker (``recon.eval.worker``) runs a wrapper in the method's own Python
environment, times it and writes the output folder; the orchestrator computes all
metrics. Nothing here knows which frames are held out.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from recon.eval.gaussians import Gaussians, crop_intrinsics, read_ply, scale_intrinsics, write_ply


@dataclass
class MethodSpec:
    code: str  # p0_eval method code, e.g. FF-MA
    name: str
    kind: str  # feedforward | baseline | reference | synthetic
    repo: str
    weights: str
    license_code: str
    license_weights: str
    install: str
    env: str  # environment name on the server (see server/bootstrap.sh)
    phase: int  # 1 = first wave, 2 = later
    configs: tuple = ("C-img",)
    output: str = "points"  # points | gaussians
    metric_scale: bool = False
    input_long_side: int = 518
    patch: int = 14
    notes: str = ""
    alt_weights: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["configs"] = list(self.configs)
        return d


@dataclass
class MethodOutput:
    frame_ids: list[int]
    c2w: np.ndarray  # (N,4,4) canonical camera-to-world in the method world
    intrinsics: list[dict]  # per frame, full-frame pixels (continuous coords)
    gaussians: Gaussians
    extra: dict = field(default_factory=dict)
    # T-016: diagnostic Gaussians from another point -> Gaussian rule (never scored), e.g. {"v2": ...}
    alt_gaussians: dict = field(default_factory=dict)
    # work that must stay out of the timed stages (diagnostics, alt rule); run once by finalize()/save()
    deferred: list = field(default_factory=list, repr=False)
    # T-016b diagnostics: small uint8 previews (saved as diag_<name>.jpg) and own-frame points of the check frames
    # {frame_id: (points float32 (n,3), colours uint8 (n,3))} (saved as diag_points.npz, never uploaded)
    diag_images: dict = field(default_factory=dict, repr=False)
    diag_points: dict = field(default_factory=dict, repr=False)
    # T-017: per-frame points before the voxel merge (X-REF init "lowop"), {"points","colors","radius","frame","stride"};
    # saved as frame_points.npz (never uploaded: hf_upload drops *.npz except cameras.npz), only when PW_FRAME_POINTS_MAX > 0
    frame_points: dict = field(default_factory=dict, repr=False)

    def finalize(self) -> None:
        while self.deferred:
            self.deferred.pop(0)(self)

    def save(self, out: Path) -> dict:
        self.finalize()
        out.mkdir(parents=True, exist_ok=True)
        np.savez(out / "cameras.npz", frame_ids=np.asarray(self.frame_ids), c2w=self.c2w,
                 K=np.array([[k["fx"], k["fy"], k["cx"], k["cy"]] for k in self.intrinsics]))
        write_ply(out / "gaussians.ply", self.gaussians)
        for name, g in self.alt_gaussians.items():
            write_ply(out / f"gaussians_alt_{name}.ply", g)
        for name, a in self.diag_images.items():
            Image.fromarray(np.asarray(a, np.uint8)).save(out / f"diag_{name}.jpg", quality=85)
        if self.diag_points:
            np.savez_compressed(out / "diag_points.npz", **{f"p_{f}": p for f, (p, _) in self.diag_points.items()},
                                **{f"c_{f}": c for f, (_, c) in self.diag_points.items()})
        if self.frame_points:
            np.savez(out / "frame_points.npz", **self.frame_points)
        (out / "extra.json").write_text(json.dumps(self.extra, indent=1, default=str), encoding="utf-8")
        return {"n_gaussians": len(self.gaussians), **{f"n_gaussians_alt_{k}": len(g) for k, g in self.alt_gaussians.items()}}

    @staticmethod
    def load(out: Path) -> "MethodOutput":
        z = np.load(out / "cameras.npz")
        ks = [dict(zip(("fx", "fy", "cx", "cy"), map(float, r))) for r in z["K"]]
        extra = json.loads((out / "extra.json").read_text()) if (out / "extra.json").is_file() else {}
        alt = {p.stem[len("gaussians_alt_"):]: read_ply(p) for p in sorted(Path(out).glob("gaussians_alt_*.ply"))}
        mo = MethodOutput([int(i) for i in z["frame_ids"]], z["c2w"], ks, read_ply(out / "gaussians.ply"), extra, alt)
        dp = Path(out) / "diag_points.npz"
        if dp.is_file():
            d = np.load(dp)
            mo.diag_points = {int(k[2:]): (d[k], d["c_" + k[2:]]) for k in d.files if k.startswith("p_")}
        return mo


@dataclass
class Prepped:
    """One preprocessed image and how to map model pixels back to the full frame."""
    frame_id: int
    array: np.ndarray  # H' x W' x 3 float [0,1]
    sx: float
    sy: float
    crop_x0: float = 0.0
    crop_y0: float = 0.0
    full_size: tuple = (0, 0)

    def to_full(self, k_model: dict) -> dict:
        """Intrinsics of the model image -> intrinsics of the full session frame."""
        k = crop_intrinsics(k_model, -self.crop_x0, -self.crop_y0)
        return scale_intrinsics(k, 1.0 / self.sx, 1.0 / self.sy)


def input_long_side(default: int, patch: int = 14) -> int:
    """L-003: model input long side (px) of this call. PW_INPUT_LONG_SIDE unset / empty / 0 = ``default`` (the spec value,
    the P0 behaviour); otherwise that value (112..1036, a multiple of ``patch``)."""
    v = os.environ.get("PW_INPUT_LONG_SIDE", "").strip()
    if v in ("", "0"):
        return default
    if not v.isdigit() or not 112 <= int(v) <= 1036 or int(v) % patch:
        raise ValueError(f"PW_INPUT_LONG_SIDE must be 0 or a multiple of {patch} in 112..1036, got {v!r}")
    return int(v)


def resize_to_patch_grid(path: Path, long_side: int, patch: int = 14) -> Prepped:
    """Resize (no crop) so the long side is ``long_side`` and both sides are multiples of ``patch``."""
    im = Image.open(path).convert("RGB")
    W, H = im.size
    s = long_side / max(W, H)
    w = max(patch, int(round(W * s / patch)) * patch)
    h = max(patch, int(round(H * s / patch)) * patch)
    arr = np.asarray(im.resize((w, h), Image.BICUBIC), dtype=np.float32) / 255.0
    return Prepped(int(path.stem), arr, w / W, h / H, 0.0, 0.0, (W, H))


def center_crop_square(path: Path, side: int) -> Prepped:
    """AnySplat-style: short side -> ``side``, then centre crop to side x side."""
    im = Image.open(path).convert("RGB")
    W, H = im.size
    if W > H:
        nh, nw = side, int(W * side / H)
    else:
        nw, nh = side, int(H * side / W)
    im2 = im.resize((nw, nh))
    x0, y0 = (nw - side) // 2, (nh - side) // 2
    arr = np.asarray(im2.crop((x0, y0, x0 + side, y0 + side)), dtype=np.float32) / 255.0
    return Prepped(int(path.stem), arr, nw / W, nh / H, float(x0), float(y0), (W, H))


def list_inputs(input_dir: Path) -> list[Path]:
    files = sorted(p for p in Path(input_dir).iterdir() if p.stem.isdigit() and p.suffix.lower() in (".jpg", ".png"))
    if not files:
        raise FileNotFoundError(f"no input frames in {input_dir}")
    return files


def focal_from_local_points(local: np.ndarray, w: int, h: int, mask: Optional[np.ndarray] = None) -> dict:
    """Least-squares focal (principal point at the centre) from a camera-frame point map (OpenCV axes)."""
    u, v = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    X, Y, Z = local[..., 0], local[..., 1], local[..., 2]
    m = (Z > 1e-6) if mask is None else (mask & (Z > 1e-6))
    a = np.concatenate([(X / Z)[m], (Y / Z)[m]])
    b = np.concatenate([(u - w / 2)[m], (v - h / 2)[m]])
    f = float((a * b).sum() / max((a * a).sum(), 1e-12))
    return {"fx": f, "fy": f, "cx": w / 2.0, "cy": h / 2.0}


class Method:
    spec: MethodSpec

    def load(self, device: str = "cuda") -> None:
        """Load weights (timed as SPD-3 cold load)."""

    def run(self, input_dir: Path, config: str = "C-img", poses_in: Optional[dict] = None, intr_in: Optional[dict] = None,
            timer=None) -> MethodOutput:
        raise NotImplementedError

    def versions(self) -> dict:
        return {}
