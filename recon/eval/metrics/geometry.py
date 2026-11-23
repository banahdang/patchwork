"""Outdoor geometry: cloud-to-cloud distances against aerial LiDAR and the alignment to ENU.

p0_eval 5.5 (GEO-1..7) and qa/metric_validation_plan.md section 6:

* C2C default is **point-to-plane**: for each reconstructed point the k = 10 nearest
  ground-truth points define a local plane (PCA); point-to-point is reported too.
  Sparse aerial LiDAR inflates point-to-point distances (QA C2b: 0.19 m for a perfect
  reconstruction on a 0.5 m grid), point-to-plane does not.
* Accuracy = reconstruction -> GT; completeness = GT -> reconstruction within tau.
* Alignment is done **once per session** with a method-independent reference cloud
  (SfM sparse points or AR-pose triangulation) and the same transform is applied to
  every method (no per-method ICP in the primary numbers).
* Point-to-plane ICP with 7 (Sim3), 6 (SE3) or 4 (x, y, z, yaw) degrees of freedom,
  correspondence distances 3.0 -> 1.0 -> 0.3 m, scale bounded to [0.5, 2] x initial.
* Observability (5.5-4b): information matrix of the point-to-plane residuals with
  rotations and log-scale multiplied by the scene radius; Schur-complement marginals
  for log-scale and horizontal translation, ratio to the largest eigenvalue >= 1e-3.
* Range checks: points far outside the GT bounding box raise :class:`GeoRangeError`
  (lat/lon swap, QA C6); a large vertical shift raises a datum warning (QA C6b).

ENU here is z-up (east, north, up), as written by tools/gt_lidar (T-004).
Session worlds are y-up; ``contracts.conventions.YUP_TO_ZUP`` maps between them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

GEOMETRY_PARAMS = {
    "c2c": {"default": "point-to-plane", "k_plane": 10, "also": "point-to-point"},
    "accuracy_tau_m": [0.10, 0.25],
    "rmse_cut_m": 2.0,
    "icp": {"schedule_m": [3.0, 1.0, 0.3], "iters_per_stage": 30, "scale_bounds": [0.5, 2.0],
            "accept": {"fitness_min": 0.3, "inlier_rmse_max_m": 0.30}},
    "observability": {"ratio_min": 1e-3, "rot_and_logscale_units": "x scene radius (median inlier distance to centroid)"},
    "range_check": {"bbox_margin_m": 200.0},
    "datum_warning_vertical_shift_m": 10.0,
    "eval_points": {"min_cam_dist_m": 0.5, "max_cam_dist_m": 30.0},
}

ICP_SCHEDULE = (3.0, 1.0, 0.3)
PLANAR_MAX_VARIATION = 0.01  # target points on edges/corners are not used as planes
STRUCTURE_MIN_SHARE = 0.10  # share of non-horizontal reconstructed points that makes walls count
FITNESS_MIN = 0.3
INLIER_RMSE_MAX = 0.30
OBS_RATIO_MIN = 1e-3


class GeoRangeError(ValueError):
    """Reconstruction lies far outside the ground-truth area (axis order / CRS error)."""


# --------------------------------------------------------------------------- distances


def local_planes(ref: np.ndarray, query: np.ndarray, k: int = 10, tree: Optional[cKDTree] = None, with_variation: bool = False):
    """For each query point: centroid and unit normal of its k nearest reference points (PCA).

    ``with_variation`` also returns the surface variation lambda_min / sum(lambda) (0 on a plane,
    large on edges and corners where the "normal" is not defined)."""
    tree = tree or cKDTree(ref)
    k = min(k, len(ref))
    _, idx = tree.query(query, k=k)
    if k == 1:
        idx = idx[:, None]
    P = ref[idx]  # (n, k, 3)
    c = P.mean(1)
    X = P - c[:, None, :]
    C = np.einsum("nki,nkj->nij", X, X)
    w, V = np.linalg.eigh(C)
    n = V[:, :, 0]  # eigenvector of the smallest eigenvalue
    if with_variation:
        return c, n, w[:, 0] / np.maximum(w.sum(1), 1e-18)
    return c, n


def point_to_point(src: np.ndarray, ref: np.ndarray, tree: Optional[cKDTree] = None) -> np.ndarray:
    return (tree or cKDTree(ref)).query(np.asarray(src, float))[0]


def point_to_plane(src: np.ndarray, ref: np.ndarray, k: int = 10, tree: Optional[cKDTree] = None, chunk: int = 200_000) -> np.ndarray:
    src = np.asarray(src, float)
    ref = np.asarray(ref, float)
    tree = tree or cKDTree(ref)
    out = np.empty(len(src))
    for s in range(0, len(src), chunk):
        q = src[s : s + chunk]
        c, n = local_planes(ref, q, k, tree)
        out[s : s + chunk] = np.abs(np.einsum("ni,ni->n", q - c, n))
    return out


def vertical_to_surface(src: np.ndarray, ground: np.ndarray, k: int = 10) -> np.ndarray:
    """|z - z_plane(x, y)| with the local plane of the k nearest ground points in xy (DTM stand-in)."""
    src = np.asarray(src, float)
    ground = np.asarray(ground, float)
    tree = cKDTree(ground[:, :2])
    _, idx = tree.query(src[:, :2], k=min(k, len(ground)))
    P = ground[idx]
    c = P.mean(1)
    X = P - c[:, None, :]
    w, V = np.linalg.eigh(np.einsum("nki,nkj->nij", X, X))
    n = V[:, :, 0]
    nz = np.where(np.abs(n[:, 2]) < 1e-6, 1e-6, n[:, 2])
    z_plane = c[:, 2] - (n[:, 0] * (src[:, 0] - c[:, 0]) + n[:, 1] * (src[:, 1] - c[:, 1])) / nz
    return np.abs(src[:, 2] - z_plane)


def summarize(d: np.ndarray, taus: Sequence[float] = (0.10, 0.25), rmse_cut: float = 2.0) -> dict:
    d = np.asarray(d, float)
    if d.size == 0:
        return {"n": 0}
    keep = d <= rmse_cut
    out = {
        "n": int(d.size),
        "median_m": float(np.median(d)),
        "mean_m": float(d.mean()),
        "p90_m": float(np.percentile(d, 90)),
        "rmse_m": float(np.sqrt(np.mean(d[keep] ** 2))) if keep.any() else None,
        "rmse_cut_m": rmse_cut,
        "rmse_excluded_pct": float(100.0 * (1 - keep.mean())),
    }
    for t in taus:
        out[f"acc_{t:.2f}_pct"] = float(100.0 * np.mean(d <= t))
    return out


def completeness(ref: np.ndarray, src: np.ndarray, tau: float = 0.10) -> float:
    """Percentage of GT points with a reconstructed point within tau (GT -> reconstruction)."""
    d = point_to_point(ref, src)
    return float(100.0 * np.mean(d <= tau))


def c2c(src: np.ndarray, ref: np.ndarray, k: int = 10, taus=(0.10, 0.25), rmse_cut: float = 2.0, with_completeness: bool = True) -> dict:
    tree = cKDTree(ref)
    p2l = point_to_plane(src, ref, k, tree)
    p2p = point_to_point(src, ref, tree)
    out = {"point_to_plane": summarize(p2l, taus, rmse_cut), "point_to_point": summarize(p2p, taus, rmse_cut)}
    if with_completeness:
        out["completeness_pct"] = {f"{t:.2f}": completeness(ref, src, t) for t in taus}
    return out


# --------------------------------------------------------------------------- transforms


@dataclass
class Sim3:
    s: float = 1.0
    R: np.ndarray = field(default_factory=lambda: np.eye(3))
    t: np.ndarray = field(default_factory=lambda: np.zeros(3))

    def apply(self, p: np.ndarray) -> np.ndarray:
        return (self.s * (self.R @ np.asarray(p, float).T)).T + self.t

    def compose(self, other: "Sim3") -> "Sim3":
        """self o other."""
        return Sim3(self.s * other.s, self.R @ other.R, self.s * self.R @ other.t + self.t)

    def inverse(self) -> "Sim3":
        Ri = self.R.T
        return Sim3(1.0 / self.s, Ri, -(Ri @ self.t) / self.s)

    def as_dict(self) -> dict:
        return {"scale": float(self.s), "R": np.asarray(self.R).tolist(), "t": np.asarray(self.t).tolist()}

    @staticmethod
    def from_dict(d: dict) -> "Sim3":
        return Sim3(float(d["scale"]), np.asarray(d["R"], float), np.asarray(d["t"], float))


def _skew(v):
    return np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])


@dataclass
class IcpResult:
    transform: Sim3
    fitness: float
    inlier_rmse: float
    n_inliers: int
    dof: int
    converged: bool
    accepted: bool
    observability: dict
    history: list

    def as_dict(self) -> dict:
        return {
            "transform": self.transform.as_dict(),
            "fitness": self.fitness,
            "inlier_rmse_m": self.inlier_rmse,
            "n_inliers": self.n_inliers,
            "dof": self.dof,
            "converged": self.converged,
            "accepted": self.accepted,
            "observability": self.observability,
        }


def _jacobian(u: np.ndarray, n: np.ndarray, dof: int, up: np.ndarray) -> np.ndarray:
    """Columns: rot(3) | trans(3) | logscale(1) for dof 7; dof 6 drops scale; dof 4 = yaw + trans."""
    Jr = np.cross(u, n)  # d(n.(w x u))/dw = u x n
    Jt = n
    Js = np.einsum("ni,ni->n", n, u)[:, None]
    if dof == 7:
        return np.hstack([Jr, Jt, Js])
    if dof == 6:
        return np.hstack([Jr, Jt])
    if dof == 4:
        return np.hstack([(Jr @ up)[:, None], Jt])
    raise ValueError(dof)


def _update(x: np.ndarray, dof: int, up: np.ndarray, c: np.ndarray) -> Sim3:
    """Small update as Sim3 acting about centroid c."""
    if dof == 4:
        w, tau, ls = up * x[0], x[1:4], 0.0
    else:
        w, tau = x[:3], x[3:6]
        ls = x[6] if dof == 7 else 0.0
    R = Rotation.from_rotvec(w).as_matrix()
    s = float(np.exp(ls))
    # p' = s R (p - c) + c + tau
    return Sim3(s, R, c + tau - s * R @ c)


def observability(u: np.ndarray, n: np.ndarray, radius: float, with_scale: bool = True) -> dict:
    """Marginal information ratios for log-scale and horizontal translation (z-up frame).

    ``with_scale=False`` evaluates the 6-DoF problem (scale fixed, 5.5-4c)."""
    J = _jacobian(u, n, 7, np.array([0, 0, 1.0])).copy()
    r = max(radius, 1e-6)
    J[:, :3] /= r  # rotation parameter in (rad x radius)
    J[:, 6] /= r  # log-scale parameter in (x radius)
    if not with_scale:
        J[:, 6] = 0.0
    H = J.T @ J
    if not with_scale:
        H[6, 6] = 1.0  # decoupled dummy so the Schur complements below stay defined
    lam_max = float(np.linalg.eigvalsh(H).max()) if len(u) else 0.0
    if lam_max <= 0:
        return {"scale_observable": False, "horizontal_observable": False, "scale_ratio": 0.0, "horizontal_ratio": 0.0}

    def marginal(idx):
        idx = np.asarray(idx)
        rest = np.setdiff1d(np.arange(7), idx)
        A = H[np.ix_(idx, idx)]
        B = H[np.ix_(idx, rest)]
        C = H[np.ix_(rest, rest)]
        return A - B @ np.linalg.pinv(C, rcond=1e-12, hermitian=True) @ B.T

    ms = float(marginal([6])[0, 0]) if with_scale else 0.0
    mh = float(np.linalg.eigvalsh(marginal([3, 4])).min())
    if not with_scale:
        lam_max = float(np.linalg.eigvalsh(H[:6, :6]).max())
    return {
        "scale_ratio": ms / lam_max,
        "horizontal_ratio": mh / lam_max,
        "scale_observable": (ms / lam_max >= OBS_RATIO_MIN) if with_scale else None,
        "scale_fixed": not with_scale,
        "horizontal_observable": mh / lam_max >= OBS_RATIO_MIN,
        "threshold": OBS_RATIO_MIN,
        "radius_m": float(radius),
    }


def icp_point_to_plane(
    src: np.ndarray,
    tgt: np.ndarray,
    init: Optional[Sim3] = None,
    dof: int = 7,
    schedule: Sequence[float] = ICP_SCHEDULE,
    iters: int = 30,
    scale_bounds: tuple[float, float] = (0.5, 2.0),
    up: Sequence[float] = (0.0, 0.0, 1.0),
    k: int = 10,
    fitness_min: float = FITNESS_MIN,
    rmse_max: float = INLIER_RMSE_MAX,
) -> IcpResult:
    """Point-to-plane ICP src -> tgt (target normals from k-NN PCA). Gauss-Newton per iteration."""
    src = np.asarray(src, float)
    tgt = np.asarray(tgt, float)
    up = np.asarray(up, float) / np.linalg.norm(up)
    T = init or Sim3()
    s0 = T.s
    tree = cKDTree(tgt)
    _, tgt_normals, tgt_var = local_planes(tgt, tgt, k, tree, with_variation=True)
    planar = tgt_var <= PLANAR_MAX_VARIATION
    history = []
    converged = False
    for dmax in schedule:
        for _ in range(iters):
            p = T.apply(src)
            d, j = tree.query(p, distance_upper_bound=dmax)
            m = np.isfinite(d)
            m[m] &= planar[j[m]]
            if m.sum() < 10:
                break
            q, nrm, pm = tgt[j[m]], tgt_normals[j[m]], p[m]
            c = pm.mean(0)
            u = pm - c
            r = np.einsum("ni,ni->n", nrm, pm - q)
            J = _jacobian(u, nrm, dof, up)
            # Huber-like weights keep the 3 m stage from being dominated by far matches
            w = 1.0 / np.maximum(1.0, np.abs(r) / (0.5 * dmax))
            H = J.T @ (J * w[:, None]) + 1e-9 * np.eye(J.shape[1])
            g = J.T @ (w * r)
            x = -np.linalg.solve(H, g)
            T = _update(x, dof, up, c).compose(T)
            if dof == 7:
                lo, hi = scale_bounds[0] * s0, scale_bounds[1] * s0
                if not lo <= T.s <= hi:
                    T = Sim3(float(np.clip(T.s, lo, hi)), T.R, T.t)
            step = float(np.linalg.norm(x))
            history.append({"dmax": dmax, "n": int(m.sum()), "rmse": float(np.sqrt(np.mean(r ** 2))), "step": step})
            if step < 1e-7:
                converged = True
                break
    p = T.apply(src)
    d, j = tree.query(p, distance_upper_bound=schedule[-1])
    m = np.isfinite(d)
    fitness = float(m.mean()) if len(m) else 0.0
    mp = m.copy()
    mp[m] &= planar[j[m]]
    if mp.sum() >= 10:
        r = np.einsum("ni,ni->n", tgt_normals[j[mp]], p[mp] - tgt[j[mp]])
        rmse = float(np.sqrt(np.mean(r ** 2)))
        u = p[mp] - p[mp].mean(0)
        radius = float(np.median(np.linalg.norm(u, axis=1)))
        obs = observability(u, tgt_normals[j[mp]], radius, with_scale=(dof == 7))
    else:
        rmse = float("inf")
        obs = {"scale_observable": False, "horizontal_observable": False, "scale_ratio": 0.0, "horizontal_ratio": 0.0}
    # structure check: if the reconstruction has walls, they must match walls too (QA C3b:
    # a wrong local minimum where only the ground fits must not pass as "aligned")
    _, src_n = local_planes(p, p, k)
    struct = np.abs(src_n @ up) < np.cos(np.radians(60))
    share = float(struct.mean()) if len(struct) else 0.0
    struct_fit = float(m[struct].mean()) if struct.any() else None
    obs["structure_share"] = share
    obs["structure_fitness"] = struct_fit
    accepted = fitness >= fitness_min and rmse <= rmse_max
    if share >= STRUCTURE_MIN_SHARE and struct_fit is not None and struct_fit < fitness_min:
        accepted = False
        obs["reject_reason"] = "STRUCTURE_FITNESS_LOW: walls do not match - needs a better initial alignment"
    return IcpResult(T, fitness, rmse, int(m.sum()), dof, converged, accepted, obs, history)


def align_with_observability(src, tgt, init: Sim3, prior_scale: Optional[float] = None, **kw) -> tuple[IcpResult, list[str]]:
    """7-DoF ICP, then the 5.5-4c fallbacks: fix scale (6 DoF) and/or keep the initial horizontal shift."""
    flags = []
    # coarse stages with the scale held at the prior (a free scale at 3 m correspondence distance
    # collapses towards whatever is nearest), then all 7 DoF at 1.0 -> 0.3 m
    coarse = icp_point_to_plane(src, tgt, init, dof=6, schedule=ICP_SCHEDULE[:2], **kw)
    res = icp_point_to_plane(src, tgt, coarse.transform, dof=7, schedule=ICP_SCHEDULE[1:], **kw)
    res.history = coarse.history + res.history
    if not res.observability.get("scale_observable", False):
        flags.append("SCALE_UNOBSERVABLE: scale fixed to the prior (camera height 1.45 m), 6-DoF re-alignment")
        base = Sim3(prior_scale if prior_scale else init.s, init.R, init.t)
        res = icp_point_to_plane(src, tgt, base, dof=6, **kw)
        res.observability = {**res.observability, **observability_after(res, src, tgt, with_scale=False)}
    if not res.observability.get("horizontal_observable", False):
        flags.append("HORIZONTAL_UNOBSERVABLE: horizontal shift kept from GPS/GPX; GEO-2 (facade) not judgeable, "
                     "C2C cannot judge horizontal alignment")
        # keep rotation, scale and height from ICP, but put the source centroid where the
        # GPS/GPX initial transform put it horizontally
        T = res.transform
        c = np.asarray(src, float).mean(0)
        shift = init.apply(c[None])[0] - T.apply(c[None])[0]
        shift[2] = 0.0
        res.transform = Sim3(T.s, T.R, T.t + shift)
    return res, flags


def observability_after(res: IcpResult, src, tgt, k: int = 10, with_scale: bool = True) -> dict:
    p = res.transform.apply(np.asarray(src, float))
    tgt = np.asarray(tgt, float)
    tree = cKDTree(tgt)
    d, j = tree.query(p, distance_upper_bound=ICP_SCHEDULE[-1])
    m = np.isfinite(d)
    if m.sum() < 10:
        return {"scale_observable": False, "horizontal_observable": False}
    _, n, var = local_planes(tgt, tgt[j[m]], k, tree, with_variation=True)
    keep = var <= PLANAR_MAX_VARIATION
    pm_ = p[m][keep]
    u = pm_ - pm_.mean(0)
    return observability(u, n[keep], float(np.median(np.linalg.norm(u, axis=1))), with_scale=with_scale)


# --------------------------------------------------------------------------- checks


def check_inside_bbox(points: np.ndarray, ref: np.ndarray, margin: float = 200.0) -> None:
    """Raise GeoRangeError if the reconstruction centre lies outside the GT bbox + margin."""
    c = np.median(np.asarray(points, float), axis=0)
    lo = np.min(ref, axis=0) - margin
    hi = np.max(ref, axis=0) + margin
    if np.any(c[:2] < lo[:2]) or np.any(c[:2] > hi[:2]):
        dist = float(np.linalg.norm(np.maximum(lo[:2] - c[:2], 0) + np.maximum(c[:2] - hi[:2], 0)))
        raise GeoRangeError(
            f"reconstruction centre {c[:2].round(1).tolist()} is {dist / 1000:.1f} km outside the ground-truth area "
            "(lat/lon order? wrong CRS? wrong region?)"
        )


def datum_warning(vertical_shift_m: float, limit: float = 10.0) -> Optional[str]:
    if abs(vertical_shift_m) > limit:
        return (f"DATUM_WARNING: alignment moved the reconstruction {vertical_shift_m:+.1f} m vertically; "
                "orthometric vs ellipsoidal height mix-up? (QA C6b)")
    return None


# --------------------------------------------------------------------------- ground / facade selection


def estimate_normals(points: np.ndarray, k: int = 12) -> np.ndarray:
    _, n = local_planes(points, points, k)
    return n


def select_eval_points(points, cam_centers, normals, cam_height_ref: float, up=(0, 0, 1.0),
                       dmin: float = 0.5, dmax: float = 30.0, max_tilt_deg: float = 20.0, below_cam_m: float = 0.8):
    """Ground / facade candidate masks (5.5-7), all in the z-up ENU frame."""
    points = np.asarray(points, float)
    up = np.asarray(up, float)
    dcam = cKDTree(cam_centers).query(points)[0]
    near = (dcam >= dmin) & (dcam <= dmax)
    cosu = np.abs(normals @ up)
    ground = near & (cosu >= np.cos(np.radians(max_tilt_deg))) & (points @ up <= cam_height_ref - below_cam_m)
    facade = near & (cosu <= np.sin(np.radians(max_tilt_deg)))
    return ground, facade


def distance_to_segments_2d(points_xy: np.ndarray, segments: np.ndarray) -> np.ndarray:
    """Horizontal distance from points (n,2) to the nearest of segments (m,2,2)."""
    P = np.asarray(points_xy, float)[:, None, :]
    A = segments[None, :, 0, :]
    B = segments[None, :, 1, :]
    AB = B - A
    t = np.clip(np.einsum("nmi,nmi->nm", P - A, AB) / np.maximum(np.einsum("nmi,nmi->nm", AB, AB), 1e-12), 0, 1)
    C = A + t[..., None] * AB
    return np.linalg.norm(P - C, axis=2).min(1)
