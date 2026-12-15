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

from contracts import conventions as cv
from recon.eval.metrics import geometry as gm

CAM_HEIGHT_PRIOR = 1.45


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


def ransac_plane(points: np.ndarray, up0: np.ndarray, thresh: float, iters: int = 400, max_tilt_deg: float = 30.0, seed: int = 0):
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
        raise ValueError("no ground plane found")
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
    """Initial Sim3 reference world -> ENU for an S-path session."""
    C = cams_T[:, :3, 3]
    up0 = cams_T[:, :3, 1].mean(0)  # canonical camera +y is image-up; handheld -> roughly world up
    up0 /= np.linalg.norm(up0)
    med_d = float(np.median(np.linalg.norm(points - C.mean(0), axis=1)))
    below = (points - C.mean(0)) @ up0 < 0
    c, n, _ = ransac_plane(points[below] if below.sum() > 50 else points, up0, 0.01 * med_d)
    heights = (C - c) @ n
    s = CAM_HEIGHT_PRIOR / float(np.median(heights))
    R1 = _rot_a_to_b(n, np.array([0, 0, 1.0]))
    tg, xy = gps_enu(gps_rows, gt.enu_frame)
    tf = t0_utc + (t_frames - t_frames[0])
    gx = np.interp(tf, tg, xy[:, 0])
    gy = np.interp(tf, tg, xy[:, 1])
    disp_gps = np.array([gx[-1] - gx[0], gy[-1] - gy[0]])
    cam_xy = (s * (R1 @ (C - C[0]).T)).T[:, :2]
    disp_cam = cam_xy[-1] - cam_xy[0]
    info = {"ground_normal_ref": n.tolist(), "scale_prior": s, "gps_track_m": float(np.linalg.norm(disp_gps))}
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


def align_session(ref_points, ref_T, t_frames, t0_utc, gps_rows, gt: GroundTruth, path_kind: str = "S", mode: str = None) -> dict:
    """Full step 2-5: returns {"transform", "icp", "flags", "accepted", "init", "geo7"}."""
    flags = []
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
    else:
        cands, info = initial_s_path(ref_points, ref_T, t_frames, t0_utc, gps_rows, gt)
        dof = 7
    gt_pts = gt.points
    gm.check_inside_bbox(cands[0].apply(ref_points), gt_pts)
    best = None
    for init in cands:
        if dof == 7:
            res, fl = gm.align_with_observability(ref_points, gt_pts, init, prior_scale=init.s)
        else:
            res, fl = gm.icp_point_to_plane(ref_points, gt_pts, init, dof=4), []
        key = (res.accepted, res.fitness, -res.inlier_rmse)
        if best is None or key > best[0]:
            best = (key, res, fl, init)
    _, res, fl, init = best
    flags += fl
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
    return {"transform": res.transform.as_dict(), "icp": res.as_dict(), "flags": flags, "accepted": bool(res.accepted),
            "init": {**info, "transform": init.as_dict()}, "geo7": geo7, "scale_check_4d": sc, "path_kind": path_kind}
