"""QA metric_validation_plan.md section 5 (T1-T9) on TRJ-1 / TRJ-0."""

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from recon.eval.metrics import pose as pm
from recon.eval.tests import synth_data as sd

T_, TRJ, V = sd.figure8()
pairs1 = np.stack([np.arange(899), np.arange(1, 900)], 1)
pairs30 = np.stack([np.arange(870), np.arange(30, 900)], 1)


def rigid(R0, t0, T, s=1.0):
    out = T.copy()
    out[:, :3, :3] = np.einsum("ij,njk->nik", R0, T[:, :3, :3])
    out[:, :3, 3] = s * (R0 @ T[:, :3, 3].T).T + t0
    return out


def test_trajectory_fixture():
    assert abs(pm.path_length(TRJ[:, :3, 3]) - 15.384) < 1e-3
    assert abs(np.sqrt((np.linalg.norm(V, axis=1) ** 2).mean()) - 0.5344) < 1e-4


def test_T1_identity():
    m = pm.pose_metrics(TRJ, TRJ, T_)
    assert m["ate_sim3"] <= 1e-9
    assert m["are_deg"] <= 1e-3
    assert m["rpe_1f"]["trans_rmse"] <= 1e-9 and m["rpe_1f"]["rot_rmse_deg"] <= 1e-3
    assert m["rpe_1s"]["rot_rmse_deg"] <= 1e-3 and m["rpe_1s"]["n"] == 870


def test_T2_rigid():
    R0 = Rotation.from_euler("yxz", [30, 0, 10], degrees=True).as_matrix()
    E = rigid(R0, np.array([5, -2, 1.0]), TRJ)
    assert abs(pm.ate(E, TRJ, "none")[0] - 5.348) < 1e-3
    assert pm.ate(E, TRJ, "se3")[0] <= 1e-6
    r = pm.rpe(E, TRJ, pairs1)
    assert r["trans_rmse"] <= 1e-6 and r["rot_rmse_deg"] <= 1e-3


def test_T3_similarity():
    R0 = Rotation.from_euler("yxz", [30, 0, 10], degrees=True).as_matrix()
    E = rigid(R0, np.array([5, -2, 1.0]), TRJ, s=0.5)
    assert abs(pm.ate(E, TRJ, "se3")[0] - 0.884) < 1e-3
    a_sim, al = pm.ate(E, TRJ, "sim3")
    assert a_sim <= 1e-6 and abs(al.s - 2.0) <= 1e-6  # estimate -> reference scale (not 1/s)
    raw = pm.rpe(E, TRJ, pairs1)  # without the Sim3 scale
    assert abs(raw["trans_rmse"] - 0.0089) < 1e-4 and raw["rot_rmse_deg"] <= 1e-3
    m = pm.pose_metrics(E, TRJ, T_)  # harness applies the Sim3 scale
    assert m["rpe_1f"]["trans_rmse"] <= 1e-6


def test_T4_position_noise():
    r = sd.rng()
    E = TRJ.copy()
    E[:, :3, 3] += r.normal(0, 0.01, (900, 3))
    a = pm.ate(E, TRJ, "se3")[0]
    assert abs(a - 0.01 * np.sqrt(3)) <= 0.05 * 0.01 * np.sqrt(3)
    rp = pm.rpe(E, TRJ, pairs1)
    assert abs(rp["trans_rmse"] - 0.01 * np.sqrt(6)) <= 0.05 * 0.01 * np.sqrt(6)
    assert rp["rot_rmse_deg"] <= 1e-3


def test_T4_rmse_not_mean():
    """RMSE, not mean: one big error dominates differently."""
    E = TRJ.copy()
    E[:, :3, 3] += np.array([0.01, 0, 0])
    E[0, :3, 3] += np.array([1.0, 0, 0])
    a = pm.ate(E, TRJ, "none")[0]
    d = np.linalg.norm(E[:, :3, 3] - TRJ[:, :3, 3], axis=1)
    assert abs(a - np.sqrt(np.mean(d ** 2))) < 1e-12 and abs(a - d.mean()) > 1e-3


def test_T5_rotation_noise():
    r = sd.rng()
    axes = r.normal(size=(900, 3))
    axes /= np.linalg.norm(axes, axis=1, keepdims=True)
    E = TRJ.copy()
    E[:, :3, :3] = np.einsum("nij,njk->nik", TRJ[:, :3, :3], Rotation.from_rotvec(axes * np.radians(1.0)).as_matrix())
    assert pm.ate(E, TRJ, "se3")[0] <= 1e-9
    v = pm.rpe(E, TRJ, pairs1)["rot_rmse_deg"]
    assert abs(v - np.sqrt(2)) <= 0.05 * np.sqrt(2)


def test_T6_time_offset():
    _, S, _ = sd.figure8()
    tt = T_ + 0.1
    w = 2 * np.pi / 30.0
    p = np.stack([2 * np.sin(w * tt), 1.4 + 0.05 * np.sin(3 * w * tt), 1.5 * np.sin(2 * w * tt)], 1)
    S[:, :3, 3] = p
    assert abs(pm.ate(S, TRJ, "se3")[0] - 0.0534) <= 0.05 * 0.0534


def test_T6b_ms_vs_s_association_fails():
    with pytest.raises(pm.AssociationError):
        pm.associate_by_time(T_ * 1000.0, T_, tol=1 / 60)
    ok = pm.associate_by_time(T_ + 0.005, T_, tol=1 / 60)
    assert len(ok) == 900


def _quat_bug(T):
    q = Rotation.from_matrix(T[:, :3, :3]).as_quat()  # xyzw
    out = T.copy()
    out[:, :3, :3] = Rotation.from_quat(q[:, [3, 0, 1, 2]]).as_matrix()
    return out


def test_T7_quaternion_order_detected():
    B = _quat_bug(TRJ)
    assert pm.ate(B, TRJ, "se3")[0] <= 1e-9  # ATE cannot see it
    assert abs(pm.rpe(B, TRJ, pairs1)["rot_rmse_deg"] - 0.4675) < 0.01
    r1s = pm.rpe(B, TRJ, pairs30)["rot_rmse_deg"]
    are, _ = pm.are(B, TRJ)
    assert abs(r1s - 12.736) < 0.05 and abs(are - 12.984) < 0.05
    m = pm.pose_metrics(B, TRJ, T_)
    assert m["rpe_1s"]["rot_rmse_deg"] > 5 and m["are_deg"] > 5
    assert any(f.startswith("ARE_ALARM") for f in m["flags"])


def test_T7b_yaw_only_cannot_detect():
    _, Y, _ = sd.figure8(tilt=False)
    B = _quat_bug(Y)
    assert pm.are(B, Y)[0] < 1e-3 and pm.rpe(B, Y, pairs30)["rot_rmse_deg"] < 1e-3


def test_T7c_quaternion_sign():
    q = np.array([cv.matrix_to_quat_xyzw(R) for R in TRJ[:, :3, :3]])
    q[1::2] *= -1
    E = pm.poses_from_arrays(TRJ[:, :3, 3], q)
    m0 = pm.pose_metrics(TRJ, TRJ, T_)
    m1 = pm.pose_metrics(E, TRJ, T_)
    for k in ("ate_sim3", "are_deg"):
        assert abs(m1[k] - m0[k]) <= 1e-6
    assert abs(m1["rpe_1f"]["rot_rmse_deg"] - m0["rpe_1f"]["rot_rmse_deg"]) <= 1e-6


def test_T8_w2c_instead_of_c2w():
    W = np.linalg.inv(TRJ)
    assert abs(pm.ate(W, TRJ, "se3")[0] - 0.911) < 0.01
    assert abs(pm.ate(W, TRJ, "sim3")[0] - 0.875) < 0.01
    assert pm.ate(W, TRJ, "sim3")[0] > 0.3


def test_T9_camera_axis_flip():
    F = cv.gl_c2w_to_cv_c2w  # right-multiplies diag(1, -1, -1)
    B = np.stack([F(T) for T in TRJ])
    assert pm.ate(B, TRJ, "se3")[0] <= 1e-9
    assert abs(pm.rpe(B, TRJ, pairs1)["rot_rmse_deg"] - 1.715) < 0.01
    are, _ = pm.are(B, TRJ)
    assert abs(are - 88.53) < 0.05 and are > 5


def test_non_rigid_rejected():
    B = TRJ.copy()
    B[0, :3, :3] = np.diag([1, 1, -1.0])  # reflection
    with pytest.raises(pm.PoseInputError):
        pm.pose_metrics(B, TRJ, T_)


def test_degenerate_baseline_flag():
    E = TRJ.copy()
    E[:, :3, 3] = E[0, :3, 3] + 1e-4 * np.random.default_rng(0).normal(size=(900, 3))
    R = E.copy()
    m = pm.pose_metrics(E, R, T_, min_spread=0.5)
    assert m["degenerate"] and any("DEGENERATE" in f for f in m["flags"])
