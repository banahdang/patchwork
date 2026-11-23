"""Shared conversion from per-view point maps to a MethodOutput (point -> Gaussian rule, p0_eval 4.4)."""

from __future__ import annotations

from typing import Optional, Sequence

import numpy as np

from contracts import conventions as cv
from recon.eval.gaussians import points_to_gaussians
from recon.eval.methods.base import MethodOutput, Prepped


def to_numpy(x):
    try:
        import torch

        if isinstance(x, torch.Tensor):
            return x.detach().float().cpu().numpy()
    except Exception:
        pass
    return np.asarray(x)


def k_from_matrix(K) -> dict:
    K = np.asarray(K, float)
    return {"fx": float(K[0, 0]), "fy": float(K[1, 1]), "cx": float(K[0, 2]), "cy": float(K[1, 2])}


def opencv_c2w_list_to_gl(c2w_cv: np.ndarray) -> np.ndarray:
    """(N,4,4) OpenCV-camera camera-to-world -> canonical (contracts.conventions)."""
    return np.stack([cv.cv_c2w_to_gl_c2w(np.asarray(T, float)) for T in c2w_cv])


def opencv_w2c_list_to_gl(w2c_cv: np.ndarray) -> np.ndarray:
    """(N,3,4) or (N,4,4) OpenCV world-to-camera -> canonical camera-to-world."""
    out = []
    for E in np.asarray(w2c_cv, float):
        M = np.eye(4)
        M[: E.shape[0], :4] = E[:, :4] if E.shape[0] == 3 else E
        out.append(cv.cv_c2w_to_gl_c2w(np.linalg.inv(M)))
    return np.stack(out)


def output_from_pointmaps(
    prepped: Sequence[Prepped],
    world_pts: np.ndarray,  # (N,H,W,3) in the model world
    c2w_gl: np.ndarray,  # (N,4,4) canonical
    k_model: Sequence[dict],  # intrinsics at model resolution
    mask: np.ndarray,  # (N,H,W) bool, after the model's default confidence rule
    extra: Optional[dict] = None,
) -> MethodOutput:
    pts, cols, depth, focal, dist = [], [], [], [], []
    for i, p in enumerate(prepped):
        m = mask[i]
        P = world_pts[i][m]
        C = p.array[m] if p.array.shape[:2] == m.shape else np.zeros((len(P), 3))
        T = cv.gl_c2w_to_cv_c2w(c2w_gl[i])
        pc = (np.linalg.inv(T)[:3, :3] @ P.T).T + np.linalg.inv(T)[:3, 3]
        pts.append(P)
        cols.append(C)
        depth.append(pc[:, 2])
        focal.append(np.full(len(P), 0.5 * (k_model[i]["fx"] + k_model[i]["fy"])))
        dist.append(np.linalg.norm(P - c2w_gl[i][:3, 3], axis=1))
    P = np.concatenate(pts)
    keep = np.concatenate(depth) > 0
    g, info = points_to_gaussians(P[keep], np.concatenate(cols)[keep], np.concatenate(depth)[keep], np.concatenate(focal)[keep], np.concatenate(dist)[keep])
    ex = dict(extra or {})
    ex["point_to_gaussian"] = info
    return MethodOutput([p.frame_id for p in prepped], c2w_gl, [p.to_full(k) for p, k in zip(prepped, k_model)], g, ex)


def confidence_mask(conf: np.ndarray, percentile: Optional[float] = None, threshold: Optional[float] = None) -> np.ndarray:
    conf = np.asarray(conf, float)
    if threshold is not None:
        return conf >= threshold
    if percentile is not None:
        return conf >= np.percentile(conf, percentile)
    return np.ones(conf.shape, bool)
