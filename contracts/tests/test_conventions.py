"""Tests for contracts/conventions.py: every row of the ADR 0001 conversion table."""

import csv
import io
import json
import zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from contracts import conventions as cv
from contracts.tests.conftest import IPHONE, S23

RNG = np.random.default_rng(0)


def random_c2w(rng=RNG) -> np.ndarray:
    q = rng.normal(size=4)
    q /= np.linalg.norm(q)
    return cv.pose_to_matrix(rng.normal(scale=5, size=3), q)


def test_quaternion_roundtrip_and_scalar_last():
    for _ in range(200):
        m = random_c2w()
        t, q = cv.matrix_to_pose(m)
        assert q[3] >= 0
        assert np.allclose(cv.pose_to_matrix(t, q), m, atol=1e-9)
    # 90 deg about +Y: x -> -z
    q = [0, np.sin(np.pi / 4), 0, np.cos(np.pi / 4)]
    assert np.allclose(cv.quat_xyzw_to_matrix(q) @ [1, 0, 0], [0, 0, -1])


def test_quaternion_matches_scipy_if_available():
    rot = pytest.importorskip("scipy.spatial.transform").Rotation
    for _ in range(50):
        r = random_c2w()[:3, :3]
        q_sp = rot.from_matrix(r).as_quat()  # scipy is scalar-last (x, y, z, w)
        q = cv.matrix_to_quat_xyzw(r)
        assert np.allclose(q, q_sp, atol=1e-9) or np.allclose(q, -q_sp, atol=1e-9)


def test_reflection_is_not_a_pose():
    m = np.diag([1.0, 1.0, -1.0, 1.0])  # left-handed flip
    with pytest.raises(ValueError, match="determinant"):
        cv.check_rigid(m)


def test_gl_cv_flip_is_involution():
    m = random_c2w()
    assert np.allclose(cv.cv_c2w_to_gl_c2w(cv.gl_c2w_to_cv_c2w(m)), m)
    # camera centre does not change; viewing direction is -Z_gl == +Z_cv
    mcv = cv.gl_c2w_to_cv_c2w(m)
    assert np.allclose(mcv[:3, 3], m[:3, 3])
    assert np.allclose(mcv[:3, 2], -m[:3, 2])


def test_colmap_roundtrip_and_camera_centre():
    for _ in range(100):
        m = random_c2w()
        q_wxyz, t = cv.gl_c2w_to_colmap(m)
        r_cw = cv.quat_xyzw_to_matrix([q_wxyz[1], q_wxyz[2], q_wxyz[3], q_wxyz[0]])
        # COLMAP: projection centre = -R^T t
        assert np.allclose(-r_cw.T @ t, m[:3, 3])
        assert np.allclose(cv.colmap_to_gl_c2w(q_wxyz, t), m)


def test_point_on_optical_axis_projects_to_principal_point():
    m = random_c2w()
    p = (m @ [0, 0, -7, 1])[:3]  # 7 m in front of the camera (camera looks along -Z)
    uv = cv.project_points_canonical(m, 500, 500, 320.5, 240.25, [p])[0]
    assert np.allclose(uv, [320.5, 240.25])
    # camera +Y is image up -> a point above the axis has smaller v
    up = (m @ [0, 1, -7, 1])[:3]
    assert cv.project_points_canonical(m, 500, 500, 320.5, 240.25, [up])[0][1] < 240.25


def test_arkit_columns_equal_nerfcapture_rows():
    m = random_c2w()
    columns = [m[:, i] for i in range(4)]  # Swift t.columns.0 ... t.columns.3
    rows = [[columns[0][r], columns[1][r], columns[2][r], columns[3][r]] for r in range(4)]  # Utils.swift arrayFromTransform
    assert np.allclose(cv.arkit_columns_to_c2w(columns), m)
    assert np.allclose(cv.nerfcapture_matrix_to_c2w(rows), m)


def test_webxr_matrix_is_column_major():
    m = random_c2w()
    m16 = m.T.reshape(-1).tolist()  # column-major Float32Array
    assert np.allclose(cv.webxr_matrix_to_c2w(m16), m)


def test_webxr_projection_matches_pinhole_projection():
    """Independent check of the projectionMatrix -> intrinsics formula: GL clip-space path == OpenCV K path."""
    w, h = 1080, 1920
    p = cv.intrinsics_to_webxr_projection(1480.0, 1475.0, 545.3, 951.7, w, h)
    k = cv.webxr_projection_to_intrinsics(p, w, h)
    assert k == pytest.approx({"fx": 1480.0, "fy": 1475.0, "cx": 545.3, "cy": 951.7})
    P = np.asarray(p).reshape(4, 4).T  # column-major -> matrix
    rng = np.random.default_rng(5)
    for _ in range(50):
        x_gl = np.array([rng.uniform(-1, 1), rng.uniform(-2, 2), -rng.uniform(1, 10), 1.0])
        clip = P @ x_gl
        ndc = clip[:3] / clip[3]
        u_gl = (ndc[0] + 1) / 2 * w
        v_gl = (1 - ndc[1]) / 2 * h  # image rows top-down
        x_cv = np.array([x_gl[0], -x_gl[1], -x_gl[2]])
        u_cv = k["fx"] * x_cv[0] / x_cv[2] + k["cx"]
        v_cv = k["fy"] * x_cv[1] / x_cv[2] + k["cy"]
        assert np.allclose([u_gl, v_gl], [u_cv, v_cv], atol=1e-6)


def test_yup_to_zup():
    assert np.allclose(cv.YUP_TO_ZUP[:3, :3] @ [0, 1, 0], [0, 0, 1])
    assert np.isclose(np.linalg.det(cv.YUP_TO_ZUP[:3, :3]), 1.0)


# ---------------------------------------------------------------- examples are consistent with the table


def _read_poses(path):
    with open(path, newline="") as f:
        return {int(r["frame_id"]): r for r in csv.DictReader(f)}


def _nerfcapture_zip():
    (zpath,) = (IPHONE / "raw").glob("*.zip")
    return zipfile.ZipFile(io.BytesIO(zpath.read_bytes()))


def test_iphone_poses_derived_from_nerfcapture_transforms():
    with _nerfcapture_zip() as z:
        manifest = json.loads(z.read(next(n for n in z.namelist() if n.endswith("transforms.json"))))
    # the async append can leave the manifest out of time order; poses.csv is sorted
    ts = [f["timestamp"] for f in manifest["frames"]]
    assert ts != sorted(ts)
    poses = _read_poses(IPHONE / "poses.csv")
    assert len(poses) == len(manifest["frames"])
    for fr in manifest["frames"]:
        fid = int(fr["file_path"].rsplit("/", 1)[1])
        row = poses[fid]
        assert float(row["t_device"]) == pytest.approx(fr["timestamp"], abs=1e-6)
        t = [float(row[k]) for k in ("tx", "ty", "tz")]
        q = [float(row[k]) for k in ("qx", "qy", "qz", "qw")]
        assert np.allclose(cv.pose_to_matrix(t, q), np.asarray(fr["transform_matrix"]), atol=2e-6)
        assert (IPHONE / "rgb" / f"{fid:06d}.png").is_file()


def test_iphone_portrait_hold_semantics():
    """ARKit camera +X runs along the long axis; held in portrait it points roughly down."""
    for row in _read_poses(IPHONE / "poses.csv").values():
        r = cv.quat_xyzw_to_matrix([float(row[k]) for k in ("qx", "qy", "qz", "qw")])
        assert r[:, 0] @ [0, 1, 0] < -0.9


def test_s23_intrinsics_from_projection_matrix():
    intr = json.loads((S23 / "intrinsics.json").read_text())
    k = cv.webxr_projection_to_intrinsics(intr["source"]["projection_matrix"], intr["width"], intr["height"])
    for key in ("fx", "fy", "cx", "cy"):
        assert k[key] == pytest.approx(intr[key], abs=1e-5)


def test_s23_camera_stays_upright_in_portrait():
    """WebXR view axes follow the screen; held upright in portrait, camera +Y points up."""
    for row in _read_poses(S23 / "poses.csv").values():
        r = cv.quat_xyzw_to_matrix([float(row[k]) for k in ("qx", "qy", "qz", "qw")])
        assert r[:, 1] @ [0, 1, 0] > 0.9
        assert float(row["ty"]) == pytest.approx(1.45)  # local-floor: camera ~1.45 m above the floor


# ---------------------------------------------------------------- clock


def test_file_mtime_fit_recovers_offset():
    rng = np.random.default_rng(7)
    t = 1000 + np.cumsum(rng.uniform(0.4, 3.0, 40))
    true = 1.7e9 + 0.37
    entry = np.floor((t + true + rng.uniform(0.05, 0.35, t.size)) / 2) * 2  # DOS: floored to even seconds
    off, rms = cv.fit_file_mtime_offset(t, entry)
    assert abs(off - true) < 0.5 and rms < 1.0


def test_iphone_clock_pairs_come_from_zip_entry_times_not_file_name():
    meta = json.loads((IPHONE / "meta.json").read_text())
    assert meta["clock_sync"]["method"] == "file_mtime"
    tz = ZoneInfo(meta["time"]["timezone"])
    with _nerfcapture_zip() as z:
        man = json.loads(z.read(next(n for n in z.namelist() if n.endswith("transforms.json"))))
        entries = {
            int(i.filename.rsplit("/", 1)[1].split(".")[0]): datetime(*i.date_time, tzinfo=tz).timestamp()
            for i in z.infolist()
            if i.filename.endswith(".png")
        }
    frames = sorted(man["frames"], key=lambda f: f["timestamp"])
    t = [f["timestamp"] for f in frames]
    off, _ = cv.fit_file_mtime_offset(t, [entries[int(f["file_path"].rsplit("/", 1)[1])] for f in frames])
    for p in meta["clock_sync"]["pairs"]:
        u = datetime.fromisoformat(p["utc"].replace("Z", "+00:00")).timestamp()
        assert u == pytest.approx(p["t_device"] + off, abs=1e-3)
