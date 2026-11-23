"""Reference SfM for the S path (HD-03): GLOMAP (main) and COLMAP incremental (cross check).

GLOMAP's own repository is deprecated and merged into COLMAP; pycolmap >= 4.0 exposes it as
``pycolmap.global_mapping`` next to ``pycolmap.incremental_mapping``. Both share one feature
database (SIFT, single camera, sequential matching with overlap 10 + loop detection off),
so sigma_S between them is a **lower bound** of the reference error (p0_eval 5.3).

    python -m recon.eval sfm --session <session> [--cross incremental|none] [--threads N]

Writes ``derived/sfm_glomap_<pycolmap version>/`` and ``derived/sfm_colmap_<version>/``:
poses.csv (contract convention via contracts.conventions), sfm_meta.json (+ stats = POS-R),
intrinsics.json, points3d.npy / points3d_rgb.npy, sparse/ (COLMAP binary model).
Frames used: every frame of the first 60 s except the held-out candidates (splits.py).
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from contracts import conventions as cv
from recon.eval import splits
from recon.eval.metrics import pose as pm
from recon.eval.session import Session, SfmRef, load_session, write_poses_csv

SFM_PARAMS = {
    "features": "SIFT (pycolmap default), single camera, camera model SIMPLE_RADIAL",
    "matching": "sequential, overlap 10, loop detection off",
    "main": "pycolmap.global_mapping (GLOMAP)",
    "cross": "pycolmap.incremental_mapping (COLMAP) on the same database",
    "frames": "first 60 s minus held-out candidates",
}


def _extract_and_match(db: Path, img_dir: Path, names: list[str], threads: int):
    import pycolmap

    ro = pycolmap.ImageReaderOptions()
    ro.camera_model = "SIMPLE_RADIAL"
    eo = pycolmap.FeatureExtractionOptions()
    if hasattr(eo, "num_threads"):
        eo.num_threads = threads
    pycolmap.extract_features(db, img_dir, image_names=names, camera_mode=pycolmap.CameraMode.SINGLE, reader_options=ro,
                              extraction_options=eo)
    po = pycolmap.SequentialPairingOptions()
    po.overlap = 10
    po.loop_detection = False
    pycolmap.match_sequential(db, pairing_options=po)


def _largest(recs: dict):
    if not recs:
        return None
    return max(recs.values(), key=lambda r: r.num_reg_images())


def reconstruction_to_ref(rec, name_to_id: dict, t_of: dict) -> tuple[list[int], np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict, dict]:
    ids, Ts = [], []
    for im in rec.images.values():
        if not im.has_pose:
            continue
        cfw = im.cam_from_world() if callable(im.cam_from_world) else im.cam_from_world
        q = np.asarray(cfw.rotation.quat, float)  # pycolmap: x, y, z, w
        t = np.asarray(cfw.translation, float)
        Ts.append(cv.colmap_to_gl_c2w([q[3], q[0], q[1], q[2]], t))
        ids.append(name_to_id[im.name])
    order = np.argsort(ids)
    ids = [ids[i] for i in order]
    Ts = np.stack([Ts[i] for i in order]) if ids else np.zeros((0, 4, 4))
    pts = np.array([p.xyz for p in rec.points3D.values()]) if rec.num_points3D() else np.zeros((0, 3))
    cols = np.array([p.color for p in rec.points3D.values()]) if rec.num_points3D() else np.zeros((0, 3))
    cam = next(iter(rec.cameras.values()))
    prm = list(cam.params)
    k = {"model": "pinhole", "width": int(cam.width), "height": int(cam.height), "fx": float(prm[0]), "fy": float(prm[0]),
         "cx": float(prm[1]), "cy": float(prm[2]), "source": {"type": "estimated", "note": f"COLMAP {cam.model_name} params {[round(float(x), 6) for x in prm]}; distortion ignored in pinhole"}}
    stats = {"reproj_px": float(rec.compute_mean_reprojection_error()), "n_points": int(rec.num_points3D()),
             "mean_track_len": float(rec.compute_mean_track_length()), "n_registered": int(rec.num_reg_images())}
    return ids, np.array([t_of[i] for i in ids]), Ts, pts, cols, k, stats


def write_ref(sess_dir: Path, tool: str, version: str, ids, t, T, pts, cols, k, stats, frames_input: int, rec=None) -> Path:
    d = sess_dir / "derived" / f"sfm_{tool}_{version}"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    write_poses_csv(d / "poses.csv", ids, t, T)
    np.save(d / "points3d.npy", pts)
    np.save(d / "points3d_rgb.npy", cols)
    (d / "intrinsics.json").write_text(json.dumps(k, indent=1))
    (d / "sfm_meta.json").write_text(json.dumps({
        "tool": tool, "tool_version": version, "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frames_input": frames_input, "frames_registered": len(ids), "world_frame": {"gravity_aligned": False, "scale": "arbitrary"},
        "pose_convention_id": cv.CONVENTION_ID, "stats": stats, "params": SFM_PARAMS}, indent=1))
    if rec is not None:
        (d / "sparse").mkdir()
        rec.write(str(d / "sparse"))
    return d


def run_reference(sess: Session, a=None, cross: str = "incremental", threads: int = -1) -> dict:
    import pycolmap

    cross = getattr(a, "sfm_cross", cross) if a is not None else cross
    ids = splits.reference_sfm_frames(sess.frame_ids, sess.t, sess.manual)
    work = Path(tempfile.mkdtemp(prefix="sfm_"))
    img = work / "images"
    img.mkdir()
    names, name_to_id = [], {}
    for i in ids:
        src = sess.rgb[i]
        (img / src.name).symlink_to(src.resolve())
        names.append(src.name)
        name_to_id[src.name] = i
    t_of = {i: float(sess.t[sess.frame_ids.index(i)]) for i in ids}
    db = work / "database.db"
    out = {"frames_input": len(ids)}
    t0 = time.perf_counter()
    _extract_and_match(db, img, names, threads)
    out["features_s"] = time.perf_counter() - t0
    ver = pycolmap.__version__
    t0 = time.perf_counter()
    (work / "glomap").mkdir()
    rec = _largest(pycolmap.global_mapping(db, img, work / "glomap"))
    out["glomap_s"] = time.perf_counter() - t0
    if rec is not None:
        r = reconstruction_to_ref(rec, name_to_id, t_of)
        r[6]["mapping_s"] = out["glomap_s"]
        out["glomap"] = str(write_ref(sess.path, "glomap", ver, *r, frames_input=len(ids), rec=rec))
    if cross == "incremental":
        t0 = time.perf_counter()
        (work / "colmap").mkdir()
        rec2 = _largest(pycolmap.incremental_mapping(db, img, work / "colmap"))
        out["colmap_s"] = time.perf_counter() - t0
        if rec2 is not None:
            r = reconstruction_to_ref(rec2, name_to_id, t_of)
            r[6]["mapping_s"] = out["colmap_s"]
            out["colmap"] = str(write_ref(sess.path, "colmap", ver, *r, frames_input=len(ids), rec=rec2))
    shutil.rmtree(work, ignore_errors=True)
    return out


def sigma_s(main: SfmRef, cross: SfmRef) -> float | None:
    """POS-0S: ATE % between the two SfM results on their common frames (Sim3)."""
    common = sorted(set(main.ids) & set(cross.ids))
    if len(common) < 3:
        return None
    a, b = main.pose_of(), cross.pose_of()
    Tm = np.stack([a[i] for i in common])
    Tc = np.stack([b[i] for i in common])
    e, _ = pm.ate(Tc, Tm, "sim3")
    L = pm.path_length(Tm[:, :3, 3])
    return 100.0 * e / L if L > 0 else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.eval sfm")
    ap.add_argument("--session", required=True, type=Path)
    ap.add_argument("--cross", default="incremental", choices=["incremental", "none"])
    ap.add_argument("--threads", type=int, default=-1)
    a = ap.parse_args(argv)
    sess = load_session(a.session)
    out = run_reference(sess, None, a.cross, a.threads)
    sess = load_session(a.session, validate=False)
    if "glomap" in sess.sfm and "colmap" in sess.sfm:
        out["sigma_s_pct"] = sigma_s(sess.sfm["glomap"], sess.sfm["colmap"])
    print(json.dumps(out, indent=1))
    return 0 if "glomap" in out else 1
