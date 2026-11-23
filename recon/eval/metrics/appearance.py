"""Appearance metrics on held-out frames: PSNR, SSIM, LPIPS, hole ratio, colour-corrected PSNR.

Parameters are frozen here and written into every result JSON (``APPEARANCE_PARAMS``);
they follow p0_eval APP-1..5 and qa/metric_validation_plan.md section 2.

* Images are float in [0, 1] (sRGB), shape (H, W, 3). uint8 input must be declared
  with ``data_range=255`` and is converted exactly (no silent rescaling).
* Render and ground truth must have the **same size**; a mismatch raises
  :class:`ShapeMismatchError` (no automatic resize, QA A8).
* PSNR is computed per image and then averaged (not from the mean MSE). Identical
  images give ``PSNR_CAP_DB`` instead of +inf (QA A1).
* SSIM: Gaussian window 11x11 (sigma 1.5, truncate 3.5), K1 0.01, K2 0.03, population
  covariance (Wang et al. 2004), per-channel mean, 5-pixel border cropped like
  scikit-image. Never clipped (an inverted image gives about -0.95, QA A5b).
* LPIPS: ``lpips`` 0.1, AlexNet, ``normalize=True`` (input in [0, 1]). Loaded lazily
  because it needs torch and downloaded weights (GPU server / Mac only).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np
from scipy.ndimage import gaussian_filter

PSNR_CAP_DB = 100.0
SSIM_SIGMA = 1.5
SSIM_TRUNCATE = 3.5  # radius int(3.5 * 1.5 + 0.5) = 5 -> 11x11 window (same as scikit-image)
SSIM_K1, SSIM_K2 = 0.01, 0.03
HOLE_ALPHA = 0.5

APPEARANCE_PARAMS = {
    "range": "float [0,1] sRGB; uint8 only with data_range=255",
    "size_policy": "render and frame must have identical size (error otherwise)",
    "psnr": {"aggregate": "mean of per-image PSNR", "cap_db": PSNR_CAP_DB},
    "ssim": {"window": "gaussian 11x11", "sigma": SSIM_SIGMA, "K1": SSIM_K1, "K2": SSIM_K2,
             "covariance": "population", "channels": "mean over RGB", "border_crop_px": 5, "impl": "recon.eval numpy"},
    "lpips": {"package": "lpips", "version": "0.1", "net": "alex", "normalize": True},
    "hole": {"alpha_threshold": HOLE_ALPHA},
    "mask": "none in the primary analysis (p0_eval 5.4-5)",
    "eval_long_side_px": 512,
}


class ShapeMismatchError(ValueError):
    """Render and reference image differ in size (never resized silently)."""


class RangeError(ValueError):
    """Pixel values outside the declared range (e.g. uint8 data passed as [0, 1])."""


def to_float01(img: np.ndarray, data_range: Optional[float] = None) -> np.ndarray:
    """Convert to float64 in [0, 1]. ``data_range`` must be given for integer input."""
    a = np.asarray(img)
    if np.issubdtype(a.dtype, np.integer):
        if data_range is None:
            raise RangeError(f"integer image ({a.dtype}) needs an explicit data_range (e.g. 255)")
        return a.astype(np.float64) / float(data_range)
    a = a.astype(np.float64)
    dr = 1.0 if data_range is None else float(data_range)
    if dr != 1.0:
        a = a / dr
    lo, hi = float(np.nanmin(a)), float(np.nanmax(a))
    if lo < -1e-6 or hi > 1.0 + 1e-6:
        raise RangeError(f"float image outside [0, {dr}] (min {lo * dr:.4g}, max {hi * dr:.4g}); wrong data_range?")
    return a


def _pair(a: np.ndarray, b: np.ndarray, data_range: Optional[float]) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(a)
    b = np.asarray(b)
    if a.shape != b.shape:
        raise ShapeMismatchError(f"render {a.shape} vs reference {b.shape}: resize explicitly before comparing")
    if a.ndim not in (2, 3):
        raise ShapeMismatchError(f"expected HxW or HxWxC, got {a.shape}")
    return to_float01(a, data_range), to_float01(b, data_range)


def _masked(x: np.ndarray, mask: Optional[np.ndarray]) -> np.ndarray:
    if mask is None:
        return x.reshape(-1) if x.ndim < 3 else x.reshape(-1, x.shape[-1])
    m = np.asarray(mask, dtype=bool)
    if m.shape != x.shape[:2]:
        raise ShapeMismatchError(f"mask {m.shape} vs image {x.shape[:2]}")
    return x[m]


def mse(a: np.ndarray, b: np.ndarray, data_range: Optional[float] = None, mask: Optional[np.ndarray] = None) -> float:
    x, y = _pair(a, b, data_range)
    d = _masked(x - y, mask)
    if d.size == 0:
        raise ValueError("empty mask")
    return float(np.mean(d ** 2))


def psnr(a: np.ndarray, b: np.ndarray, data_range: Optional[float] = None, mask: Optional[np.ndarray] = None) -> float:
    """PSNR in dB for one image pair, 10 log10(1 / MSE) on [0, 1] data, capped at PSNR_CAP_DB."""
    m = mse(a, b, data_range, mask)
    if m <= 10 ** (-PSNR_CAP_DB / 10):
        return PSNR_CAP_DB
    return float(10.0 * np.log10(1.0 / m))


def ssim_map(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Per-pixel SSIM for one channel (float [0,1]); reflect padding like scikit-image."""
    c1 = (SSIM_K1 * 1.0) ** 2
    c2 = (SSIM_K2 * 1.0) ** 2

    def f(z):
        return gaussian_filter(z, sigma=SSIM_SIGMA, truncate=SSIM_TRUNCATE, mode="reflect")

    ux, uy = f(x), f(y)
    vx = f(x * x) - ux * ux
    vy = f(y * y) - uy * uy
    vxy = f(x * y) - ux * uy
    return ((2 * ux * uy + c1) * (2 * vxy + c2)) / ((ux * ux + uy * uy + c1) * (vx + vy + c2))


def ssim(a: np.ndarray, b: np.ndarray, data_range: Optional[float] = None, mask: Optional[np.ndarray] = None) -> float:
    """Mean SSIM (Wang 2004 settings), averaged over channels; border of 5 px excluded."""
    x, y = _pair(a, b, data_range)
    if x.ndim == 2:
        x, y = x[..., None], y[..., None]
    pad = int(SSIM_TRUNCATE * SSIM_SIGMA + 0.5)
    vals = []
    for c in range(x.shape[2]):
        s = ssim_map(x[..., c], y[..., c])
        if mask is not None:
            m = np.asarray(mask, dtype=bool).copy()
            m[:pad, :] = m[-pad:, :] = False
            m[:, :pad] = m[:, -pad:] = False
            vals.append(float(s[m].mean()))
        else:
            vals.append(float(s[pad:-pad, pad:-pad].mean()))
    return float(np.mean(vals))


def hole_ratio(alpha: np.ndarray, threshold: float = HOLE_ALPHA) -> float:
    """Fraction (0-1) of pixels whose accumulated opacity is below ``threshold`` (APP-4)."""
    a = np.asarray(alpha, dtype=np.float64)
    if a.ndim == 3:
        a = a[..., 0]
    return float(np.mean(a < threshold))


def color_corrected(render: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Least-squares 3x4 affine colour transform render -> ref (APP-5), clipped to [0, 1]."""
    x, y = _pair(render, ref, None)
    X = np.concatenate([x.reshape(-1, 3), np.ones((x.shape[0] * x.shape[1], 1))], axis=1)
    A, *_ = np.linalg.lstsq(X, y.reshape(-1, 3), rcond=None)
    return np.clip((X @ A).reshape(x.shape), 0.0, 1.0)


class LPIPS:
    """Lazy wrapper around ``lpips.LPIPS(net='alex', version='0.1')`` with ``normalize=True``."""

    _instance = None

    def __init__(self, device: str = "cpu"):
        import lpips  # noqa: WPS433 - optional heavy dependency
        import torch

        self.torch = torch
        self.device = device
        self.model = lpips.LPIPS(net="alex", version="0.1", verbose=False).to(device).eval()
        self.package_version = getattr(lpips, "__version__", "unknown")

    @classmethod
    def get(cls, device: str = "cpu") -> "LPIPS":
        if cls._instance is None or cls._instance.device != device:
            cls._instance = cls(device)
        return cls._instance

    def __call__(self, a: np.ndarray, b: np.ndarray, data_range: Optional[float] = None) -> float:
        x, y = _pair(a, b, data_range)
        if x.ndim != 3 or x.shape[2] != 3:
            raise ShapeMismatchError("LPIPS needs HxWx3 images")
        t = self.torch
        tx = t.from_numpy(x).permute(2, 0, 1)[None].float().to(self.device)
        ty = t.from_numpy(y).permute(2, 0, 1)[None].float().to(self.device)
        with t.no_grad():
            return float(self.model(tx, ty, normalize=True).item())


def lpips_available() -> bool:
    try:
        import lpips  # noqa: F401
        import torch  # noqa: F401
    except Exception:
        return False
    return True


@dataclass
class FrameScore:
    frame_id: int
    psnr_db: float
    ssim: float
    lpips_alex: Optional[float]
    hole_pct: Optional[float]
    psnr_cc_db: Optional[float]


def score_frames(
    pairs: Sequence[tuple[int, np.ndarray, np.ndarray, Optional[np.ndarray]]],
    use_lpips: bool = True,
    lpips_device: str = "cpu",
    color_correct: bool = True,
) -> tuple[list[FrameScore], dict]:
    """Score (frame_id, render, reference, alpha) tuples; returns per-frame rows and run means."""
    lp = LPIPS.get(lpips_device) if (use_lpips and lpips_available()) else None
    rows: list[FrameScore] = []
    for fid, render, ref, alpha in pairs:
        rows.append(
            FrameScore(
                frame_id=int(fid),
                psnr_db=psnr(render, ref),
                ssim=ssim(render, ref),
                lpips_alex=lp(render, ref) if lp is not None else None,
                hole_pct=100.0 * hole_ratio(alpha) if alpha is not None else None,
                psnr_cc_db=psnr(color_corrected(render, ref), ref) if color_correct else None,
            )
        )

    def mean(key):
        v = [getattr(r, key) for r in rows if getattr(r, key) is not None]
        return float(np.mean(v)) if v else None

    summary = {
        "n_frames": len(rows),
        "psnr_db": mean("psnr_db"),
        "ssim": mean("ssim"),
        "lpips_alex": mean("lpips_alex"),
        "hole_pct": mean("hole_pct"),
        "psnr_cc_db": mean("psnr_cc_db"),
        "lpips_status": "ok" if lp is not None else ("disabled" if not use_lpips else "unavailable (no torch/lpips here)"),
    }
    return rows, summary
