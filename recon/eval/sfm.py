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


# ------------------------------------------------------------------ T-019: evaluation-only held-out registration
from recon.eval.session import EVAL_SFM_PREFIX as EVAL_PREFIX, EVAL_SFM_PURPOSE as EVAL_PURPOSE  # noqa: E402

# derived/sfm_eval_<tool>-<version>/: never a method / B1 / B2 input (session.py keeps it apart)
EVAL_REGISTER_PARAMS = {
    "model": "the reference SfM model (sparse/) is FIXED: no input pose, intrinsic or 3D point is changed",
    "features": "SIFT (pycolmap) on the held-out frame and on up to 4 nearest registered INPUT frames (k-2..k+2)",
    "association": "re-extracted keypoints of a registered frame -> its triangulated observations within 1.0 px",
    "matching": "mutual nearest neighbour + ratio 0.8 (L2 on SIFT descriptors)",
    "pose": "pycolmap.estimate_and_refine_absolute_pose (LO-RANSAC + refinement, pose only) with the model camera",
    "accept": "inliers >= 30 and inlier ratio >= 0.25",
    "use": "held-out reference pose for the ref_sim3 appearance placement only (T-019); the input-frame Sim3 never sees it",
}
EVAL_MIN_INLIERS = 30
EVAL_MIN_INLIER_RATIO = 0.25
EVAL_ASSOC_PX = 1.0
EVAL_RATIO = 0.8


def eval_folder_name(tool: str, version: str) -> str:
    """derived/ folder for the evaluation-only registration; matches the contract's sfm_{tool}_{version} pattern
    (tool = 'eval', version = '<tool>-<version>'), and starts with EVAL_PREFIX so session.py never loads it as input."""
    v = "".join(c if (c.isalnum() or c in ".+-") else "-" for c in f"{tool}-{version}")
    return f"{EVAL_PREFIX}{v}"


def is_eval_folder(folder) -> bool:
    return Path(folder).name.startswith(EVAL_PREFIX)


def _sift(gray: np.ndarray):
    """(keypoints xy (n,2), descriptors (n,128) float32) with pycolmap's SIFT (same family as the reference SfM)."""
    import warnings

    import pycolmap

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        kp, d = pycolmap.Sift().extract(np.ascontiguousarray(gray, dtype=np.uint8))
    return np.asarray(kp, float)[:, :2], np.asarray(d, np.float32)


def image_features(path: Path):
    from PIL import Image

    with Image.open(path) as im:
        return _sift(np.asarray(im.convert("L")))


def rec_observations(rec) -> dict:
    """{image name: (xy (n,2), xyz (n,3), point3D ids (n,))} of the triangulated observations of each registered image."""
    out = {}
    for im in rec.images.values():
        if not im.has_pose:
            continue
        p2 = [p for p in im.points2D if p.has_point3D()]
        if not p2:
            continue
        out[im.name] = (np.array([p.xy for p in p2], float), np.array([rec.points3D[p.point3D_id].xyz for p in p2], float),
                        np.array([p.point3D_id for p in p2], np.int64))
    return out


def match_descriptors(da: np.ndarray, db: np.ndarray, ratio: float = EVAL_RATIO) -> np.ndarray:
    """(m,2) index pairs a -> b: mutual nearest neighbours that also pass the ratio test."""
    from scipy.spatial import cKDTree

    if len(da) < 2 or len(db) < 2:
        return np.zeros((0, 2), int)
    dist, idx = cKDTree(db).query(da, k=2)
    ok = dist[:, 0] < ratio * dist[:, 1]
    _, back = cKDTree(da).query(db, k=1)
    a = np.nonzero(ok)[0]
    a = a[back[idx[a, 0]] == a]
    return np.stack([a, idx[a, 0]], 1) if len(a) else np.zeros((0, 2), int)


def correspondences_2d3d(feat_h, neighbour_feats: list, neighbour_obs: list, assoc_px: float = EVAL_ASSOC_PX):
    """Held-out keypoints <-> 3D points of the FIXED model through matches to registered neighbours.
    ``neighbour_feats``: [(xy, desc)] re-extracted on each neighbour; ``neighbour_obs``: [(xy, xyz, pid)] from the model."""
    from scipy.spatial import cKDTree

    xy_h, d_h = feat_h
    best: dict = {}  # point3D id -> (held-out xy, xyz)
    used_kp: set = set()
    for (xy_n, d_n), (oxy, oxyz, opid) in zip(neighbour_feats, neighbour_obs):
        if len(xy_n) == 0 or len(oxy) == 0:
            continue
        dist, j = cKDTree(oxy).query(xy_n, k=1)
        has3d = dist <= assoc_px
        if not has3d.any():
            continue
        keep = np.nonzero(has3d)[0]
        m = match_descriptors(d_h, d_n[keep])
        for a_i, b_i in m:
            n_i = keep[b_i]
            pid = int(opid[j[n_i]])
            if pid in best or int(a_i) in used_kp:
                continue
            best[pid] = (xy_h[a_i], oxyz[j[n_i]])
            used_kp.add(int(a_i))
    if not best:
        return np.zeros((0, 2)), np.zeros((0, 3))
    v = list(best.values())
    return np.array([x[0] for x in v], float), np.array([x[1] for x in v], float)


def solve_absolute_pose(p2: np.ndarray, p3: np.ndarray, camera) -> dict:
    """pycolmap LO-RANSAC + refinement; {"ok", "c2w" (canonical GL), "n_inliers", "n_corr", "why"}."""
    import pycolmap

    n = len(p2)
    if n < EVAL_MIN_INLIERS:
        return {"ok": False, "n_corr": n, "n_inliers": 0, "why": f"{n} 2D-3D correspondences < {EVAL_MIN_INLIERS}"}
    res = pycolmap.estimate_and_refine_absolute_pose(np.asarray(p2, float), np.asarray(p3, float), camera)
    if not res:
        return {"ok": False, "n_corr": n, "n_inliers": 0, "why": "absolute pose estimation failed"}
    ni = int(res.get("num_inliers", int(np.sum(res.get("inlier_mask", [])))))
    cfw = res["cam_from_world"]
    q = np.asarray(cfw.rotation.quat, float)  # x, y, z, w
    T = cv.colmap_to_gl_c2w([q[3], q[0], q[1], q[2]], np.asarray(cfw.translation, float))
    ok = ni >= EVAL_MIN_INLIERS and ni >= EVAL_MIN_INLIER_RATIO * n
    return {"ok": bool(ok), "c2w": T, "n_corr": n, "n_inliers": ni,
            "why": None if ok else f"{ni} inliers of {n} (need >= {EVAL_MIN_INLIERS} and >= {EVAL_MIN_INLIER_RATIO:.0%})"}


def register_heldout_for_eval(sess: Session, ref: SfmRef, split: splits.Split, features=image_features, write: bool = True) -> dict:
    """T-019: register the held-out frames into the FIXED reference model (inputs, intrinsics and points untouched) for the
    ref_sim3 appearance placement. Writes ``derived/sfm_eval_<tool>-<version>/`` (input poses copied unchanged + the
    registered held-out frames), which session.py loads as ``sess.sfm_eval`` and NEVER as ``sess.sfm``: it can not reach a
    method, B1 or B2 (run_all refuses an eval folder as input: LEAK_EVAL_SFM_AS_INPUT). The leak guard
    LEAK_SFM_INCLUDES_HELDOUT keeps applying to the method-input SfM only.

    ``features(path) -> (xy, desc)`` is injectable (tests). Returns {"folder", "poses": {id: c2w}, "per_frame", "failed"}."""
    import pycolmap

    sparse = ref.folder / "sparse"
    if not sparse.is_dir():
        raise FileNotFoundError(f"{ref.folder.name}: no sparse/ model (only harness-made SfM can take an evaluation registration)")
    rec = pycolmap.Reconstruction(str(sparse))
    obs = rec_observations(rec)
    cam = next(iter(rec.cameras.values()))
    name_of = {i: sess.rgb[i].name for i in sess.frame_ids}
    ref_ids = set(int(i) for i in ref.ids)
    poses, per, failed = {}, [], []
    for h in split.heldout_ids:
        if h in ref_ids:
            failed.append(h)
            per.append({"frame_id": int(h), "ok": False, "why": "already in the reference model (not an S-path harness SfM?)"})
            continue
        k = split.candidate_k.get(h)
        id_of_k = {kk: f for f, kk in split.candidate_k.items()}
        near = [id_of_k.get(k + d) for d in (-1, 1, -2, 2)] if k is not None else list(split.neighbours.get(h, ()))
        near = [f for f in near if f is not None and f in split.input_ids and f in ref_ids and name_of[f] in obs][:4]
        if not near:
            failed.append(h)
            per.append({"frame_id": int(h), "ok": False, "why": "no registered input neighbour"})
            continue
        fh = features(sess.rgb[h])
        p2, p3 = correspondences_2d3d(fh, [features(sess.rgb[f]) for f in near], [obs[name_of[f]] for f in near])
        res = solve_absolute_pose(p2, p3, cam)
        per.append({"frame_id": int(h), "ok": res["ok"], "neighbours": [int(f) for f in near], "n_corr": res["n_corr"],
                    "n_inliers": res["n_inliers"], "why": res["why"]})
        if res["ok"]:
            poses[int(h)] = res["c2w"]
        else:
            failed.append(h)
    out = {"poses": poses, "per_frame": per, "failed": [int(x) for x in failed], "folder": None}
    if write and poses:
        d = sess.path / "derived" / eval_folder_name(ref.tool, ref.tool_version)
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        base = ref.pose_of()
        ids = sorted(set(base) | set(poses))
        T = np.stack([poses[i] if i in poses else base[i] for i in ids])
        t = np.array([float(sess.t[sess.frame_ids.index(i)]) for i in ids])
        write_poses_csv(d / "poses.csv", ids, t, T)
        (d / "sfm_meta.json").write_text(json.dumps({
            "tool": "eval", "tool_version": f"{ref.tool}-{ref.tool_version}", "purpose": EVAL_PURPOSE,
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "frames_input": len(ids), "frames_registered": len(ids),
            "world_frame": (ref.meta.get("world_frame") or {"gravity_aligned": False, "scale": "arbitrary"}),
            "pose_convention_id": cv.CONVENTION_ID, "base_ref": ref.folder.name, "fixed_input_model": True,
            "heldout_registered": sorted(poses), "heldout_failed": out["failed"], "per_frame": per, "params": EVAL_REGISTER_PARAMS,
            "notes": "EVALUATION ONLY (T-019): input poses copied unchanged from the base reference; held-out frames registered "
                     "into the fixed model. Never a method / B1 / B2 input (session.py: sess.sfm_eval; run_all: LEAK_EVAL_SFM_AS_INPUT).",
        }, indent=1))
        out["folder"] = str(d)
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
