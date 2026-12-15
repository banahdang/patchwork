"""Regression tests for harness integration defects found by the T-011 rehearsal."""

import json
from types import SimpleNamespace

import numpy as np

from recon.eval import geo_align, run_all
from recon.eval.synth_scene import gtlidar_crs, write_las


def _area(root, name, lat, lon, radius=150.0):
    d = root / name
    (d / "clip").mkdir(parents=True)
    EnuFrame, _ = gtlidar_crs()
    fr = EnuFrame(lat, lon, 0.0)
    write_las(d / "clip" / f"{name}_lm-skog_r150_enu.las", np.random.default_rng(0).uniform(-50, 50, (500, 3)), np.full(500, 2))
    (d / "meta.json").write_text(json.dumps({"enu_frame": fr.as_dict(), "aoi": {"kind": "circle", "center_lat": lat, "center_lon": lon, "radius_m": radius}},
                                            default=float))
    return d


def test_gt_area_by_start_point(tmp_path):
    """D3 / E27: a Lund session must get the Lund area (se-malmo-*), not the preset Malmo clip."""
    _area(tmp_path, "se-malmo", 55.605, 13.000, 500)
    _area(tmp_path, "se-malmo-lund-domkyrkan", 55.7043, 13.1935)
    gps = [{"t_utc": "1796648601.0", "lat": "55.70435", "lon": "13.19360"}]
    gt, info = geo_align.load_gt_for_session(tmp_path, "se-malmo", gps, 1796648601.0)
    assert gt is not None and info["chosen"] == "se-malmo-lund-domkyrkan"
    assert set(info["candidates"]) == {"se-malmo", "se-malmo-lund-domkyrkan"}
    far = [{"t_utc": "1796648601.0", "lat": "55.80", "lon": "13.40"}]
    gt2, info2 = geo_align.load_gt_for_session(tmp_path, "se-malmo", far)
    assert gt2 is None and info2["reason"] == "OUTSIDE_GT"
    malmo = [{"t_utc": "1", "lat": "55.6052", "lon": "13.0010"}]
    assert geo_align.load_gt_for_session(tmp_path, "se-malmo", malmo)[1]["chosen"] == "se-malmo"


def test_geometry_without_gps_alignment():
    """D4: GT present, no GPS -> session alignment None -> 'not judgeable', not an AttributeError."""
    gt = SimpleNamespace(points=np.zeros((10, 3)))
    g = run_all.geometry_for(None, None, None, gt, [])
    assert g["aligned"] is False and g["reason"] == "NO_GPS"


def test_truth_folder(tmp_path):
    """D5: --truth may be a folder of <session_id>.npz for many synthetic sessions."""
    a = SimpleNamespace(truth=tmp_path)
    assert run_all.truth_for(a, "20261130_iph13mini_001") == tmp_path / "20261130_iph13mini_001.npz"
    f = tmp_path / "one.npz"
    f.write_bytes(b"")
    assert run_all.truth_for(SimpleNamespace(truth=f), "x") == f
    assert run_all.truth_for(SimpleNamespace(truth=None), "x") is None


def test_indoor_session_gets_no_gt(tmp_path):
    """D11: an indoor session near an outdoor GT area (e.g. a station hall next to its facade) must not be scored against it."""
    _area(tmp_path, "se-malmo-centralen", 55.6090, 13.0002)
    gps = [{"t_utc": "1796648601.0", "lat": "55.6092", "lon": "13.0005"}]
    meta = {"environment": "indoor", "time": {"start_utc": "2026-12-07T13:03:21Z"}}
    sess = SimpleNamespace(meta=meta, region="se-malmo", gps=gps)
    gt, info = run_all.session_gt(tmp_path, sess)
    assert gt is None and info["reason"] == "INDOOR"
    sess.meta = dict(meta, environment="outdoor")
    gt, info = run_all.session_gt(tmp_path, sess)
    assert gt is not None and info["chosen"] == "se-malmo-centralen"


def _geo_inputs(obs):
    from recon.eval.geo_align import GroundTruth

    rng = np.random.default_rng(1)
    g = np.c_[rng.uniform(-10, 10, (4000, 2)), np.zeros(4000)]
    wall = np.c_[rng.uniform(-10, 10, 1500), np.full(1500, 8.0), rng.uniform(0, 6, 1500)]
    P = np.r_[g, wall]
    gt = GroundTruth(P, np.r_[np.full(4000, 2), np.full(1500, 6)], {}, "synthetic")
    mo = SimpleNamespace(gaussians=SimpleNamespace(opacity=np.ones(len(P)), means=P + rng.normal(0, 0.02, P.shape)),
                         c2w=np.tile(np.eye(4), (5, 1, 1)))
    mo.c2w[:, 2, 3] = 1.45  # cameras 1.45 m above the ground (ENU z up)
    ident = {"scale": 1.0, "R": np.eye(3).tolist(), "t": [0, 0, 0]}
    align = {"accepted": True, "transform": ident, "icp": {"dof": 6, "observability": obs, "fitness": 0.6, "inlier_rmse_m": 0.05}}
    return mo, ident, align, gt


def test_scale_fixed_to_prior_is_relative_only():
    """D12 / E22: observability {scale_observable: None, scale_fixed: True} (6-DoF re-alignment, scale = camera-height
    prior) was reported as 'absolute' because only `is False` was tested."""
    mo, ident, align, gt = _geo_inputs({"scale_observable": None, "scale_fixed": True, "horizontal_observable": False})
    flags = []
    g = run_all.geometry_for(mo, ident, align, gt, flags)
    assert g["judgeable"] == "relative_only" and any("GEO_RELATIVE_ONLY" in f for f in flags)
    mo, ident, align, gt = _geo_inputs({"scale_observable": np.True_, "horizontal_observable": True})
    assert run_all.geometry_for(mo, ident, align, gt, [])["judgeable"] == "absolute"
