"""Pose metrics: ATE (Sim3/SE3), ARE, RPE (frame and time interval), association.

Definitions follow p0_eval 5.1/5.3 (POS-1..7) and qa/metric_validation_plan.md 5:

* Poses are camera-to-world in the session convention (``patchwork-gl-c2w-v1``).
  Conversions from model outputs happen in ``recon.eval.methods`` through
  ``contracts.conventions`` only.
* ATE: Umeyama alignment of camera centres (estimate -> reference), RMSE of the
  residual position error. ``mode`` = "sim3" | "se3" | "none".
* Degenerate baselines (spread below ``min_spread``): the alignment rotation comes
  from the chordal L2 rotation average instead of Umeyama and ATE is flagged.
* ARE: global rotation Ra = argmin sum ||R_ref_i - Ra R_est_i||_F (chordal L2), then
  RMSE of the per-frame angle of R_ref_i^T Ra R_est_i, angles via
  ``scipy.spatial.transform.Rotation.magnitude`` (stable near 0).
* RPE: relative motion over a frame step or a time step (1.0 s by default), the
  translation error expressed in the reference frame i, after applying the Sim3
  scale to the estimate (scale-free comparison); rotation error is the geodesic angle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np
from scipy.spatial.transform import Rotation

from contracts import conventions as cv

POSE_PARAMS = {
    "convention": cv.CONVENTION_ID,
    "ate": {"alignment": "Umeyama on camera centres (estimate -> reference)", "modes": ["sim3", "se3"], "statistic": "RMSE"},
    "are": {"alignment": "chordal L2 rotation average", "angle": "scipy Rotation.magnitude", "statistic": "RMSE", "qa_alarm_deg": 5.0},
    "rpe": {"steps": ["1 frame", "1.0 s"], "scale": "Sim3 scale applied to the estimate", "statistic": "RMSE",
            "time_tolerance": "0.5 x median frame interval"},
    "association": {"by": "frame_id (default) or nearest timestamp", "time_tol": "1/(2 fps)", "min_matched_fraction": 0.9},
    "ate_pct": "ATE RMSE / reference path length (input order) x 100",
    "degenerate": "spread (RMS distance of reference centres to their centroid) < min_spread",
}

ARE_ALARM_DEG = 5.0


class AssociationError(ValueError):
    """Too few estimate/reference pairs (e.g. timestamps in ms vs s)."""


class PoseInputError(ValueError):
    """Invalid pose array (shape, non-rigid rotation, NaN)."""


def as_poses(T: np.ndarray) -> np.ndarray:
    """Validate an (N, 4, 4) array of rigid camera-to-world transforms."""
    T = np.asarray(T, dtype=np.float64)
    if T.ndim != 3 or T.shape[1:] != (4, 4):
        raise PoseInputError(f"expected (N,4,4) poses, got {T.shape}")
    if not np.all(np.isfinite(T)):
        raise PoseInputError("poses contain NaN/inf")
    for i in range(len(T)):
        try:
            cv.check_rigid(T[i], tol=1e-3)
        except ValueError as exc:
            raise PoseInputError(f"pose {i}: {exc}") from exc
    return T


def poses_from_arrays(t: np.ndarray, q_xyzw: np.ndarray) -> np.ndarray:
    """(N,3) positions + (N,4) quaternions (x, y, z, w) -> (N,4,4) via contracts.conventions."""
    return np.stack([cv.pose_to_matrix(ti, qi) for ti, qi in zip(np.asarray(t), np.asarray(q_xyzw))])


# --------------------------------------------------------------------------- alignment


def umeyama(src: np.ndarray, dst: np.ndarray, with_scale: bool) -> tuple[float, np.ndarray, np.ndarray]:
    """Least-squares similarity dst ~ s R src + t (Umeyama 1991)."""
    src = np.asarray(src, float)
    dst = np.asarray(dst, float)
    mu_s, mu_d = src.mean(0), dst.mean(0)
    xs, xd = src - mu_s, dst - mu_d
    S = xd.T @ xs / len(src)
    U, D, Vt = np.linalg.svd(S)
    E = np.eye(3)
    E[2, 2] = np.sign(np.linalg.det(U) * np.linalg.det(Vt)) or 1.0
    R = U @ E @ Vt
    var = xs.var(0).sum()
    s = float((D * np.diag(E)).sum() / var) if (with_scale and var > 0) else 1.0
    t = mu_d - s * R @ mu_s
    return s, R, t


def chordal_rotation(R_est: np.ndarray, R_ref: np.ndarray) -> np.ndarray:
    """Ra = argmin sum ||R_ref_i - Ra R_est_i||_F (proper rotation)."""
    M = np.einsum("nij,nkj->ik", R_ref, R_est)  # sum R_ref_i R_est_i^T
    U, _, Vt = np.linalg.svd(M)
    d = np.sign(np.linalg.det(U @ Vt)) or 1.0
    return U @ np.diag([1.0, 1.0, d]) @ Vt


def align_given_rotation(src: np.ndarray, dst: np.ndarray, R: np.ndarray, with_scale: bool) -> tuple[float, np.ndarray]:
    """Scale and translation for dst ~ s R src + t with R fixed."""
    mu_s, mu_d = src.mean(0), dst.mean(0)
    xs, xd = src - mu_s, dst - mu_d
    rs = (R @ xs.T).T
    den = float((xs ** 2).sum())
    s = float((xd * rs).sum() / den) if (with_scale and den > 0) else 1.0
    return s, mu_d - s * R @ mu_s


def spread(p: np.ndarray) -> float:
    p = np.asarray(p, float)
    return float(np.sqrt(((p - p.mean(0)) ** 2).sum(1).mean()))


def path_length(p: np.ndarray) -> float:
    p = np.asarray(p, float)
    return float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum()) if len(p) > 1 else 0.0


@dataclass
class Alignment:
    s: float
    R: np.ndarray
    t: np.ndarray
    mode: str
    degenerate: bool

    def apply_points(self, p: np.ndarray) -> np.ndarray:
        return (self.s * (self.R @ np.asarray(p, float).T)).T + self.t

    def apply_poses(self, T: np.ndarray) -> np.ndarray:
        out = np.array(T, dtype=float, copy=True)
        out[:, :3, :3] = np.einsum("ij,njk->nik", self.R, out[:, :3, :3])
        out[:, :3, 3] = self.apply_points(out[:, :3, 3])
        return out

    def as_dict(self) -> dict:
        return {"scale": self.s, "R": self.R.tolist(), "t": self.t.tolist(), "mode": self.mode, "degenerate": self.degenerate}


def align(T_est: np.ndarray, T_ref: np.ndarray, mode: str = "sim3", min_spread: float = 0.0) -> Alignment:
    """Alignment estimate -> reference. Falls back to chordal rotation when the baseline is degenerate."""
    if mode not in ("sim3", "se3", "none"):
        raise ValueError(mode)
    pe, pr = T_est[:, :3, 3], T_ref[:, :3, 3]
    if mode == "none":
        return Alignment(1.0, np.eye(3), np.zeros(3), mode, False)
    degenerate = spread(pr) < min_spread or len(pe) < 3
    if degenerate:
        R = chordal_rotation(T_est[:, :3, :3], T_ref[:, :3, :3])
        s, t = align_given_rotation(pe, pr, R, mode == "sim3")
    else:
        s, R, t = umeyama(pe, pr, mode == "sim3")
    return Alignment(s, R, t, mode, bool(degenerate))


# --------------------------------------------------------------------------- metrics


def ate(T_est: np.ndarray, T_ref: np.ndarray, mode: str = "sim3", min_spread: float = 0.0) -> tuple[float, Alignment]:
    a = align(T_est, T_ref, mode, min_spread)
    d = a.apply_points(T_est[:, :3, 3]) - T_ref[:, :3, 3]
    return float(np.sqrt((d ** 2).sum(1).mean())), a


def angles_deg(R: np.ndarray) -> np.ndarray:
    return np.degrees(Rotation.from_matrix(R).magnitude())


def are(T_est: np.ndarray, T_ref: np.ndarray) -> tuple[float, np.ndarray]:
    """Absolute rotation error (deg RMSE) after the chordal global rotation; returns (are, Ra)."""
    Re, Rr = T_est[:, :3, :3], T_ref[:, :3, :3]
    Ra = chordal_rotation(Re, Rr)
    E = np.einsum("nji,jk,nkl->nil", Rr, Ra, Re)  # R_ref^T Ra R_est
    ang = angles_deg(E)
    return float(np.sqrt(np.mean(ang ** 2))), Ra


def _pairs_by_step(n: int, step: int) -> np.ndarray:
    i = np.arange(max(n - step, 0))
    return np.stack([i, i + step], 1)


def pairs_by_time(t: np.ndarray, dt: float, tol: Optional[float] = None) -> np.ndarray:
    """Index pairs (i, j) with t_j closest to t_i + dt within tol (default half the median interval)."""
    t = np.asarray(t, float)
    if len(t) < 2:
        return np.zeros((0, 2), int)
    if tol is None:
        tol = 0.5 * float(np.median(np.diff(t)))
    out = []
    for i, ti in enumerate(t):
        j = int(np.argmin(np.abs(t - (ti + dt))))
        if j > i and abs(t[j] - (ti + dt)) <= tol:
            out.append((i, j))
    return np.asarray(out, int).reshape(-1, 2)


def rpe(T_est: np.ndarray, T_ref: np.ndarray, pairs: np.ndarray, scale: float = 1.0) -> dict:
    """Relative pose error over index pairs. ``scale`` multiplies estimate translations (Sim3 scale)."""
    if len(pairs) == 0:
        return {"n": 0, "trans_rmse": None, "trans_pct": None, "rot_rmse_deg": None}
    i, j = pairs[:, 0], pairs[:, 1]
    Rg_i, Rg_j = T_ref[i, :3, :3], T_ref[j, :3, :3]
    Re_i, Re_j = T_est[i, :3, :3], T_est[j, :3, :3]
    dRg = np.einsum("nji,njk->nik", Rg_i, Rg_j)
    dRe = np.einsum("nji,njk->nik", Re_i, Re_j)
    tg = np.einsum("nji,nj->ni", Rg_i, T_ref[j, :3, 3] - T_ref[i, :3, 3])
    te = scale * np.einsum("nji,nj->ni", Re_i, T_est[j, :3, 3] - T_est[i, :3, 3])
    E = np.einsum("nji,njk->nik", dRg, dRe)
    terr = np.einsum("nji,nj->ni", dRg, te - tg)
    tn = np.linalg.norm(terr, axis=1)
    ref_motion = np.sqrt(np.mean(np.linalg.norm(tg, axis=1) ** 2))
    ang = angles_deg(E)
    tr = float(np.sqrt(np.mean(tn ** 2)))
    return {
        "n": int(len(pairs)),
        "trans_rmse": tr,
        "trans_pct": float(100.0 * tr / ref_motion) if ref_motion > 0 else None,
        "rot_rmse_deg": float(np.sqrt(np.mean(ang ** 2))),
    }


def associate_by_time(t_est: Sequence[float], t_ref: Sequence[float], tol: float, min_fraction: float = 0.9) -> np.ndarray:
    """Nearest-timestamp pairs (i_est, j_ref) within ``tol`` seconds; raises if < min_fraction matched."""
    te = np.asarray(t_est, float)
    tr = np.asarray(t_ref, float)
    pairs = []
    used = set()
    for i, ti in enumerate(te):
        j = int(np.argmin(np.abs(tr - ti)))
        if abs(tr[j] - ti) <= tol and j not in used:
            pairs.append((i, j))
            used.add(j)
    frac = len(pairs) / max(min(len(te), len(tr)), 1)
    if frac < min_fraction:
        raise AssociationError(
            f"only {len(pairs)} of {min(len(te), len(tr))} poses matched within {tol * 1000:.1f} ms "
            f"({frac:.0%} < {min_fraction:.0%}); check time units (s vs ms) and clock offsets"
        )
    return np.asarray(pairs, int).reshape(-1, 2)


def associate_by_id(ids_est: Sequence[int], ids_ref: Sequence[int], min_fraction: float = 0.9) -> np.ndarray:
    """Pairs of indices with equal frame_id; raises if fewer than min_fraction of the estimate is matched."""
    pos = {int(f): j for j, f in enumerate(ids_ref)}
    pairs = [(i, pos[int(f)]) for i, f in enumerate(ids_est) if int(f) in pos]
    frac = len(pairs) / max(len(ids_est), 1)
    if frac < min_fraction:
        raise AssociationError(f"only {len(pairs)}/{len(ids_est)} estimated frames have a reference pose ({frac:.0%})")
    return np.asarray(pairs, int).reshape(-1, 2)


def pose_metrics(
    T_est: np.ndarray,
    T_ref: np.ndarray,
    t: Optional[np.ndarray] = None,
    rpe_dt: float = 1.0,
    min_spread: float = 0.0,
    metric_reference: bool = False,
) -> dict:
    """All pose metrics for already-associated pose lists (same length, same order).

    ``t``: timestamps (s) of the reference frames for the 1 s RPE. ``metric_reference``:
    the reference is metric (A path), so metre values, SE3 ATE and the scale error are kept.
    """
    T_est = as_poses(T_est)
    T_ref = as_poses(T_ref)
    if len(T_est) != len(T_ref):
        raise PoseInputError("estimate and reference must be associated first")
    if len(T_est) < 3:
        raise PoseInputError("need at least 3 poses")
    ate_sim3, a = ate(T_est, T_ref, "sim3", min_spread)
    ate_se3, _ = ate(T_est, T_ref, "se3", min_spread)
    are_deg, _ = are(T_est, T_ref)
    L = path_length(T_ref[:, :3, 3])
    sp = spread(T_ref[:, :3, 3])
    r1 = rpe(T_est, T_ref, _pairs_by_step(len(T_est), 1), scale=a.s)
    rt = rpe(T_est, T_ref, pairs_by_time(t, rpe_dt), scale=a.s) if t is not None else {"n": 0, "trans_rmse": None, "trans_pct": None, "rot_rmse_deg": None}
    out = {
        "n": int(len(T_est)),
        "ate_sim3": ate_sim3,
        "ate_pct": 100.0 * ate_sim3 / L if L > 0 else None,
        "ate_spread_ratio": ate_sim3 / sp if sp > 0 else None,
        "are_deg": are_deg,
        "rpe_1s": rt,
        "rpe_1f": r1,
        "sim3_scale": a.s,
        "path_length": L,
        "spread": sp,
        "degenerate": a.degenerate,
        "alignment": a.as_dict(),
        "flags": [],
    }
    if metric_reference:
        out["ate_se3_m"] = ate_se3
        out["scale_err_pct"] = 100.0 * abs(a.s - 1.0)  # POS-5: |s - 1| of the Sim3 scale (estimate -> metric reference)
    if are_deg > ARE_ALARM_DEG:
        out["flags"].append(f"ARE_ALARM: {are_deg:.1f} deg > {ARE_ALARM_DEG} deg - check pose convention / quaternion order before reading other pose metrics")
    if a.degenerate:
        out["flags"].append("DEGENERATE_BASELINE: ATE not interpretable, read RPE rotation and ARE only")
    return out
