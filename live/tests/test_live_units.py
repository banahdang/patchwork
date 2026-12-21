"""Source / fault injection, keyframes, controls monotonicity, memory cap, alignment."""

import time

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from live.controls import PRESETS, from_preset, settings
from live.keyframes import KeyframeSelector
from live.map import GlobalMap, agreement, align_window
from live.source import FramePacket, ReplaySource


# ---------------------------------------------------------------- source
def test_replay_order_and_faults(synth):
    s0 = ReplaySource(synth["session"])
    p = list(s0)
    assert len(p) == synth["n_frames"] and all(a.t <= b.t for a, b in zip(p, p[1:]))
    s1, s2 = ReplaySource(s0.session, drop=0.3, seed=5), ReplaySource(s0.session, drop=0.3, seed=5)
    assert [q.frame_id for q in s1] == [q.frame_id for q in s2]
    assert 0 < s1.describe()["n_dropped"] < synth["n_frames"] and list(s1)[0].frame_id == p[0].frame_id
    s3 = ReplaySource(s0.session, spike_prob=0.2, spike_s=1.5, seed=2)
    q = list(s3)
    arr = [x.arrival for x in q]
    assert arr == sorted(arr) and s3.describe()["n_spiked"] > 0 and max(x.arrival - x.t for x in q) >= 1.5 - 1e-9


def test_realtime_pacing(synth):
    src = ReplaySource(synth["session"], realtime=True, speed=40.0, max_frames=9)  # 2 s of capture at 40x = 50 ms
    t0 = time.monotonic()
    assert len(list(src)) == 9
    assert time.monotonic() - t0 >= 0.04


def test_spike_raises_latency(synth, tmp_path):
    from live.run import run

    kw = dict(truth=synth["truth"], window=6, stride=3, page=False, batch=False, runner="inproc")
    a = run(synth["session"], "SYN-PTS", tmp_path / "a", **kw)["result"]["telemetry"]
    b = run(synth["session"], "SYN-PTS", tmp_path / "b", spike_prob=0.3, spike_s=2.0, seed=1, **kw)["result"]["telemetry"]
    assert b["first_map_s"]["virtual"] > a["first_map_s"]["virtual"]


# ---------------------------------------------------------------- keyframes
def _pk(i, t, pos, yaw=0.0):
    T = np.eye(4)
    T[:3, :3] = Rotation.from_euler("y", yaw, degrees=True).as_matrix()
    T[:3, 3] = pos
    return FramePacket(i, t, None, t, T)


def test_keyframes_pose_path():
    cfg = settings(0.5).keyframes  # trans 0.275 m, rot 8.5 deg, min_dt 0.44 s, max_dt 2 s
    sel = KeyframeSelector(cfg)
    seq = [_pk(0, 0.0, [0, 0, 0]), _pk(1, 0.25, [1, 0, 0]),  # too soon
           _pk(2, 0.5, [0.05, 0, 0]),  # still
           _pk(3, 0.75, [0.5, 0, 0]),  # moved
           _pk(4, 1.25, [0.5, 0, 0], yaw=20),  # turned
           _pk(5, 3.5, [0.5, 0, 0], yaw=20)]  # max_dt
    assert [sel.decide(p).keep for p in seq] == [True, False, False, True, True, True]
    assert sel.summary()["reasons"]["pose_motion"] == 2


def test_keyframes_image_path_sensitivity(synth):
    src = ReplaySource(synth["session"])
    n = []
    for s in (0.1, 0.5, 0.9):
        sel = KeyframeSelector(settings(s).keyframes)
        n.append(sum(sel.decide(p).keep for p in src))
    assert n[0] <= n[1] <= n[2] and n[0] < n[2]


# ---------------------------------------------------------------- controls
def test_controls_mapping_and_presets():
    lo, hi = settings(0.0, 0.0), settings(1.0, 1.0)
    assert lo.map.conf_min > hi.map.conf_min and lo.map.consistency_tol_pct < hi.map.consistency_tol_pct
    assert lo.map.min_views >= hi.map.min_views and lo.keyframes.img_diff > hi.keyframes.img_diff
    assert lo.window.window < hi.window.window and lo.map.voxel_frac > hi.map.voxel_frac and lo.map.max_points < hi.map.max_points
    assert set(PRESETS) == {"preview", "balanced", "precise"}
    for name in PRESETS:
        d = from_preset(name).as_dict()
        assert d["preset"] == name and {"keyframes", "map", "window", "placeholders"} <= set(d)
        assert all(v["applied"] is False for v in d["placeholders"].values())
    with pytest.raises(ValueError):
        settings(1.2)
    with pytest.raises(ValueError):
        settings(0.5, window=4, stride=4)


def test_sensitivity_monotone_points(synth, tmp_path):
    """Sensitivity up -> exported (passing) points up: full pipeline (fixed degree / window) and display filter alone."""
    from live.run import run

    n, states = [], []
    for s in (0.1, 0.5, 0.9):
        r = run(synth["session"], "SYN-PTS", tmp_path / f"s{s}", truth=synth["truth"], preset="custom", sensitivity=s, degree=0.3,
                window=6, stride=3, page=False, batch=False, runner="inproc")
        n.append(r["result"]["map"]["n_exported"])
        states.append(r["state"])
    assert n[0] <= n[1] <= n[2] and n[0] < n[2]
    gm = states[1].gmap
    m = [len(gm.export(settings(s).map.conf_min, settings(s).map.min_views)["points"]) for s in np.linspace(0, 1, 6)]
    assert m == sorted(m) and m[0] < m[-1]


# ---------------------------------------------------------------- map
def _cloud(n=6000, seed=0):
    r = np.random.default_rng(seed)
    return r.uniform(-5, 5, (n, 3)), r.integers(0, 255, (n, 3)).astype(np.uint8), np.repeat(np.arange(3), n // 3)


@pytest.mark.parametrize("policy", ["coarsen", "evict_low_conf"])
def test_memory_cap(policy):
    P, C, F = _cloud()
    gm = GlobalMap(0.05, 1500, policy)
    for u in range(3):
        info = gm.integrate(P + u * 0.01, C, F + 3 * u, np.full(len(P), 0.5), u)
        assert len(gm) <= 1500
    assert gm.events and gm.events[0].detail["after"] <= 1500
    if policy == "coarsen":
        assert gm.voxel > 0.05
    assert gm.peak_bytes >= gm.nbytes


def test_views_counted_once_per_frame():
    P = np.zeros((10, 3)) + 0.01
    gm = GlobalMap(1.0, 100)
    gm.integrate(P, np.zeros((10, 3), np.uint8), np.array([0] * 5 + [1] * 5), np.ones(10), 0)
    gm.integrate(P, np.zeros((10, 3), np.uint8), np.array([2] * 10), np.ones(10), 1)
    assert len(gm) == 1 and gm.n_views[0] == 3 and gm.n_pts[0] == 20 and gm.birth[0] == 0
    gm.integrate(P[:2], np.zeros((2, 3), np.uint8), np.array([3, 3]), np.zeros(2), 2)  # rejected by agreement
    assert gm.n_views[0] == 3


def test_agreement_rejects_outliers():
    r = np.random.default_rng(1)
    surf = np.c_[r.uniform(-1, 1, (2000, 2)), np.full(2000, 5.0)]
    P = np.concatenate([surf, surf + r.normal(0, 0.002, surf.shape), np.array([[0, 0, 3.0]])])
    F = np.r_[np.zeros(2000, int), np.ones(2000, int), [0]]
    cams = {0: np.eye(4), 1: np.eye(4)}
    s = agreement(P, F, cams, tol_pct=1.0)
    assert s[:-1].mean() > 0.95 and s[-1] == 0


def test_align_window_recovers_sim3():
    r = np.random.default_rng(2)
    glob = {}
    for i in range(5):
        T = np.eye(4)
        T[:3, :3] = Rotation.from_rotvec(r.normal(0, 0.2, 3)).as_matrix()
        T[:3, 3] = [i * 0.3, 0.1 * i ** 2, 0]
        glob[i] = T
    R = Rotation.from_euler("zyx", [30, -20, 10], degrees=True).as_matrix()
    s, t = 2.5, np.array([1.0, -2, 3])
    win = {}
    for i, T in glob.items():  # window = inverse similarity of the global frame
        W = np.eye(4)
        W[:3, :3] = R.T @ T[:3, :3]
        W[:3, 3] = R.T @ (T[:3, 3] - t) / s
        win[i] = W
    rg = {i: 10.0 for i in glob}
    rw = {i: 10.0 / s for i in glob}
    for mode in ("centres", "centres+depth"):
        a, info = align_window(win, glob, mode=mode, win_range=rw, glob_range=rg)
        assert info["mode"] == mode and abs(a.s - s) < 1e-6 and np.allclose(a.R, R, atol=1e-6) and info["rmse_centres"] < 1e-6
