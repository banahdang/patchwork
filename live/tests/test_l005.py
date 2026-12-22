"""L-005: default preset, T2 beside the stream (segments, scheduler, resident refiner, page), anchors, failed windows."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from live import anchors as anc
from live.controls import DEFAULT_PRESET, from_preset, settings
from live.refiner import RefineWorker
from live.run import parse_args, run
from live.schedule import SegmentScheduler, SegmentSettings
from live.telemetry import Telemetry
from live.tests.test_gpu_stage import SYN_HASH, SYN_HASH2, _entry, _state, _steps
from live.window import WindowCaller

REPO = Path(__file__).resolve().parents[2]


def _kw(synth, **kw):
    return {**dict(truth=synth["truth"], window=6, stride=3, warm_start=3, runner="inproc", page=False), **kw}


def test_preview_is_the_default(synth):
    assert DEFAULT_PRESET == "preview" == parse_args(["--session", "x", "--method", "y", "--out", "z"]).preset
    assert from_preset("default") == from_preset("fast") == from_preset("preview")


# ---------------------------------------------------------------- scheduler alone (seconds given, no process)
class _Fake:
    def __init__(self, pieces, fail=()):
        self.pieces, self.fail, self.n = pieces, fail, -1

    def begin(self, job):
        self.n, self.k = self.n + 1, 0

    def step(self):
        self.k += 1
        if self.n in self.fail:
            return {"done": True, "ok": False, "s": 0.1, "error": "CRASH: test"}
        return {"done": self.k == len(self.pieces), "ok": True, "s": self.pieces[self.k - 1], "step": self.k}


def _drive(pieces, t1=2.0, every=2.5, n=8, fail=(), **cfg):
    tel = Telemetry()
    tel.packet(0.0, 0.0)
    sc = SegmentScheduler(SegmentSettings(**{"keyframes": 10, "overlap": 2, "max_s": 0.0, **cfg}), tel, _Fake(pieces, fail), lambda s: None, lambda s: {}, True)
    arr = {f: 0.5 * f for f in range(5 * n)}
    for i in range(n):
        trig = every * (i + 1)
        sc.advance(trig)
        tel.kf_wall_pending = 0.0
        tel.update(i, trig, {"infer": t1}, 0, 0, 0)
        sc.on_update(list(range(5 * i, 5 * i + 5)), i, arr)
    sc.finish(n - 1, arr)
    return sc, sc.report(every * n), tel


def test_t1_goes_first_and_waits_for_at_most_one_piece():
    sc, r, tel = _drive([0.4] * 10)
    assert [len(s["new_ids"]) for s in r["segments"]] == [10] * 4 and r["segments"][1]["overlap_ids"] == [8, 9]
    d = [u["t2_delay_s"] for u in tel.updates]
    assert 0 < max(d) <= 0.4 + 1e-9 and all(u["latency_without_t2_s"] == pytest.approx(2.0) for u in tel.updates)
    # one lane: nothing overlaps
    busy = sorted([(a, b) for a, b, _ in r["lane"]["t1"] + r["lane"]["t2"]])
    assert all(b0 <= a1 + 2e-3 for (_, b0), (a1, _) in zip(busy, busy[1:]))
    assert all(s["work_s"] == pytest.approx(4.0) and s["t2_latency_s"] >= 4.0 - 1e-9 for s in r["segments"])
    # the same work in one piece holds T1 back for much longer
    _, r1, _ = _drive([4.0])
    assert r1["t1_delay"]["max_s"] > 3 * r["t1_delay"]["max_s"]
    assert r["load"]["asked_t1"] == pytest.approx(0.8) and r["load"]["asked_t2"] == pytest.approx(0.8)


def test_segment_rules_and_failures():
    sc, r, _ = _drive([1.0], keyframes=30, max_s=6.0)  # 15 keyframes span 7 s
    assert [len(s["new_ids"]) for s in r["segments"]] == [15, 15, 10]
    sc, r, _ = _drive([1.0], fail=(1,))
    assert [bool(s["error"]) for s in r["segments"]] == [False, True, False, False] and r["segments"][1]["ready_v"] is None
    sc, r, _ = _drive([1.0], n=1, keyframes=30, overlap=0)
    assert len(r["segments"]) == 1
    for bad in ({"keyframes": 2}, {"overlap": 20}, {"steps": 0}, {"chunk": -1}):
        with pytest.raises(ValueError):
            SegmentSettings(**bad)


# ---------------------------------------------------------------- the whole path with the stub refiner
SEG = SegmentSettings(keyframes=6, overlap=2, steps=100, max_s=0.0)


@pytest.fixture(scope="module")
def seg_runs(synth, tmp_path_factory):
    d = tmp_path_factory.mktemp("seg")
    kw = _kw(synth, segments=SEG, t1_model_s=0.9, t2_model="0.2,6,0.1")
    return d, run(synth["session"], "SYN-PTS", d / "a", **{**kw, "page": True}, export_gaussians=True), run(synth["session"], "SYN-PTS", d / "b", **kw)


def test_segments_beside_the_stream(synth, seg_runs):
    d, a, b = seg_runs
    r, t = a["result"], a["result"]["t2_segments"]
    held = r["session"]["held_out_frames"]
    ids = [f for s in t["segments"] for f in s["new_ids"]]
    assert sorted(ids) == r["keyframes"]["ids"] and not set(held) & set(ids) and len(t["segments"]) >= 2
    assert all(s["error"] is None and s["work_s"] == pytest.approx(0.9) and s["n_pieces"] == 5 for s in t["segments"])
    # modelled seconds on both sides -> the schedule itself is reproducible; the live map is that of the run without T2
    assert b["result"]["t2_segments"]["segments"] == t["segments"] and b["result"]["t2_segments"]["lane"] == t["lane"]
    plain = run(synth["session"], "SYN-PTS", d / "p", **_kw(synth, t2=True))["result"]
    assert plain["determinism"]["digest"] == r["determinism"]["digest"] == b["result"]["determinism"]["digest"]
    doc = json.loads((d / "a" / "t2_segments.json").read_text())
    assert doc["stub"] and not [x for x in doc["rows"] if x.get("error")] and len(doc["rows"]) == 4 * len(t["segments"])
    w = {(x["source"], x["what"]): x for x in doc["whole"]}
    assert set(w) == {(s, k) for s in ("live", "offline") for k in ("points", "refined")}
    assert w[("live", "refined")]["heldout"]["n_frames"] == len(held) and w[("live", "refined")]["heldout"]["psnr_db"] > 12.5
    assert {s["source"] for s in doc["seams"]} == {"live", "offline"} and all(5 < s["psnr_between_db"] for s in doc["seams"])
    assert not (d / "a" / "_work" / "t2seg").exists() and not list((d / "a").rglob("*.pid"))


def test_page_switches_points_to_refined(seg_runs):
    d, a, _ = seg_runs
    p = d / "a" / "timeline.html"
    html = p.read_text(encoding="utf-8")
    assert p.stat().st_size <= 1_200_000 and "://" not in html and "<b>스텁</b>" in html
    data = json.loads(html.split('id="data">')[1].split("</script>")[0])
    v = data["views"]
    assert v and {x["kind"] for x in v} == {"keyframe", "heldout"} and all(x["t_points"] <= x["t_closed"] < x["t_refined"] and x["refined"] != x["points"] for x in v)
    from live.timeline_page import fit_views

    big = [{"kind": k, "photo": "x" * 100, "points": "x" * 100, "refined": None} for k in ("keyframe", "heldout") * 5]
    kept = fit_views(big, 1000)
    assert len(kept) == 5 and all(x["kind"] == "heldout" for x in kept)


def test_export_for_the_web_viewer(seg_runs):
    from recon.eval.gaussians import read_ply

    d, a, _ = seg_runs
    f = d / "a" / "_stage_gaussians"
    info = json.loads((f / "segments.json").read_text())
    assert len(info["segments"]) == len(a["result"]["t2_segments"]["segments"]) and np.linalg.det(np.array(info["R"])) == pytest.approx(1.0)
    s = info["segments"][0]
    assert len(read_ply(f / s["ply"])) == s["n_gaussians"] and (f / s["spz"]["file"]).stat().st_size > 0
    up = np.stack([a["state"].glob_c2w[i] for i in a["state"].glob_c2w])[:, :3, 1].mean(0)
    assert (np.array(info["R"]) @ up)[1] > 0.95 * np.linalg.norm(up)  # y is up, as in the session frame


def test_refiner_process(tmp_path):
    import os

    w = RefineWorker("cpu", sys.executable, dict(os.environ, PYTHONPATH=str(REPO)), tmp_path / "refine_worker.log", model="0.5,10,0.25")
    try:
        assert w.start()["pid"] and w.ready["backend"] == "stub"
        w.begin({"id": "x", "init": "/nope", "train": "/nope", "out": str(tmp_path / "o"), "steps": 40, "chunk": 20})
        r = w.step()
        assert r["done"] and not r["ok"] and "Error" in r["error"]  # one bad job, the process lives on
        from live.refiner import _warm_job

        j = {**_warm_job(tmp_path), "steps": 40}
        w.begin({"id": "y", **j, "chunk": 20})
        r = [w.step() for _ in range(3)]
        assert [x["done"] for x in r] == [False, False, True] and [x["s"] for x in r] == pytest.approx([0.5, 0.2, 0.45])
        w.begin({"id": "z", **j, "chunk": 20})
        w.step()
        w.proc.kill()
        w.proc.wait()
        r = w.step()  # died in the middle: reported at once, no hang; the next job gets a new process
        assert r["done"] and not r["ok"]
        w.begin({"id": "q", **j, "chunk": 0})
        assert w.step()["ok"] and len(w.starts) == 2
    finally:
        w.stop()
    g = subprocess.run([sys.executable, "-m", "live.refiner", "--device", "cuda"], cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert g.returncode == 3 and "gsplat" in g.stdout  # a GPU run never falls back to the stub


def test_trainer_hook_is_off_by_default():
    from recon.eval.methods.gsplat_train import GsplatTrainer

    assert GsplatTrainer("X-REF").step_hook is None and GsplatTrainer("B1").step_hook is None


# ---------------------------------------------------------------- failed windows (QA L-004 L1, L2)
@pytest.mark.parametrize("window,stride,bad", [(6, 3, 1), (6, 3, -1), (6, 4, 2)])
def test_failed_window_does_not_end_the_run(synth, tmp_path, monkeypatch, window, stride, bad):
    n_calls = len(run(synth["session"], "SYN-PTS", tmp_path / "n", **_kw(synth, window=window, stride=stride, batch=False))["result"]["windows"])
    bad = bad % n_calls
    real = WindowCaller.call

    def call(self, frames, index):
        if index == bad:
            return self._failed(index, "OOM", "test")
        return real(self, frames, index)

    monkeypatch.setattr(WindowCaller, "call", call)
    r = run(synth["session"], "SYN-PTS", tmp_path / "r", **_kw(synth, window=window, stride=stride, segments=SEG, t1_model_s=0.5))["result"]
    assert r["failures"] == 1 and [w["status"] for w in r["windows"]].count("OK") == n_calls - 1
    f = r["offline_comparison"]["frames"]
    assert f["same"] and f["live"] == f["batch"] == r["keyframes"]["n_keyframes"] - len(f["keyframes_not_in_live_map"]) and f["keyframes_not_in_live_map"]
    if bad + 1 < n_calls and window - stride <= stride:
        assert r["windows"][bad + 1]["recovery"]["left_out"]
    assert r["metrics"]["trajectory"]["live"]["ate_pct"] < 3 and not [x for x in r["t2_segments"]["whole"] if x["n_failed"]]


def test_failed_window_with_the_drop_policy(synth, tmp_path, monkeypatch):
    real = WindowCaller.call
    monkeypatch.setattr(WindowCaller, "call", lambda self, fr, i: self._failed(i, "OOM", "test") if i == 1 else real(self, fr, i))
    r = run(synth["session"], "SYN-PTS", tmp_path / "r", **_kw(synth, late_policy="drop", batch=False))["result"]
    assert [w["status"] for w in r["windows"]].count("OK") == len(r["windows"]) - 1


# ---------------------------------------------------------------- anchors
def test_anchor_choice():
    K = dict(fx=100.0, fy=100.0, cx=50.0, cy=50.0)
    c2w, pts = {}, {}
    for i in range(20):  # looks at the same wall, turns away for 5..9
        T = np.eye(4)
        T[0, 3] = 0.05 * i
        if 5 <= i < 10:
            T[:3, :3] = np.diag([-1.0, 1.0, -1.0])
        c2w[i] = T
        g = np.stack(np.meshgrid(np.linspace(-1, 1, 10), np.linspace(-1, 1, 10)), -1).reshape(-1, 2)
        pts[i] = np.c_[g, np.full(100, -3.0)] @ T[:3, :3].T + T[:3, 3]
    intr = {i: K for i in range(20)}
    ids, info = anc.pick(list(range(25)), 8, 5, 2, pts, c2w, intr)  # 20..24 are new: no pose yet
    assert ids[0] == 0 and len(ids) == 2 and not set(ids) & set(range(5, 10)) and max(ids) < 12 and info["reference"] == 19
    assert anc.pick(list(range(12)), 8, 5, 2, pts, c2w, intr)[0] == []  # nothing old enough
    assert anc.pick(list(range(25)), 8, 5, 2, pts, {i: c2w[i] for i in range(20) if 5 <= i < 10 or i > 12}, intr)[0] == []  # nothing that sees the place
    for a, n, s in ((5, 10, 5), (3, 6, 3)):
        with pytest.raises(ValueError):
            settings(window=n, stride=s, anchors=a)


def test_anchors_in_the_stream(synth, tmp_path):
    kw = _kw(synth, window=8, stride=3, batch=False)
    a = run(synth["session"], "SYN-PTS", tmp_path / "a", anchors=2, diag=True, **kw)["result"]
    b = run(synth["session"], "SYN-PTS", tmp_path / "b", anchors=2, **kw)["result"]
    c = run(synth["session"], "SYN-PTS", tmp_path / "c", **kw)["result"]
    assert a["failures"] == 0 and a["determinism"]["digest"] == b["determinism"]["digest"] != c["determinism"]["digest"]
    used = [w for w in a["windows"] if (w.get("anchors") or {}).get("ids")]
    assert used and all(w["n_frames"] == 8 and w["alignment"]["n_shared"] == 5 and len(set(w["frame_ids"])) == 8 for w in used)
    assert [len(w["frame_ids"]) for w in a["windows"]] == [len(w["frame_ids"]) for w in c["windows"]]  # same window sizes = same call time
    assert not any("anchors" in w for w in c["windows"]) and a["diagnosis"]["align_replay"]["centres+depth"]["ate_pct"] == pytest.approx(
        a["metrics"]["trajectory"]["live"]["ate_pct"] if a["metrics"]["trajectory"] else a["diagnosis"]["live"]["ate_pct"], rel=1e-6)


# ---------------------------------------------------------------- GPU stage on the CPU
def test_gpu_stage_plan_on_cpu(tmp_path):
    p = _entry(tmp_path, {"STAGE": "live", "SCENES": f"{SYN_HASH},{SYN_HASH2}", "LIVE_RUNS": "main,seg,anchor,seg10x600,balseg", "LIVE_RUNS_MORE": "seg", "LIVE_GRID": ""})
    assert p.returncode == 0, (p.stdout[-3000:], p.stderr[-2000:])
    assert all(v == "ok" for v in _steps(tmp_path).values()) and _state(tmp_path)["state"] == "ok"
    live = tmp_path / "home" / "run" / "reports" / "live"
    r = {n: json.loads((live / "ffffffff" / n / "live_run.json").read_text()) for n in ("main", "seg", "anchor", "seg10x600", "balseg")}
    assert {n: x["settings"]["preset"] for n, x in r.items()} == {**dict.fromkeys(r, "preview"), "balseg": "balanced"}
    assert r["anchor"]["settings"]["window"]["anchors"] == 1 and "t2_segments" not in r["main"]
    s = {n: r[n]["t2_segments"]["settings"] for n in ("seg", "seg10x600")}
    assert (s["seg"]["keyframes"], s["seg"]["steps"], s["seg10x600"]["keyframes"], s["seg10x600"]["steps"]) == (20, 300, 10, 600)
    assert sorted(q.relative_to(live).as_posix() for q in live.rglob("timeline.html")) == ["aaaaaaaa/seg/timeline.html", "ffffffff/main/timeline.html", "ffffffff/seg/timeline.html"]
    page = (live / "live_compare.html").read_text(encoding="utf-8")
    assert page.count("스트림 도중의 구간 정제") == 4 and "href='aaaaaaaa/seg/timeline.html'" in page and "://" not in page
    assert not list(live.rglob("t2seg")) and not list(live.rglob("*.pid"))
