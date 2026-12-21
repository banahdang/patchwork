"""L-003: ATE definition = harness, loss diagnosis, point alignment, non-rigid synthetic windows, input resolution, keep-up
rule, map tail metrics, settings grid, resident clean-up."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from live.controls import from_preset, settings
from live.evaluate import keep_up_state, map_agreement, trajectory_metrics
from live.map import GlobalMap, agreement, align_window, grid_by_frame
from live.run import run

REPO = Path(__file__).resolve().parents[2]


def _run(synth, out, **kw):
    kw = {"window": 6, "stride": 3, "page": False, "runner": "inproc", **kw}
    return run(synth["session"], "SYN-PTS", out, truth=synth["truth"], **kw)


# ------------------------------------------------------------------ A: one definition of ATE %
def _poses(p):
    T = np.tile(np.eye(4), (len(p), 1, 1))
    T[:, :3, 3] = p
    return T


def test_ate_is_the_harness_definition():
    from recon.eval.metrics.pose import path_length, pose_metrics, spread

    t = np.linspace(0, 1, 54)
    ref = _poses(np.c_[20 * t, 3 * np.sin(6 * t), 0 * t])
    est = ref.copy()
    est[:, :3, 3] += np.random.default_rng(0).normal(0, 0.05, (54, 3))
    m = trajectory_metrics(dict(enumerate(est)), dict(enumerate(ref)))
    h = pose_metrics(est, ref)
    assert m["ate_pct"] == h["ate_pct"] and m["are_deg"] == h["are_deg"]
    # the L-002 number = the same error over the spread; the conversion factor is path length / spread
    assert m["ate_spread_pct"] == pytest.approx(100 * h["ate_sim3"] / spread(ref[:, :3, 3]))
    assert m["ate_spread_pct"] / m["ate_pct"] == pytest.approx(path_length(ref[:, :3, 3]) / spread(ref[:, :3, 3])) == m["path_over_spread"]


def test_harness_equivalent_call_equals_harness_run(synth, tmp_path):
    """The live path (resident-style wrapper output, live metrics) and recon.eval on the same input frames: same numbers."""
    r = _run(synth, tmp_path / "l", diag=True, input_long_side=0)["result"]
    he = r["diagnosis"]["harness_equivalent"]
    from recon.eval import splits
    from recon.eval.methods import make
    from recon.eval.metrics.pose import pose_metrics
    from recon.eval.session import load_session

    s = load_session(synth["session"])
    sp = splits.make_split(s.frame_ids, s.t, s.manual, 30)
    d = tmp_path / "in"
    d.mkdir()
    for f in sp.input_ids:
        (d / f"{f:06d}.jpg").symlink_to(s.rgb[f])
    m = make("SYN-PTS", truth=synth["truth"])
    m.load("cpu")
    mo = m.run(d)  # PW_WRAPPER_OUTPUT unset = the P0 path
    ref = next(iter([v for k, v in s.sfm.items() if k.startswith("sfm_")])).pose_of()
    h = pose_metrics(mo.c2w, np.stack([ref[f] for f in mo.frame_ids]))
    assert he["n_input"] == len(sp.input_ids) and he["trajectory"]["ate_pct"] == pytest.approx(h["ate_pct"], rel=1e-12)


# ------------------------------------------------------------------ B: diagnosis
def test_diagnosis_split_and_replay(synth, tmp_path):
    a = _run(synth, tmp_path / "a", diag=True, warm_start=3)
    r, d = a["result"], a["result"]["diagnosis"]
    plain = _run(synth, tmp_path / "b", batch=False, warm_start=3)["result"]
    assert r["determinism"]["digest"] == plain["determinism"]["digest"]  # evaluation only: the live result is untouched
    live = r["metrics"]["trajectory"]["live"]["ate_pct"]
    rep = d["align_replay"]
    assert rep["centres+depth"]["is_run_mode"] and rep["centres+depth"]["ate_pct"] == pytest.approx(live, rel=1e-6)
    assert d["oracle"]["ate_pct"] < live < rep["centres"]["ate_pct"]
    ls = d["loss_split"]
    assert ls["chain_alignment_pp"] + ls["small_window_pp"] == pytest.approx(ls["total_pp"])
    assert len(d["windows"]) == len(r["windows"]) and all(w["own_ate_pct_session_path"] > 0 for w in d["windows"])
    assert all(abs(w["scale_ratio_to_prev"] - 1) < 0.2 for w in d["windows"][1:])
    wp = json.loads((tmp_path / "a" / "window_poses.json").read_text())
    assert [w["ids"] for w in wp["windows"]] == [w["frame_ids"] for w in r["windows"]] and wp["reference"]


def _pair(seed=0, n=5, tilt=0.0):
    """A window and the map: same frames, same pixels, the map = Sim3 of the window."""
    r = np.random.default_rng(seed)
    win = _poses(np.c_[0.3 * np.arange(n), 0.02 * np.arange(n) ** 2, np.zeros(n)])
    G = {"points": [], "frame": [], "pix": [], "conf": []}
    for f in range(n):
        pix = np.sort(r.choice(5000, 400, replace=False))
        G["points"].append(win[f, :3, 3] + np.c_[(pix % 100) / 25 - 2, (pix // 100) / 25 - 1, -5 - (pix % 7) / 3])
        G["frame"].append(np.full(400, f))
        G["pix"].append(pix)
        G["conf"].append(np.ones(400))
    G = {k: np.concatenate(v) for k, v in G.items()}
    R, s, t = Rotation.from_euler("zyx", [30, -20, 10], degrees=True).as_matrix(), 2.5, np.array([1.0, -2, 3])
    glob = win.copy()
    glob[:, :3, :3] = R @ win[:, :3, :3]
    glob[:, :3, 3] = s * win[:, :3, 3] @ R.T + t
    H = {**G, "points": s * G["points"] @ R.T + t}
    return dict(enumerate(win)), dict(enumerate(glob)), G, H, (s, R, t)


def test_points_alignment_exact_and_robust():
    win, glob, G, H, (s, R, t) = _pair()
    H["points"] = H["points"].copy()
    bad = np.random.default_rng(1).choice(len(H["points"]), 200, replace=False)  # 10 % gross outliers
    H["points"][bad] += 5.0
    keep = np.random.default_rng(2).random(len(G["pix"])) > 0.3  # another mask in the other call: fewer common pixels
    G = {k: v[keep] for k, v in G.items()}
    a, info = align_window(win, glob, mode="points", win_grid=grid_by_frame(G, range(5)), glob_grid=grid_by_frame(H, range(5)))
    assert info["mode"] == "points" and abs(a.s - s) < 1e-6 and np.allclose(a.R, R, atol=1e-6) and np.allclose(a.t, t, atol=1e-5)
    assert info["points"]["n_pairs"] == keep.sum() and 0.85 < info["points"]["inlier_frac"] < 0.95
    b, info = align_window(win, glob, mode="points", win_grid={}, glob_grid={}, win_range={i: 1.0 for i in win}, glob_range={i: s for i in win})
    assert info["mode"] == "centres+depth" and "fallback" in info["points"] and abs(b.s - s) < 1e-9
    with pytest.raises(ValueError):
        align_window(win, glob, mode="icp")


def test_points_mode_runs_and_equals_its_replay(synth, tmp_path):
    r = _run(synth, tmp_path / "p", align="points", diag=True, runner="resident")["result"]
    assert r["failures"] == 0 and all(w["alignment"]["mode"] == "points" for w in r["windows"][1:])
    rep = r["diagnosis"]["align_replay"]
    assert rep["points"]["ate_pct"] == pytest.approx(r["metrics"]["trajectory"]["live"]["ate_pct"], rel=1e-6)
    assert rep["points"]["points"]["fallbacks"] == 0
    w = _run(synth, tmp_path / "w", align="points", runner="worker", batch=False)["result"]
    assert w["determinism"]["digest"] == r["determinism"]["digest"]


def test_syn_warp_separates_alignment_rules(synth, tmp_path, monkeypatch):
    base = _run(synth, tmp_path / "0", diag=True)["result"]
    monkeypatch.setenv("PW_SYN_WARP", "0,0.10")
    r = _run(synth, tmp_path / "t", diag=True)["result"]
    a, b = base["diagnosis"]["align_replay"], r["diagnosis"]["align_replay"]
    assert b["centres"]["ate_pct"] == pytest.approx(a["centres"]["ate_pct"], rel=1e-6)  # poses are not warped
    assert b["points"]["ate_pct"] > 1.5 * a["points"]["ate_pct"]  # a depth tilt turns the point-based Sim3
    assert abs(b["points"]["ate_pct"] - b["centres+depth"]["ate_pct"]) > 5 * abs(a["points"]["ate_pct"] - a["centres+depth"]["ate_pct"])
    monkeypatch.setenv("PW_SYN_WARP", "x")
    from recon.eval.methods.synthetic import warp_sd

    with pytest.raises(ValueError):
        warp_sd()


# ------------------------------------------------------------------ C: resolution, keep-up rule, grid
def test_input_long_side(tmp_path, monkeypatch):
    from recon.eval.methods.base import input_long_side

    assert [from_preset(p).window.input_long_side for p in ("preview", "balanced", "precise")] == [0, 0, 0]  # L-004: wrapper default
    assert {settings(degree=d).window.input_long_side for d in np.linspace(0, 1, 11)} == {504, 518}
    assert settings(input_long_side=0).window.input_long_side == 0
    with pytest.raises(ValueError):
        settings(input_long_side=400)
    monkeypatch.delenv("PW_INPUT_LONG_SIDE", raising=False)
    assert input_long_side(518) == 518
    monkeypatch.setenv("PW_INPUT_LONG_SIDE", "0")
    assert input_long_side(504) == 504
    monkeypatch.setenv("PW_INPUT_LONG_SIDE", "420")
    assert input_long_side(518) == 420
    monkeypatch.setenv("PW_INPUT_LONG_SIDE", "421")
    with pytest.raises(ValueError):
        input_long_side(518)


def test_mapanything_wrapper_takes_the_resolution(tmp_path, monkeypatch):
    """The FF-MA wrapper with a fake model package: size handed to preprocess_inputs, model_hw, lattice points, confidence."""
    import types

    from PIL import Image

    seen, rng = {}, np.random.default_rng(0)

    def preprocess_inputs(views, resize_mode, size):
        seen["size"] = size
        return views

    mod = types.ModuleType("mapanything.utils.image")
    mod.preprocess_inputs = preprocess_inputs
    for n, m in (("mapanything", types.ModuleType("mapanything")), ("mapanything.utils", types.ModuleType("mapanything.utils")), ("mapanything.utils.image", mod)):
        monkeypatch.setitem(sys.modules, n, m)

    class Fake:
        def infer(self, views, **kw):
            out = []
            for v in views:
                h, w = v["img"].shape[:2]
                u, y = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
                P = np.stack([(u - w / 2) / w * 4, (y - h / 2) / w * 4, np.full((h, w), 4.0)], -1)
                K = np.array([[float(w), 0, w / 2], [0, float(w), h / 2], [0, 0, 1]])
                out.append({"pts3d": P[None], "camera_poses": np.eye(4)[None], "intrinsics": K[None], "mask": np.ones((1, h, w, 1)),
                            "conf": rng.random((1, h, w))})
            return out

    from recon.eval.methods.mapanything import MapAnythingMethod

    for i in range(2):
        Image.new("RGB", (960, 540), (90, 120, 40)).save(tmp_path / f"{i:06d}.jpg")
    m = MapAnythingMethod()
    m.torch, m.model, m.device = types.SimpleNamespace(from_numpy=lambda a: a), Fake(), "cpu"  # arrays stand in for tensors
    for k, v in {"PW_WRAPPER_OUTPUT": "frame_points", "PW_FRAME_POINTS_MAX": "2000", "PW_P2G_ALT": "none"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PW_INPUT_LONG_SIDE", raising=False)
    out = m.run(tmp_path)
    assert seen["size"] == (518, 294) and out.extra["model_hw"] == [294, 518] and "grid_points" not in out.frame_points
    monkeypatch.setenv("PW_INPUT_LONG_SIDE", "420")
    monkeypatch.setenv("PW_FRAME_GRID_MAX", "1200")
    out = m.run(tmp_path)
    assert seen["size"] == (420, 238) and out.extra["model_hw"] == [238, 420]
    fp = out.frame_points
    assert 600 < (fp["grid_frame"] == 0).sum() <= 1200 and len(np.unique(fp["grid_conf"])) > 100
    assert np.array_equal(fp["grid_pix"][fp["grid_frame"] == 0], fp["grid_pix"][fp["grid_frame"] == 1])


def test_keep_up_rule():
    assert keep_up_state(0.7, 0.0, 2.5)[0] == "yes" and keep_up_state(0.7, 3.0, 2.5)[0] == "marginal"
    assert keep_up_state(0.98, 0.0, 2.5)[0] == keep_up_state(0.9, 0.0, 2.5)[0] == keep_up_state(1.0, 0.0, 2.5)[0] == "marginal"
    assert keep_up_state(1.01, 0.0, 2.5)[0] == "behind" and keep_up_state(None, None, None)[0] is None


def test_agreement_only_new_frames_same_scores():
    r = np.random.default_rng(3)
    P, F = r.uniform(-1, 1, (3000, 3)), np.repeat(np.arange(6), 500)
    c = {i: _poses(np.array([[0.1 * i, 0, 5.0]]))[0] for i in range(6)}
    full, part = agreement(P, F, c, 2.0, 5), agreement(P, F, c, 2.0, 5, only=[4, 5])
    assert np.array_equal(full[F >= 4], part[F >= 4]) and (part[F < 4] == 1).all()


def test_map_tail_sees_partial_shift():
    from live.pipeline import LiveState

    r = np.random.default_rng(0)
    P = np.c_[r.uniform(-10, 10, (40000, 2)), np.zeros(40000)]
    P[:, 2] = 0.5 * np.sin(P[:, 0])
    C, F, S = np.zeros((len(P), 3), np.uint8), np.zeros(len(P), int), np.ones(len(P))
    cams = dict(enumerate(_poses(r.uniform(-3, 3, (6, 3)) + [0, 0, 8.0])))
    st = []
    for shift in (0.0, 0.8):
        s = LiveState(settings())
        s.gmap, s.scene_scale, s.glob_c2w = GlobalMap(0.08, 10 ** 6), 8.0, cams
        Q = P.copy()
        Q[P[:, 0] > 7, 2] += shift  # 15 % of the map moved by 10 % of the scene size
        s.gmap.integrate(Q, C, F, S, 0)
        st.append(s)
    a, b = map_agreement(st[0], st[0])["all"], map_agreement(st[1], st[0])["all"]
    assert abs(b["live_to_batch_median_pct"] - a["live_to_batch_median_pct"]) < 0.5  # the median does not see it
    assert b["live_to_batch_p90_pct"] > a["live_to_batch_p90_pct"] + 3


def test_grid_one_load_many_points(synth, tmp_path):
    p = subprocess.run([sys.executable, "-m", "live.grid", "--session", str(synth["session"]), "--truth", str(synth["truth"]), "--method", "SYN-PTS",
                        "--out", str(tmp_path / "g"), "--points", "6:3:0,6:3:420,4:9:420"], cwd=REPO, capture_output=True, text=True, timeout=300)
    assert p.returncode == 3, p.stderr[-2000:]  # the last point is invalid (stride >= window): reported, the others kept
    g = json.loads((tmp_path / "g" / "grid.json").read_text())
    assert [("error" in r) for r in g["rows"]] == [False, False, True]
    assert g["rows"][1]["model_hw"] == [73, 97] and g["rows"][0]["ate_live_pct"] > 0 and g["rows"][0]["budget_ratio"] > 0
    assert (tmp_path / "g" / "_work" / "resident_worker.log").read_text().count("=== start") == 1
    assert not list((tmp_path / "g").rglob("*.html")) and not list((tmp_path / "g").rglob("*.npz"))
    one = _run(synth, tmp_path / "one", input_long_side=0, warm_start=3, preset="preview")["result"]
    same = json.loads((tmp_path / "g" / "n6_s3_r0" / "live_run.json").read_text())
    assert same["determinism"]["digest"] == one["determinism"]["digest"]


def test_scene_page_survives_broken_scene_json(tmp_path):
    from live.compare_page import collect_scenes

    for s, text in (("s1", ""), ("s2", '{"label": "실내 Temples (s2)", "n": 0, "runs": ["main"]}')):
        (tmp_path / s).mkdir()
        (tmp_path / s / "scene.json").write_text(text, encoding="utf-8")
    sc = collect_scenes(tmp_path, ["main", "alignpts"])
    assert [(x["scene"], x["label"], x["missing"]) for x in sc] == [("s2", "실내 Temples (s2)", ["main"]), ("s1", "s1", ["main", "alignpts"])]


# ------------------------------------------------------------------ D: resident clean-up
def test_resident_without_hello_is_stopped(tmp_path):
    from live.resident import ResidentWorker, WorkerError

    fake = tmp_path / "py"
    fake.write_text('#!/bin/sh\necho \'{"event": "surprise"}\'\nexec sleep 600\n')
    fake.chmod(0o755)
    w = ResidentWorker("SYN-PTS", "cpu", str(fake), {"PATH": "/usr/bin:/bin"}, tmp_path / "w" / "resident_worker.log")
    with pytest.raises(WorkerError) as e:
        w.start()
    assert "no hello" in e.value.message and w.proc is None and not w.pid_path.exists()


def test_timeline_is_small(synth, tmp_path):
    from live.timeline_page import MAX_BYTES, build_page

    r = _run(synth, tmp_path / "t", page=True)
    assert MAX_BYTES == 2 ** 20 and (tmp_path / "t" / "timeline.html").stat().st_size <= MAX_BYTES
    p = build_page(r["result"], r["state"], tmp_path / "big.html", total_points=2_000_000)
    assert p.stat().st_size <= MAX_BYTES
