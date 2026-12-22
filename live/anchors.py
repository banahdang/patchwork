"""Older keyframes ("anchors") in a window (L-005, off by default).

A sliding window overlaps only the window before it, so the alignment is an open chain and every step's scale / rotation error
stays in all later poses. With ``anchors = A`` a full window is A much older keyframes, already in the map, + the last N - A
keyframes: the same number of frames per call (same inference time), fewer recent shared frames (N - A - S instead of N - S).

Choice (causal: only poses and points already in the map): an anchor has to see the place the camera is at now, otherwise the
model cannot relate it to the rest. Co-visibility of two keyframes = share of the sampled points of one that project into the
other's image, the smaller of the two directions (no occlusion test). Candidates: at least S keyframes older than the window's
recent part and co-visibility >= ``MIN_COVIS`` with the newest keyframe in the map. Anchor 1 = the oldest candidate (longest
bridge), further ones spread evenly over the candidates. No candidate -> the plain window.
"""

from __future__ import annotations

from typing import Optional, Sequence

import numpy as np

from contracts import conventions as cv

MIN_COVIS = 0.3
SAMPLES = 256


def sample(points: np.ndarray, n: int = SAMPLES) -> np.ndarray:
    return np.asarray(points[:: max(1, int(np.ceil(len(points) / n)))], float) if len(points) else np.zeros((0, 3))


def seen_share(points: np.ndarray, c2w: np.ndarray, k: Optional[dict]) -> float:
    """Share of ``points`` in front of the camera and inside its image (image size = twice the principal point)."""
    if len(points) == 0 or not k:
        return 0.0
    Tcw = np.linalg.inv(cv.gl_c2w_to_cv_c2w(np.asarray(c2w, float)))
    front = points @ Tcw[2, :3] + Tcw[2, 3] > 1e-9
    if not front.any():
        return 0.0
    uv = cv.project_points_canonical(c2w, k["fx"], k["fy"], k["cx"], k["cy"], points[front])
    inside = (uv[:, 0] >= 0) & (uv[:, 0] < 2 * k["cx"]) & (uv[:, 1] >= 0) & (uv[:, 1] < 2 * k["cy"])
    return float(inside.sum() / len(points))


def covisibility(a: int, b: int, pts: dict, c2w: dict, intr: dict) -> float:
    return min(seen_share(pts[a], c2w[b], intr[b]), seen_share(pts[b], c2w[a], intr[a]))


def pick(keyframes: Sequence[int], n_recent: int, stride: int, n_anchors: int, pts: dict, c2w: dict, intr: dict,
         min_covis: float = MIN_COVIS) -> tuple[list, dict]:
    """``keyframes``: ids in stream order up to the newest one. Returns (anchor ids, info)."""
    old = [f for f in keyframes[: max(0, len(keyframes) - n_recent - stride)] if f in c2w and f in pts]
    inmap = [f for f in keyframes if f in c2w and f in pts]
    if not old or n_anchors < 1:
        return [], {"n_old": len(old), "n_candidates": 0}
    g = inmap[-1]
    cov = {f: covisibility(f, g, pts, c2w, intr) for f in old}
    cand = [f for f in old if cov[f] >= min_covis]
    idx = np.unique(np.linspace(0, len(cand) - 1, n_anchors + 1)[:-1].round().astype(int)) if cand else []
    out = [int(cand[i]) for i in idx]
    return out, {"n_old": len(old), "n_candidates": len(cand), "reference": int(g), "covis": {int(f): round(cov[f], 3) for f in out},
                 "covis_max": round(max(cov.values()), 3)}
