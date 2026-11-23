"""QA metric_validation_plan.md section 6 (C1-C6b, G1-G4) and section 7 (D1-D4)."""

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from recon.eval.metrics import depth as dm
from recon.eval.metrics import geometry as gm
from recon.eval.tests import synth_data as sd


def test_C1_identical():
    P = sd.rand_plane(20000)
    assert gm.point_to_point(P, P).max() <= 1e-9
    P3 = P + np.random.default_rng(1).normal(0, 0.3, P.shape) * [1, 1, 0]  # still planar
    assert gm.point_to_plane(P3, P3).max() <= 1e-9


def test_C2a_dense_offset():
    gt = sd.grid_plane(0.01, half=3.0)
    rec = sd.rand_plane(20000, half=2.5) + [0, 0, 0.10]
    assert abs(gm.point_to_point(rec, gt).mean() - 0.100) <= 0.002


def test_C2b_sparse_gt_inflation():
    gt = sd.grid_plane(0.5)
    rec = sd.rand_plane(20000)
    assert abs(gm.point_to_point(rec, gt).mean() - 0.1915) <= 0.03 * 0.1915
    assert gm.point_to_plane(rec, gt).mean() <= 1e-6


def test_C2c_distance_kind():
    gt = sd.grid_plane(0.5)
    rec = sd.rand_plane(20000) + [0, 0, 0.10]
    assert abs(gm.point_to_plane(rec, gt).mean() - 0.100) <= 0.001
    assert abs(gm.point_to_point(rec, gt).mean() - 0.219) <= 0.005
    s = gm.c2c(rec, gt, with_completeness=False)
    assert abs(s["point_to_plane"]["median_m"] - 0.10) <= 0.001


def _box_pair(seed_gt=1, seed_rec=2):
    gt = sd.box_scene(20, np.random.default_rng(seed_gt))
    rec = sd.box_scene(5, np.random.default_rng(seed_rec), ground_half=12.0)
    return gt, rec


def test_C3_alignment_recovers_transform():
    gt, rec_true = _box_pair()
    R = Rotation.from_euler("z", 2, degrees=True).as_matrix()
    deform = gm.Sim3(0.8, R, np.array([0.5, 0.0, 0.0]))
    rec = deform.apply(rec_true)
    res = gm.icp_point_to_plane(rec, gt, gm.Sim3(), dof=7)
    assert res.accepted
    est = res.transform.compose(deform)  # should be identity
    ang = np.degrees(Rotation.from_matrix(est.R).magnitude())
    assert ang <= 0.05 and np.linalg.norm(est.t) <= 0.005 and abs(est.s - 1) <= 1e-3
    d = gm.point_to_plane(res.transform.apply(rec), gt)
    assert np.median(d) <= 0.005
    assert res.observability["scale_observable"] and res.observability["horizontal_observable"]


@pytest.mark.parametrize("yaw,shift", [(45, 10.0), (90, 10.0), (180, 10.0), (45, 40.0)])
def test_C3b_gross_misalignment_never_silently_wrong(yaw, shift):
    """QA C3b: a gross misalignment must either be reported as failed or be truly recovered.
    A plausible small residual with a wrong transform (hidden local minimum) fails the test."""
    gt, rec_true = _box_pair()
    R = Rotation.from_euler("z", yaw, degrees=True).as_matrix()
    deform = gm.Sim3(1.0, R, np.array([shift, 0, 0]))
    res = gm.icp_point_to_plane(deform.apply(rec_true), gt, gm.Sim3(), dof=7)
    est = res.transform.compose(deform)
    correct = np.degrees(Rotation.from_matrix(est.R).magnitude()) <= 0.05 and np.linalg.norm(est.t) <= 0.005
    assert (not res.accepted) or correct, (res.fitness, res.inlier_rmse, res.observability)
    if shift >= 40:
        assert not res.accepted  # nothing within 3 m: must report failure


def test_C3c_flat_scene_horizontal_unobservable():
    gt = sd.grid_plane(0.5)
    rec = sd.rand_plane(20000) + [3.0, 0, 0]
    assert gm.point_to_plane(rec, gt).mean() <= 1e-6  # C2C cannot see a 3 m horizontal shift
    res, flags = gm.align_with_observability(rec, gt, gm.Sim3())
    assert not res.observability["horizontal_observable"]
    assert any("C2C cannot judge horizontal alignment" in f for f in flags)


@pytest.mark.parametrize("kind,scale_obs,final_horiz_obs", [
    ("plane", False, False),
    ("plane+wall", False, False),
    ("plane+2orth", False, True),  # scale about the corner remains; with scale fixed, x/y are fixed
    ("plane+2par+cross", True, True),
])
def test_C3d_observability(kind, scale_obs, final_horiz_obs):
    gt = sd.walls_scene(kind, np.random.default_rng(3))
    rec = sd.walls_scene(kind, np.random.default_rng(4))
    src = gm.Sim3(0.8, np.eye(3), np.zeros(3)).apply(rec)
    init = gm.Sim3(1.25, np.eye(3), np.zeros(3))
    res7 = gm.icp_point_to_plane(src, gt, init, dof=7)
    assert res7.observability["scale_observable"] == scale_obs, res7.observability
    res, flags = gm.align_with_observability(src, gt, init, prior_scale=1.25)
    assert res.observability["horizontal_observable"] == final_horiz_obs, res.observability
    assert any(f.startswith("SCALE_UNOBSERVABLE") for f in flags) == (not scale_obs)
    assert any(f.startswith("HORIZONTAL_UNOBSERVABLE") for f in flags) == (not final_horiz_obs)


def test_C4_completeness_half():
    gt = sd.grid_plane(0.1, half=5.0)
    rec = sd.rand_plane(40000, half=5.0)
    rec = rec[rec[:, 0] < 0]
    assert abs(gm.completeness(gt, rec, 0.1) - 50.5) <= 2.0
    assert abs(gm.point_to_point(rec, gt).mean() - 0.038) <= 0.003


def test_C5_outliers_median_vs_mean():
    gt = sd.grid_plane(0.5)
    rec = sd.rand_plane(20000) + [0, 0, 0.10]
    rec[: len(rec) // 100, 2] += 10.0
    s = gm.summarize(gm.point_to_plane(rec, gt))
    assert abs(s["median_m"] - 0.100) <= 0.001
    assert abs(s["mean_m"] - 0.200) <= 0.005
    assert abs(s["rmse_excluded_pct"] - 1.0) < 1e-9 and abs(s["rmse_m"] - 0.10) < 1e-3


def test_C6_latlon_swap_range_error():
    pyproj = pytest.importorskip("pyproj")
    tr = pyproj.Transformer.from_crs(4326, 25831, always_xy=True)
    lat, lon = 39.77, 3.02
    e1, n1 = tr.transform(lon, lat)
    e2, n2 = tr.transform(lat, lon)  # wrong order
    gt = sd.grid_plane(0.5, half=150.0) + [e1, n1, 0]
    rec_ok = sd.rand_plane(1000, half=20.0) + [e1, n1, 0]
    gm.check_inside_bbox(rec_ok, gt)
    rec_bad = sd.rand_plane(1000, half=20.0) + [e2, n2, 0]
    with pytest.raises(gm.GeoRangeError, match="km outside"):
        gm.check_inside_bbox(rec_bad, gt)


def test_C6b_datum_warning():
    assert gm.datum_warning(-48.9) is not None
    assert gm.datum_warning(0.3) is None


def test_vertical_to_surface_and_facade_distance():
    gt = sd.grid_plane(0.5, half=10)
    rec = sd.rand_plane(5000, half=8) + [0, 0, 0.2]
    assert abs(np.median(gm.vertical_to_surface(rec, gt)) - 0.2) < 1e-6
    seg = np.array([[[0.0, 0.0], [10.0, 0.0]]])
    d = gm.distance_to_segments_2d(np.array([[5.0, 2.0], [12.0, 0.0]]), seg)
    np.testing.assert_allclose(d, [2.0, 2.0])


# --------------------------------------------------------------- G: projection (via contracts.conventions)

K = dict(fx=500.0, fy=500.0, cx=320.0, cy=240.0)


def test_G1_projection_axes():
    p_cv = np.array([0.1, -0.2, 2.0])
    p_gl = np.array([0.1, 0.2, -2.0])
    uv = cv.project_points_canonical(np.eye(4), **K, points_world=[p_gl])[0]
    np.testing.assert_allclose(uv, [345.0, 190.0], atol=0.5)
    assert np.allclose(cv.FLIP_YZ[:3, :3] @ p_cv, p_gl)


def test_G2_backprojection_plane():
    from recon.eval.gaussians import backproject_depth

    depth = np.full((48, 64), 2.0)
    pts = backproject_depth(depth, np.eye(4), fx=50.0, fy=50.0, cx=32.0, cy=24.0)
    assert np.allclose(pts[..., 2], -2.0)  # canonical (GL) camera looks along -z
    width = pts[..., 0].max() - pts[..., 0].min()
    assert abs(width - 2.0 * 63 / 50.0) / (2.0 * 63 / 50.0) < 0.01


def test_G3_unscaled_intrinsics_detected():
    from recon.eval.gaussians import backproject_depth, scale_intrinsics

    depth = np.full((192, 256), 2.0)
    k_full = dict(fx=1500.0, fy=1500.0, cx=960.0, cy=720.0)  # for 1920x1440
    wrong = backproject_depth(depth, np.eye(4), **k_full)
    right = backproject_depth(depth, np.eye(4), **scale_intrinsics(k_full, 256 / 1920, 192 / 1440))
    ratio = np.ptp(wrong[..., 0]) / np.ptp(right[..., 0])
    assert abs(ratio - 256 / 1920) < 1e-3


def test_G4_rotated_image_intrinsics():
    from recon.eval.gaussians import rotate_intrinsics_90

    W, H = 640, 480
    k2 = rotate_intrinsics_90(K, W, H)  # image rotated 90 deg clockwise -> size 480 x 640
    assert k2["fx"] == K["fy"] and k2["fy"] == K["fx"]
    # continuous pixel coordinates (COLMAP corner origin): (u, v) -> (H - v, u) for a clockwise turn
    assert abs(k2["cx"] - (H - K["cy"])) < 1e-9 and abs(k2["cy"] - K["cx"]) < 1e-9


# --------------------------------------------------------------- D: optional depth


def test_D_depth_metrics():
    r = sd.rng()
    gt = r.uniform(0.5, 5.0, (192, 256))
    d1 = dm.depth_metrics(1.1 * gt, gt)
    assert abs(d1["abs_rel"] - 0.1) < 1e-9 and d1["delta_1_25"] == 1.0
    assert dm.depth_metrics(1.3 * gt, gt)["delta_1_25"] == 0.0
    d3 = dm.depth_metrics(1.3 * gt, gt, median_scale=True)
    assert d3["abs_rel"] < 1e-9 and d3["delta_1_25"] == 1.0
    gt0 = gt.copy()
    gt0[:10] = 0
    d4 = dm.depth_metrics(1.1 * gt, gt0)
    assert np.isfinite(d4["abs_rel"]) and d4["n"] == gt.size - 10 * 256
