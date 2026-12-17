"""Synthetic outdoor scene -> contract-valid session + GT LiDAR + truth file (CPU only).

Used by the end-to-end tests and the example comparison page. Nothing here is a
measurement: frames are rendered with the CPU splatter from a known Gaussian scene.

Layout written under ``root``::

    export/zz-misc/<session_id>/          contract 1.2.x session (blurred-export shape, raw/ = manifest only)
        derived/sfm_synthetic_1.0.0/      "reference SfM": true poses in an arbitrary Sim3 world (+ sparse points), held-out left out
        derived/sfm_eval_synthetic-1.0.0/ T-019 evaluation-only reference with the held-out frames (same world; eval_reference=True)
    gt_lidar/zz-misc/clip/synthetic_r500_enu.las + meta.json   (T-004 layout, ENU z-up)
    truth/<session_id>.npz                scene Gaussians (ENU), true poses (session y-up world), intrinsics
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from recon.eval.gaussians import Gaussians, from_points
from recon.eval.render import render_cpu
from recon.eval.session import write_poses_csv

ORIGIN = (55.70466, 13.19104, 0.0)  # Lund-ish, zz-misc-lund area (synthetic)
EXAMPLE = Path(__file__).resolve().parents[2] / "contracts" / "examples" / "valid" / "sessions" / "zz-misc" / "20261207_iph13mini_001"
SESSION_ID = "20261207_iph13mini_001"
W, H = 240, 180
K = {"fx": 190.0, "fy": 190.0, "cx": 120.0, "cy": 90.0}
CAM_HEIGHT = 1.45
ENU_TO_SESSION = np.linalg.inv(cv.YUP_TO_ZUP)  # session y-up <- ENU z-up


def _texture(xy: np.ndarray, kind: str, rng) -> np.ndarray:
    x, y = xy[:, 0], xy[:, 1]
    if kind == "ground":
        tile = ((np.floor(x / 1.0) + np.floor(y / 1.0)) % 2) * 0.12
        base = np.stack([0.42 + tile, 0.40 + tile, 0.36 + tile], 1)
        stripe = (np.abs(((x + 0.5 * y) % 6.0) - 3.0) < 0.15)[:, None] * np.array([0.35, 0.33, 0.1])
        return np.clip(base + stripe + rng.normal(0, 0.04, base.shape), 0, 1)
    if kind == "wall":
        brick = ((np.floor(y / 0.5) % 2) * 0.5 + x / 1.2) % 1.0 < 0.92
        win = ((x % 2.5) > 0.8) & ((x % 2.5) < 1.7) & ((y % 3.0) > 1.0) & ((y % 3.0) < 2.2)
        c = np.where(brick[:, None], np.array([0.72, 0.38, 0.26]), np.array([0.85, 0.82, 0.78]))
        c = np.where(win[:, None], np.array([0.15, 0.22, 0.32]), c)
        return np.clip(c + rng.normal(0, 0.03, c.shape), 0, 1)
    return np.clip(np.array([0.30, 0.32, 0.34]) + rng.normal(0, 0.03, (len(x), 3)), 0, 1)


def _rect(o, a, b, la, lb, density, rng):
    n = int(density * la * lb)
    s = rng.uniform(0, 1, (n, 2)) * [la, lb]
    return o + s[:, :1] * a + s[:, 1:] * b, s


def make_scene(seed: int = 7, density: float = 60.0):
    """Returns (points ENU, colours, class codes) of ground + two buildings."""
    rng = np.random.default_rng(seed)
    ex, ey, ez = np.eye(3)
    P, C, L = [], [], []

    def add(o, a, b, la, lb, kind, cls, dens=density):
        p, uv = _rect(np.asarray(o, float), a, b, la, lb, dens, rng)
        P.append(p)
        C.append(_texture(uv, kind, rng))
        L.append(np.full(len(p), cls))

    add([-20, -20, 0], ex, ey, 40, 40, "ground", 2, density * 0.6)
    for (x0, y0, lx, ly, hz) in [(2.0, 4.0, 10.0, 8.0, 6.0), (-11.0, 2.0, 4.0, 4.0, 3.0)]:
        add([x0, y0, 0], ex, ez, lx, hz, "wall", 6)
        add([x0, y0 + ly, 0], ex, ez, lx, hz, "wall", 6)
        add([x0, y0, 0], ey, ez, ly, hz, "wall", 6)
        add([x0 + lx, y0, 0], ey, ez, ly, hz, "wall", 6)
        add([x0, y0, hz], ex, ey, lx, ly, "roof", 6)
    P, C, L = np.concatenate(P), np.concatenate(C), np.concatenate(L)
    inside = np.zeros(len(P), bool)
    for (x0, y0, lx, ly, _) in [(2.0, 4.0, 10.0, 8.0, 6.0), (-11.0, 2.0, 4.0, 4.0, 3.0)]:
        inside |= (L == 2) & (P[:, 0] > x0) & (P[:, 0] < x0 + lx) & (P[:, 1] > y0) & (P[:, 1] < y0 + ly)
    return P[~inside], C[~inside], L[~inside]


def look_at_c2w(pos, target, up=(0, 1.0, 0)) -> np.ndarray:
    """Canonical camera-to-world (camera -z towards target, +y up) in the y-up session world."""
    f = np.asarray(target, float) - pos
    f /= np.linalg.norm(f)
    r = np.cross(f, up)
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    T = np.eye(4)
    T[:3, :3] = np.stack([r, u, -f], 1)
    T[:3, 3] = pos
    return T


def trajectory(duration_s: float = 30.0, fps: float = 4.0):
    """Walk past the main building (ENU), returned in the session y-up world."""
    n = int(round(duration_s * fps))
    t = np.arange(n) / fps
    s = t / duration_s
    x = -8.0 + 22.0 * s
    y = -3.0 + 2.0 * np.sin(2 * np.pi * s)
    enu = np.stack([x, y, np.full(n, CAM_HEIGHT)], 1)
    target_enu = np.stack([np.full(n, 7.0) - 6.0 * (s - 0.5), np.full(n, 8.0), np.full(n, 2.0)], 1)
    target_enu[:, 0] += 2.5 * np.sin(4 * np.pi * s)
    pos = (ENU_TO_SESSION[:3, :3] @ enu.T).T
    tgt = (ENU_TO_SESSION[:3, :3] @ target_enu.T).T
    Ts = np.stack([look_at_c2w(p, q) for p, q in zip(pos, tgt)])
    # small hand shake (roll / pitch) so all three rotation axes move
    shake = Rotation.from_euler("xz", np.stack([3 * np.sin(2 * np.pi * 0.15 * t), 2 * np.sin(2 * np.pi * 0.11 * t)], 1), degrees=True).as_matrix()
    Ts[:, :3, :3] = np.einsum("nij,njk->nik", Ts[:, :3, :3], shake)
    return t, Ts, enu


def scene_gaussians(P, C) -> Gaussians:
    """Scene in the session y-up world, radius ~ sample spacing."""
    Ps = (ENU_TO_SESSION[:3, :3] @ P.T).T
    return from_points(Ps, C, np.full(len(P), 0.07), opacity=0.99)


def gtlidar_crs():
    """Reuse the T-004 ENU frame (tools/gt_lidar/gtlidar/crs.py) instead of a second implementation."""
    import sys

    p = str(Path(__file__).resolve().parents[2] / "tools" / "gt_lidar")
    if p not in sys.path:
        sys.path.insert(0, p)
    from gtlidar.crs import EnuFrame, ecef_to_geog3d

    return EnuFrame, ecef_to_geog3d


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build(root: Path, duration_s: float = 30.0, fps: float = 4.0, seed: int = 7, eval_reference: bool = True) -> dict:
    root = Path(root)
    sess = root / "export" / "zz-misc" / SESSION_ID
    if sess.exists():
        shutil.rmtree(sess)
    shutil.copytree(EXAMPLE, sess, ignore=shutil.ignore_patterns("rgb", "derived", "*.MOV", "*.gpx"))
    (sess / "rgb").mkdir()
    P, C, L = make_scene(seed)
    g = scene_gaussians(P, C)
    t, Ts, enu = trajectory(duration_s, fps)
    for i, T in enumerate(Ts):
        rgb, _ = render_cpu(g, T, K, W, H)
        Image.fromarray((np.clip(rgb, 0, 1) * 255).round().astype(np.uint8)).save(sess / "rgb" / f"{i:06d}.jpg", quality=95)
    n = len(Ts)
    with open(sess / "frames.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame_id", "t_device"])
        for i, ti in enumerate(t):
            w.writerow([i, f"{ti:.3f}"])
    meta = json.loads((sess / "meta.json").read_text())
    meta["time"]["end_utc"] = "2026-12-07T13:03:%02d.000Z" % (21 + int(np.ceil(duration_s)))
    meta["capture"]["rgb"]["count"] = n
    meta["capture"]["target_duration_s"] = 30 if duration_s >= 30 else 15
    v = meta["capture"]["video"]
    v.update({"width": W, "height": H, "rotation_deg": 0, "duration_s": float(duration_s)})
    v["extraction"]["fps"] = fps
    meta["notes"] = "SYNTHETIC evaluation scene (recon.eval.synth_scene): CPU-rendered frames of a known Gaussian scene."
    (sess / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    rep = json.loads((sess / "privacy" / "blur_report.json").read_text())
    rep["frames_total"] = rep["frames_processed"] = n
    rep["per_frame"] = [{"frame_id": i, "face": 0, "license_plate": 0, "boxes": []} for i in range(n)]
    from recon.io.export import stamp_frame_hashes

    stamp_frame_hashes(sess, rep)  # same binding as the converter (T-011): export refuses frames it did not hash
    (sess / "privacy" / "blur_report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    man = json.loads((sess / "raw" / "raw_manifest.json").read_text())
    for fe in man["files"]:
        if fe["role"] == "capture_video":
            fe["metadata"].update({"width": W, "height": H, "rotation_deg": 0, "duration_s": float(duration_s)})
    (sess / "raw" / "raw_manifest.json").write_text(json.dumps(man, indent=2), encoding="utf-8")
    # GPS (1 Hz, 0.5 m noise: a smoothed logger track) from ENU via the T-004 ENU frame
    EnuFrame, ecef_to_geog3d = gtlidar_crs()

    fr = EnuFrame(*ORIGIN)
    rng = np.random.default_rng(seed + 1)
    t0 = 1796648601.0  # 2026-12-07T13:03:21Z
    rows = []
    for k in range(int(duration_s) + 1):
        i = min(int(k * fps), n - 1)
        e = enu[i] + np.r_[rng.normal(0, 0.5, 2), 0]
        X, Y, Z = fr.to_ecef(e[0:1], e[1:2], e[2:3] - CAM_HEIGHT + 52.0)
        lon, lat, h = ecef_to_geog3d(X, Y, Z)
        rows.append([f"{t0 + k:.3f}", f"{float(lat[0]):.7f}", f"{float(lon[0]):.7f}", "52.0", "0.5", "", "", ""])
    with open(sess / "gps.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_utc", "lat", "lon", "alt", "h_acc", "v_acc", "speed", "heading"])
        w.writerows(rows)
    # reference "SfM": true poses in an arbitrary Sim3 world (scale 0.4, rotated, shifted), like GLOMAP output
    S = Rotation.from_euler("xyz", [20, -35, 10], degrees=True).as_matrix()
    s, tt = 0.4, np.array([3.0, -1.0, 2.0])
    Tsfm = Ts.copy()
    Tsfm[:, :3, :3] = np.einsum("ij,njk->nik", S, Ts[:, :3, :3])
    Tsfm[:, :3, 3] = s * (S @ Ts[:, :3, 3].T).T + tt
    from recon.eval.splits import reference_sfm_frames

    ref_ids = reference_sfm_frames(list(range(n)), t, manual=False)
    d = sess / "derived" / "sfm_synthetic_1.0.0"
    write_poses_csv(d / "poses.csv", ref_ids, t[ref_ids], Tsfm[ref_ids])
    pts_idx = np.random.default_rng(seed + 2).choice(len(P), 4000, replace=False)
    sparse = s * (S @ g.means[pts_idx].T).T + tt
    np.save(d / "points3d.npy", sparse)
    (d / "sfm_meta.json").write_text(json.dumps({
        "tool": "synthetic", "tool_version": "1.0.0", "created_utc": "2026-12-08T09:00:00Z",
        "frames_input": len(ref_ids), "frames_registered": len(ref_ids),
        "world_frame": {"gravity_aligned": False, "scale": "arbitrary"}, "pose_convention_id": cv.CONVENTION_ID,
        "notes": "Synthetic reference: true poses under a known Sim3 (scale 0.4). Not an SfM run."}, indent=2))
    (d / "intrinsics.json").write_text(json.dumps({"model": "pinhole", "width": W, "height": H, **K, "source": {"type": "calibration"}}))
    if eval_reference:
        # T-019: stand-in for the evaluation-only held-out registration (recon.eval.sfm.register_heldout_for_eval): the same
        # reference world, input poses unchanged, held-out frames added. Loaded as sess.sfm_eval, never as a method input.
        from recon.eval.session import EVAL_SFM_PURPOSE

        de = sess / "derived" / "sfm_eval_synthetic-1.0.0"
        write_poses_csv(de / "poses.csv", list(range(n)), t, Tsfm)
        (de / "sfm_meta.json").write_text(json.dumps({
            "tool": "eval", "tool_version": "synthetic-1.0.0", "purpose": EVAL_SFM_PURPOSE, "created_utc": "2026-12-08T09:00:00Z",
            "frames_input": n, "frames_registered": n, "world_frame": {"gravity_aligned": False, "scale": "arbitrary"},
            "pose_convention_id": cv.CONVENTION_ID, "base_ref": d.name, "fixed_input_model": True,
            "notes": "Synthetic evaluation-only reference: true poses of every frame under the reference Sim3 (held-out included)."}, indent=2))
    # GT LiDAR (ENU, T-004 layout)
    gtd = root / "gt_lidar" / "zz-misc"
    (gtd / "clip").mkdir(parents=True, exist_ok=True)
    keep = np.random.default_rng(seed + 3).uniform(size=len(P)) < 0.08
    write_las(gtd / "clip" / "zz-misc_synthetic_r500_enu.las", P[keep], L[keep])
    (gtd / "meta.json").write_text(json.dumps({"dataset": "synthetic", "enu_frame": fr.as_dict(), "note": "SYNTHETIC ground truth"}, indent=1, default=float))
    # truth for the synthetic methods
    tr = root / "truth"
    tr.mkdir(parents=True, exist_ok=True)
    np.savez(tr / f"{SESSION_ID}.npz", means=g.means, log_scales=g.log_scales, sh0=g.sh0, opacity_logit=g.opacity_logit,
             c2w=Ts, t=t, K=np.array([K["fx"], K["fy"], K["cx"], K["cy"]]), sfm_s=s, sfm_R=S, sfm_t=tt)
    return {"session": sess, "gt_lidar": gtd, "truth": tr / f"{SESSION_ID}.npz", "n_frames": n}


def write_las(path: Path, xyz: np.ndarray, cls: np.ndarray) -> None:
    import laspy

    hdr = laspy.LasHeader(point_format=6, version="1.4")
    hdr.offsets = xyz.min(0)
    hdr.scales = np.array([1e-4, 1e-4, 1e-4])
    las = laspy.LasData(hdr)
    las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    las.classification = cls.astype(np.uint8)
    las.write(str(path))
