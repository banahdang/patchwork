"""L-010: what the front end asked for (server state, options of a session, films, result files), an old client beside it, and where live and batch come apart.
Synthetic stand-in on the CPU, no phone, no GPU."""

from __future__ import annotations

import asyncio
import json
import signal
import time
import zlib
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from live import accuracy, options
from live.controls import from_preset
from live.net import protocol as P
from live.net.fake_phone import FakePhone, fetch_result, http_get, session_frames, split_url
from live.net.replay import replay
from live.net.serve import keyframes_line, parse_args, session_line
from live.net.server import LiveServer, ServerConfig, parse_args as server_args
from live.pipeline import run_live
from live.source import FramePacket, StreamSource
from live.tests.test_l007 import Output, entry, hello, refused, with_server
from live.tests.test_l009 import check, slow_calls
from live.window import WindowResult

PV = {n: from_preset(n, warm_start=3, preview=4, preview_first=2) for n in ("preview", "balanced", "precise")}


async def idle(srv):
    while srv.session is not None:
        await asyncio.sleep(0.02)


# ------------------------------------------------------------------ A1: the state of the server
def test_server_state_needs_the_key_and_adds_up(synth, tmp_path):
    async def go(srv, port):
        g = lambda path="/api/server", key="k", verb="GET": http_get("127.0.0.1", port, path, key, verb)  # noqa: E731
        c, h, b = await g()
        a = json.loads(b)
        assert c == 200 and a["state"] == "ready" and a["session"] is None and "access-control-allow-origin" not in h and "no-store" in h["cache-control"]
        assert a["commit"] == "abc" and a["v"] == "0.4" and a["accepts"] == ["0.1", "0.2", "0.3", "0.4"]
        assert 3600 <= a["up_s"] < 3700 and a["price_per_h"] == 1.8 and a["spent_usd"] == pytest.approx(1.8 * a["up_s"] / 3600) and "not the bill" in a["spent_is"]
        assert a["left_s"] is a["ends_at"] is None and a["settings"] == {"preset": "preview", "window": 10, "stride": 2, "t2": False, "preview": 4, "accuracy": False, "conf_min": 0.45, "min_views": 2}
        srv.ends_at = time.time() + 100
        assert 95 < json.loads((await g())[2])["left_s"] <= 100
        assert a["choices"]["preset"] == {"preview": {"window": 10, "stride": 2}, "balanced": {"window": 15, "stride": 7}, "precise": {"window": 20, "stride": 9}}
        assert a["choices"]["refine"] == [False] and a["choices"]["compare"] == [False] and a["stand_in"]
        ph = FakePhone("127.0.0.1", port, token="k")
        t = asyncio.create_task(ph.run(session_frames(synth["session"], 12)))
        await asyncio.wait_for(ph.up.wait(), 5)
        s = json.loads((await g())[2])
        assert s["state"] == "busy" and s["session"]["preset"] == "preview" and s["session"]["source"] == "camera"
        await t
        await idle(srv)
        await asyncio.sleep(0.3)
        assert json.loads((await g())[2])["idle_s"] >= 0.3 and json.loads((await g())[2])["idle_s"] >= 0.3  # asking does not count as use
        # without a key nothing is told and nothing is counted; wrong keys count together with those of the hello
        assert (await g(key=None))[0] == 401 and srv.counts["auth_failed"] == 0
        c, _, b = await g(key="wrong")
        assert c == 401 and b"commit" not in b and srv.counts["auth_failed"] == 1
        assert (await g(verb="POST"))[0] == 405 and (await g("/api/other"))[0] == 404
        assert (await g(verb="OPTIONS"))[0] == 405
        for _ in range(9):
            await g(key="wrong")
        assert (await g())[0] == 429 and (await refused(port, hello()))["code"] == "too_many"

    with_server(synth, tmp_path, go, presets=PV, settings=PV["preview"], commit="abc", started_at=time.time() - 3600, price_per_h=1.8)


def test_page_files_of_the_front_end_are_served_by_name_only(synth, tmp_path):
    app = tmp_path / "app"
    (app / "sub").mkdir(parents=True)
    for n in ("index.html", "a.js", "x.py", ".env.js", "sub/b.js"):
        (app / n).write_text("hi")

    async def go(srv, port):
        g = lambda p: http_get("127.0.0.1", port, p)  # noqa: E731
        assert [(await g(p))[0] for p in ("/app/", "/app/index.html", "/app/a.js", "/app")] == [200, 200, 200, 302]
        assert [(await g(p))[0] for p in ("/app/x.py", "/app/.env.js", "/app/sub/b.js", "/app/../app/a.js", "/app/%2e%2e/a.js", "/app/nope.js")] == [404] * 6

    with_server(synth, tmp_path / "s", go, app_dir=app)

    async def without(srv, port):
        return [(await http_get("127.0.0.1", port, p))[0] for p in ("/app/", "/app", "/")]

    assert with_server(synth, tmp_path / "t", without, app_dir=tmp_path / "missing") == [404, 404, 200]


# ------------------------------------------------------------------ A2: options of a session
@pytest.mark.parametrize("opt,field,allowed", [({"preset": "turbo"}, "preset", ["preview", "balanced"]), ({"preset": "precise"}, "preset", ["preview", "balanced"]), ({"refine": True}, "refine", [False]),
                                               ({"compare": True}, "compare", [False]), ({"refine": "yes"}, "refine", [True, False]), ({"window": 30}, "options", list(P.OPTIONS)), ("fast", "options", list(P.OPTIONS)),
                                               ({"preset": 3}, "preset", [])])
def test_options_outside_the_limits_are_refused_with_the_reason(synth, tmp_path, opt, field, allowed):
    async def go(srv, port):
        m = await refused(port, hello(options=opt))
        assert (m["code"], m["field"], m["allowed"], m["retry_s"]) == ("bad_options", field, allowed, None) and field in m["message"] and "turbo" not in m["message"]
        assert srv.session is None

    with_server(synth, tmp_path, go, presets={"balanced": PV["balanced"]}, settings=PV["preview"])


def test_a_session_gets_what_it_chose_and_the_next_one_the_default(synth, tmp_path):
    async def go(srv, port):
        out = {}
        for name, opt in (("a", {"preset": "balanced", "refine": False, "compare": True}), ("b", None), ("c", {"refine": True, "compare": False})):
            ph = FakePhone("127.0.0.1", port, token="k", options=opt, realtime=False)
            rep = await ph.run(session_frames(synth["session"]))
            await idle(srv)
            out[name] = (ph.welcome, rep["final"], srv.last_result, replay(srv.last_result["session_dir"])["same"], ph.refined)
        return out

    r = with_server(synth, tmp_path, go, presets=PV, settings=PV["preview"], accuracy=True, t2=True, t2_model="0.01,0.2,0.01")
    (wa, fa, ra, same_a, ref_a), (wb, fb, rb, same_b, ref_b), (wc, fc, _, _, ref_c) = r["a"], r["b"], r["c"]
    assert (wa["preset"], wa["window"], wa["stride"]) == ("balanced", 15, 7) and wa["options"] == {"preset": "balanced", "refine": False, "compare": True, "result": False}
    assert (wb["preset"], wb["window"]) == ("preview", 10) and wb["options"] == {"preset": "preview", "refine": True, "compare": True, "result": False}
    assert ra["settings"]["window"]["window"] == 15 and max(w["n_frames"] for w in ra["windows"]) > 10 >= max(w["n_frames"] for w in rb["windows"])
    assert fa["t2"] is None and not ref_a and fa["accuracy"]["status"] == "OK" and fb["t2"] and ref_b and fc["accuracy"] is None and fc["t2"] and ref_c
    assert same_a and same_b and fa["digest"] != fb["digest"] == fc["digest"]
    assert fa["options"]["preset"] == "balanced" and "result" not in fa


def test_options_reach_the_servers_and_their_limits_are_checked():
    a = parse_args(["--mode", "cpu", "--run", "x", "--tag", "serve-t", "--preview", "4", "--window", "8", "--stride", "4"])
    p = options.session_presets(a, warm_start=3, late_policy="wait")
    assert {k: (v.window.window, v.window.stride, v.window.preview, v.window.preview_first) for k, v in p.items()} == {"balanced": (15, 7, 4, 2), "precise": (20, 9, 4, 2)}
    b = server_args(["--out", "x", "--session-presets", ""])
    assert options.session_presets(b) == {}
    b.session_presets = "turbo"
    with pytest.raises(ValueError):
        options.session_presets(b)


# ------------------------------------------------------------------ A3: films
def film(synth, out, pace, monkeypatch=None, window_s=0.0, source="video", frames=None, **kw):
    if window_s:
        slow_calls(monkeypatch, window_s)

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source=source, pace=pace, skew_ms=5e6, **kw)
        t0 = time.perf_counter()
        rep = await ph.run(session_frames(synth["session"]) if frames is None else frames)
        wall = time.perf_counter() - t0
        await idle(srv)
        return srv.last_result, ph, rep, wall

    return with_server(synth, out, go, settings=PV["preview"])


@pytest.fixture(scope="module")
def paces(synth, tmp_path_factory):
    return {p: film(synth, tmp_path_factory.mktemp("film") / p, p) for p in ("real", "max")}


def test_a_film_gives_the_same_map_at_both_paces(paces, synth):
    (a, _, ra, wa), (b, _, rb, wb) = paces["real"], paces["max"]
    assert a["digest"] == b["digest"] and a["error"] is b["error"] is None and wa > 11.7 > wb
    for r in (a, b):
        assert r["source"]["released"] == 48 and r["source"]["lost"] == 0 and r["lane"]["dropped_late_frames"] == 0
        again = replay(r["session_dir"])
        assert again["same"]
    t = [float(x.split(",")[1]) for x in (Path(a["session_dir"]) / "frames.csv").read_text().splitlines()[1:]]
    assert t[0] == 0.0 and np.allclose(np.diff(t), 0.25)  # the film's time, not the clock's


def test_at_real_pace_the_latency_means_what_it_means_for_a_camera(paces, synth, tmp_path):
    f = paces["real"][2]["final"]
    assert f["input"]["speed_x"] == pytest.approx(1.0, abs=0.12) and f["input"]["media_s"] == pytest.approx(11.75)
    cam = film(synth, tmp_path, "real", source="camera")[0]
    a, b = paces["real"][0]["latency"], cam["latency"]
    assert b.get("live") is None and abs(a["total_newest_frame_ms"]["median"] - b["total_newest_frame_ms"]["median"]) < 300
    for r in a["frames"]:
        if r["total_ms"] is not None:
            assert sum(r["legs_ms"].values()) == pytest.approx(r["total_ms"], abs=0.01)
    assert f["server_ms"]["median"] < f["total_newest_frame_ms"]["median"] and f["keyframes"]["seen"] == 48


def test_at_full_speed_there_is_no_live_latency_and_nothing_is_dropped(synth, tmp_path, monkeypatch):
    """The calculation is slower than the sender: the pictures wait, all are calculated, nobody is told of a bad link."""
    from live.net.server import LiveSession

    seen, st0 = [], LiveSession.status
    monkeypatch.setattr(LiveSession, "status", lambda self, now: seen.append(st0(self, now)) or seen[-1])
    res, ph, rep, _ = film(synth, tmp_path, "max", monkeypatch, 0.2)
    f, lat = rep["final"], res["latency"]
    assert f["n_frames"] == 48 and f["lane"]["skipped_windows"] == f["lane"]["dropped_keyframes"] == 0 and f["lane"]["late_policy"] == "wait"
    assert f["total_ms"] is f["total_newest_frame_ms"] is f["first_points"] is f["legs_ms"] is f["server_ms"] is None
    assert lat["live"] is False and lat["queued_ms"]["total_newest_frame_ms"]["median"] > 0 and "NOT a live latency" in lat["queued_ms"]["definition"]
    assert f["input"]["speed_x"] > 1.2 and f["input"]["pace"] == "max"
    assert {s["late_cause"] for s in seen} == {None} and {s["pace"] for s in seen} == {"max"} and max(s["taken"] for s in seen) <= 48
    assert max(a["backlog"] for a in ph.acks) <= ph.welcome["max_ahead"] + 2 and max(a["backlog"] for a in ph.acks) > 5
    assert "e2e_newest_median=- " in session_line("S", res) and "pace=max" in keyframes_line("S", res)


def test_a_drop_server_still_calculates_a_film_completely(synth, tmp_path, monkeypatch):
    slow_calls(monkeypatch, 0.3)

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max")
        return (await ph.run(session_frames(synth["session"])))["final"]

    f = with_server(synth, tmp_path, go, settings=from_preset("preview", warm_start=3, late_policy="drop", late_frame_s=0.5, kf_interval_s=0.5))
    assert f["lane"]["late_policy"] == "wait" and f["lane"]["dropped_keyframes"] == f["lane"]["dropped_late_frames"] == 0 and f["n_frames"] == 48


def test_pictures_and_broken_films(synth, tmp_path):
    fr = [{**f, "t": 2.5 * i} for i, f in enumerate(session_frames(synth["session"], 10))]
    f = film(synth, tmp_path / "a", "max", source="images", frames=fr)[2]["final"]
    assert f["n_keyframes"] == 10 and f["input"]["source"] == "images"  # 2.5 s apart: every picture is used

    async def go(srv, port):
        for cap, field in (({"source": "tape"}, "capture.source"), ({"source": "images", "pace": "real"}, "capture.pace"), ({"pace": "max"}, "capture.pace"), ({"mode": "upload", "source": "camera"}, "capture.source")):
            m = await refused(port, hello(capture={"mode": "synthetic", **cap}))
            assert m["code"] == "bad_options" and m["field"] == field and m["allowed"]

        class NoTime(FakePhone):
            def hello(self):
                h = super().hello()
                h["capture"].update(source="video", pace="max")
                return h

        ph = NoTime("127.0.0.1", port, token="k", realtime=False)
        rep = await ph.run(session_frames(synth["session"], 4))
        assert rep["final"]["n_frames"] == 0 and "t_media" in ph.errors[0]["message"]

    with_server(synth, tmp_path / "b", go)


def test_a_reconnect_in_the_middle_of_a_film(synth, tmp_path, paces):
    res, ph, rep, _ = film(synth, tmp_path, "max", cut_after=[10, 30])
    assert ph.n_connects == 3 and res["digest"] == paces["max"][0]["digest"]


def test_a_page_that_only_changes_the_mode_works_too(synth, tmp_path, paces):
    """F-002, request 3: 0.1 messages with capture.mode upload, a desktop, and no time inside the film."""
    class Page(FakePhone):
        def hello(self):
            h = super().hello()
            if "device" in h:
                h["device"]["platform"] = "desktop"
            return h

    async def go(srv, port):
        ph = Page("127.0.0.1", port, token="k", mode="upload", v="0.1")
        f = (await ph.run(session_frames(synth["session"], 20)))["final"]
        await idle(srv)
        return ph.welcome, f, srv.last_result

    w, f, r = with_server(synth, tmp_path, go, settings=PV["preview"])
    assert f["n_frames"] == 20 and f["input"]["source"] == "video" and f["input"]["speed_x"] == pytest.approx(1.0, abs=0.2) and f["total_ms"] and r["device"]["platform"] == "desktop"
    assert w["settings"] == {"preset": "preview", "window": 10, "stride": 2, "t2": False, "preview": 4, "accuracy": False, "conf_min": 0.45, "min_views": 2}
    assert json.loads((Path(r["session_dir"]) / "meta.json").read_text())["device"]["platform"] == "desktop" and replay(r["session_dir"])["same"]


@pytest.mark.parametrize("when", ["filming", "after stop"])
def test_cancel_frees_the_server_at_once(synth, tmp_path, monkeypatch, when):
    slow_calls(monkeypatch, 0.3)
    told = []
    monkeypatch.setattr(accuracy, "compare", lambda *a: told.append("compared") or {"status": "OK"})

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options={"result": True})
        t = asyncio.create_task(ph.run(session_frames(synth["session"])))
        await asyncio.wait_for(ph.up.wait(), 5)
        while len(ph.maps) < 2 or (when == "after stop" and srv.session.stopped_by != "phone"):
            await asyncio.sleep(0.01)
        t0 = time.perf_counter()
        await ph.ws.send(P.dumps({"type": "cancel"}))
        f = (await t)["final"]
        await idle(srv)
        took = time.perf_counter() - t0
        assert f["stopped_by"] == "cancel" and "result" not in f and f["accuracy"] is None and not f["error"] and not srv.files._d
        assert (await FakePhone("127.0.0.1", port, token="k").run(session_frames(synth["session"], 6)))["final"]["n_frames"] == 6
        return took

    took = with_server(synth, tmp_path, go, settings=PV["preview"], accuracy=True, t2=True, t2_model="0.5,20,0.5")
    assert took < 3.0 and len(told) == 1  # only the session after it was compared


# ------------------------------------------------------------------ A4: result files
def read_ply(b: bytes) -> np.ndarray:
    head, _, body = b.partition(b"end_header\n")
    kinds = {"float": "<f4", "uchar": "u1", "int": "<i4"}
    dt = np.dtype([(x.split()[2], kinds[x.split()[1]]) for x in head.decode().splitlines() if x.startswith("property")])
    n = int(next(x for x in head.decode().splitlines() if x.startswith("element vertex")).split()[2])
    assert len(body) == n * dt.itemsize and b"NOT metres" in head
    return np.frombuffer(body, dt)


def test_result_files_hold_the_final_map_and_no_photo(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", options={"result": True}, source="video", pace="max")
        r = (await ph.run(session_frames(synth["session"])))["final"]["result"]
        await idle(srv)
        files = await fetch_result("127.0.0.1", port, "k", r)
        whole = await http_get("127.0.0.1", port, r["path"] + "map.ply", "k")
        assert whole[2] == files["map.ply"] and json.loads((await http_get("127.0.0.1", port, r["path"], "k"))[2])["files"] == r["files"]
        g = lambda p, key="k": http_get("127.0.0.1", port, p, key)  # noqa: E731
        assert [(await g(r["path"] + p))[0] for p in ("map.ply?part=999", "map.ply?part=x", "run.json", "../server")] == [404, 400, 404, 404]
        assert (await g(r["path"] + "map.ply", None))[0] == 401
        srv.files.keep_s = 0
        for k, (_, f) in list(srv.files._d.items()):
            srv.files._d[k] = (0.0, f)
        assert (await g(r["path"]))[0] == 404 and not srv.files._d  # expired: gone from the memory
        return r, files, srv.last_result, ph

    r, files, res, ph = with_server(synth, tmp_path, go, settings=PV["preview"], accuracy=True, t2=True, t2_model="0.01,0.2,0.01", result_part_bytes=20_000)
    assert set(files) == {"map.ply", "map_shown.ply", "refined.ply", "numbers.json"} and r["bytes"] == sum(map(len, files.values())) and max(f["parts"] for f in r["files"]) > 3
    z = np.load(Path(res["session_dir"]) / "net" / "map_final.npz")
    m = read_ply(files["map.ply"])
    assert np.array_equal(np.stack([m[k] for k in "xyz"], 1), z["points"]) and np.array_equal(m["red"], z["colors"][:, 0]) and np.array_equal(m["views"], z["n_views"])
    q = read_ply(files["refined.ply"])
    assert {int(x) for x in np.unique(q["segment"])} == {x["segment"] for x in ph.refined}
    n = json.loads(files["numbers.json"])
    assert n["schema"] == "live-result/0.1" and n["digest"] == res["digest"] and n["accuracy"]["status"] == "OK" and n["every_kth_point"] == {"map.ply": 1, "map_shown.ply": 1, "refined.ply": 1}
    assert len(n["cameras"]["rows"]) == n["n_keyframes"] and len(n["cameras"]["rows"][0]) == len(n["cameras"]["columns"]) and n["engine"]["method"] == "SYN-PTS"
    assert not any(b"\xff\xd8\xff" in b for b in files.values()) and not list(Path(tmp_path).rglob("*.ply"))


def test_result_files_stay_below_the_limit():
    from types import SimpleNamespace

    from live.map import GlobalMap
    from live.net.result import build

    rng = np.random.default_rng(0)
    g = GlobalMap(0.01, 400_000)
    g.integrate(rng.uniform(0, 5, (200_000, 3)), np.zeros((200_000, 3), np.uint8), np.zeros(200_000, int), np.ones(200_000), 0)
    st = SimpleNamespace(gmap=g, glob_c2w={}, keyframes=[], settings=SimpleNamespace(map=SimpleNamespace(conf_min=0.0, min_views=1)))
    f = build(st, [(k, rng.normal(size=(100_000, 3)), np.zeros((100_000, 3), np.uint8)) for k in range(4)], {}, 4 * 2 ** 20)
    assert sum(map(len, f.values())) <= 4 * 2 ** 20 and min(json.loads(f["numbers.json"])["every_kth_point"].values()) > 1
    assert set(build(None, [], {"error": "x"}, 2 ** 22)) == {"numbers.json"}


# ------------------------------------------------------------------ the client of before
def test_an_old_client_is_served_as_before(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", v="0.1")
        f = (await ph.run(session_frames(synth["session"], 24)))["final"]
        await idle(srv)
        return ph, f, srv.last_result, srv.files._d

    ph, f, res, files = with_server(synth, tmp_path, go)
    assert f["n_frames"] == 24 and f["total_ms"] and f["input"] is None and "result" not in f and not files and ph.map.pts
    assert res["capture"]["source"] == "camera" and replay(res["session_dir"])["same"]


# ------------------------------------------------------------------ B: where live and batch come apart
class Src(StreamSource):
    def __init__(self, n):
        self.n = n

    def __iter__(self):
        return (FramePacket(i, i * 0.5, Path("x"), i * 0.5) for i in range(self.n))


class Bent:
    """A model with a chosen error on a hand-held path: ``bend`` deg end to end of every call, the same each time; ``white`` = (deg, share of the depth) per camera."""

    resident, accel, accel_off, frame_points_max = None, "", None, 1000

    def __init__(self, n, bend=0.0, white=(0.02, 0.0005)):
        a = np.arange(n) / 63.0 * 3.0
        self.T, self.bend, self.white = np.tile(np.eye(4), (n, 1, 1)), bend, white
        self.T[:, :3, :3] = Rotation.from_euler("y", (a + np.pi)[:, None]).as_matrix()
        self.T[:, :3, 3] = np.stack([0.9 * np.sin(1.6 * a), 0.05 * np.sin(4 * a), 0.9 * np.cos(1.1 * a)], 1)

    def use_accel(self, a):
        pass

    def call(self, frames, index):
        ids = [p.frame_id for p in frames]
        r, n, x = np.random.default_rng(zlib.crc32(str(ids).encode())), len(ids), np.array(ids) - np.mean(ids)
        rv = np.radians(self.bend) * np.outer(x / max(1, np.ptp(ids)), [0, 1, 0]) + np.radians(self.white[0]) * r.normal(size=(n, 3)) / np.sqrt(3)
        T = self.T[ids].copy()
        T[:, :3, :3] = Rotation.from_rotvec(rv).as_matrix() @ T[:, :3, :3]
        T[:, :3, 3] += 4 * self.white[1] * r.normal(size=(n, 3)) / np.sqrt(3)
        P_, F = [], np.repeat(ids, 40)
        for f, M in zip(ids, T):
            q = np.random.default_rng(f)
            d = 4 * q.uniform(0.6, 1.6, 40)
            P_.append(np.stack([q.uniform(-0.5, 0.5, 40) * d, q.uniform(-0.5, 0.5, 40) * d, -d], 1) @ M[:3, :3].T + M[:3, 3])
        P_ = np.concatenate(P_)
        return WindowResult(index, ids, dict(zip(ids, T)), {f: dict(fx=500.0, fy=500.0, cx=259.0, cy=196.0) for f in ids}, P_, np.zeros((len(P_), 3), np.uint8), F, "OK", {"infer": 0.01, "wall": 0.01})


def compared(n=64, **kw):
    c = Bent(n, **kw)
    return accuracy.compare(run_live(Src(n), from_preset("preview", warm_start=3, kf_interval_s=0.5), c), c)


def test_the_comparison_tells_an_error_that_adds_up_from_a_shaky_model():
    a, b = compared(bend=1.4), compared(white=(0.6, 0.012))
    at = lambda r, k: r["where"]["split"][k]  # noqa: E731
    span = lambda r: [x[1] for x in r["where"]["spans"]["rows"]]  # noqa: E731
    # adds up at the joins: gone with the batch's rotations, grows with the distance, the batch agrees with itself
    assert at(a, "live")["are_deg"] > 1.5 and at(a, "without_joins")["are_deg"] < 0.3 and at(a, "batch_rotation")["are_deg"] < 0.3 and at(a, "batch_scale")["are_deg"] > 1.5
    assert span(a)[-1] > 5 * span(a)[2] and a["repeat"]["are_deg"] < 0.2
    # every camera a bit off: nothing of that
    assert at(b, "without_joins")["ate_pct"] > 0.7 * at(b, "live")["ate_pct"] and span(b)[-1] < 1.5 * span(b)[2] and b["repeat"]["ate_pct"] > 0.7 * b["trajectory"]["ate_pct"]
    for r in (a, b):
        w = r["where"]
        assert len(w["curve"]["rows"]) == r["n_batch"] == 60 and all(len(x) == len(w["curve"]["columns"]) for x in w["curve"]["rows"]) and len(w["joins"]["rows"]) == w["joins"]["n"]
        assert "batch_vs_itself=" in accuracy.line("S", r)


def test_a_long_session_fits_the_upload_and_the_second_call_the_time(tmp_path):
    r = compared(n=700, bend=0.2)
    d = tmp_path / "session_01"
    d.mkdir()
    (d / "accuracy.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
    assert not check(tmp_path) and "skipped" in r["where"]["split"] and len(r["where"]["joins"]["rows"]) <= 150
    c = Bent(20)
    st = run_live(Src(20), from_preset("preview", warm_start=3, kf_interval_s=0.5), c)
    assert accuracy.compare(st, c, 60, 1e-9)["repeat"]["status"] == "SKIPPED"


# ------------------------------------------------------------------ the whole job
def test_serve_stage_with_a_film_and_its_result(synth, tmp_path):
    p = entry(tmp_path, {"SERVE_MODE": "gpu", "LIVE_METHOD": "SYN-PTS", "LIVE_DEVICE": "cpu", "SERVE_PUBLIC": "local", "SERVE_MINUTES": "5", "SERVE_PREVIEW": "4", "SERVE_T2": "1", "SERVE_ACCURACY": "1"})
    o = Output(p)
    try:
        o.wait(r"^SETTINGS=.*session_presets preview\+balanced\+precise commit \w")
        host, port, _, key = split_url(o.wait(r"^READY: ").split("PHONE_URL=")[1])

        async def go():
            a = json.loads((await http_get(host, port, "/api/server", key))[2])
            ph = FakePhone(host, port, token=key, source="video", pace="max", options={"preset": "balanced", "result": True})
            f = (await ph.run(session_frames(synth["session"])))["final"]
            return a, f, await fetch_result(host, port, key, f["result"])

        a, f, files = asyncio.run(go())
        assert a["state"] == "ready" and 200 < a["left_s"] <= 300 and a["price_per_h"] == 1.8 and a["choices"]["refine"] == [False, True] and a["commit"] != "unknown"
        assert f["options"]["preset"] == "balanced" and {"map.ply", "numbers.json"} <= set(files)
        o.wait(r"^SESSION 1: .*e2e_newest_median=- ")
        o.wait(r"^SESSION 1 keyframes: chosen=\d+/48 .*preset=balanced .*source=video pace=max media=11\.8s")
        o.wait(r"^SESSION 1 disk: photos_left=0 derived_left=0")
        o.wait(r"^UPLOAD=ok")

        async def give_up():
            ph = FakePhone(host, port, token=key)
            t = asyncio.create_task(ph.run(session_frames(synth["session"])))
            while not ph.maps:
                await asyncio.sleep(0.02)
            await ph.ws.send(P.dumps({"type": "cancel"}))
            return (await t)["final"]["stopped_by"]

        assert asyncio.run(give_up()) == "cancel"
        o.wait(r"^SESSION 2: cancelled by the client .*nothing of it is kept")
        o.wait(r"^SESSION 2 disk: photos_left=0 derived_left=0")
        p.send_signal(signal.SIGTERM)
        assert p.wait(60) == 0
    finally:
        if p.poll() is None:
            p.kill()
    o.wait(r"^SERVE=ended\(ok, signal SIGTERM\) sessions=2 photos_left_on_disk=0 derived_left_on_disk=0", 5)
    run = tmp_path / "home" / "run"
    assert not (run / "public" / "session_02").exists() and not check(run / "public") and not list(run.rglob("*.ply")) and not list(run.rglob("*.jpg"))
    assert {q.name for q in (run / "public" / "session_01").iterdir()} == {"latency.json", "accuracy.json", "run.json", "clock.json", "map_points.npz", "timeline.html"}


@pytest.mark.parametrize("v", ["turbo", "preview,"])
def test_session_presets_of_the_job_are_checked(tmp_path, v):
    p = entry(tmp_path, {"SERVE_PRESETS": v}, stubs=None)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 2 and "SERVE_PRESETS must be" in out, out
