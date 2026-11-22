"""Convention evidence on a converted NeRFCapture session (T-002 criterion 2, QA P-01/P-02/P-03)."""

import importlib.util

import pytest

from recon.viz import compare_poses as cp


def test_epipolar_geometry_matches_recorded_poses(converted):
    r = cp.epipolar_check(converted["nc"])
    assert r["pairs"] >= 3
    assert r["median_px_correct"] < 1.0  # synthetic renders: sub-pixel
    assert r["median_px_control_quat_wxyz"] > 4 * r["median_px_correct"]  # P-03 order error is visible
    assert r["median_px_control_w2c"] > 1.5 * r["median_px_correct"]  # P-02 c2w/w2c error is visible


@pytest.mark.skipif(importlib.util.find_spec("pycolmap") is None, reason="pycolmap not installed (requirements-dev.txt)")
def test_colmap_agrees_with_converted_arkit_poses(converted, tmp_path):
    sfm = cp.run_colmap(converted["nc"])
    res = cp.compare(converted["nc"], sfm, tmp_path / "overlay.png")
    assert res["frames_common"] >= 12
    assert res["correct"]["ate_rel_extent"] < 0.01 and res["correct"]["rot_err_deg_median"] < 1.0
    assert res["control_w2c"]["rot_err_deg_median"] > 90
    from contracts.validate import validate_session

    assert validate_session(converted["nc"]).ok  # derived/sfm_colmap_* passes E_DERIVED_SFM
