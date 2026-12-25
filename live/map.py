"""Incremental point map in one global frame.

* **Alignment** of a window to the global frame: Sim3 from the keyframes the window shares
  with the map; rules in ``align_window`` (``ALIGN_MODES``). Pose matrices stay in the
  canonical convention of ``contracts.conventions``; only that module converts axes.
* **Multi-view agreement** (per call, before integration): a point of frame f is supported
  by another frame g of the same call when g has a point within ``tol_pct`` % of the
  point's range from f's camera. score = supporting frames / min(3, frames compared);
  score 0 -> rejected.
* **Integration**: only the window's *new* frames (not yet in the map) are added, so every
  frame is integrated exactly once and ``n_views`` = distinct frames per voxel.
* **Confidence** (0..1) per voxel = 0.5 x min(n_views / 4, 1) + 0.5 x mean agreement score.
* **Memory cap**: at most ``max_points`` voxels. ``coarsen`` grows the voxel 1.5x and
  re-merges until under the cap (n_views -> max of the merged voxels, a lower bound);
  ``evict_low_conf`` drops the lowest-confidence voxels down to 90 % of the cap.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np
from scipy.spatial import cKDTree

from recon.eval.metrics.pose import Alignment, align

_OFF = 1 << 20


def voxel_keys(points: np.ndarray, voxel: float) -> np.ndarray:
    ijk = np.floor(np.asarray(points, float) / voxel).astype(np.int64) + _OFF
    if (ijk < 0).any() or (ijk >= 2 * _OFF).any():
        raise ValueError("map extent exceeds the voxel key range (2^21 voxels per axis)")
    return (ijk[:, 0] << 42) | (ijk[:, 1] << 21) | ijk[:, 2]


def agreement(points: np.ndarray, frame: np.ndarray, centres: dict, tol_pct: float, neighbours: int = 7,
              only: Optional[Sequence[int]] = None) -> np.ndarray:
    """Per-point multi-view agreement score in [0, 1] (see module doc). ``frame`` = -1 -> no attribution -> score 1.
    ``only`` (L-003): score just these frames' points (the ones that will be integrated); the others stay at 1."""
    score = np.ones(len(points))
    if len(points) == 0 or (frame < 0).all():
        return score
    order = [f for f in sorted(centres) if (frame == f).any()]
    if len(order) < 2:
        return np.zeros(len(points))
    trees: dict = {}  # built on first use
    want = None if only is None else set(int(f) for f in only)
    for i, f in enumerate(order):
        if want is not None and f not in want:
            continue
        idx = np.flatnonzero(frame == f)
        P = points[idx]
        r = np.linalg.norm(P - centres[f][:3, 3], axis=1) * tol_pct / 100.0
        lo, hi = max(0, i - neighbours), min(len(order), i + neighbours + 1)
        others = [g for g in order[lo:hi] if g != f]
        enough, sup = max(1, min(3, len(others))), np.zeros(len(idx))
        for g in sorted(others, key=lambda g: abs(order.index(g) - i)):  # nearest first; a point with enough supporting frames needs no more (L-009)
            q = np.flatnonzero(sup < enough)
            if not len(q):
                break
            if g not in trees:
                trees[g] = cKDTree(points[frame == g])
            d, _ = trees[g].query(P[q], k=1, distance_upper_bound=float(r.max()), workers=-1)
            sup[q] += d <= r[q]
        score[idx] = sup / enough
    return score


@dataclass
class MapEvent:
    update: int
    kind: str
    detail: dict


@dataclass
class GlobalMap:
    voxel: float
    max_points: int
    overflow: str = "coarsen"
    keys: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    sum_xyz: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    sum_rgb: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    n_pts: np.ndarray = field(default_factory=lambda: np.zeros(0))
    n_views: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    agree_sum: np.ndarray = field(default_factory=lambda: np.zeros(0))
    birth: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    events: list = field(default_factory=list)
    peak_bytes: int = 0

    def __len__(self) -> int:
        return len(self.keys)

    @property
    def nbytes(self) -> int:
        return int(sum(a.nbytes for a in (self.keys, self.sum_xyz, self.sum_rgb, self.n_pts, self.n_views, self.agree_sum, self.birth)))

    def points(self) -> np.ndarray:
        return self.sum_xyz / self.n_pts[:, None] if len(self) else np.zeros((0, 3))

    def colors(self) -> np.ndarray:
        return (self.sum_rgb / self.n_pts[:, None]).round().astype(np.uint8) if len(self) else np.zeros((0, 3), np.uint8)

    def confidence(self) -> np.ndarray:
        if not len(self):
            return np.zeros(0)
        return 0.5 * np.minimum(self.n_views / 4.0, 1.0) + 0.5 * (self.agree_sum / self.n_pts)

    def integrate(self, points: np.ndarray, colors: np.ndarray, frame: np.ndarray, score: np.ndarray, update: int) -> dict:
        keep = score > 0
        P, C, F, S = points[keep], colors[keep].astype(float), frame[keep], score[keep]
        n_in = int(len(points))
        if len(P):
            k = voxel_keys(P, self.voxel)
            # distinct frames per voxel among the new points
            kf = np.unique(np.stack([k, F], 1), axis=0)
            uk, cnt = np.unique(kf[:, 0], return_counts=True)
            all_k = np.concatenate([self.keys, k])
            uniq, inv = np.unique(all_k, return_inverse=True)
            inv = inv.reshape(-1)
            m = len(uniq)
            sx, sr, npt, nv, ag = np.zeros((m, 3)), np.zeros((m, 3)), np.zeros(m), np.zeros(m, np.int64), np.zeros(m)
            b = np.full(m, update, np.int64)
            no = len(self.keys)
            if no:
                io = inv[:no]
                sx[io], sr[io], npt[io], nv[io], ag[io], b[io] = self.sum_xyz, self.sum_rgb, self.n_pts, self.n_views, self.agree_sum, self.birth
            inn = inv[no:]
            np.add.at(sx, inn, P)
            np.add.at(sr, inn, C)
            np.add.at(npt, inn, 1.0)
            np.add.at(ag, inn, S)
            nv[np.searchsorted(uniq, uk)] += cnt
            self.keys, self.sum_xyz, self.sum_rgb, self.n_pts, self.n_views, self.agree_sum, self.birth = uniq, sx, sr, npt, nv, ag, b
        self.peak_bytes = max(self.peak_bytes, self.nbytes)
        over = self._enforce_cap(update)
        self.peak_bytes = max(self.peak_bytes, self.nbytes)
        return {"n_in": n_in, "n_rejected_agreement": int((~keep).sum()), "n_integrated": int(keep.sum()), "n_map": len(self), "cap": over}

    def _enforce_cap(self, update: int) -> Optional[dict]:
        if len(self) <= self.max_points:
            return None
        before, v0 = len(self), self.voxel
        if self.overflow == "evict_low_conf":
            target = int(0.9 * self.max_points)
            conf = self.confidence()
            order = np.lexsort((self.keys, conf))  # lowest confidence first, key breaks ties (deterministic)
            keep = np.sort(order[len(self) - target:])
            self._subset(keep)
        else:
            while len(self) > self.max_points:
                self.voxel *= 1.5
                self._remerge()
        ev = {"policy": self.overflow, "before": before, "after": len(self), "voxel_before": v0, "voxel_after": self.voxel}
        self.events.append(MapEvent(update, "cap", ev))
        return ev

    def _subset(self, idx: np.ndarray) -> None:
        for name in ("keys", "sum_xyz", "sum_rgb", "n_pts", "n_views", "agree_sum", "birth"):
            setattr(self, name, getattr(self, name)[idx])

    def _remerge(self) -> None:
        k = voxel_keys(self.points(), self.voxel)
        uniq, inv = np.unique(k, return_inverse=True)
        inv = inv.reshape(-1)
        m = len(uniq)
        sx, sr, npt, ag = np.zeros((m, 3)), np.zeros((m, 3)), np.zeros(m), np.zeros(m)
        nv, b = np.zeros(m, np.int64), np.full(m, np.iinfo(np.int64).max)
        np.add.at(sx, inv, self.sum_xyz)
        np.add.at(sr, inv, self.sum_rgb)
        np.add.at(npt, inv, self.n_pts)
        np.add.at(ag, inv, self.agree_sum)
        np.maximum.at(nv, inv, self.n_views)
        np.minimum.at(b, inv, self.birth)
        self.keys, self.sum_xyz, self.sum_rgb, self.n_pts, self.n_views, self.agree_sum, self.birth = uniq, sx, sr, npt, nv, ag, b

    def export(self, conf_min: float = 0.0, min_views: int = 1) -> dict:
        conf = self.confidence()
        m = (conf >= conf_min) & (self.n_views >= min_views)
        return {"points": self.points()[m], "colors": self.colors()[m], "conf": conf[m], "n_views": self.n_views[m], "birth": self.birth[m]}

    def digest(self) -> str:
        h = hashlib.sha256()
        for a in (self.keys, np.round(self.points(), 6), self.colors(), self.n_views, np.round(self.confidence(), 6)):
            h.update(np.ascontiguousarray(a).tobytes())
        return h.hexdigest()


def frame_ranges(points: np.ndarray, frame: np.ndarray, c2w: dict) -> dict:
    """Median camera-to-point distance per frame (scale cue that does not need a camera baseline)."""
    out = {}
    for f, T in c2w.items():
        m = frame == f
        if m.sum() >= 20:
            out[int(f)] = float(np.median(np.linalg.norm(points[m] - T[:3, 3], axis=1)))
    return out


ALIGN_MODES = ("centres", "centres+depth", "points", "pose", "auto")
POINTS_MIN = 100  # fewer matched pixels than this -> fall back to centres+depth


def grid_by_frame(grid: Optional[dict], frames: Sequence[int], a: Optional[Alignment] = None) -> dict:
    """{frame: {pix, points, conf}} of the pixel-lattice points, moved by ``a`` when given."""
    out: dict = {}
    if grid is None:
        return out
    for f in frames:
        m = grid["frame"] == f
        if m.any():
            P = grid["points"][m]
            out[int(f)] = {"pix": grid["pix"][m], "points": P if a is None else a.apply_points(P), "conf": grid["conf"][m]}
    return out


def match_grid(win: dict, glob: dict, shared: Sequence[int], conf_drop_pct: float = 20.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Same-pixel point pairs (window, map, frame) of the shared frames. Of each frame, the ``conf_drop_pct`` % least
    confident pixels of either call are left out (wrappers without confidence report a constant: nothing is dropped)."""
    X, Y, F = [], [], []
    for f in shared:
        if f not in win or f not in glob:
            continue
        w, g = win[f], glob[f]
        _, i, j = np.intersect1d(w["pix"], g["pix"], assume_unique=True, return_indices=True)
        if len(i) == 0:
            continue
        cw, cg = w["conf"][i], g["conf"][j]
        ok = (cw >= np.percentile(cw, conf_drop_pct)) & (cg >= np.percentile(cg, conf_drop_pct))
        X.append(w["points"][i[ok]])
        Y.append(g["points"][j[ok]])
        F.append(np.full(int(ok.sum()), f))
    if not X:
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, int)
    return np.concatenate(X), np.concatenate(Y), np.concatenate(F)


def weighted_sim3(X: np.ndarray, Y: np.ndarray, w: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Weighted least-squares similarity Y ~ s R X + t (Umeyama with weights)."""
    w = w / w.sum()
    mx, my = w @ X, w @ Y
    Xc, Yc = X - mx, Y - my
    U, D, Vt = np.linalg.svd((Yc * w[:, None]).T @ Xc)
    E = np.diag([1.0, 1.0, np.sign(np.linalg.det(U) * np.linalg.det(Vt)) or 1.0])
    R = U @ E @ Vt
    s = float((D * np.diag(E)).sum() / (w * (Xc ** 2).sum(1)).sum())
    return s, R, my - s * R @ mx


def robust_points_sim3(X: np.ndarray, Y: np.ndarray, rng_y: np.ndarray, iters: int = 10) -> tuple[Alignment, dict]:
    """Sim3 of same-pixel pairs. Depth errors grow with depth, so residuals are taken relative to the point's range
    ``rng_y`` (weight 1 / range^2); pairs beyond 3 x the median relative residual are left out and the fit repeats."""
    w = 1.0 / np.maximum(rng_y, 1e-9) ** 2
    keep = np.ones(len(X), bool)
    for _ in range(iters):
        s, R, t = weighted_sim3(X[keep], Y[keep], w[keep])
        r = np.linalg.norm(s * X @ R.T + t - Y, axis=1) / np.maximum(rng_y, 1e-9)
        new = r <= max(3.0 * float(np.median(r)), 1e-9)
        if (new == keep).all():
            break
        keep = new
    return Alignment(s, R, t, "sim3-points", False), {"n_pairs": int(len(X)), "inlier_frac": float(keep.mean()),
                                                      "residual_median_pct_range": 100.0 * float(np.median(r))}


def scale_cues(Te: np.ndarray, Tg: np.ndarray, R: np.ndarray, ratios: Sequence[float]) -> dict:
    """The two scale measurements of an overlap and their standard errors (relative), rotation fixed (L-004).

    * depth: median of the per-frame point-range ratios map / window; error = sd of the log ratios / sqrt(n).
    * centre: least-squares scale of the shared camera centres; error from the centre residuals over the overlap's baseline.
    A cue without redundancy (fewer than 3 frames, or no baseline) has an infinite error."""
    from recon.eval.metrics.pose import align_given_rotation

    Ce, Cg = Te[:, :3, 3], Tg[:, :3, 3]
    n = len(Ce)
    out = {"s_depth": None, "se_depth": np.inf, "s_centre": None, "se_centre": np.inf}
    if len(ratios):
        out["s_depth"] = float(np.median(ratios))
        if len(ratios) >= 3:
            out["se_depth"] = float(np.std(np.log(ratios), ddof=1) / np.sqrt(len(ratios)))
    var = float(((Ce - Ce.mean(0)) ** 2).sum())
    if n >= 2 and var > 0:
        s, t = align_given_rotation(Ce, Cg, R, True)
        if np.isfinite(s) and s > 0:
            out["s_centre"] = float(s)
            if n >= 3:  # 3 n equations, 4 unknowns (scale, translation)
                res = float(((s * Ce @ R.T + t - Cg) ** 2).sum())
                out["se_centre"] = float(np.sqrt(res / (3 * n - 4) / (var * s * s)))
    return out


def align_window(win_c2w: dict, glob_c2w: dict, min_spread: float = 0.0, mode: str = "centres+depth",
                 win_range: Optional[dict] = None, glob_range: Optional[dict] = None, win_grid: Optional[dict] = None,
                 glob_grid: Optional[dict] = None) -> tuple[Alignment, dict]:
    """Sim3 window world -> global world from the keyframes the window shares with the map.

    * ``centres``: Umeyama on the shared camera centres (``recon.eval.metrics.pose.align``).
    * ``centres+depth`` (default): scale = median over shared frames of (global / window median point range),
      rotation = chordal mean of the shared camera rotations, translation from the centres. The baseline between
      a few neighbouring keyframes is short, so a centre-only scale drifts from window to window; the per-frame
      depth ratio uses every point of the shared frames. Falls back to ``centres`` without ranges.
    * ``points`` (L-003): robust Sim3 of the shared frames' own 3D points at the same pixels in both calls
      (``grid_by_frame`` / ``match_grid`` / ``robust_points_sim3``). Falls back to ``centres+depth`` below POINTS_MIN pairs.
    * ``pose`` (L-004): as ``centres+depth`` (the rotation there already is the mean over the shared cameras), but the scale is the
      geometric mean of the depth ratio and the centre scale; only one of them when the other cannot be measured.
    * ``auto`` (L-004): as ``pose``, but takes the ONE scale cue with the smaller standard error in this overlap (``scale_cues``).
    """
    from recon.eval.metrics.pose import chordal_rotation

    shared = sorted(set(win_c2w) & set(glob_c2w))
    if not shared:
        raise ValueError("window shares no keyframe with the map (stride >= window?)")
    Te = np.stack([win_c2w[f] for f in shared])
    Tg = np.stack([glob_c2w[f] for f in shared])
    ratios = [glob_range[f] / win_range[f] for f in shared if win_range and glob_range and f in win_range and f in glob_range and win_range[f] > 0]
    if mode not in ALIGN_MODES:
        raise ValueError(f"align mode must be one of {ALIGN_MODES}")
    used, pinfo, a = mode, None, None
    if mode == "points":
        X, Y, F = match_grid(win_grid or {}, glob_grid or {}, shared)
        if len(X) >= POINTS_MIN:
            C = {f: glob_c2w[f][:3, 3] for f in shared}
            a, pinfo = robust_points_sim3(X, Y, np.linalg.norm(Y - np.stack([C[f] for f in F]), axis=1))
        else:
            used = "centres+depth"
            pinfo = {"n_pairs": int(len(X)), "fallback": f"fewer than {POINTS_MIN} same-pixel pairs"}
    if a is not None:
        pass
    elif mode in ("pose", "auto"):
        R = chordal_rotation(Te[:, :3, :3], Tg[:, :3, :3])
        q = scale_cues(Te, Tg, R, ratios)
        sd, sc = q["s_depth"], q["s_centre"]
        if sd is None or sc is None:
            s, pick = (sd, "depth") if sd is not None else ((sc, "centre") if sc is not None else (1.0, "none"))
        elif mode == "pose":
            s, pick = float(np.sqrt(sd * sc)), "both"
        else:  # equal errors (also: both unknown) -> the default rule's cue
            s, pick = (sc, "centre") if q["se_centre"] < q["se_depth"] else (sd, "depth")
        t = (Tg[:, :3, 3] - s * Te[:, :3, 3] @ R.T).mean(0)
        a = Alignment(s, R, t, f"sim3-{mode}", False)
        cues = {k: (None if v is None or not np.isfinite(v) else float(v)) for k, v in q.items()}
        pinfo = {**cues, "picked": pick}
    elif used == "centres+depth" and ratios:
        R = chordal_rotation(Te[:, :3, :3], Tg[:, :3, :3])
        s = float(np.median(ratios))
        t = (Tg[:, :3, 3] - s * Te[:, :3, 3] @ R.T).mean(0)
        a = Alignment(s, R, t, "sim3-depth", False)
    else:
        used = "centres"
        a = align(Te, Tg, "sim3", min_spread)
    d = a.apply_points(Te[:, :3, 3]) - Tg[:, :3, 3]
    return a, {"mode": used, "n_shared": len(shared), "scale": float(a.s), "degenerate": bool(a.degenerate),
               "rmse_centres": float(np.sqrt((d ** 2).sum(1).mean())),
               "depth_ratio_spread": float(np.ptp(ratios) / np.median(ratios)) if len(ratios) > 1 else None,
               **({"scale_cues" if mode in ("pose", "auto") else "points": pinfo} if pinfo else {})}


def window_new_frames(frame_ids: Sequence[int], glob_c2w: dict) -> list[int]:
    return [f for f in frame_ids if f not in glob_c2w]
