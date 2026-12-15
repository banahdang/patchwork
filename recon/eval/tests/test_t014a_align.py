"""T-014a (QA D14): session alignment must not accept a facade laid on the ground, must accept a plaza with ground
points, must reject non-physical scales, and the comparison page must survive large SfM coordinates."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from recon.eval import geo_align as ga
from recon.eval import run_all
from recon.eval.gaussians import Gaussians, save_spz
from recon.eval.geo_align import GroundTruth
from recon.eval.metrics.geometry import Sim3

PITCH_DEG = 20.0  # cameras look up at the facade: the mean camera +y is tilted by this much (old up estimate)


def _gt(rng):
    """Airborne-LiDAR-like truth in ENU: ground (class 2) and a roof (class 6); almost no facade points."""
    g = np.c_[rng.uniform(-40, 40, (30000, 2)), rng.normal(0, 0.02, 30000)]
    roof = np.c_[rng.uniform(8, 20, 3000), rng.uniform(-20, 30, 3000), np.full(3000, 10.0)]
    return GroundTruth(np.r_[g, roof], np.r_[np.full(len(g), 2), np.full(len(roof), 6)], {}, "synthetic")


def _cams_enu(n=30, length=15.0, pitch=PITCH_DEG, yaw_swing=30.0):
    """Walk north along x=0 at 1.45 m, looking east (+x) at the facade (heading swinging +-yaw_swing), pitched up,
    zero roll (gl c2w, camera -Z)."""
    T = np.tile(np.eye(4), (n, 1, 1))
    for i in range(n):
        yaw = np.radians(yaw_swing * np.sin(2 * np.pi * i / n))
        fwd = np.array([np.cos(np.radians(pitch)) * np.cos(yaw), np.cos(np.radians(pitch)) * np.sin(yaw), np.sin(np.radians(pitch))])
        right = np.array([np.sin(yaw), -np.cos(yaw), 0.0])
        up = np.cross(right, fwd)
        T[i, :3, 0], T[i, :3, 1], T[i, :3, 2] = right, up, -fwd
        T[i, :3, 3] = [0.0, length * i / (n - 1), 1.45]
    return T


def _to_ref(T_enu, P_enu, S: Sim3):
    """Express ENU cameras/points in an arbitrary SfM gauge: ref = S^-1(enu)."""
    Si = S.inverse()
    T = T_enu.copy()
    T[:, :3, :3] = Si.R @ T_enu[:, :3, :3]
    T[:, :3, 3] = Si.apply(T_enu[:, :3, 3])
    return T, Si.apply(P_enu)


TRUE_REF_TO_ENU = Sim3(2.7, Rotation.from_euler("xyz", [70, -25, 140], degrees=True).as_matrix(), np.array([3.0, -2.0, 5.0]))


def _scene(kind, rng):
    facade = np.c_[np.full(1500, 8.0) + rng.normal(0, 0.01, 1500), rng.uniform(-3, 18, 1500), rng.uniform(0.2, 9.5, 1500)]
    if kind == "facade":
        P = facade  # 0 % ground points (alley / facade scan)
    else:
        ground = np.c_[rng.uniform(-6, 7, 700), rng.uniform(-3, 18, 700), rng.normal(0, 0.01, 700)]
        P = np.r_[facade[:500], ground]
    return P


@pytest.fixture
def gps_patch(monkeypatch):
    """GPS rows carry ENU (e, n) directly: the test is about alignment, not about the CRS."""

    def fake(rows, enu_frame):
        return np.array([float(r["t_utc"]) for r in rows]), np.array([[float(r["e"]), float(r["n"])] for r in rows])

    monkeypatch.setattr(ga, "gps_enu", fake)


def _run(kind, seed=0):
    rng = np.random.default_rng(seed)
    gt = _gt(rng)
    Te = _cams_enu()
    T, P = _to_ref(Te, _scene(kind, rng), TRUE_REF_TO_ENU)
    t = np.arange(len(T)) * 0.5
    gps = [{"t_utc": str(1000.0 + x), "e": str(c[0]), "n": str(c[1])} for x, c in zip(t, Te[:, :3, 3])]
    return ga.align_session(P, T, t, 1000.0, gps, gt, "S", "M2")


def test_camera_up_ignores_pitch():
    """Root cause 1: mean camera +y is off by the pitch; the x-axis null space is not."""
    T, _ = _to_ref(_cams_enu(pitch=25.0), np.zeros((1, 3)), TRUE_REF_TO_ENU)
    true_up = TRUE_REF_TO_ENU.R.T @ np.array([0, 0, 1.0])
    u, info = ga.camera_up_estimate(T)
    assert ga._angle_deg(u, true_up) < 0.5
    assert ga._angle_deg(T[:, :3, 1].mean(0), true_up) > 20  # what the old code used


def test_camera_up_fixed_heading_is_flagged():
    """Sideways walk with a fixed heading: pitch cannot be told from up by orientations alone -> flagged, ground decides."""
    T, _ = _to_ref(_cams_enu(pitch=25.0, yaw_swing=0.0), np.zeros((1, 3)), TRUE_REF_TO_ENU)
    u, info = ga.camera_up_estimate(T)
    assert info.get("pitch_unresolved") and "CAM_UP_PITCH_UNRESOLVED" in info["flag"]


def test_facade_only_sfm_is_not_accepted(gps_patch):
    """(i) 0 % ground points: no ground plane, no transform, reason NO_GROUND_PLANE (old code: accepted at ~90 deg tilt)."""
    info = _run("facade")
    assert info["accepted"] is False and info["reason"] == ga.NO_GROUND_PLANE
    assert "transform" not in info and any("NO_GROUND_PLANE" in f for f in info["flags"])


def test_plaza_with_ground_is_accepted_and_right(gps_patch):
    """(ii) enough ground points: accepted, tilt < 5 deg and scale 0.9-1.1 against the true transform."""
    info = _run("plaza")
    assert info["accepted"] is True and info["reason"] is None and info["status"] == "ALIGNED", info.get("flags")
    S = Sim3.from_dict(info["transform"])
    tilt = np.degrees(np.arccos(np.clip((S.R @ TRUE_REF_TO_ENU.R.T)[2, 2], -1, 1)))
    assert tilt < 5.0
    assert 0.9 <= S.s / TRUE_REF_TO_ENU.s <= 1.1
    pl = info["plausibility"]
    assert 0.8 <= pl["cam_height_m"] <= 2.5 and pl["ground_fitness"] >= ga.GROUND_FITNESS_MIN
    assert info["rules"]["accept"]["up_tilt_max_deg"] == ga.UP_TILT_MAX_DEG


def _plaus_inputs():
    rng = np.random.default_rng(3)
    gt = _gt(rng)
    Te = _cams_enu()
    T, _ = _to_ref(Te, np.zeros((1, 3)), TRUE_REF_TO_ENU)
    ground_enu = np.c_[rng.uniform(-5, 5, 200), rng.uniform(0, 15, 200), np.zeros(200)]
    ground_ref = TRUE_REF_TO_ENU.inverse().apply(ground_enu)
    up = TRUE_REF_TO_ENU.R.T @ np.array([0, 0, 1.0])
    return gt, T[:, :3, 3], ground_ref, up


@pytest.mark.parametrize("factor, reason", [(-1.0, ga.SCALE_NONPOSITIVE), (3.0, ga.SCALE_OUT_OF_RANGE), (0.2, ga.SCALE_OUT_OF_RANGE),
                                            (2.0, ga.SCALE_AT_BOUND), (0.5, ga.SCALE_AT_BOUND)])
def test_negative_and_extreme_scale_rejected(factor, reason):
    """(iii) a reflection (negative scale, seen 3x in T-011) or a scale at/over the ICP bound is never accepted."""
    gt, cams, ground, up = _plaus_inputs()
    gidx = ga.GroundIndex(gt.ground)
    S = TRUE_REF_TO_ENU
    pl = ga.plausibility(Sim3(S.s * factor, S.R, S.t), S.s, up, cams, ground, gidx)
    assert reason in pl["reasons"]
    ok = ga.plausibility(S, S.s, up, cams, ground, gidx)
    assert ok["reasons"] == [] and abs(ok["cam_height_m"] - 1.45) < 0.05


def test_tilt_and_height_rejected():
    gt, cams, ground, up = _plaus_inputs()
    gidx = ga.GroundIndex(gt.ground)
    S = TRUE_REF_TO_ENU
    tilted = Sim3(S.s, Rotation.from_euler("x", 30, degrees=True).as_matrix() @ S.R, S.t)
    assert ga.UP_TILT in ga.plausibility(tilted, S.s, up, cams, ground, gidx)["reasons"]
    high = Sim3(S.s, S.R, S.t + np.array([0, 0, 3.0]))
    r = ga.plausibility(high, S.s, up, cams, ground, gidx)["reasons"]
    assert ga.CAM_HEIGHT in r and ga.GROUND_FITNESS_LOW in r
    assert ga.FEW_GROUND_POINTS in ga.plausibility(S, S.s, up, cams, ground[:5], gidx)["reasons"]


def test_failed_alignment_reason_reaches_result_and_csv():
    gt = SimpleNamespace(points=np.zeros((10, 3)))
    g = run_all.geometry_for(None, None, {"accepted": False, "status": "ALIGN_FAILED", "reason": "NO_GROUND_PLANE"}, gt, [])
    assert g["reason"] == "ALIGN_FAILED" and g["align_reason"] == "NO_GROUND_PLANE"
    from recon.eval.results import CSV_COLUMNS

    assert ("align_reason", "geometry.align_reason") in CSV_COLUMNS and ("align_status", "geometry.align_status") in CSV_COLUMNS


def test_synthetic_oracle_blanks_geometry():
    """B: SYN-GOOD ground median > 0.5 m -> ALIGN_IMPLAUSIBLE and no geometry values; no SYN-GOOD -> no oracle."""
    good = {"method": "SYN-GOOD", "duration_s": 15, "geometry": {"aligned": True, "ground_med_m": 4.2, "judgeable": "relative_only"}}
    other = {"method": "FF-VG", "duration_s": 15, "geometry": {"aligned": True, "ground_med_m": 0.3}, "flags": []}
    o = run_all.synthetic_oracle([good, other])
    assert o and o["max_m"] == 4.2
    run_all.blank_geometry(other, o)
    assert other["geometry"]["aligned"] is False and other["geometry"]["align_reason"] == ga.ALIGN_IMPLAUSIBLE
    assert "ground_med_m" not in other["geometry"] and other["geometry"]["withheld"]["ground_med_m"] == 0.3
    assert run_all.synthetic_oracle([other]) is None
    assert run_all.synthetic_oracle([dict(good, geometry={"aligned": True, "ground_med_m": 0.04})]) is None


def _gauss(means):
    n = len(means)
    return Gaussians(means, np.full((n, 3), -3.0), np.tile([1.0, 0, 0, 0], (n, 1)), np.full(n, 2.0), np.zeros((n, 3)), None)


def test_large_sfm_coordinates_view_frame():
    """(iv) the SfM reference gauge reached 6033 units in T-011: the viewer frame is centred/shrunk and SPZ writes."""
    from recon.eval.report.build import VIEW_RANGE, to_view_frame

    rng = np.random.default_rng(0)
    means = rng.normal(0, 300, (2000, 3)) + 6000.0
    cams = rng.normal(0, 50, (10, 3)) + 6000.0
    r = {"pose": {"alignment": {"scale": 1.0, "R": np.eye(3).tolist(), "t": [0, 0, 0]}}}
    with pytest.raises(ValueError):
        from recon.eval.gaussians import write_spz_v2_fallback

        write_spz_v2_fallback("/dev/null", _gauss(means))
    g, c, frame = to_view_frame(_gauss(means), cams, r, {"accepted": False})
    assert np.abs(g.means).max() < VIEW_RANGE and "중심 이동" in frame
    from recon.eval.gaussians import write_spz_v2_fallback as w

    assert w("/dev/null", g)["version"] == "2"


def test_report_page_survives_large_coordinates(tmp_path):
    """(iv) build() on a session whose splat sits at 6000 units in the reference frame: page written, splat embedded."""
    from recon.eval.gaussians import write_ply
    from recon.eval.report.build import build
    from recon.eval.results import new_result, write_result

    sdir = tmp_path / "res" / "se-malmo" / "20261130_iph13mini_005"
    run = sdir / "SYN-GOOD_C-img_15s"
    (run / "method_out").mkdir(parents=True)
    rng = np.random.default_rng(1)
    write_ply(run / "method_out" / "gaussians.ply", _gauss(rng.normal(0, 200, (3000, 3)) + 6033.0))
    np.savez(run / "method_out" / "cameras.npz", c2w=np.tile(np.eye(4), (5, 1, 1)) + np.pad(np.full((5, 3, 1), 6000.0), ((0, 0), (0, 1), (3, 0))))
    info = {"session_id": sdir.name, "region": "se-malmo", "scene": "S1", "mode": "M1", "capture_path": "D1-V"}
    r = new_result(info, "SYN-GOOD", "C-img", 15)
    r.update({"status": "OK", "n_input": 26, "n_heldout": 4,
              "pose": {"alignment": {"scale": 1.0, "R": np.eye(3).tolist(), "t": [0, 0, 0]}},
              "geometry": {"aligned": False, "reason": "ALIGN_FAILED", "align_reason": "NO_GROUND_PLANE"}})
    write_result(sdir, r)
    (sdir / "session.json").write_text(json.dumps({"alignment": {"accepted": False, "reason": "NO_GROUND_PLANE",
                                                                 "reject_reasons": ["NO_GROUND_PLANE"]}}))
    out = build(tmp_path / "res", tmp_path / "r.html", 15, 20.0, 200_000, True)
    h = out.read_text()
    data = json.loads(h.split('<script id="splat-data" type="application/json">')[1].split("</script>")[0])
    assert len(data) == 1 and "NO_GROUND_PLANE" in h
