"""L-004: presets at the measured settings, alignment rules pose / auto, alignment replay on recorded poses, T2 refinement (stub)."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from live.controls import from_preset
from live.map import align_window
from live.run import run
from live.tests.test_gpu_stage import STUBS, SYN_HASH, SYN_HASH2, _entry, _state, _steps

REPO = Path(__file__).resolve().parents[2]


def test_presets_windows_and_overrides():
    w = lambda *a, **k: (lambda s: (s.window, s.stride, s.input_long_side))(from_preset(*a, **k).window)  # noqa: E731
    assert [w(p) for p in ("preview", "balanced", "precise")] == [(10, 2, 0), (15, 7, 0), (20, 9, 0)]  # preview: 10/5 until L-008 r2
    assert w("balanced", window=8, stride=4) == (8, 4, 0) and w("balanced", window=8) == (8, 4, 0)
    assert w("balanced", degree=0.5)[:2] == (10, 5) and w("balanced", sensitivity=0.5)[:2] == (15, 7)
    assert w("preview", input_long_side=420)[2] == 420
    # balanced keeps the keyframe spacing it was measured at: frames 0.5 s apart -> every second frame at most
    assert 0.5 < from_preset("balanced").keyframes.min_dt_s < 1.0 and from_preset("preview").keyframes.min_dt_s < 0.5


def _overlap(noise_c=0.0, noise_d=0.0, seed=0, n=5):
    r = np.random.default_rng(seed)
    win = np.tile(np.eye(4), (n, 1, 1))
    win[:, :3, 3] = np.c_[0.3 * np.arange(n), 0.05 * np.arange(n) ** 2, np.zeros(n)]
    R, s, t = Rotation.from_euler("zyx", [30, -20, 10], degrees=True).as_matrix(), 2.5, np.array([1.0, -2, 3])
    glob = win.copy()
    glob[:, :3, :3] = R
    glob[:, :3, 3] = s * (win[:, :3, 3] + r.normal(0, noise_c, (n, 3))) @ R.T + t
    return dict(enumerate(win)), dict(enumerate(glob)), {i: 4.0 for i in range(n)}, {i: 4.0 * s * np.exp(r.normal(0, noise_d)) for i in range(n)}, (s, R, t)


@pytest.mark.parametrize("mode", ["pose", "auto"])
def test_pose_rules_exact(mode):
    w, g, rw, rg, (s, R, t) = _overlap()
    a, info = align_window(w, g, mode=mode, win_range=rw, glob_range=rg)
    assert info["mode"] == mode and abs(a.s - s) < 1e-9 and np.allclose(a.R, R) and np.allclose(a.t, t)
    # no ranges: the centre scale; two shared frames: no error estimate -> the default rule's cue
    b, info = align_window(w, g, mode=mode)
    assert abs(b.s - s) < 1e-9 and info["scale_cues"]["picked"] == "centre"
    two = {i: g[i] for i in (0, 1)}
    _, info = align_window(w, two, mode="auto", win_range=rw, glob_range=rg)
    assert info["scale_cues"]["picked"] == "depth" and info["scale_cues"]["se_depth"] is None
    json.dumps(info)


def test_auto_takes_the_cue_with_the_smaller_error():
    for nc, nd, want in ((0.05, 0.001, "depth"), (0.0005, 0.10, "centre")):
        w, g, rw, rg, (s, _, _) = _overlap(nc, nd)
        a, info = align_window(w, g, mode="auto", win_range=rw, glob_range=rg)
        assert info["scale_cues"]["picked"] == want and abs(a.s / s - 1) < 0.02
        if want == "depth":  # then it IS the default rule
            b, _ = align_window(w, g, mode="centres+depth", win_range=rw, glob_range=rg)
            assert a.s == b.s and np.array_equal(a.t, b.t) and np.array_equal(a.R, b.R)


def test_replay_of_recorded_poses_equals_the_run(synth, tmp_path):
    r = run(synth["session"], "SYN-PTS", tmp_path / "r", truth=synth["truth"], window=6, stride=3, warm_start=3, runner="inproc", page=False,
            diag=True, align="auto", input_long_side=0)["result"]
    rep = r["diagnosis"]["align_replay"]
    live = r["metrics"]["trajectory"]["live"]["ate_pct"]
    assert rep["auto"]["is_run_mode"] and rep["auto"]["ate_pct"] == pytest.approx(live, rel=1e-6) and sum(rep["auto"]["scale_picked"].values()) == len(r["windows"]) - 1
    p = subprocess.run([sys.executable, "-m", "live.replay_align", str(tmp_path / "r" / "window_poses.json"), "--json", str(tmp_path / "x.json")],
                       cwd=REPO, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    x = next(iter(json.loads((tmp_path / "x.json").read_text()).values()))
    for m in ("centres", "centres+depth", "pose", "auto"):  # poses are stored with 7 decimals
        assert x[m]["ate_pct"] == pytest.approx(rep[m]["ate_pct"], rel=1e-3)
    assert {"auto target_mean", "auto joint", "ref_scale", "oracle"} <= set(x) and "points" not in x


def test_t2_inputs_and_stub_refinement(synth, tmp_path):
    from live.refine import pick_backend, refine_run
    from recon.eval.methods.gsplat_train import GsplatTrainer

    kw = dict(truth=synth["truth"], window=6, stride=3, warm_start=3, runner="inproc", page=False)
    a = run(synth["session"], "SYN-PTS", tmp_path / "t", t2=True, **kw)
    r, st = a["result"], a["state"]
    held = r["session"]["held_out_frames"]
    assert held and not set(held) & set(r["keyframes"]["ids"]) and r["session"]["n_dropped"] == 0
    # the kept points are the points of the map: merging them again gives the same number of integrated points
    assert sum(len(k["points"]) for k in st.kept) == sum(w["n_integrated"] for w in r["windows"]) == r["t2_input"]["sources"]["live"]["n_points"]
    # the real trainer can start from the folder (init only, needs no GPU)
    g, c2w, ks = GsplatTrainer("X-REF", init_dir=tmp_path / "t" / "t2_input" / "live")._init(r["keyframes"]["ids"], "lowop")
    assert len(g) == r["t2_input"]["sources"]["live"]["n_points"] and np.allclose(c2w[0], st.glob_c2w[r["keyframes"]["ids"][0]])
    d = refine_run(tmp_path / "t", [20], "cpu", "auto", n_input_views=3, n_pictures=2)
    assert d["stub"] and [(x["source"], x["steps"]) for x in d["rows"]] == [("live", 0), ("offline", 0), ("live", 20), ("offline", 20)]
    assert all("error" not in x and x["placement"] == "OK" and x["heldout"]["n_frames"] == len(held) and x["input"]["n_frames"] == 3 for x in d["rows"])
    # a held-out camera that is placed wrongly would see something else: the point map must look like the photo
    assert d["rows"][0]["heldout"]["psnr_db"] > 14 and abs(d["rows"][0]["heldout"]["psnr_db"] - d["rows"][0]["input"]["psnr_db"]) < 3
    assert d["rows"][2]["t2_latency_s"] >= d["rows"][2]["optimise_s"] > 0 and (tmp_path / "t" / "t2_compare.png").is_file()
    with pytest.raises(RuntimeError):  # a GPU job without gsplat must fail, not report stub numbers
        pick_backend("auto", "cuda")
    with pytest.raises(ValueError):
        run(synth["session"], "SYN-PTS", tmp_path / "u", t2=True, batch=False, **kw)


def test_t2_row_failure_keeps_the_others(synth, tmp_path, monkeypatch):
    from live import refine

    run(synth["session"], "SYN-PTS", tmp_path / "t", t2=True, truth=synth["truth"], window=6, stride=3, runner="inproc", page=False)
    real = refine._Stub.run

    def boom(self, input_dir, config, timer=None):
        if "R30-" in config:
            raise RuntimeError("CUDA out of memory (test)")
        return real(self, input_dir, config, timer)

    monkeypatch.setattr(refine._Stub, "run", boom)
    assert refine.main(["--run", str(tmp_path / "t"), "--steps", "20,30", "--input-views", "2"]) == 3
    d = json.loads((tmp_path / "t" / "t2.json").read_text())
    assert [bool(x.get("error")) for x in d["rows"]] == [False, False, False, False, True, True] and d["picture"]["file"]


def test_gpu_stage_with_t2_on_cpu(tmp_path):
    """The L-004 plan: new run names, T2 after its stream run, a failing refinement stays soft."""
    stubs = STUBS + r'''
eval "real_$(declare -f s_live_refine)"
s_live_refine() { case "$1" in aaaaaaaa) echo "no gsplat"; return 1 ;; esac; real_s_live_refine "$@"; }
'''
    p = _entry(tmp_path, {"STAGE": "live", "SCENES": f"{SYN_HASH},{SYN_HASH2}", "LIVE_RUNS": "main,preview,prevauto,prevpose,t2,dense15",
                          "LIVE_RUNS_MORE": "t2,preview", "LIVE_GRID": "", "LIVE_T2_STEPS": "300,1000"}, stubs=stubs)
    assert p.returncode == 4, (p.stdout[-3000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert {k: v for k, v in st.items() if v != "ok"} == {"refine_aaaaaaaa": "FAIL(1)"} and st["live_aaaaaaaa_preview"] == "ok"
    assert _state(tmp_path)["state"] == "partial:refine_aaaaaaaa"
    live = tmp_path / "home" / "run" / "reports" / "live"
    s = {n: json.loads((live / "ffffffff" / n / "live_run.json").read_text())["settings"] for n in ("main", "preview", "prevauto", "prevpose", "t2", "dense15")}
    assert {n: (x["window"]["window"], x["window"]["stride"], x["map"]["align"], x["sensitivity"]) for n, x in s.items()} == {
        "main": (10, 2, "centres+depth", 0.5), "preview": (10, 2, "centres+depth", 0.5), "prevauto": (10, 2, "auto", 0.5),
        "prevpose": (10, 2, "pose", 0.5), "t2": (10, 2, "centres+depth", 0.5), "dense15": (15, 7, "centres+depth", 0.5)}
    t2 = json.loads((live / "ffffffff" / "t2" / "t2.json").read_text())
    assert [x["steps"] for x in t2["rows"]] == [0, 0, 300, 300, 1000, 1000] and t2["stub"]
    assert t2["rows"][2]["heldout"]["psnr_db"] > 12.5  # cameras and images belong together
    page = (live / "live_compare.html").read_text(encoding="utf-8")
    assert "T2: 스트림이 끝난 뒤" in page and "<b>스텁</b>" in page and "data:image/jpeg;base64," in page
    up = subprocess.run([sys.executable, "-m", "tools.open_data.hf_upload", "--run", str(tmp_path / "home" / "run"), "--repo", "x/y", "--tag", "t", "--dry",
                         "--staging", str(tmp_path / "up")], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert up.returncode == 0, up.stderr
    names = {q.relative_to(tmp_path / "up" / "reports" / "live" / "ffffffff" / "t2").as_posix() for q in (tmp_path / "up/reports/live/ffffffff/t2").rglob("*") if q.is_file()}
    assert {"t2.json", "t2_compare.png", "live_run.json"} <= names and not [n for n in names if n.endswith((".npz", ".ply", ".jpg")) and not n.endswith("cameras.npz")]
