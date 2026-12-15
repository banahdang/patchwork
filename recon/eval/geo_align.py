"""Session-level alignment of the reference frame to the ground-truth ENU frame (p0_eval 5.5 steps 2-5).

One transform per session, computed from a **method-independent** cloud (reference SfM sparse
points on the S path), then applied to every method. S path initial values: gravity from the
ground plane, scale from a 1.45 m camera height, translation from GPS at the start, heading
from the GPS track (>= 10 m) or 72 candidates. Then point-to-plane ICP (7 DoF, scale bounded),
observability checks and the 4c fall-backs (metrics/geometry.py).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.spatial.transform import Rotation

from scipy.spatial import cKDTree

from contracts import conventions as cv
from recon.eval.metrics import geometry as gm

CAM_HEIGHT_PRIOR = 1.45

# --------------------------------------------------------------------------- T-014a (D14) acceptance rules
# All thresholds of the session-alignment acceptance live here, by name (written into session_alignment.json).
# Before T-014a the only rule was ICP fitness >= 0.3 and inlier RMSE <= 0.3 m on *all* reference points; on
# facade-only SfM clouds that accepted 90-degree tilted transforms (facade laid on the LiDAR ground) and rejected
# right ones (SfM facade points have no counterpart in airborne LiDAR) - QA 1st review, section 5.
CAM_UP_ROLL_MAX_DEG = 15.0        # rms camera roll (x axis out of the horizontal plane) above which the x-axis
                                  # null space is not trusted and the mean camera +y is used instead (flagged)
CAM_UP_DEGENERATE_EIG = 0.01      # 2nd eigenvalue of sum(x x^T)/n below this: x axes nearly parallel (no yaw)
GROUND_NORMAL_MAX_DEG = 35.0      # ground-plane normal vs camera-up estimate (before and after the SVD refit)
GROUND_MIN_INLIERS = 30           # RANSAC ground plane needs at least this many reference points ...
GROUND_MIN_SPREAD = 0.15          # ... spread in 2-D (sqrt(l2/l1) of the inliers; a facade strip is ~1-D)
SCALE_RATIO_RANGE = (0.5, 2.0)    # final scale / prior scale (camera height 1.45 m); = ICP bounds
SCALE_BOUND_MARGIN = 0.02         # |log ratio| within 2 % of the bound = ICP stopped at the bound -> reject
UP_TILT_MAX_DEG = 5.0             # aligned camera-up vs ENU +z (T-011 rehearsal: right alignments <= 4.1 deg,
                                  # wrong-but-otherwise-plausible ones >= 5.05 deg - thin margin, see report)
CAM_HEIGHT_RANGE_M = (0.8, 2.5)   # median aligned camera height above the ground-truth ground
GROUND_FIT_DIST_M = 0.30          # ground candidate within this vertical distance of the GT ground = inlier
GROUND_FIT_MIN_POINTS = 30        # fewer ground candidates over GT ground -> not judgeable (FEW_GROUND_POINTS)
GROUND_FITNESS_MIN = 0.5          # share of ground candidates on the GT ground
GPS_PATH_RATIO_RANGE = (0.67, 1.5)  # GPS track / aligned camera path (5.5-4d, GPS track >= 10 m): outside -> flag only.
                                    # Not an acceptance rule: it rejected 3 right alignments in the T-011 rehearsal
GT_GROUND_NEAR_M = 2.0            # a point counts as "over GT ground" if a GT ground point is this close in xy
ORACLE_GROUND_MED_MAX_M = 0.5     # synthetic oracle (harness, SYN-GOOD only): ground median above this -> implausible

ALIGN_RULES = {
    "version": "t014a-1",
    "cam_up": {"source": "null space of camera x axes (level roll)", "roll_max_deg": CAM_UP_ROLL_MAX_DEG,
               "degenerate_eig": CAM_UP_DEGENERATE_EIG},
    "ground_plane": {"normal_max_deg": GROUND_NORMAL_MAX_DEG, "min_inliers": GROUND_MIN_INLIERS, "min_spread": GROUND_MIN_SPREAD},
    "accept": {"scale_ratio_range": list(SCALE_RATIO_RANGE), "scale_bound_margin": SCALE_BOUND_MARGIN,
               "up_tilt_max_deg": UP_TILT_MAX_DEG, "cam_height_range_m": list(CAM_HEIGHT_RANGE_M),
               "ground_fit_dist_m": GROUND_FIT_DIST_M, "ground_fit_min_points": GROUND_FIT_MIN_POINTS,
               "ground_fitness_min": GROUND_FITNESS_MIN, "gps_path_ratio_range_flag_only": list(GPS_PATH_RATIO_RANGE)},
    "legacy_icp_accept": {"fitness_min": gm.FITNESS_MIN, "inlier_rmse_max_m": gm.INLIER_RMSE_MAX,
                          "note": "recorded only (legacy_icp_accepted); no longer decides acceptance"},
    "oracle": {"syn_good_ground_med_max_m": ORACLE_GROUND_MED_MAX_M},
    "fallback": "if the 7-DoF result fails a check: 4-DoF ICP (yaw + xyz) from the start, height snapped to GT ground",
}

# reason codes (session_alignment.json "reason" / "reject_reasons", results.csv align_reason)
NO_GROUND_PLANE = "NO_GROUND_PLANE"
FEW_GROUND_POINTS = "FEW_GROUND_POINTS"      # not judgeable (not a failure of the reconstruction)
SCALE_NONPOSITIVE = "SCALE_NONPOSITIVE"
SCALE_OUT_OF_RANGE = "SCALE_OUT_OF_RANGE"
SCALE_AT_BOUND = "SCALE_AT_BOUND"
UP_TILT = "UP_TILT"
CAM_HEIGHT = "CAM_HEIGHT"
GROUND_FITNESS_LOW = "GROUND_FITNESS_LOW"
GPS_PATH_MISMATCH = "GPS_PATH_MISMATCH"
ALIGN_IMPLAUSIBLE = "ALIGN_IMPLAUSIBLE"      # set by the harness oracle (synthetic rehearsal only)


@dataclass
class GroundTruth:
    points: np.ndarray  # ENU (z up)
    classes: np.ndarray
    enu_frame: dict
    source: str

    @property
    def ground(self) -> np.ndarray:
        g = self.points[self.classes == 2]
        return g if len(g) else self.points


def load_gt(gt_dir: Path) -> Optional[GroundTruth]:
    """T-004 output folder <gt_lidar>/<region>/: clip/*_enu.laz|las + meta.json."""
    gt_dir = Path(gt_dir)
    files = sorted(list((gt_dir / "clip").glob("*_enu.laz")) + list((gt_dir / "clip").glob("*_enu.las")))
    if not files or not (gt_dir / "meta.json").is_file():
        return None
    import laspy

    las = laspy.read(str(files[0]))
    P = np.stack([np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)], 1).astype(np.float64)
    meta = json.loads((gt_dir / "meta.json").read_text())
    return GroundTruth(P, np.asarray(las.classification), meta["enu_frame"], files[0].name)


def gt_areas(gt_root: Path, region: str) -> list[Path]:
    """T-004 area folders of a region: the preset ``<region>/`` and the extra ``<region>-*/`` areas that
    ``fetch.py check-coverage`` asks for (e.g. Lund inside se-malmo, HD-31)."""
    gt_root = Path(gt_root)
    out = [gt_root / region] if (gt_root / region).is_dir() else []
    out += sorted(p for p in gt_root.glob(f"{region}-*") if p.is_dir())
    return out


def load_gt_for_session(gt_root: Path, region: str, gps_rows: list[dict], t0: Optional[float] = None) -> tuple[Optional[GroundTruth], dict]:
    """Ground truth for one session: the area whose centre is nearest to the session's start GPS point and
    whose circle holds it (T-011 C1: the harness used to read only ``<region>/`` and so compared a Lund
    session with the Malmo clip). Without GPS only a single area can be used unambiguously."""
    areas = [a for a in gt_areas(gt_root, region) if (a / "meta.json").is_file()]
    info = {"candidates": [a.name for a in areas], "chosen": None}
    if not areas:
        info["reason"] = "NO_GT_AREA"
        return None, info
    if not gps_rows:
        if len(areas) == 1:
            info["chosen"] = areas[0].name
            return load_gt(areas[0]), info
        info["reason"] = "NO_GPS_MANY_AREAS"
        return None, info
    rows = gps_rows
    if t0 is not None:
        rows = [min(gps_rows, key=lambda r: abs(float(r["t_utc"]) - t0))]
    best = None
    for a in areas:
        meta = json.loads((a / "meta.json").read_text())
        _, xy = gps_enu(rows[:1], meta["enu_frame"])
        d = float(np.hypot(*xy[0]))
        radius = float((meta.get("aoi") or {}).get("radius_m") or 500.0)
        info.setdefault("distances_m", {})[a.name] = round(d, 1)
        if d <= radius and (best is None or d < best[0]):
            best = (d, a)
    if best is None:
        info["reason"] = "OUTSIDE_GT"
        return None, info
    info["chosen"] = best[1].name
    return load_gt(best[1]), info


def gps_enu(gps_rows: list[dict], enu_frame: dict) -> tuple[np.ndarray, np.ndarray]:
    """gps.csv rows -> (t_utc, ENU xy at the ground-truth origin) using the T-004 ENU frame."""
    from recon.eval.synth_scene import gtlidar_crs

    EnuFrame, _ = gtlidar_crs()
    fr = EnuFrame(enu_frame["origin_lat_deg"], enu_frame["origin_lon_deg"], enu_frame["origin_h_ellipsoidal_m"])
    from gtlidar.crs import geog3d_to_ecef

    t = np.array([float(r["t_utc"]) for r in gps_rows])
    lat = np.array([float(r["lat"]) for r in gps_rows])
    lon = np.array([float(r["lon"]) for r in gps_rows])
    X, Y, Z = geog3d_to_ecef(lon, lat, np.zeros_like(lat))
    e, n, _ = fr.from_ecef(X, Y, Z)
    return t, np.stack([e, n], 1)


class NoGroundPlane(ValueError):
    """No plane whose normal is within GROUND_NORMAL_MAX_DEG of the camera-up estimate (facade-only cloud)."""


def _angle_deg(a, b) -> float:
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    return float(np.degrees(np.arccos(np.clip(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)), -1.0, 1.0))))


def camera_up_estimate(cams_T: np.ndarray) -> tuple[np.ndarray, dict]:
    """World "up" of the reference frame from the camera orientations alone.

    Hand-held phones are held level (little roll), so every camera x axis (image right) is horizontal and up is the
    direction most perpendicular to all of them: the smallest eigenvector of sum(x x^T). This does not depend on
    the pitch. The mean camera +y (used before T-014a) does: cameras looking up at a facade tilt it backwards by the
    pitch (median 12.8 deg, max 32 deg in the T-011 rehearsal), enough to let a facade pass as "ground".
    Sign: +y of the gl camera is image up. If the x axes are nearly parallel (no yaw), walking displacements (also
    horizontal) fix the missing direction; if the roll is not level the mean +y is used and flagged."""
    X = cams_T[:, :3, 0] / np.linalg.norm(cams_T[:, :3, 0], axis=1, keepdims=True)
    ymean = cams_T[:, :3, 1].mean(0)
    ymean = ymean / np.linalg.norm(ymean)
    e, V = np.linalg.eigh(X.T @ X / len(X))
    u = V[:, 0]
    info = {"cam_up_source": "x_axis_null_space", "cam_x_eig": [float(v) for v in e]}
    if e[1] < CAM_UP_DEGENERATE_EIG:
        C = cams_T[:, :3, 3]
        d = np.diff(C, axis=0)
        L = np.linalg.norm(d, axis=1)
        d = d[L > 1e-9 * max(L.max(initial=0.0), 1e-12)]
        B = V[:, :2]
        M = None
        if len(d) >= 2:
            dd = d / np.linalg.norm(d, axis=1, keepdims=True)
            M = B.T @ (dd.T @ dd / len(dd)) @ B
        if M is not None and np.linalg.eigvalsh(M)[1] > 0.3:  # walking has a component in the null space: it is horizontal
            a = np.linalg.eigh(M)[1][:, 0]
            info["cam_up_source"] = "x_axis_null_space+walk_direction"
        else:  # sideways walk along a facade with a fixed heading: the pitch cannot be separated from up by orientations
            a = B.T @ ymean
            info["cam_up_source"] = "x_axis_null_space+mean_y"
            info["pitch_unresolved"] = True
            info["flag"] = ("CAM_UP_PITCH_UNRESOLVED: no yaw change and no forward walk - up taken from the ground plane "
                            "(projected on the plane normal to the camera x axes); UP_TILT check is weak for this session")
        u = B @ a
        u = u / np.linalg.norm(u)
    if u @ ymean < 0:
        u = -u
    roll_rms = float(np.degrees(np.arcsin(np.sqrt(np.clip(np.mean((X @ u) ** 2), 0, 1)))))
    info["roll_rms_deg"] = roll_rms
    info["angle_to_mean_y_deg"] = _angle_deg(u, ymean)
    info["null_space_basis"] = V[:, :2].tolist() if info.get("pitch_unresolved") else None
    if roll_rms > CAM_UP_ROLL_MAX_DEG:
        u = ymean
        info["cam_up_source"] = "mean_camera_y (roll not level)"
        info["flag"] = f"CAM_UP_FROM_MEAN_Y: rms roll {roll_rms:.1f} deg > {CAM_UP_ROLL_MAX_DEG} - up may be tilted by the pitch"
    return u, info


def find_ground_plane(points: np.ndarray, cam_centers: np.ndarray, up: np.ndarray, seed: int = 0):
    """RANSAC ground plane below the cameras with its normal within GROUND_NORMAL_MAX_DEG of ``up``.

    Returns (centroid, normal, inlier mask over ``points``, info). Raises :class:`NoGroundPlane` when no such plane
    exists - the facade is never used as the ground (T-014a)."""
    C0 = cam_centers.mean(0)
    med_d = float(np.median(np.linalg.norm(points - C0, axis=1)))
    below = (points - C0) @ up < 0
    if below.sum() < GROUND_MIN_INLIERS:
        raise NoGroundPlane(f"only {int(below.sum())} reference points below the cameras")
    idx = np.flatnonzero(below)
    c, n, inl = ransac_plane(points[idx], up, 0.01 * med_d, max_tilt_deg=GROUND_NORMAL_MAX_DEG, seed=seed)
    tilt = _angle_deg(n, up)
    P = points[idx][inl]
    sv = np.linalg.svd(P - P.mean(0), compute_uv=False)
    spread = float(sv[1] / max(sv[0], 1e-12))
    info = {"ground_inliers": int(inl.sum()), "ground_share": float(inl.sum() / len(points)), "ground_normal_vs_cam_up_deg": tilt,
            "ground_spread": spread, "ransac_thresh_ref": 0.01 * med_d}
    if inl.sum() < GROUND_MIN_INLIERS:
        raise NoGroundPlane(f"ground plane has {int(inl.sum())} inliers < {GROUND_MIN_INLIERS}")
    if tilt > GROUND_NORMAL_MAX_DEG:
        raise NoGroundPlane(f"refitted ground normal {tilt:.1f} deg from camera up > {GROUND_NORMAL_MAX_DEG}")
    if spread < GROUND_MIN_SPREAD:
        raise NoGroundPlane(f"ground inliers are a strip, not a plane (spread {spread:.3f} < {GROUND_MIN_SPREAD})")
    if float(np.median((cam_centers - c) @ n)) <= 0:
        raise NoGroundPlane("plane is not below the cameras")
    mask = np.zeros(len(points), bool)
    mask[idx[inl]] = True
    return c, n, mask, info


def ransac_plane(points: np.ndarray, up0: np.ndarray, thresh: float, iters: int = 400, max_tilt_deg: float = 30.0, seed: int = 0):
    if len(points) < 3:
        raise NoGroundPlane("fewer than 3 points")
    rng = np.random.default_rng(seed)
    best, best_n = None, -1
    for _ in range(iters):
        s = points[rng.choice(len(points), 3, replace=False)]
        n = np.cross(s[1] - s[0], s[2] - s[0])
        if np.linalg.norm(n) < 1e-12:
            continue
        n /= np.linalg.norm(n)
        if n @ up0 < 0:
            n = -n
        if n @ up0 < np.cos(np.radians(max_tilt_deg)):
            continue
        inl = np.abs((points - s[0]) @ n) < thresh
        if inl.sum() > best_n:
            best, best_n = inl, int(inl.sum())
    if best is None:
        raise NoGroundPlane(f"no plane within {max_tilt_deg:.0f} deg of the camera up")
    P = points[best]
    c = P.mean(0)
    n = np.linalg.svd(P - c)[2][-1]
    if n @ up0 < 0:
        n = -n
    return c, n, best


def _rot_a_to_b(a, b) -> np.ndarray:
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    if np.linalg.norm(v) < 1e-12:
        return np.eye(3) if c > 0 else Rotation.from_rotvec(np.pi * np.array([1.0, 0, 0])).as_matrix()
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx * (1 / (1 + c))


def initial_s_path(points, cams_T, t_frames, t0_utc, gps_rows, gt: GroundTruth) -> tuple[gm.Sim3, dict]:
    """Initial Sim3 candidates reference world -> ENU for an S-path session (raises NoGroundPlane)."""
    C = cams_T[:, :3, 3]
    up0, up_info = camera_up_estimate(cams_T)
    c, n, gmask, g_info = find_ground_plane(points, C, up0)
    if up_info.get("pitch_unresolved"):  # the ground plane fixes the pitch; keep the level-roll constraint
        B = np.asarray(up_info["null_space_basis"])
        up0 = B @ (B.T @ n)
        up0 = up0 / np.linalg.norm(up0)
        up_info["cam_up_source"] += "+ground_plane"
    heights = (C - c) @ n
    s = CAM_HEIGHT_PRIOR / float(np.median(heights))  # > 0: find_ground_plane checks the plane is below
    R1 = _rot_a_to_b(n, np.array([0, 0, 1.0]))
    tg, xy = gps_enu(gps_rows, gt.enu_frame)
    tf = t0_utc + (t_frames - t_frames[0])
    gx = np.interp(tf, tg, xy[:, 0])
    gy = np.interp(tf, tg, xy[:, 1])
    disp_gps = np.array([gx[-1] - gx[0], gy[-1] - gy[0]])
    cam_xy = (s * (R1 @ (C - C[0]).T)).T[:, :2]
    disp_cam = cam_xy[-1] - cam_xy[0]
    info = {"ground_normal_ref": n.tolist(), "scale_prior": s, "gps_track_m": float(np.linalg.norm(disp_gps)),
            "cam_up_ref": up0.tolist(), **up_info, **g_info, "_ground_mask": gmask}
    yaws = []
    if np.linalg.norm(disp_gps) >= 10.0 and np.linalg.norm(disp_cam) > 1e-6:
        yaws = [np.arctan2(disp_gps[1], disp_gps[0]) - np.arctan2(disp_cam[1], disp_cam[0])]
        info["heading_source"] = "gpx_track"
    else:
        yaws = list(np.radians(np.arange(0, 360, 5)))
        info["heading_source"] = "72_candidates"
    cands = []
    ground = gt.ground
    for yaw in yaws:
        Rz = Rotation.from_euler("z", yaw).as_matrix()
        R = Rz @ R1
        start = np.array([gx[0], gy[0]])
        near = ground[np.linalg.norm(ground[:, :2] - start, axis=1) < 5.0]
        zg = float(np.median(near[:, 2])) if len(near) else float(np.median(ground[:, 2]))
        # first camera -> GPS start, at ground height + camera height above the fitted plane
        p0 = s * (R @ C[0])
        h0 = s * float((C[0] - c) @ n)
        t = np.array([start[0], start[1], zg + h0]) - p0
        cands.append(gm.Sim3(s, R, t))
    return cands, info


def gpx_scale_check(ref_T, t_frames, t0_utc, gps_rows, gt: GroundTruth, T: gm.Sim3, step_s: float = 5.0) -> dict:
    """5.5-4d: GPS track length / aligned camera path length (report only, never graded).

    GPS is resampled every ``step_s`` seconds before measuring its length (1 Hz phone GPS noise
    would otherwise inflate the length); the camera path is sampled at the same times."""
    tg, xy = gps_enu(gps_rows, gt.enu_frame)
    tf = t0_utc + (t_frames - t_frames[0])
    ts = np.arange(max(tg[0], tf[0]), min(tg[-1], tf[-1]) + 1e-9, step_s)
    if len(ts) < 3:
        return {"ratio": None, "note": "too short"}
    g = np.stack([np.interp(ts, tg, xy[:, 0]), np.interp(ts, tg, xy[:, 1])], 1)
    c = T.apply(ref_T[:, :3, 3])
    cs = np.stack([np.interp(ts, tf, c[:, 0]), np.interp(ts, tf, c[:, 1])], 1)
    lg = float(np.linalg.norm(np.diff(g, axis=0), axis=1).sum())
    lc = float(np.linalg.norm(np.diff(cs, axis=0), axis=1).sum())
    if lg < 10.0 or lc <= 0:
        return {"ratio": None, "gps_len_m": lg, "note": "GPS track < 10 m"}
    return {"ratio": lg / lc, "gps_len_m": lg, "cam_len_m": lc, "resample_s": step_s}


def overlay_png(path, gt_points: np.ndarray, ref_points_enu: np.ndarray, cams_enu: np.ndarray, size: int = 900, margin_m: float = 15.0) -> None:
    """Top-down overlap picture for the QA visual check (5.5-5): GT grey, reference cloud red, cameras yellow."""
    from PIL import Image, ImageDraw

    lo = np.minimum(ref_points_enu[:, :2].min(0), cams_enu[:, :2].min(0)) - margin_m
    hi = np.maximum(ref_points_enu[:, :2].max(0), cams_enu[:, :2].max(0)) + margin_m
    s = size / float(max(hi - lo))
    im = Image.new("RGB", (size, size), (250, 250, 248))
    d = ImageDraw.Draw(im)

    def px(p):
        return (p[:, 0] - lo[0]) * s, size - (p[:, 1] - lo[1]) * s

    for pts, col in ((gt_points, (170, 170, 170)), (ref_points_enu, (200, 40, 40))):
        m = np.all((pts[:, :2] >= lo) & (pts[:, :2] <= hi), axis=1)
        sel = pts[m]
        if len(sel) > 200_000:
            sel = sel[np.random.default_rng(0).choice(len(sel), 200_000, replace=False)]
        x, y = px(sel)
        for a, b in zip(x, y):
            d.point((float(a), float(b)), fill=col)
    x, y = px(cams_enu)
    d.line(list(zip(x.tolist(), y.tolist())), fill=(230, 170, 0), width=3)
    d.text((10, 10), f"top view, {1 / s:.3f} m/px - grey: ground truth, red: reference cloud (aligned), yellow: cameras", fill=(0, 0, 0))
    im.save(path)


FALLBACK_4DOF = False  # off: in the T-011 set it recovered 4 right alignments but accepted 3 wrong ones (scale from a
                       # wrong ground plane cannot be checked once the height is snapped). Kept for the HUB decision.


def icp_gravity_locked(src, tgt, init: gm.Sim3, ground_ref, gidx: "GroundIndex") -> tuple[gm.IcpResult, list]:
    """Fallback (T-014a): ICP with yaw + translation only (scale and gravity from the start), then the height snapped so
    the ground candidates sit on the GT ground (median signed height -> 0). Horizontal shift kept from GPS when it is
    not observable, as in gm.align_with_observability."""
    flags = ["ALIGN_4DOF_FALLBACK: 7-DoF result implausible; gravity (ground plane) and scale (camera height) kept, "
             "ICP yaw + xyz only, height snapped to the GT ground"]
    res = gm.icp_point_to_plane(src, tgt, init, dof=4)
    T = res.transform
    if not res.observability.get("horizontal_observable", False):
        c = np.asarray(src, float).mean(0)
        shift = init.apply(c[None])[0] - T.apply(c[None])[0]
        shift[2] = 0.0
        T = gm.Sim3(T.s, T.R, T.t + shift)
        flags.append("HORIZONTAL_UNOBSERVABLE: horizontal shift kept from GPS/GPX; GEO-2 (facade) not judgeable")
    if ground_ref is not None and len(ground_ref):
        h, d = gidx.signed_height(T.apply(ground_ref))
        ok = d <= GT_GROUND_NEAR_M
        if ok.sum() >= GROUND_FIT_MIN_POINTS:
            T = gm.Sim3(T.s, T.R, T.t - np.array([0.0, 0.0, float(np.median(h[ok]))]))
    res.transform = T
    res.observability = {**res.observability, "scale_observable": None, "scale_fixed": True}
    return res, flags


class GroundIndex:
    """GT ground (class 2) with an xy KD-tree, for signed heights above the local ground plane."""

    def __init__(self, ground: np.ndarray, k: int = 10):
        self.g = np.asarray(ground, float)
        self.k = min(k, len(self.g))
        self.tree = cKDTree(self.g[:, :2])

    def signed_height(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(z - z_ground(x, y), nearest GT-ground xy distance) for points p (n, 3) in ENU."""
        p = np.asarray(p, float).reshape(-1, 3)
        d, idx = self.tree.query(p[:, :2], k=self.k)
        if self.k == 1:
            d, idx = d[:, None], idx[:, None]
        P = self.g[idx]
        c = P.mean(1)
        X = P - c[:, None, :]
        n = np.linalg.eigh(np.einsum("nki,nkj->nij", X, X))[1][:, :, 0]
        nz = np.where(np.abs(n[:, 2]) < 1e-6, 1e-6, n[:, 2])
        zp = c[:, 2] - (n[:, 0] * (p[:, 0] - c[:, 0]) + n[:, 1] * (p[:, 1] - c[:, 1])) / nz
        return p[:, 2] - zp, d[:, 0]


def plausibility(T: gm.Sim3, s_prior: Optional[float], cam_up_ref: Optional[np.ndarray], cams_ref: np.ndarray,
                 ground_ref: Optional[np.ndarray], gidx: GroundIndex, dof: int = 7) -> dict:
    """Physical checks of a reference -> ENU transform (T-014a). Returns values + ``reasons`` (empty = plausible).

    Order of ``reasons`` is the priority used for the single ``reason`` field."""
    out: dict = {"scale": float(T.s)}
    reasons = []
    if dof == 7 and s_prior is not None:
        if not (T.s > 0 and s_prior > 0):
            reasons.append(SCALE_NONPOSITIVE)
        else:
            ratio = float(T.s / s_prior)
            out["scale_ratio_to_prior"] = ratio
            lo, hi = SCALE_RATIO_RANGE
            if not lo <= ratio <= hi:
                reasons.append(SCALE_OUT_OF_RANGE)
            elif min(abs(np.log(ratio / lo)), abs(np.log(hi / ratio))) < SCALE_BOUND_MARGIN:
                reasons.append(SCALE_AT_BOUND)
    if cam_up_ref is not None:
        tilt = _angle_deg(T.R @ cam_up_ref, np.array([0.0, 0.0, 1.0]))
        out["up_tilt_deg"] = tilt
        if tilt > UP_TILT_MAX_DEG:
            reasons.append(UP_TILT)
    h, dn = gidx.signed_height(T.apply(cams_ref))
    near = dn <= GT_GROUND_NEAR_M
    hm = float(np.median(h[near])) if near.any() else float(np.median(h))
    out["cam_height_m"] = hm
    out["cam_height_over_gt_ground_pct"] = float(100.0 * near.mean())
    if not CAM_HEIGHT_RANGE_M[0] <= hm <= CAM_HEIGHT_RANGE_M[1]:
        reasons.append(CAM_HEIGHT)
    if ground_ref is not None:
        hg, dg = gidx.signed_height(T.apply(ground_ref))
        ok = dg <= GT_GROUND_NEAR_M
        out["ground_points"] = int(len(ground_ref))
        out["ground_points_over_gt"] = int(ok.sum())
        if ok.sum() < GROUND_FIT_MIN_POINTS:
            out["ground_fitness"] = None
            reasons.append(FEW_GROUND_POINTS)
        else:
            out["ground_fitness"] = float(np.mean(np.abs(hg[ok]) <= GROUND_FIT_DIST_M))
            out["ground_med_abs_m"] = float(np.median(np.abs(hg[ok])))
            if out["ground_fitness"] < GROUND_FITNESS_MIN:
                reasons.append(GROUND_FITNESS_LOW)
    out["reasons"] = reasons
    return out


def _failed(reason: str, note: str, flags: list, **extra) -> dict:
    return {"accepted": False, "status": "ALIGN_FAILED", "reason": reason, "reject_reasons": [reason], "note": note,
            "flags": flags + [f"ALIGN_FAILED {reason}: {note}"], "rules": ALIGN_RULES, **extra}


def align_session(ref_points, ref_T, t_frames, t0_utc, gps_rows, gt: GroundTruth, path_kind: str = "S", mode: str = None) -> dict:
    """Full step 2-5: returns {"transform", "icp", "flags", "accepted", "reason", "reject_reasons", "plausibility", "init", "geo7"}.

    T-014a: S path needs a ground plane consistent with the camera-up estimate (else ``reason=NO_GROUND_PLANE``,
    no transform); acceptance = all physical checks of :func:`plausibility` pass. The legacy ICP rule
    (fitness/RMSE on all points) is only recorded as ``legacy_icp_accepted``."""
    flags = []
    ground_ref = None
    cam_up = None
    if path_kind == "A":
        # device world is metric and gravity aligned (y up): only x, y, z, yaw are free
        R0 = cv.YUP_TO_ZUP[:3, :3]
        tg, xy = gps_enu(gps_rows, gt.enu_frame)
        start = xy[0]
        ground = gt.ground
        near = ground[np.linalg.norm(ground[:, :2] - start, axis=1) < 5.0]
        zg = float(np.median(near[:, 2])) if len(near) else 0.0
        cands = []
        for yaw in np.radians(np.arange(0, 360, 5)):
            R = Rotation.from_euler("z", yaw).as_matrix() @ R0
            p0 = R @ ref_T[0, :3, 3]
            cands.append(gm.Sim3(1.0, R, np.array([start[0], start[1], zg + CAM_HEIGHT_PRIOR]) - p0))
        info = {"heading_source": "72_candidates", "dof": 4}
        dof = 4
        cam_up = np.array([0.0, 1.0, 0.0])  # device world is y-up
    else:
        try:
            cands, info = initial_s_path(ref_points, ref_T, t_frames, t0_utc, gps_rows, gt)
        except NoGroundPlane as exc:
            up, up_info = camera_up_estimate(ref_T)
            return _failed(NO_GROUND_PLANE, f"no ground plane within {GROUND_NORMAL_MAX_DEG:.0f} deg of the camera up ({exc}); "
                           "the facade is not used as ground -> GEO not judgeable", flags,
                           init={"cam_up_ref": up.tolist(), **up_info}, path_kind=path_kind)
        dof = 7
        ground_ref = np.asarray(ref_points, float)[info.pop("_ground_mask")]
        cam_up = np.asarray(info["cam_up_ref"])
        if info.get("flag"):
            flags.append(info["flag"])
    gt_pts = gt.points
    gidx = GroundIndex(gt.ground)
    cams_ref = ref_T[:, :3, 3]
    gm.check_inside_bbox(cands[0].apply(ref_points), gt_pts)
    best = None
    for init in cands:
        if dof == 7:
            res, fl = gm.align_with_observability(ref_points, gt_pts, init, prior_scale=init.s)
        else:
            res, fl = gm.icp_point_to_plane(ref_points, gt_pts, init, dof=4), []
        pl = plausibility(res.transform, init.s if dof == 7 else None, cam_up, cams_ref, ground_ref, gidx, dof)
        gf = pl.get("ground_fitness")
        ok = not pl["reasons"] and (dof == 7 or res.accepted)
        key = (ok, -len(pl["reasons"]), gf if gf is not None else -1.0, res.fitness, -res.inlier_rmse)
        if best is None or key > best[0]:
            best = (key, res, fl, init, pl)
    _, res, fl, init, pl = best
    if dof == 7 and pl["reasons"] and FALLBACK_4DOF:
        # the free ICP rotated / lifted a plausible start (all-point ICP is pulled by facade points that the airborne
        # LiDAR does not have). Keep gravity and scale from the start (ground plane, camera height) and fit yaw + xyz only
        res4, fl4 = icp_gravity_locked(ref_points, gt_pts, init, ground_ref, gidx)
        pl4 = plausibility(res4.transform, init.s, cam_up, cams_ref, ground_ref, gidx, 7)
        if len(pl4["reasons"]) < len(pl["reasons"]):
            res, fl, pl = res4, fl4, pl4
            info["fallback"] = "4dof_gravity_locked"
    flags += fl
    reasons = list(pl["reasons"])
    if dof == 4 and not res.accepted:  # A path: metric, gravity-aligned; no ground plane -> keep the ICP rule too
        reasons.append("ICP_FIT_LOW")
    dz = float(res.transform.apply(ref_points).mean(0)[2] - init.apply(ref_points).mean(0)[2])
    w = gm.datum_warning(dz)
    if w:
        flags.append(w)
    c0 = ref_T[0, :3, 3][None]
    geo7 = {"init_offset_m": float(np.linalg.norm(init.apply(c0) - res.transform.apply(c0))),
            "init_yaw_err_deg": float(np.degrees(Rotation.from_matrix(res.transform.R @ init.R.T).as_euler("zyx")[0]))}
    if not res.observability.get("horizontal_observable", True):
        geo7 = {"init_offset_m": None, "init_yaw_err_deg": None, "note": "horizontal unobservable -> GEO-7 not computed"}
    sc = gpx_scale_check(ref_T, t_frames, t0_utc, gps_rows, gt, res.transform) if path_kind == "S" else {"ratio": None, "note": "A path: metric"}
    if sc.get("ratio") is not None and mode == "M3" and abs(sc["ratio"] - 1.0) > 0.10:
        flags.append(f"SCALE_CHECK_UNSTABLE: GPS/camera path length ratio {sc['ratio']:.2f} (5.5-4d, report only)")
    pl["gps_path_ratio"] = sc.get("ratio")
    if sc.get("ratio") is not None and not GPS_PATH_RATIO_RANGE[0] <= sc["ratio"] <= GPS_PATH_RATIO_RANGE[1]:
        # report only (5.5-4d): in the T-011 rehearsal 3 right alignments had ratios 1.5-2.9 (GPS noise lengthens the track)
        flags.append(f"{GPS_PATH_MISMATCH}: GPS track / aligned camera path {sc['ratio']:.2f} outside {GPS_PATH_RATIO_RANGE} (report only)")
    pl["reasons"] = reasons
    accepted = not reasons
    if reasons:
        unjudgeable = reasons == [FEW_GROUND_POINTS]
        flags.append(f"ALIGN_{'NOT_JUDGEABLE' if unjudgeable else 'REJECTED'}: {', '.join(reasons)} "
                     f"(scale/prior {pl.get('scale_ratio_to_prior', float('nan')):.2f}, up tilt {pl.get('up_tilt_deg', float('nan')):.1f} deg, "
                     f"camera height {pl['cam_height_m']:.2f} m, ground fitness {pl.get('ground_fitness')})")
    icp = res.as_dict()
    icp["accepted"] = accepted  # downstream readers (report, run_all) see the T-014a decision
    return {"transform": res.transform.as_dict(), "icp": icp, "flags": flags, "accepted": accepted,
            "status": "ALIGNED" if accepted else ("NOT_JUDGEABLE" if reasons == [FEW_GROUND_POINTS] else "ALIGN_REJECTED"),
            "reason": reasons[0] if reasons else None, "reject_reasons": reasons, "plausibility": pl,
            "legacy_icp_accepted": bool(res.accepted), "rules": ALIGN_RULES,
            "init": {**info, "transform": init.as_dict()}, "geo7": geo7, "scale_check_4d": sc, "path_kind": path_kind}
