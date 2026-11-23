"""Optional near-range depth metrics (GEO-6): AbsRel and delta < 1.25.

Only used when a LiDAR iPhone session exists (p0_eval 5.6, T-010 CR-3). Invalid
ground-truth pixels (0, NaN, outside [dmin, dmax]) are excluded; never divides by zero.
"""

from __future__ import annotations

from typing import Optional

import numpy as np


def depth_metrics(pred: np.ndarray, gt: np.ndarray, dmin: float = 0.2, dmax: float = 5.0,
                  median_scale: bool = False, conf: Optional[np.ndarray] = None, conf_min: int = 2) -> dict:
    pred = np.asarray(pred, float)
    gt = np.asarray(gt, float)
    if pred.shape != gt.shape:
        raise ValueError(f"pred {pred.shape} vs gt {gt.shape}: resize the prediction to the LiDAR depth grid first")
    m = np.isfinite(gt) & (gt > 0) & (gt >= dmin) & (gt <= dmax) & np.isfinite(pred) & (pred > 0)
    if conf is not None:
        m &= np.asarray(conf) >= conf_min
    if not m.any():
        return {"n": 0, "abs_rel": None, "delta_1_25": None, "scale": None}
    p, g = pred[m], gt[m]
    s = float(np.median(g) / np.median(p)) if median_scale else 1.0
    p = p * s
    return {
        "n": int(m.sum()),
        "abs_rel": float(np.mean(np.abs(p - g) / g)),
        "delta_1_25": float(np.mean(np.maximum(p / g, g / p) < 1.25)),
        "scale": s,
    }
