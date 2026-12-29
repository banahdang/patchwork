"""L-009: transport stalls against a slow server, the first points, T2 beside the live server, live against batch at the end of a session.
Synthetic stand-in on the CPU; T2 = the stub, which takes its modelled seconds. No phone, no GPU."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import live.tests.test_net_e2e as e2e
from live import accuracy
from live.controls import from_preset
from live.net import protocol as P
from live.net.fake_phone import FakePhone, session_frames, split_url
from live.net.replay import replay
from live.net.serve import first_line, parse_args, session_line, t2_line, write_public
from live.net.timing import t2_delay
from live.schedule import BudgetScheduler, SegmentSettings
from live.source import FramePacket, LinkDelay
from live.telemetry import Telemetry
from live.tests.test_l007 import Output, entry, with_server
from live.tests.test_l008 import go
from live.window import WindowCaller


REPO = Path(__file__).resolve().parents[2]


def check(folder) -> str:
    """The uploader's own check, as a process (live/ imports nothing from tools/). "" = may be uploaded."""
    r = subprocess.run([sys.executable, "-m", "tools.open_data.serve_upload", "--folder", str(folder), "--tag", "serve-t", "--dry"], cwd=REPO, capture_output=True, text=True)
    return "" if r.returncode == 0 else r.stdout + r.stderr


def slow_calls(monkeypatch, window: float, preview: float = 0.05):
    real = WindowCaller._call_inproc

    def slow(self, inp, out, index):
        time.sleep(preview if index >= 100_000 else window)
        return real(self, inp, out, index)

    monkeypatch.setattr(WindowCaller, "_call_inproc", slow)


class StalledPhone(FakePhone):
    """The uplink stands still for ``stall`` = (start s, length s); the camera goes on; then everything arrives at once."""

    stall = (2.0, 0.0)

    async def _open(self):
        await super()._open()
        send, q, t0 = self.ws.send, asyncio.Queue(), []

        async def pump():
            while True:
                m = await q.get()
                a, n = self.stall
                e = time.perf_counter() - t0[0]
                if a <= e < a + n:
                    await asyncio.sleep(a + n - e)
                await send(m)

        self._pump = asyncio.create_task(pump())

        async def put(m):
            if isinstance(m, str) and '"stop"' not in m:
                return await send(m)
            t0 or t0.append(time.perf_counter())
            q.put_nowait(m)

        self.ws.send = put


# ------------------------------------------------------------------ A: late frames
def test_link_delay_knows_a_stall_from_a_slow_link():
    pk = lambda t, d: FramePacket(0, t, Path("x"), t + d)  # noqa: E731
    k = LinkDelay()
    assert not any(k.add(pk(i, 0.9)) for i in range(20))  # always 0.9 s: slow, not stalled
    assert [k.add(pk(20 + i, d)) for i, d in enumerate((3.0, 2.0, 1.0, 0.9))] == [True, True, False, False] and k.n_stalls == 1


@pytest.mark.parametrize("policy,seconds", [("drop", 2), ("drop", 4), ("drop", 8), ("wait", 4)])
def test_a_transport_stall_costs_no_keyframe(synth, tmp_path, monkeypatch, policy, seconds):
    """QA L-008 E1: the server is fast enough (load about 0.6); only the uplink stood still."""
    from live.net.server import LiveSession

    slow_calls(monkeypatch, 0.45)  # so the pile takes a while and new keyframes join it
    monkeypatch.setattr(e2e, "FakePhone", StalledPhone)
    monkeypatch.setattr(StalledPhone, "stall", (2.0, seconds))
    st0, seen = LiveSession.status, []
    monkeypatch.setattr(LiveSession, "status", lambda self, now: seen.append(st0(self, now)) or seen[-1])
    cfg = from_preset("preview", warm_start=3, kf_interval_s=0.5, late_policy=policy, late_frame_s=5.0)
    res, _, rep, _ = e2e.run_phone(synth, tmp_path, server_kw={"settings": cfg})
    lane = rep["final"]["lane"]
    assert res["error"] is None and lane["load"] < 1 and lane["dropped_keyframes"] == lane["skipped_windows"] == 0 and lane["late_link_keyframes"] >= seconds
    got = [f for w in res["windows"] for f in w["new_frames"]]
    assert len(got) == len(set(got)) == res["latency"]["n_keyframes"]
    late = lane["dropped_late_frames"]  # more than 5 s late: dropped as before, but now the phone is told
    assert (late >= 8 and f"dropped_late_frames={late} " in session_line("S", res)) if (policy, seconds) == ("drop", 8) else late == 0
    assert "link" in {s["late_cause"] for s in seen} and "server" not in {s["late_cause"] for s in seen}


def test_a_slow_server_still_drops_but_not_what_the_link_delayed(synth, tmp_path, monkeypatch):
    slow_calls(monkeypatch, 1.3)
    monkeypatch.setattr(e2e, "FakePhone", StalledPhone)
    monkeypatch.setattr(StalledPhone, "stall", (5.0, 2.0))
    cfg = from_preset("preview", warm_start=3, kf_interval_s=0.5, late_policy="drop", late_frame_s=5.0)
    res, _, rep, _ = e2e.run_phone(synth, tmp_path, server_kw={"settings": cfg})
    lane = rep["final"]["lane"]
    assert res["error"] is None and lane["load"] > 1 and lane["dropped_keyframes"] >= 2 and lane["late_link_keyframes"] >= 2
    got = {f for w in res["windows"] for f in w["new_frames"]}
    fr = {r["seq"]: r for r in res["latency"]["frames"]}
    held = [f for f in fr if fr[f]["legs_ms"]["uplink"] > 900]
    assert held and not [f for f in held if f not in got and fr[f]["keyframe"]]


# ------------------------------------------------------------------ B: first points
@pytest.fixture(scope="module")
def first(synth, tmp_path_factory):
    out = {}
    for k in (0, 2):
        cfg = from_preset("preview", warm_start=3, preview=4, preview_first=k, kf_interval_s=0.5)
        out[k] = e2e.run_phone(synth, tmp_path_factory.mktemp("first") / str(k), server_kw={"settings": cfg}, draw_ms=5, encode_ms=10)
    return out


def test_first_preview_comes_a_keyframe_earlier_and_changes_no_map(first):
    a, b = (first[k][0]["latency"]["first_points"] for k in (0, 2))
    assert (a["session"]["via"], a["session"]["n_keyframes"], b["session"]["via"], b["session"]["n_keyframes"]) == ("window", 3, "preview", 2)
    assert 300 < a["session"]["total_ms"] - b["session"]["total_ms"] < 900  # one keyframe interval of 0.5 s, less or more compute
    assert first[2][0]["previews"][0]["before_first_window"] and not first[2][1].map.provisional
    for res, _, rep, _ in first.values():
        s = res["latency"]["first_points"]
        assert s["session"]["from"] == "tap on start" and abs(sum(s["session"]["parts_ms"].values()) - s["session"]["total_ms"]) < 1e-6
        assert min(s["session"]["parts_ms"].values()) > -5 and rep["final"]["first_points"]["session"]["total_ms"] == pytest.approx(s["session"]["total_ms"])
        assert s["steady"]["preview"]["total_ms"]["median"] < s["steady"]["window"]["total_ms"]["median"]  # two ways, two medians
        assert replay(res["session_dir"])["same"]
        assert re.search(r"first point: total=\d+ms from=tap_on_start by=\w+\(\d keyframes\) camera_open=.* frames_wait=\d+ .*later_by_preview=\d+ms", first_line("S", res))


def test_first_preview_and_quick_start_in_the_replay(synth, tmp_path):
    kw = dict(window=10, stride=2, preview=4)
    a, b, c = go(synth, tmp_path / "a", **kw)["state"], go(synth, tmp_path / "b", preview_first=2, **kw)["state"], go(synth, tmp_path / "c", start_fast=True, **kw)["state"]
    from live.run import run_digest

    assert run_digest(a) == run_digest(b) and b.previews[0]["before_first_window"] and not any(p.get("before_first_window") for p in a.previews)
    assert [p.frame_id for p in c.keyframes[:3]] == [0, 2, 4]  # every min_dt until the first map
    with pytest.raises(ValueError):
        from_preset("preview", preview=4, preview_first=1)
    a = parse_args(["--mode", "gpu", "--run", "x", "--tag", "t", "--preview", "4"])
    assert a.preview_first == 2 and not a.start_fast and not a.accuracy


# ------------------------------------------------------------------ C: T2 in what is left over
class Bench:
    """A scheduler on a made-up clock with a worker that needs ``ms`` per step."""

    def __init__(self, load=0.5, ms=10.0, after=30.0, **kw):
        self.t, self.ms, self.alive, self.jobs, self.aborted, self.stop = 0.0, ms, True, [], 0, False
        st = SimpleNamespace(telemetry=Telemetry(stream_t0=0.0), kf_times=[], keyframes=[], glob_c2w={}, settings=from_preset("preview"))
        self.st, self.ready, self.timeout_s = st, [], None
        self.s = BudgetScheduler(SegmentSettings(**kw), st, self, lambda seg: None, lambda seg: {"id": seg.index, "steps": seg.real["steps"]}, True,
                                 lambda: self.t, lambda: load, after, lambda seg: self.ready.append(seg.index), lambda: self.stop)

    def begin(self, job):
        self.job, self.at = job, None
        self.jobs.append(job)

    def step(self, chunk=None):
        if self.at is None:
            self.at, s = 0, 0.2
            r = {"done": False, "step": 0}
        else:
            n = min(chunk or 25, self.job["steps"] - self.at)
            self.at, s = self.at + n, n * self.ms / 1000
            r = {"done": self.at >= self.job["steps"], "step": self.at, "ok": True}
            s += 0.1 if r["done"] else 0
        self.t += 1000 * s
        return {**r, "s": s}

    def abort(self):
        self.aborted += 1

    def frames(self, n, dt=0.5, busy=0.25):
        """``n`` keyframes, one every ``dt`` s; T1 needs ``busy`` s after each; T2 gets the rest."""
        late = []
        for _ in range(n):
            f = len(self.st.keyframes)
            due = 1000 * f * dt
            late.append(max(0.0, self.t - due))
            self.t = max(self.t, due) + 1000 * busy
            self.st.kf_times.append(f * dt)
            self.st.keyframes.append(SimpleNamespace(frame_id=f, meta={"t_recv_ms": due}))
            self.st.glob_c2w[f] = 1
            self.s.on_update([f], f, {i: i * dt for i in range(f + 1)})
            while self.t < due + 1000 * dt and self.s.idle():
                pass
        return late


def test_pieces_fit_the_gaps_and_the_steps_the_budget():
    b = Bench()
    late = b.frames(70)
    s = b.s.report(35.0)["summary"]
    assert b.ready and s["ready_in_stream"] >= 1 and all(150 <= n <= 300 for n in s["steps"])
    n_setup = sum(x[3] == "setup" for x in b.s.spans)
    assert sum(x > 60 for x in late) <= 2 * n_setup and np.median(late) <= 50  # only set-up and end may push, rarely
    assert max(e - a for a, e, _, w in b.s.spans if w == "step") <= 255  # never more than 25 steps
    b = Bench(ms=15.0)  # slower: the first one is still at work when the second fills up
    b.frames(70, busy=0.36)
    assert [len(x.new_ids) for x in b.s.segments][0] == 20 < len(b.s.segments[1].new_ids) <= 40


def test_a_busy_lane_leaves_everything_for_the_end_and_the_end_is_bounded():
    b = Bench(load=0.85)
    b.frames(45)
    assert not b.s.spans and b.s.held_back and len(b.s.segments) >= 1
    b.s.finish(44, {i: i * 0.5 for i in range(45)})
    s = b.s.report(22.5)["summary"]
    assert s["ready"] == s["closed"] >= 2 and s["ready_in_stream"] == s["left_out"] == 0 and set(s["steps"]) == {300} and b.ready == [0, 1]
    b = Bench(load=0.85, after=4.0)  # not enough time: fewer steps, then nothing
    b.frames(130)
    b.s.finish(129, {i: i * 0.5 for i in range(130)})
    s = b.s.report(65.0)["summary"]
    assert s["left_out"] >= 1 and s["ready"] >= 1 and s["after_stream_s"] < 4.6 and s["ready"] + s["left_out"] == s["closed"]
    b = Bench(load=0.85)
    b.frames(45)
    b.stop = True
    b.s.finish(44, {i: i * 0.5 for i in range(45)})
    assert b.s.report(22.5)["summary"]["left_out"] == len(b.s.segments) and b.aborted == 1 and "server stops" in b.s.segments[0].error


def test_a_dead_refiner_does_not_stop_the_live_map():
    b = Bench()
    b.frames(22)
    b.alive = False
    n = len(b.s.spans)
    b.frames(20)
    b.s.finish(41, {i: i * 0.5 for i in range(42)})
    assert len(b.s.spans) == n and all("gone" in s.error for s in b.s.segments if s.ready is None)


def test_an_error_of_t2_never_reaches_the_live_map():
    b = Bench()

    def full(seg):
        raise OSError("no space left")

    b.s.write = full
    b.frames(45)
    b.s.finish(44, {i: i * 0.5 for i in range(45)})
    assert "no space" in b.s._broken and not b.s.spans and b.s.report(22.5)["summary"]["ready"] == 0


def test_a_hanging_refiner_costs_the_live_map_one_second(tmp_path):
    """QA L-009 F1: the T2 process stands still (SIGSTOP) while somebody films. T1 waits once, for the limit, then goes on without T2."""
    from live.net.serve import synthetic

    syn = synthetic(tmp_path / "syn", 400)
    frames = [dict(syn["frames"][i % len(syn["frames"])], t=i * 0.35) for i in range(80)]
    cfg = from_preset("preview", warm_start=3, preview=4, preview_first=2, kf_interval_s=0.35)

    async def film(srv, port):
        async def hang():
            while not (srv.session and srv.session.sched and srv.session.sched._running):
                await asyncio.sleep(0.01)
            pid, late = srv.refiner.proc.pid, srv.session.sched.after
            os.kill(pid, signal.SIGSTOP)
            return pid, late

        h = asyncio.create_task(hang())
        rep = await FakePhone("127.0.0.1", port, token="k").run(frames)
        pid, late = await asyncio.wait_for(h, 1)
        await asyncio.wait_for(srv.session.done.wait() if srv.session else asyncio.sleep(0), 30)
        assert srv.refiner.alive and srv.refiner.proc.pid != pid and not Path(f"/proc/{pid}").exists()  # a new one for the next session
        return rep, srv.last_result, late

    rep, res, late = with_server({"truth": syn["truth"]}, tmp_path / "s", film, settings=cfg, t2=True, t2_backend="stub", t2_model="0.2,8,0.1")
    t2, d = res["t2_segments"], res["t2_segments"]["t1_delay_ms"]
    waits = [b - a for a, b, *_ in t2_spans(res)]
    assert not late and rep["final"]["error"] is None and res["source"]["released"] == 80 and all(w["status"] == "OK" for w in res["windows"])
    assert max(d["windows"]["max_ms"], d["previews"]["max_ms"]) < 1300 and max(waits) >= 0.95
    s = t2["summary"]
    assert "gave no answer within 1.0 s" in s["switched_off"] and "while filming" in s["switched_off"] and s["failed"] == 1 and s["ready"] + s["left_out"] + 1 == s["closed"]
    assert "switched_off(a piece of segment" in t2_line("S", res) and replay(res["session_dir"])["same"]


def t2_spans(res) -> list:
    return [x for x in res["t2_segments"]["lane"]["t2"]]


def test_a_piece_may_take_a_second_while_filming_and_the_rest_of_the_time_after_it():
    b = Bench(load=0.85)
    b.frames(45)
    b.s.finish(44, {i: i * 0.5 for i in range(45)})
    assert b.s.END_PIECE_S >= b.timeout_s > 1.0  # nobody waits after the stream
    b = Bench()
    b.frames(24)
    assert b.s.spans and b.timeout_s == 1.0
    b.step = lambda chunk=None: {"done": True, "ok": False, "error": "TIMEOUT: no reply", "s": 1.0}
    n = len(b.s.spans)
    b.frames(30)
    assert len(b.s.spans) == n + 1 and "no answer" in b.s._broken  # once, not once per piece
    b.s.finish(53, {i: i * 0.5 for i in range(54)})
    assert "no answer" in b.s.report(27.0)["summary"]["switched_off"]


def test_t2_delay_counts_only_waiting_for_a_piece():
    fr = {i: {"t_recv": 1000.0 * i} for i in range(5)}
    up = {0: {"new": [0, 1], "start": 1300.0, "due": None}, 1: {"new": [2, 3], "start": 3000.0, "due": None}}
    d = t2_delay(up, fr, [[900.0, 1200.0, 0, "step"], [2000.0, 2900.0, 0, "step"]], {0: {"new": [4], "start": 4100.0}})
    assert (d["windows"]["max_ms"], d["windows"]["n_delayed"], d["previews"]["max_ms"]) == (200.0, 1, 0.0)


def test_server_refines_and_the_phone_gets_the_segments(synth, tmp_path):
    """10/2 + previews + T2 + the comparison at the end, as in the job; the map is that of a run without T2."""
    cfg = from_preset("preview", warm_start=3, preview=4, preview_first=2, kf_interval_s=0.5)

    async def film(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k")
        rep = await ph.run(session_frames(synth["session"]))
        return ph, rep, srv.last_result

    ph, rep, res = with_server(synth, tmp_path, film, settings=cfg, t2=True, t2_backend="stub", t2_model="0.1,2,0.05", accuracy=True)
    s = rep["final"]["t2"]
    assert not rep["final"]["error"] and s["ready"] == s["closed"] >= 1 and s["failed"] == 0 and replay(res["session_dir"])["same"]
    assert [m["segment"] for m in ph.refined] == list(range(s["closed"])) and all(0 < m["n"] <= 8000 and np.isfinite(m["points"]).all() for m in ph.refined)
    lo, hi = np.percentile(ph.map.points(), [1, 99], axis=0)
    mid = np.median(ph.refined[0]["points"], 0)
    assert ((mid > lo) & (mid < hi)).all()  # the same world as the map
    assert res["t2_segments"]["t1_delay_ms"]["windows"]["n"] == len(res["windows"]) and "segments_ready=" in t2_line("S", res)
    a = rep["final"]["accuracy"]
    assert a["status"] == "OK" and a["trajectory"]["ate_pct"] < 5 and "정확도가 아니다" in a["note"] and "NOT an error" in accuracy.line("S", a)
    write_public(tmp_path / "pub" / "session_01", SimpleNamespace(state=None), res)
    assert not check(tmp_path / "pub") and json.loads((tmp_path / "pub" / "session_01" / "accuracy.json").read_text())["n_batch"] == a["n_batch"]
    (tmp_path / "pub" / "session_01" / "accuracy.json").write_text(json.dumps({"x": "A" * 300}))
    assert check(tmp_path / "pub")


def test_without_a_refiner_the_server_still_works(synth, tmp_path, monkeypatch):
    from live import refiner

    def broken(self):
        raise RuntimeError("no gsplat here")

    monkeypatch.setattr(refiner.RefineWorker, "start", broken)

    async def film(srv, port):
        rep = await FakePhone("127.0.0.1", port, token="k", realtime=False).run(session_frames(synth["session"], 16))
        return rep, srv

    rep, srv = with_server(synth, tmp_path, film, t2=True, t2_backend="stub")
    assert rep["final"]["error"] is None and rep["final"]["t2"] is None and "no gsplat" in srv.refiner_error
    assert "off(" in t2_line("S", {"t2_segments": None}, srv.refiner_error)


# ------------------------------------------------------------------ D: live against batch
def test_comparison_sees_a_bent_path_and_samples_long_sessions(synth, tmp_path):
    import copy

    r = go(synth, tmp_path / "r", window=10, stride=2, kf_interval_s=0.25)
    st = r["state"]
    c = WindowCaller("SYN-PTS", tmp_path / "w", truth=synth["truth"], runner="inproc", frame_points_max=st.settings.window.frame_points_max)
    a = accuracy.compare(st, c)
    assert a["status"] == "OK" and not a["sampled"] and a["map"]["live_within_2pct"] > 80
    bent = copy.copy(st)
    n = len(st.glob_c2w)
    bent.glob_c2w = {f: T + np.eye(4)[:, [3]] @ np.zeros((1, 4)) for f, T in st.glob_c2w.items()}
    for i, f in enumerate(sorted(bent.glob_c2w)):
        bent.glob_c2w[f][1, 3] += 0.2 * st.scene_scale * np.sin(3 * i / n)
    assert accuracy.compare(bent, c)["trajectory"]["ate_pct"] > 2 * a["trajectory"]["ate_pct"] + 0.5
    s = accuracy.compare(st, c, max_frames=12)
    assert s["sampled"] and s["n_batch"] == 12 and "live_within_2pct" not in s["map"] and s["trajectory"]["ate_pct"] < 5
    assert accuracy.sample(list(range(100)), 5) == [0, 25, 50, 74, 99]
    json.dumps(a)


@pytest.mark.parametrize("how", ["hangs", "fails"])
def test_a_comparison_that_goes_wrong_is_bounded_and_the_session_ends(synth, tmp_path, monkeypatch, how):
    from live.evaluate import BATCH_INDEX

    real = WindowCaller._call_inproc

    def bad(self, inp, out, index):
        if index == BATCH_INDEX:
            if how == "fails":
                raise RuntimeError("no memory")
            time.sleep(4)
        return real(self, inp, out, index)

    monkeypatch.setattr(WindowCaller, "_call_inproc", bad)

    async def film(srv, port):
        t = time.perf_counter()
        rep = await FakePhone("127.0.0.1", port, token="k", realtime=False).run(session_frames(synth["session"], 16))
        took = time.perf_counter() - t
        await asyncio.wait_for(srv.results.get(), 1)  # the photos can be deleted now
        second = None
        for _ in range(60):
            second = await FakePhone("127.0.0.1", port, token="k", realtime=False).run(session_frames(synth["session"], 6))
            if "refused" not in second:
                break
            assert second["refused"]["code"] == "preparing" and "준비 중" in second["refused"]["message"]  # the model is not back yet: nobody else films (QA F3)
            await asyncio.sleep(0.2)
        return rep["final"], took, second

    f, took, second = with_server(synth, tmp_path, film, accuracy=True, accuracy_timeout_s=1.0)
    assert f["error"] is None and f["digest"] and f["accuracy"]["status"] == ("SKIPPED" if how == "hangs" else "FAILED")
    assert "final" in second and (how == "fails" or took < 25)


def test_while_the_model_comes_back_the_phone_is_told_so(synth, tmp_path, monkeypatch):
    """QA L-009 F3: the result is out, a worker is being started again. Nobody films, so not "busy"."""
    from live.net.server import LiveServer

    real = LiveServer.revive

    async def slow(self):
        await asyncio.sleep(1.5)
        await real(self)

    monkeypatch.setattr(LiveServer, "revive", slow)

    async def film(srv, port):
        fr = session_frames(synth["session"], 8)
        phone = lambda: FakePhone("127.0.0.1", port, token="k", realtime=False).run(fr)  # noqa: E731
        await phone()
        told = (await phone())["refused"]
        await asyncio.sleep(1.7)
        return told, await phone()

    told, after = with_server(synth, tmp_path, film)
    assert told["code"] == "preparing" and told["retry_s"] and "다음 촬영을 준비 중" in told["message"] and "final" in after


DRIVER = """
import os, signal, sys
from live import accuracy
from live.net import serve
from live.window import WindowCaller
how, real, n = sys.argv.pop(1), accuracy.compare, [0]
def compare(st, caller, k=60, *more):
    n[0] += 1
    if n[0] > 1:  # not the self check
        pid = caller.resident.proc.pid
        work = [os.path.join(d, x) for d, _, f in os.walk(caller.work_dir / "t2seg") for x in f]
        print("INJECTED", how, "derived files now:", len(work), flush=True)
        if how == "error":
            read = caller._read_out
            def broken(*a):
                caller._read_out = read
                raise RuntimeError("injected, after the call wrote its output")
            caller._read_out = broken
        if how in ("hang", "sigterm"):
            os.kill(pid, signal.SIGSTOP)
        if how == "killed":
            os.kill(pid, signal.SIGKILL)
        if how == "sigterm":
            os.kill(os.getpid(), signal.SIGTERM)
    return real(st, caller, k, *more)
accuracy.compare = compare
sys.exit(serve.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("how", ["ok", "error", "hang", "killed", "sigterm"])
def test_nothing_made_from_the_photos_stays_after_a_session(synth, tmp_path, how):
    """QA L-009 F2, on the disk: after a session only the files that may be uploaded are left (and the workers' logs, the stand-in's poses)."""
    run = tmp_path / "run"
    p = subprocess.Popen([sys.executable, "-c", DRIVER, how, "--mode", "gpu", "--method", "SYN-PTS", "--device", "cpu", "--public", "local", "--run", str(run), "--tag", "serve-t",
                          "--minutes", "5", "--preview", "4", "--accuracy", "--accuracy-timeout-s", "3", "--t2", "--t2-stub-model", "0.1,2,0.05"],
                         cwd=REPO, env=dict(os.environ, PYTHONPATH=str(REPO), PYTHONUNBUFFERED="1"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    o = Output(p)

    def left():
        return sorted(str(q.relative_to(run)) for q in run.rglob("*") if (q.is_symlink() or not q.is_dir()) and q.relative_to(run).parts[0] != "public")

    try:
        host, port, _, key = split_url(o.wait(r"^READY: ").split("PHONE_URL=")[1])
        ph = FakePhone(host, port, token=key)
        rep = asyncio.run(ph.run(session_frames(synth["session"])))
        assert int(o.wait(r"^INJECTED ").split(": ")[1]) > 0 and rep["final"]["t2"]["ready"] >= 1  # there was something to delete
        assert o.wait(r"^SESSION 1 disk:", 40) == "SESSION 1 disk: photos_left=0 derived_left=0"
        want = {"ok": ("OK",), "error": ("FAILED",), "hang": ("SKIPPED", "FAILED"), "killed": ("OK", "FAILED"), "sigterm": ("SKIPPED",)}[how]  # killed: started again, or noticed only in the call
        assert rep["final"]["accuracy"]["status"] in want
        if how != "sigterm":
            assert set(left()) <= {"live/_synthetic/truth_long.npz", "live/_work/refine_worker.log", "live/_work/refine_worker.pid", "live/_work/resident_worker.log", "live/_work/resident_worker.pid"}
            p.send_signal(signal.SIGTERM)
        assert p.wait(60) == 0
    finally:
        if p.poll() is None:
            p.kill()
    o.wait(r"^SERVE=ended\(ok, signal SIGTERM\) sessions=1 photos_left_on_disk=0 derived_left_on_disk=0$", 5)
    assert not left() and not check(run / "public") and not list(run.rglob("*.ply")) and not list(run.rglob("*.jpg"))
    assert {q.name for q in (run / "public" / "session_01").iterdir()} == {"latency.json", "accuracy.json", "run.json", "clock.json", "map_points.npz", "timeline.html"}


def test_serve_stage_with_t2_and_comparison(synth, tmp_path):
    """The whole job as in the hand-in (stand-in model, stub T2): no photo left, only allowed files, the new lines in the log."""
    p = entry(tmp_path, {"SERVE_MODE": "gpu", "LIVE_METHOD": "SYN-PTS", "LIVE_DEVICE": "cpu", "SERVE_PUBLIC": "local", "SERVE_MINUTES": "5", "SERVE_PREVIEW": "4", "SERVE_T2": "1", "SERVE_ACCURACY": "1"})
    o = Output(p)
    try:
        o.wait(r"^SETTINGS=window 10 stride 2 preview 4 preview_first 2 late_policy wait t2 on\(stub.*accuracy on")
        url = o.wait(r"^READY: ").split("PHONE_URL=")[1]
        o.wait(r"^SELFCHECK SESSION accuracy: live_vs_batch", 1)
        o.wait(r"^SELFCHECK SESSION t2: segments_ready=(\d)/\1 ", 1)
        host, port, _, key = split_url(url)
        ph = FakePhone(host, port, token=key)
        assert asyncio.run(ph.run(session_frames(synth["session"])))["final"]["n_frames"] == 48 and ph.refined
        o.wait(r"^SESSION 1 accuracy: live_vs_batch ate=[\d.]+%path are=[\d.]+deg .*NOT an error against ground truth")
        o.wait(r"^SESSION 1 t2: segments_ready=")
        o.wait(r"^SESSION 1 first point: total=")
        time.sleep(1.0)
        live = tmp_path / "home" / "run" / "live"
        assert not list(live.glob("zz-misc/*/rgb/*")) and not (live / "_work" / "t2seg").exists()
        p.send_signal(signal.SIGTERM)
        assert p.wait(60) == 0
    finally:
        if p.poll() is None:
            p.kill()
    o.wait(r"^SERVE=ended\(ok, signal SIGTERM\) sessions=1 photos_left_on_disk=0 derived_left_on_disk=0", 5)
    pub = tmp_path / "home" / "run" / "public"
    assert not check(pub) and not list((tmp_path / "home").glob("run/**/*.jpg"))
    a = json.loads((pub / "session_01" / "accuracy.json").read_text())
    assert a["status"] == "OK" and "정확도가 아니다" in a["note"]
    assert {q.name for q in (pub / "session_01").iterdir()} == {"latency.json", "accuracy.json", "run.json", "clock.json", "map_points.npz", "timeline.html"}


@pytest.mark.parametrize("env,msg", [({"SERVE_ACCURACY": "yes"}, "SERVE_ACCURACY must be 0 or 1"), ({"LIVE_START_FAST": "2"}, "LIVE_START_FAST must be 0 or 1"), ({"SERVE_T2_WAIT_S": "0"}, "SERVE_T2_WAIT_S must be"),
                                     ({"SERVE_PREVIEW": "4", "LIVE_PREVIEW_FIRST": "9"}, "preview_first must be")])
def test_new_settings_are_checked(tmp_path, env, msg):
    p = entry(tmp_path, env, stubs=None)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 2 and msg in out, out


# ------------------------------------------------------------------ E: the same numbers in less time
def test_agreement_gives_the_same_scores_as_asking_every_frame():
    from scipy.spatial import cKDTree

    from live.map import agreement

    rng = np.random.default_rng(0)
    F = np.repeat(np.arange(8), 400)
    P_ = np.c_[rng.uniform(-1, 1, (3200, 2)), -3 + rng.normal(0, 0.02, 3200)]
    C = {i: np.eye(4) for i in range(8)}
    want = np.ones(len(P_))
    for f in range(8):
        i = F == f
        r = 0.02 * np.linalg.norm(P_[i], axis=1)
        o = [g for g in range(max(0, f - 5), min(8, f + 6)) if g != f]
        want[i] = np.minimum(1.0, sum((cKDTree(P_[F == g]).query(P_[i])[0] <= r).astype(float) for g in o) / 3)
    got = agreement(P_, F, C, 2.0, neighbours=5)
    assert np.array_equal(got, want) and 0 < got.min() + (got == 1).mean() < 1.5 and len(np.unique(got)) == 4


def test_thinned_points_equal_the_long_way(monkeypatch):
    from recon.eval.methods import common as C
    from recon.eval.methods.base import Prepped

    rng = np.random.default_rng(1)
    N, H, W = 3, 40, 30
    pts = rng.normal(0, 1, (N, H, W, 3)).astype(np.float32) + np.array([0, 0, -1.5], np.float32)  # some behind the cameras
    c2w = np.tile(np.eye(4), (N, 1, 1))
    c2w[:, 0, 3] = [0, 0.1, 0.2]
    ks = [{"fx": 30.0 + i, "fy": 31.0, "cx": 15.0, "cy": 20.0} for i in range(N)]
    prep = [Prepped(7 + i, rng.random((H, W, 3)).astype(np.float32), 0.5, 0.5, 0, 0, (60, 80)) for i in range(N)]
    mask = rng.random((N, H, W)) > 0.3
    mask[1] = False
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "300")
    monkeypatch.setenv("PW_P2G_ALT", "none")
    long = C.output_from_pointmaps(prep, pts, c2w, ks, mask, {})
    for d in long.deferred[:1]:
        d(long)
    a = long.frame_points
    b = C.thinned_frame_points(prep, pts, c2w, ks, mask, 300)
    assert set(a) >= set(b) and all(np.array_equal(a[k], b[k]) and a[k].dtype == b[k].dtype for k in ("points", "colors", "frame", "stride"))
    assert np.allclose(a["radius"], b["radius"], rtol=2e-7) and len(b["points"]) > 100
