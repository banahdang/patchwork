"""L-002: resident worker, warm start, per-call synthetic worlds, late-frame policy, real-data metrics, wrapper switch."""

import json
import os
import sys

import numpy as np
import pytest

from live.controls import settings
from live.run import run
from live.window import WindowCaller, plan_windows


def _run(synth, out, **kw):
    kw.setdefault("window", 6)
    kw.setdefault("stride", 3)
    kw.setdefault("page", False)
    return run(synth["session"], "SYN-PTS", out, truth=synth["truth"], **kw)


# ------------------------------------------------------------------ resident worker
def test_resident_same_digest_and_timings(synth, tmp_path):
    w = _run(synth, tmp_path / "w", batch=False, drop=0.1, seed=3)["result"]
    r = _run(synth, tmp_path / "r", runner="resident", drop=0.1, seed=3)["result"]
    assert r["determinism"]["digest"] == w["determinism"]["digest"]  # same frame points, same map
    assert r["failures"] == 0 and r["method"]["runner"] == "resident"
    rs = r["resident"]
    for k in ("spawn_wall_s", "load_s", "import_s", "warmup_s", "first_call_infer_s", "later_infer_median_s"):
        assert isinstance(rs[k], float) and rs[k] >= 0, k
    assert rs["restarts"] == 0 and os.path.realpath(rs["python"]) == os.path.realpath(sys.executable)
    # the model load is before the stream: no call carries it
    assert all(x["timing_s"]["load"] == 0.0 for x in r["windows"])
    assert all("worker" in x and x["worker"]["call_index"] == i + 1 for i, x in enumerate(r["windows"]))
    log = tmp_path / "r" / "_work" / "resident_worker.log"
    assert log.is_file() and "live.resident" in log.read_text()
    m = r["metrics"]
    assert m["timing"]["first_map_s"] > 0 and m["timing"]["infer_per_window_s"]["median"] > 0
    assert m["trajectory"]["live"]["are_deg"] >= 0 and m["map_agreement"]["filtered"]["live_within_5pct"] > 50
    assert "no geometric ground truth" in m["limits"]


def test_resident_protocol_errors_and_restart(synth, tmp_path):
    from live.resident import ResidentWorker, WorkerError

    caller = WindowCaller("SYN-PTS", tmp_path / "work", truth=synth["truth"], runner="resident", device="cpu", frame_points_max=6000)
    try:
        st = caller.open(warmup_size=(240, 180))
        assert st["load_s"] >= 0 and st["warmup_s"] is not None
        rw = caller.resident
        assert rw.request({"op": "ping"}, 30)["ok"]
        assert rw.request({"op": "bogus"}, 30)["ok"] is False
        bad = rw.request({"op": "run", "id": 1, "input": str(tmp_path / "nope"), "out": str(tmp_path / "o")}, 30)
        assert bad["ok"] is False and bad["status"] == "CRASH" and "FileNotFoundError" in bad["error"]
        assert rw.alive  # one failed window does not kill the server
        from live.source import ReplaySource

        frames = list(ReplaySource(synth["session"]))[:4]
        caller.timeout_s = 1e-4  # no reply in time -> TIMEOUT, server killed
        r1 = caller.call(frames, 0)
        assert r1.status == "TIMEOUT" and not rw.alive
        caller.timeout_s = 60
        r2 = caller.call(frames, 1)  # restarted, the load is on this call
        assert r2.status == "OK" and caller.restarts == 1 and r2.timing["load"] > 0
        assert r2.points_source == "frame_points" and set(np.unique(r2.frame)) == {p.frame_id for p in frames}
    finally:
        caller.close()
    assert caller.resident.proc is None
    with pytest.raises(WorkerError) as e:
        ResidentWorker("NOPE", "cpu", sys.executable, caller.env(resident=True), tmp_path / "x.log", load_timeout_s=60).start()
    assert e.value.status == "CRASH" and "unknown method" in e.value.message


# ------------------------------------------------------------------ warm start
def test_plan_windows_warm_start():
    assert plan_windows(20, 8, 4) == [(0, 8), (4, 12), (8, 16), (12, 20)]
    assert plan_windows(20, 8, 4, first=3) == [(0, 3), (0, 7), (3, 11), (7, 15), (11, 19), (12, 20)]
    assert plan_windows(2, 8, 4, first=3) == [(0, 2)]
    with pytest.raises(ValueError):
        settings(window=6, stride=3, warm_start=1)
    with pytest.raises(ValueError):
        settings(window=6, stride=3, warm_start=7)


def test_warm_start_first_map_earlier(synth, tmp_path):
    a = _run(synth, tmp_path / "a", runner="inproc")["result"]
    b = _run(synth, tmp_path / "b", runner="inproc", warm_start=2)["result"]
    assert a["failures"] == b["failures"] == 0
    n = b["keyframes"]["n_keyframes"]
    assert [w["frame_ids"] for w in b["windows"]] == [b["keyframes"]["ids"][x:y] for x, y in plan_windows(n, 6, 3, first=2)]
    assert b["windows"][0]["n_frames"] == 2 and b["settings"]["window"]["warm_start"] == 2
    assert b["telemetry"]["first_map_s"]["virtual"] < a["telemetry"]["first_map_s"]["virtual"] - 0.5
    assert sorted(b["keyframes"]["ids"]) == sorted(int(f) for w in b["windows"] if w["status"] == "OK" for f in w["new_frames"])
    assert b["realtime_loss"]["ate_ratio_live_over_batch"] < 3.0  # SYN-PTS stand-in: windowing loss stays bounded


# ------------------------------------------------------------------ synthetic: a different world per call
def test_syn_world_per_call(synth, tmp_path, monkeypatch):
    from recon.eval.methods import make

    m = make("SYN-PTS", truth=synth["truth"])
    m.load("cpu")
    d1, d2 = tmp_path / "i1", tmp_path / "i2"
    for d, ids in ((d1, (0, 1, 2)), (d2, (3, 4, 5))):
        d.mkdir()
        for i in ids:
            (d / f"{i:06d}.jpg").symlink_to(synth["session"] / "rgb" / f"{i:06d}.jpg")
    monkeypatch.setenv("PW_SYN_WORLD", "fixed")
    s_fixed = {m.run(d).extra["world_sim3"]["s"] for d in (d1, d2)}
    monkeypatch.setenv("PW_SYN_WORLD", "per_call")
    s_per = [m.run(d).extra["world_sim3"]["s"] for d in (d1, d2)]
    assert len(s_fixed) == 1 and s_per[0] != s_per[1] and s_per[0] == m.run(d1).extra["world_sim3"]["s"]  # deterministic
    monkeypatch.setenv("PW_SYN_WORLD", "nonsense")
    with pytest.raises(ValueError):
        m.run(d1)


def test_live_alignment_survives_per_call_worlds(synth, tmp_path, monkeypatch):
    a = _run(synth, tmp_path / "a", runner="inproc")["result"]
    monkeypatch.setenv("PW_SYN_WORLD", "per_call")
    b = _run(synth, tmp_path / "b", runner="resident")["result"]
    assert b["failures"] == 0 and b["determinism"]["digest"] != a["determinism"]["digest"]  # other worlds -> other map frame
    La, Lb = a["realtime_loss"], b["realtime_loss"]
    assert abs(Lb["ate_pct_live"] - La["ate_pct_live"]) < 0.05  # per-call Sim3 removed by the window alignment
    assert Lb["ate_ratio_live_over_batch"] < 3.0
    assert b["metrics"]["map_agreement"]["filtered"]["live_within_2pct"] > 80


# ------------------------------------------------------------------ late frames / keyframes
def test_late_policy_drop_vs_wait(synth, tmp_path):
    kw = dict(window=4, stride=1, sensitivity=0.95, runner="inproc", batch=False, spike_prob=0.15, spike_s=3.0, seed=1)
    w = _run(synth, tmp_path / "w", late_policy="wait", **kw)["result"]
    d = _run(synth, tmp_path / "d", late_policy="drop", late_frame_s=1.0, **kw)["result"]
    assert w["late"]["policy"] == "wait" and w["late"]["n_frames_dropped_late"] == w["late"]["n_keyframes_dropped"] == 0
    assert d["late"]["n_frames_dropped_late"] > 0  # spiked frames (3 s late) and the ones held behind them
    assert d["telemetry"]["latency_s"]["max"] < w["telemetry"]["latency_s"]["max"]
    dropped = set(d["late"]["dropped_keyframe_ids"])
    assert not dropped & set(d["keyframes"]["ids"])
    integ = [int(f) for x in d["windows"] if x["status"] == "OK" for f in x["new_frames"]]
    assert sorted(integ) == sorted(d["keyframes"]["ids"]) and len(integ) == len(set(integ))
    with pytest.raises(ValueError):
        settings(late_policy="later")


# ------------------------------------------------------------------ wrapper switch (recon/eval/methods/common.py, CR-1)
def test_wrapper_output_frame_points_equals_full(monkeypatch):
    from recon.eval.methods.base import Prepped
    from recon.eval.methods.common import output_from_pointmaps

    N, H, W = 3, 28, 42
    rng = np.random.default_rng(0)
    c2w = np.tile(np.eye(4), (N, 1, 1))
    c2w[:, 0, 3] = np.arange(N) * 0.1
    k = {"fx": 40.0, "fy": 40.0, "cx": W / 2, "cy": H / 2}
    u, v = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    z = 3 + rng.random((H, W))
    loc = np.stack([(u - W / 2) / 40 * z, -(v - H / 2) / 40 * z, -z], -1)
    pts = np.stack([loc + c2w[i, :3, 3] for i in range(N)])
    prepped = [Prepped(i, rng.random((H, W, 3)).astype(np.float32), 0.5, 0.5, 0, 0, (2 * W, 2 * H)) for i in range(N)]
    mask = rng.random((N, H, W)) > 0.2
    monkeypatch.setenv("PW_P2G_ALT", "none")
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "1500")
    full = output_from_pointmaps(prepped, pts, c2w, [k] * N, mask)
    full.finalize()
    monkeypatch.setenv("PW_WRAPPER_OUTPUT", "frame_points")
    fast = output_from_pointmaps(prepped, pts, c2w, [k] * N, mask)
    assert not fast.deferred and len(fast.gaussians) == 0 and "diagnostics" not in fast.extra
    for key in ("points", "colors", "frame", "radius", "stride"):
        assert np.array_equal(fast.frame_points[key], full.frame_points[key]), key
    assert fast.intrinsics == full.intrinsics and np.array_equal(fast.c2w, full.c2w)
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "0")
    with pytest.raises(ValueError):
        output_from_pointmaps(prepped, pts, c2w, [k] * N, mask)
    monkeypatch.setenv("PW_WRAPPER_OUTPUT", "dense")
    with pytest.raises(ValueError):
        output_from_pointmaps(prepped, pts, c2w, [k] * N, mask)


# ------------------------------------------------------------------ summary page
def test_compare_page(synth, tmp_path):
    from live.compare_page import main as cp

    _run(synth, tmp_path / "runs" / "main", runner="resident", warm_start=2, page=True)
    _run(synth, tmp_path / "runs" / "nowarm", runner="resident")
    assert cp(["--runs", str(tmp_path / "runs"), "--out", str(tmp_path / "runs"), "--order", "main,preview,nowarm"]) == 0
    page = (tmp_path / "runs" / "live_compare.html").read_text(encoding="utf-8")
    assert "href='main/timeline.html'" in page and "preview" in page  # missing run listed
    assert "http://" not in page and "https://" not in page and "<script" not in page and 'name=\'viewport\'' in page
    assert "예시(합성)" in page and "정확도가 아니다" in page
    csv = (tmp_path / "runs" / "live_summary.csv").read_text(encoding="utf-8").splitlines()
    assert len(csv) == 3 and csv[1].startswith(",main,")
    md = (tmp_path / "runs" / "live_summary.md").read_text(encoding="utf-8")
    assert "| main |" in md and "결과가 없는 실행" in md
    json.loads((tmp_path / "runs" / "main" / "live_run.json").read_text())
