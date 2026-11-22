"""Device poses vs SfM poses (T-002 acceptance criterion 2: convention evidence).

    python -m recon.viz.compare_poses SESSION_DIR [--run-colmap] [--out DIR]

* ``--run-colmap``: runs COLMAP (pycolmap, incremental) on ``rgb/`` with the
  session's pinhole intrinsics fixed and writes
  ``derived/sfm_colmap_{version}/{poses.csv, sfm_meta.json}`` converted with
  ``contracts.conventions.colmap_to_gl_c2w`` (world->camera, OpenCV axes,
  QW-first -> canonical camera->world, GL axes, xyzw).
* Aligns the SfM camera centres to the device poses with a similarity
  (Umeyama), then reports ATE (position RMSE) and rotation error, and draws
  both paths from above. A control run interprets the device poses with the
  wrong convention (world->camera); its errors must be much larger.

pycolmap is a development dependency only (requirements-dev.txt).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from contracts import conventions as cv  # noqa: E402
from recon.viz.preview import _read_poses  # noqa: E402

POSES_HEADER = "frame_id,t_device,tx,ty,tz,qx,qy,qz,qw"


def umeyama(src: np.ndarray, dst: np.ndarray, scale: bool = True):
    """s, R, t minimising |dst - (s R src + t)|."""
    mu_s, mu_d = src.mean(0), dst.mean(0)
    a, b = src - mu_s, dst - mu_d
    cov = b.T @ a / len(src)
    u, d, vt = np.linalg.svd(cov)
    sgn = np.eye(3)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        sgn[2, 2] = -1
    r = u @ sgn @ vt
    s = float(np.trace(np.diag(d) @ sgn) / (a ** 2).sum(1).mean()) if scale else 1.0
    return s, r, mu_d - s * r @ mu_s


def run_colmap(session: Path) -> Path:
    import pycolmap

    intr = json.loads((session / "intrinsics.json").read_text(encoding="utf-8"))
    out = session / "derived" / f"sfm_colmap_{pycolmap.__version__}"
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "db.db"
        ro = pycolmap.ImageReaderOptions()
        ro.camera_model = "PINHOLE"
        ro.camera_params = ",".join(str(intr[k]) for k in ("fx", "fy", "cx", "cy"))
        pycolmap.extract_features(db, session / "rgb", camera_mode=pycolmap.CameraMode.SINGLE, reader_options=ro, device=pycolmap.Device.cpu)
        pycolmap.match_exhaustive(db, device=pycolmap.Device.cpu)
        opts = pycolmap.IncrementalPipelineOptions()
        for attr in ("ba_refine_focal_length", "ba_refine_principal_point", "ba_refine_extra_params"):
            for obj in (opts, getattr(opts, "mapper", None)):
                if obj is not None and hasattr(obj, attr):
                    setattr(obj, attr, False)
        recs = pycolmap.incremental_mapping(db, session / "rgb", Path(td) / "sparse", opts)
    if not recs:
        raise RuntimeError("COLMAP registered no model")
    rec = max(recs.values(), key=lambda r: r.num_reg_images())
    rows = []
    for img in rec.images.values():
        if hasattr(img, "has_pose") and not img.has_pose:
            continue
        cfw = img.cam_from_world() if callable(img.cam_from_world) else img.cam_from_world
        m = np.asarray(cfw.matrix())  # 3x4 world->camera (OpenCV axes)
        q_xyzw = cv.matrix_to_quat_xyzw(m[:3, :3])
        t_wc = cv.colmap_to_gl_c2w([q_xyzw[3], q_xyzw[0], q_xyzw[1], q_xyzw[2]], m[:3, 3])
        rows.append((int(Path(img.name).stem), t_wc))
    rows.sort()
    times = {fid: t for fid, t, _ in _read_poses(session / "poses.csv")} if (session / "poses.csv").is_file() else {}
    out.mkdir(parents=True, exist_ok=True)
    lines = [POSES_HEADER]
    for fid, m in rows:
        p, q = cv.matrix_to_pose(m)
        lines.append(",".join([str(fid), f"{times.get(fid, fid):.6f}"] + [f"{v:.9f}" for v in (*p, *q)]))
    (out / "poses.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    n_in = len([p for p in (session / "rgb").iterdir() if p.suffix in (".png", ".jpg")])
    (out / "sfm_meta.json").write_text(json.dumps({
        "tool": "colmap", "tool_version": pycolmap.__version__, "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frames_input": n_in, "frames_registered": len(rows), "world_frame": {"gravity_aligned": False, "scale": "arbitrary"},
        "notes": "pycolmap incremental, PINHOLE fixed to intrinsics.json; converted with contracts.conventions.colmap_to_gl_c2w",
    }, indent=2) + "\n", encoding="utf-8")
    return out


def check_sfm_counts(sfm_dir: Path) -> None:
    """QA T-001 F-2 (until the validator does it): sfm_meta counts must match poses.csv / rgb/."""
    meta = json.loads((sfm_dir / "sfm_meta.json").read_text(encoding="utf-8"))
    n_rows = len((sfm_dir / "poses.csv").read_text(encoding="utf-8").strip().splitlines()) - 1
    n_rgb = len([p for p in (sfm_dir.parents[1] / "rgb").iterdir() if p.suffix in (".png", ".jpg")])
    if meta["frames_registered"] != n_rows or meta["frames_input"] != n_rgb:
        raise ValueError(f"{sfm_dir.name}: frames_registered {meta['frames_registered']} vs {n_rows} rows, frames_input {meta['frames_input']} vs {n_rgb} images")


def compare(session: Path, sfm_dir: Path, out_png: Path | None = None) -> dict:
    check_sfm_counts(sfm_dir)
    dev = {fid: m for fid, _, m in _read_poses(session / "poses.csv")}
    sfm = {fid: m for fid, _, m in _read_poses(sfm_dir / "poses.csv")}
    ids = sorted(set(dev) & set(sfm))
    if len(ids) < 3:
        raise ValueError("fewer than 3 common frames")

    def errors(dev_mats):
        a = np.array([sfm[i][:3, 3] for i in ids])
        b = np.array([dev_mats[i][:3, 3] for i in ids])
        s, r, t = umeyama(a, b)
        a2 = (s * (r @ a.T)).T + t
        ate = float(np.sqrt(((a2 - b) ** 2).sum(1).mean()))
        rot = [float(np.degrees(np.arccos(np.clip((np.trace((r @ sfm[i][:3, :3]).T @ dev_mats[i][:3, :3]) - 1) / 2, -1, 1)))) for i in ids]
        extent = float(np.linalg.norm(b - b.mean(0), axis=1).max())
        return {"ate_m": ate, "ate_rel_extent": ate / extent, "rot_err_deg_median": float(np.median(rot)), "rot_err_deg_max": float(np.max(rot)), "scale": s}, a2, b

    good, a2, b = errors(dev)
    wrong = {i: np.linalg.inv(m) for i, m in dev.items()}  # control: device poses read as world->camera
    bad, _, _ = errors(wrong)
    res = {"frames_common": len(ids), "frames_device": len(dev), "frames_sfm": len(sfm), "correct": good, "control_w2c": bad}
    if out_png:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(7, 6))
        ax.plot(b[:, 0], b[:, 2], "o-", color="#1f77b4", ms=5, label="device poses.csv (ARKit, metres)")
        ax.plot(a2[:, 0], a2[:, 2], "x--", color="#d62728", ms=7, label="COLMAP -> colmap_to_gl_c2w, Sim3-aligned")
        for i, fid in enumerate(ids):
            for mats, col in ((dev, "#1f77b4"), (None, "#d62728")):
                if mats is None:
                    continue
                f = mats[fid][:3, :3] @ np.array([0, 0, -0.4])
                ax.annotate("", xy=(b[i, 0] + f[0], b[i, 2] + f[2]), xytext=(b[i, 0], b[i, 2]), arrowprops=dict(arrowstyle="->", color=col, lw=0.8))
        ax.invert_yaxis()
        ax.set_aspect("equal", adjustable="datalim")
        ax.set_xlabel("X [m]")
        ax.set_ylabel("Z [m] (up = -Z)")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8, loc="lower right")
        ax.set_title(
            f"{session.name}: {len(ids)} frames\ncorrect: ATE {good['ate_m'] * 100:.1f} cm ({good['ate_rel_extent'] * 100:.2f}% of extent), rot median {good['rot_err_deg_median']:.2f} deg\n"
            f"control (c2w read as w2c): ATE {bad['ate_m']:.2f} m, rot median {bad['rot_err_deg_median']:.0f} deg",
            fontsize=9,
        )
        fig.tight_layout()
        fig.savefig(out_png, dpi=110)
        plt.close(fig)
        res["figure"] = str(out_png)
    return res


def epipolar_check(session: Path, pairs: int = 6) -> dict:
    """QA P-01 (4) / P-03: ORB matches between frames ~0.5 m apart; median epipolar distance (px) with the
    recorded poses vs. deliberately wrong readings: camera->world taken as world->camera, and the quaternion
    read in w,x,y,z order. (A missing GL->CV axis flip is not a usable control: it mirrors x and is invisible
    for motion along the image y axis, as in a portrait M1 arc.)"""
    import cv2

    intr = json.loads((session / "intrinsics.json").read_text(encoding="utf-8"))
    ki = np.linalg.inv(cv.cv_intrinsics_matrix(intr["fx"], intr["fy"], intr["cx"], intr["cy"]))
    poses = _read_poses(session / "poses.csv")
    orb = cv2.ORB_create(2000)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)

    def wxyz(m):
        p, q = cv.matrix_to_pose(m)
        return cv.pose_to_matrix(p, [q[3], q[0], q[1], q[2]])

    readings = {"correct": lambda m: m, "control_w2c": np.linalg.inv, "control_quat_wxyz": wxyz}

    def dist(t1, t2, p1, p2):
        rel = np.linalg.inv(cv.gl_c2w_to_cv_c2w(t2)) @ cv.gl_c2w_to_cv_c2w(t1)  # camera1 -> camera2 (OpenCV axes)
        r, t = rel[:3, :3], rel[:3, 3]
        tx = np.array([[0, -t[2], t[1]], [t[2], 0, -t[0]], [-t[1], t[0], 0]])
        f = ki.T @ tx @ r @ ki
        l2 = (f @ np.c_[p1, np.ones(len(p1))].T).T
        return np.abs((np.c_[p2, np.ones(len(p2))] * l2).sum(1)) / np.hypot(l2[:, 0], l2[:, 1])

    c = np.array([m[:3, 3] for _, _, m in poses])
    step = max(1, int(np.searchsorted(np.cumsum(np.r_[0, np.linalg.norm(np.diff(c, axis=0), axis=1)]), 0.5)))
    out: dict[str, list] = {k: [] for k in readings}
    for i in range(0, len(poses) - step, max(1, (len(poses) - step) // pairs)):
        (f1, _, t1), (f2, _, t2) = poses[i], poses[i + step]
        im1 = cv2.imread(str(next((session / "rgb").glob(f"{f1:06d}.*"))), cv2.IMREAD_GRAYSCALE)
        im2 = cv2.imread(str(next((session / "rgb").glob(f"{f2:06d}.*"))), cv2.IMREAD_GRAYSCALE)
        k1, d1 = orb.detectAndCompute(im1, None)
        k2, d2 = orb.detectAndCompute(im2, None)
        if d1 is None or d2 is None:
            continue
        m = bf.match(d1, d2)
        if len(m) < 20:
            continue
        p1 = np.array([k1[x.queryIdx].pt for x in m]) + 0.5  # OpenCV pixel centres -> COLMAP corner convention
        p2 = np.array([k2[x.trainIdx].pt for x in m]) + 0.5
        for k, fn in readings.items():
            out[k].append(float(np.median(dist(fn(t1), fn(t2), p1, p2))))
    res = {"pairs": len(out["correct"]), "frame_step": step}
    res.update({f"median_px_{k}": float(np.median(v)) for k, v in out.items() if v})
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.viz.compare_poses", description=__doc__.split("\n\n")[0])
    ap.add_argument("session")
    ap.add_argument("--run-colmap", action="store_true")
    ap.add_argument("--sfm", help="derived/sfm_* folder (default: newest)")
    ap.add_argument("--out", help="output PNG")
    args = ap.parse_args(argv)
    s = Path(args.session)
    sfm = run_colmap(s) if args.run_colmap else Path(args.sfm) if args.sfm else sorted((s / "derived").glob("sfm_*"))[-1]
    res = compare(s, sfm, Path(args.out) if args.out else s / "derived" / f"{sfm.name}_vs_device.png")
    res["epipolar"] = epipolar_check(s)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
