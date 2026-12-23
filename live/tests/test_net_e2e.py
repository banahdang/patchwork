"""live.net (L-006) end to end on the CPU: fake phone -> real sockets -> unchanged pipeline (SYN-PTS) -> map back.

Localhost only: no phone, no GPU, no real network. Delays are injected by ``live.net.sim``.
"""

import asyncio
import json
import urllib.error
import urllib.request

import numpy as np
import pytest

from live.net import SCHEMA
from live.net.fake_phone import FakePhone, session_frames, with_poses
from live.net.replay import replay
from live.net.server import LiveServer, ServerConfig
from live.net.sim import BadNetwork, Link
from live.net.timing import LEGS, server_ms
from live.net.ws import WsClosed, connect
from live.controls import from_preset
from live.source import ReplaySource


def run_phone(synth, out, link=None, limit=None, frames=None, server_kw=None, cut_net_after=None, **kw):
    """One session; returns (server result, phone, its report, true offset server - phone at the end)."""
    frames = session_frames(synth["session"], limit) if frames is None else frames

    async def go():
        srv = LiveServer(ServerConfig(out=out, truth=synth["truth"], **(server_kw or {})))
        port = await srv.start()
        await asyncio.wait_for(srv.ready.wait(), 60)
        net = None
        if link:
            net = BadNetwork(port, *link)
            port = await net.start()
        ph = FakePhone("127.0.0.1", port, token=(server_kw or {}).get("token"), **kw)
        rep = await ph.run(frames)
        off = server_ms() - ph.now()
        for _ in range(100):
            if srv.session is None:
                break
            await asyncio.sleep(0.05)
        await srv.stop()
        if net:
            await net.stop()
        return srv.last_result, ph, rep, off

    return asyncio.run(go())


@pytest.fixture(scope="module")
def paced(synth, tmp_path_factory):
    """Real-time session over a link of 60 ms each way, phone clock 1 h 23 min off. Shared by several tests."""
    return run_phone(synth, tmp_path_factory.mktemp("net") / "paced", link=(Link(60), Link(60)), skew_ms=4.98e6, encode_ms=20, draw_ms=25)


def test_latency_split_recovers_the_injected_delays(paced):
    res, ph, rep, off = paced
    assert res["schema"] == SCHEMA and res["error"] is None and res["digest"]
    lat = res["latency"]
    legs = {k: v["median"] for k, v in lat["legs_ms"].items()}
    assert set(legs) == set(LEGS)
    # the phone clock is 4,980 s off; the pings find the offset to a few ms (symmetric link)
    assert abs(lat["clock"]["offset_ms"] - off) < 8
    assert 58 <= legs["uplink"] < 90 and 58 <= legs["downlink"] < 90
    assert 19 <= legs["capture_to_send"] < 40 and 24 <= legs["display"] < 80
    rows = [r for r in lat["frames"] if r["total_ms"] is not None]
    assert len(rows) == lat["n_keyframes"] == rep["final"]["n_keyframes"] >= 15
    assert all(abs(sum(r["legs_ms"].values()) - r["total_ms"]) < 1e-3 for r in rows)
    json.dumps(res)


def test_phone_ends_with_the_servers_map(paced):
    res, ph, rep, _ = paced
    from pathlib import Path

    z = np.load(Path(res["session_dir"]) / "net" / "map_final.npz")
    mp = res["settings"]["map"]
    m = (z["conf"] >= mp["conf_min"] - 1e-6) & (z["n_views"] >= mp["min_views"])
    got = ph.map.points()
    # conf is saved as float32: a voxel whose float64 value is the last digit below the limit (0.44999999999999996) cannot be told from one at it
    unsure = int((np.abs(z["conf"][m] - mp["conf_min"]) < 1e-6).sum())
    assert int(m.sum()) - unsure <= len(got) <= int(m.sum()) and unsure < 10 and len(got) > 3000
    from scipy.spatial import cKDTree

    d, _ = cKDTree(z["points"][m]).query(got)
    assert d.max() < 0.6 * res["windows"][0].get("voxel", 1e9) and np.median(d) < 0.01
    assert sorted(ph.map.cams) == [r["seq"] for r in res["latency"]["frames"] if r["keyframe"]]


def test_recording_replays_to_the_same_result(paced, synth):
    from recon.eval.session import load_session

    res = paced[0]
    r = replay(res["session_dir"])
    assert r["same"] and r["digest_replay"] == res["digest"] and r["late_policy"] == "wait"
    # the plain replay source of L0 (no recorded arrival times) also takes the folder and gives the same frames
    ids = [p.frame_id for p in ReplaySource(load_session(res["session_dir"], validate=False))]
    assert ids == [f["seq"] for f in res["latency"]["frames"]]


def test_asymmetric_link_shifts_the_split_not_the_sum(synth, tmp_path):
    res, _, _, off = run_phone(synth, tmp_path, link=(Link(100), Link(20)), limit=20)
    lat = res["latency"]
    assert abs((lat["clock"]["offset_ms"] - off) - 40) < 8  # (100 - 20) / 2: cannot be seen by pings
    assert 118 <= lat["transport_ms"]["median"] < 150
    assert abs(lat["clock"]["offset_ms"] - off) <= lat["clock"]["uncertainty_ms"] + 5


def test_bandwidth_jitter_and_loss(synth, tmp_path):
    """2 Mbit/s up: a 27 kB frame needs about 110 ms; jitter and retransmissions on top. Nothing is lost at the end."""
    res, _, rep, _ = run_phone(synth, tmp_path, link=(Link(30, 20, 2.0, 0.01), Link(30, 20, 10.0, 0.01)), limit=24)
    lat = res["latency"]
    expect = 30 + lat["bytes"]["frame"]["median"] * 8 / 2e6 * 1e3
    assert expect * 0.85 < lat["legs_ms"]["uplink"]["median"] < expect + 120
    assert res["source"]["released"] == 24 and res["source"]["lost"] == 0 and lat["n_shown"] == lat["n_keyframes"]


def test_lost_swapped_frames_and_reconnects(synth, tmp_path):
    drop, swap, cut = [7, 20, 21, 47], [3, 11, 30], [15, 33]
    res, ph, rep, _ = run_phone(synth, tmp_path, realtime=False, drop=drop, swap=swap, cut_after=cut)
    s = res["source"]
    assert rep["n_connects"] == 3 == res["n_connections"] and res["error"] is None
    assert [f["seq"] for f in res["latency"]["frames"]] == [k for k in range(48) if k not in drop]
    assert s["lost"] == len(drop) and s["reordered"] >= len(swap)
    assert rep["maps"][0]["reset"] and rep["final"]["digest"] == res["digest"]
    assert replay(res["session_dir"])["same"]
    # which frames got through is all that matters: the same frames without the faults give the same result
    assert res["digest"] == run_phone(synth, tmp_path / "b", realtime=False, drop=drop)[0]["digest"]


def test_poses_and_intrinsics_travel(synth, tmp_path):
    z = np.load(synth["truth"])
    K = dict(zip(("fx", "fy", "cx", "cy"), map(float, z["K"])))
    fr = with_poses(session_frames(synth["session"], 24), z["c2w"], K)
    res = run_phone(synth, tmp_path, frames=fr, realtime=False, mode="webxr")[0]
    r = replay(res["session_dir"])
    assert r["same"] and r["source"]["has_device_poses"] and r["source"]["pose_source"] == "arcore"
    from recon.eval.session import load_session

    s = load_session(res["session_dir"], validate=False)
    assert np.allclose(s.device_T, z["c2w"][:24], atol=1e-6) and abs(s.intrinsics["fx"] - K["fx"]) < 1e-3


def test_phone_vanishes_the_recording_survives(synth, tmp_path):
    async def go():
        srv = LiveServer(ServerConfig(out=tmp_path, truth=synth["truth"], resume_timeout_s=0.5))
        port = await srv.start()
        await srv.ready.wait()
        ph = FakePhone("127.0.0.1", port, realtime=False)
        t = asyncio.create_task(ph.run(session_frames(synth["session"], 40), timeout=5))
        while srv.session is None or srv.session.src.stats["released"] < 12:
            await asyncio.sleep(0.01)
        sess = srv.session
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        await asyncio.wait_for(sess.done.wait(), 60)
        again = await FakePhone("127.0.0.1", port, realtime=False).run(session_frames(synth["session"], 12))  # the server takes the next phone
        await srv.stop()
        return sess, again

    sess, again = asyncio.run(go())
    assert sess.stopped_by == "resume_timeout" and (sess.rec.dir / "meta.json").is_file()
    assert replay(sess.rec.dir)["same"] and again["final"]["n_frames"] == 12


def test_refusals_static_files_and_token(synth, tmp_path):
    async def get(port, path):
        def f():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
                    return r.status, r.read(), dict(r.headers)
            except urllib.error.HTTPError as e:
                return e.code, b"", {}

        return await asyncio.get_running_loop().run_in_executor(None, f)

    async def go():
        srv = LiveServer(ServerConfig(out=tmp_path, truth=synth["truth"], token="open-sesame"))
        port = await srv.start()
        await srv.ready.wait()
        code, body, hdr = await get(port, "/")
        assert code == 200 and "실시간 3D 촬영".encode() in body and b"https://" not in body and "camera=(self)" in hdr["Permissions-Policy"]
        for p in ("/app.js", "/xr.js", "/healthz"):
            assert (await get(port, p))[0] == 200
        for p in ("/../server.py", "/net/server.py", "/zz-misc/"):
            assert (await get(port, p))[0] == 404
        assert (await get(port, "/ws"))[0] == 400
        fr = session_frames(synth["session"], 3)
        assert (await FakePhone("127.0.0.1", port, token="wrong").run(fr))["refused"]["code"] == "token"
        a = FakePhone("127.0.0.1", port, token="open-sesame")
        t = asyncio.create_task(a.run(session_frames(synth["session"], 16)))
        await asyncio.wait_for(a.up.wait(), 10)
        assert (await FakePhone("127.0.0.1", port, token="open-sesame").run(fr))["refused"]["code"] == "busy"
        ws = await connect("127.0.0.1", port)
        await ws.send("{not json")
        assert json.loads(await ws.recv())["code"] == "bad_hello"
        with pytest.raises(WsClosed):
            await ws.recv()
        await a.ws.send(b"\0\0")  # garbage inside a session: reported, the session goes on
        r = await t
        assert r["final"]["n_frames"] == 16 and a.errors[0]["code"] == "message"
        await srv.stop()

    asyncio.run(go())


def test_observing_does_not_change_the_pipeline(synth, tmp_path):
    from live import pipeline
    from live.net.observe import ObservedCaller, run_observed
    from live.run import run_digest

    cfg = from_preset("preview", warm_start=3)
    seen, before = [], pipeline.snapshot
    mk = lambda n: ObservedCaller("SYN-PTS", tmp_path / n, truth=synth["truth"], runner="inproc", frame_points_max=cfg.window.frame_points_max)  # noqa: E731
    a = run_observed(ReplaySource(synth["session"]), cfg, mk("a"), lambda st, k: seen.append(k))
    b = pipeline.run_live(ReplaySource(synth["session"]), cfg, mk("b"))
    assert run_digest(a) == run_digest(b) and seen == list(range(len(b.windows))) and pipeline.snapshot is before
