"""live.net (L-006) parts without a pipeline: WebSocket framing, messages, clocks, map differences, reordering, link model."""

import asyncio
import json
import time

import numpy as np
import pytest

from contracts import conventions as cv
from live.net import protocol as P
from live.net.recorder import SessionRecorder
from live.net.sim import BadNetwork, Link
from live.net.source import NetworkSource, RecordedSource
from live.net.timing import LEGS, ClockSync, LatencyLog, server_ms
from live.net.ws import WebSocket, WsClosed, accept_key, connect, mask_bytes, parse_headers, upgrade_response



def jpeg(w=64, h=48):
    from io import BytesIO

    from PIL import Image

    b = BytesIO()
    Image.new("RGB", (w, h), (90, 120, 60)).save(b, "JPEG")
    return b.getvalue()


JPEG = jpeg()  # L-007: the recorder decodes every frame


def hello(mode="gum", **kw):
    return {"type": "hello", "protocol": P.PROTOCOL, "v": P.PROTOCOL_VERSION, "device": {"id": "s23", "model": "Test", "platform": "android"},
            "clock": {"t_ms": 1000.0, "utc_ms": 1.8e12}, "pose_convention": cv.CONVENTION_ID, "capture": {"mode": mode}, **kw}


def frame(seq, t_ms=None, **kw):
    t = 1000.0 + 250.0 * seq if t_ms is None else t_ms
    return P.parse_frame({"type": "frame", "seq": seq, "t_capture": t, "t_send": t + 5, "w": 64, "h": 48, **kw}, JPEG)


# ---------------------------------------------------------------- websocket
def test_ws_accept_key_rfc_example():
    assert accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    assert mask_bytes(mask_bytes(b"hello world", b"abcd"), b"abcd") == b"hello world"
    assert upgrade_response({"upgrade": "websocket", "sec-websocket-version": "13"}) is None


async def _echo_server(max_size=2 ** 20):
    async def client(r, w):
        head = (await r.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        w.write(upgrade_response(parse_headers(head[1:])))
        ws = WebSocket(r, w, client=False, max_size=max_size)
        try:
            while True:
                await ws.send(await ws.recv())
        except WsClosed:
            pass

    s = await asyncio.start_server(client, "127.0.0.1", 0)
    return s, s.sockets[0].getsockname()[1]


def test_ws_roundtrip_sizes_fragments_and_limit():
    async def go():
        s, port = await _echo_server()
        ws = await connect("127.0.0.1", port)
        for m in ("", "안녕", b"", b"a" * 125, b"b" * 126, b"c" * 65535, b"d" * 65536, b"e" * 300_000):
            await ws.send(m)
            assert await ws.recv() == m
        key = b"\1\2\3\4"  # one message in two fragments with a ping in between
        ws.w.write(bytes([0x02, 0x80 | 3]) + key + mask_bytes(b"abc", key) + bytes([0x89, 0x80]) + key + bytes([0x80, 0x80 | 2]) + key + mask_bytes(b"de", key))
        assert await ws.recv() == b"abcde"
        await ws.send(b"z" * (2 ** 20 + 1))
        with pytest.raises(WsClosed) as e:
            await ws.recv()
        assert e.value.code in (1009, 1006)
        s.close()

    asyncio.run(go())


# ---------------------------------------------------------------- messages
def test_pack_unpack_and_bad_messages():
    h, p = P.unpack(P.pack({"type": "frame", "a": 1}, b"xyz"))
    assert h["a"] == 1 and p == b"xyz"
    for bad in (b"", b"\xff\xff\xff\xff{}", P.pack({"a": 1}), b"\x02\0\0\0[]"):
        with pytest.raises(P.ProtocolError):
            P.unpack(bad)
    ok = {"type": "frame", "seq": 0, "t_capture": 1.0, "t_send": 2.0, "w": 64, "h": 48}
    for change in ({"seq": -1}, {"seq": 1_000_000}, {"w": "64"}, {"t_send": None}, {"w": True}, {"pose": {"p": [0, 0], "q": [0, 0, 0, 1]}},
                   {"pose": {"p": [0, 0, 0], "q": [0, 0, 0, 0]}}, {"projection": [0.0] * 16}, {"gps": {"t_utc_ms": 1, "lat": 99, "lon": 0}}):
        with pytest.raises(P.ProtocolError):
            P.parse_frame({**ok, **change}, JPEG)
    with pytest.raises(P.ProtocolError):
        P.parse_frame(ok, b"GIF89a")


def test_hello_checks():
    P.check_hello(hello())
    for bad in (hello(v="0.2"), hello(mode="video"), hello(pose_convention="opencv"), hello(clock={"t_ms": 1}), {"type": "ping"}):
        with pytest.raises(P.ProtocolError):
            P.check_hello(bad)


def test_projection_goes_through_contract_conventions():
    K = {"fx": 500.0, "fy": 501.0, "cx": 31.0, "cy": 25.0}
    f = frame(0, projection=[float(v) for v in cv.intrinsics_to_webxr_projection(*K.values(), 64, 48)], pose={"p": [1, 2, 3], "q": [0, 0, 0, -1.0]})
    assert all(abs(f.intrinsics[k] - K[k]) < 1e-6 for k in K)
    assert f.pose[1] == (0.0, 0.0, 0.0, 1.0) and np.allclose(f.c2w()[:3, 3], [1, 2, 3])


# ---------------------------------------------------------------- clocks
def test_clock_offset_known_skew_and_asymmetry():
    rng = np.random.default_rng(0)

    def pings(up, down, skew, n=30, jitter=40.0):
        c = ClockSync()
        for k in range(n):
            t0 = 1000.0 * k
            t1 = t0 + skew + up + rng.uniform(0, jitter)
            c.add(t0, t1, t1 + 0.3, t1 + 0.3 - skew + down + rng.uniform(0, jitter))
        return c

    c = pings(50, 50, 7.7e6)
    assert abs(c.offset() - 7.7e6) < 10 and 100 <= c.best()[1] < 125
    c = pings(80, 20, 0.0, jitter=0.0)
    assert abs(c.offset() - 30.0) < 1e-6  # half of the asymmetry: a limit of the method, stated in the README
    assert abs(c.offset()) <= c.summary()["uncertainty_ms"]
    assert not c.add(10, 5, 6, 9)  # reply before the question
    assert ClockSync().offset() is None


def test_clock_follows_drift():
    c = ClockSync()
    for k in range(0, 600):  # 10 min, 100 ppm: 60 ms in total
        t0, off = 1000.0 * k, 5000.0 + 0.1 * k
        c.add(t0, t0 + off + 20, t0 + off + 20, t0 + 40)
    assert abs(c.offset(0.0) - 5000) < 7 and abs(c.offset(599_000.0) - 5059.9) < 7


def test_latency_legs_add_up():
    c = ClockSync()
    c.add(0, 1030, 1030, 60)  # offset 1000
    log = LatencyLog(c)
    log.frame(0, 100, 110, 1150, 9)
    log.frame(1, 300, 310, 1350, 9)
    log.update(0, [0], 1400, 1500)
    log.sent(1, 0, 1510, 5, 70)
    assert log.shown(1, 540, 556) and not log.shown(9, 0, 0)
    r = log.result()
    row = r["frames"][0]
    assert row["legs_ms"] == dict(zip(LEGS, (10, 40, 250, 100, 10, 30, 16))) and row["total_ms"] == 456 == sum(row["legs_ms"].values())
    assert r["n_shown"] == 1 and r["frames"][1]["total_ms"] is None and r["transport_ms"]["median"] == 70


# ---------------------------------------------------------------- map differences
def snap(update, keys, pts, conf, voxel=0.1):
    keys = np.asarray(keys, np.int64)
    o = np.argsort(keys)
    return P.MapSnapshot(update, keys[o], np.asarray(pts, float)[o], np.full((len(keys), 3), 100, np.uint8), np.asarray(conf, float)[o], voxel,
                         {update: np.eye(4)}, {}, 0.0)


def test_delta_encoder_mirrors_the_map():
    rng = np.random.default_rng(1)
    e, m = P.DeltaEncoder(max_points=300), P.MapMirror()
    keys, pts = np.arange(500), rng.uniform(-10, 10, (500, 3))
    s = snap(0, keys, pts, np.full(500, 0.5))
    n = []
    for want_complete in (False, True):  # 500 points in messages of at most 300
        h, p, done = e.encode(s)
        assert done is want_complete and len(p) == 14 * h["n"] + 4 * h["n_removed"]
        m.apply(json.loads(json.dumps(h)), p)
        n.append(h["n"])
    assert n == [300, 200] and len(m.points()) == 500
    err = np.abs(np.sort(m.points()[:, 0]) - np.sort(pts[:, 0])).max()
    assert err < 20 / 65535
    h, p, done = e.encode(s)
    assert h["n"] == 0 and done and h["cams"] == []  # nothing changed, nothing sent
    pts2, conf2 = pts.copy(), np.full(500, 0.5)
    pts2[3] += 0.09  # more than a quarter voxel
    pts2[4] += 0.001  # not worth a message
    conf2[5] = 0.9
    keep = np.arange(500) != 7
    h, p, _ = e.encode(snap(1, np.r_[keys[keep], 9999], np.r_[pts2[keep], [[0, 0, 0]]], np.r_[conf2[keep], 1.0]))
    m.apply(h, p)
    assert h["n"] == 3 and h["n_removed"] == 1 and not h["reset"] and len(m.points()) == 500
    h, p, _ = e.encode(snap(2, [1, 2], [[0, 0, 0], [1, 1, 1]], [1, 1], voxel=0.15))  # the map was coarsened
    m.apply(h, p)
    assert h["reset"] and len(m.points()) == 2


# ---------------------------------------------------------------- source: order, gaps, duplicates
def make_source(tmp_path, **kw):
    c = ClockSync()
    c.add(0, 5000, 5000, 0)  # server = phone + 5000 ms
    return NetworkSource(SessionRecorder(tmp_path, hello(kw.pop("mode", "gum"))), c, 0.4, **kw)


def drain(src):
    return list(iter(src))


def test_source_reorders_and_gives_up_gaps(tmp_path):
    s = make_source(tmp_path)
    at = lambda k: 6000 + 250.0 * k + 30  # noqa: E731 - server time of arrival, 30 ms transport
    assert [s.push(frame(k), at(k)) for k in (0, 2, 1)] == ["ok"] * 3
    assert s.push(frame(1), at(3)) == "duplicate"
    s.push(frame(4), at(4))  # 3 is missing
    s.tick(at(4) + 399)
    assert s.next_seq == 3
    s.tick(at(4) + 401)
    assert s.next_seq == 5 and s.stats["lost"] == 1
    assert s.push(frame(3), at(5)) == "late"
    s.push(frame(5, t_ms=1000.0), at(5))  # clock went backwards
    s.finish(7, at(6))
    assert not s.closed
    s.tick(at(6) + 500)
    p = drain(s)
    assert [q.frame_id for q in p] == [0, 1, 2, 4] and s.closed
    assert s.stats["rejected"] == {"time_order": 1} and s.stats["lost"] == 3 and s.stats["reordered"] >= 2
    arr = [q.arrival for q in p]
    assert arr == sorted(arr) and abs(arr[0] - 1.03) < 1e-9 and all(q.arrival >= q.t for q in p)
    assert all(q.image.read_bytes() == JPEG for q in p)


def test_source_rejects_turned_phone_and_missing_pose(tmp_path):
    s = make_source(tmp_path)
    s.push(frame(0), 6000)
    assert s.push(P.parse_frame({"type": "frame", "seq": 1, "t_capture": 1250, "t_send": 1251, "w": 48, "h": 64}, JPEG), 6260) == "size_changed"
    assert s.push(frame(2), 6500) == "ok" and s.next_seq == 3  # no waiting for the rejected one
    x = make_source(tmp_path, mode="webxr", need_pose=True)
    assert x.push(frame(0), 6000) == "no_pose"
    assert x.rec.session_id != s.rec.session_id


def test_recorded_session_gives_the_live_packets_and_fails_the_contract_gate(tmp_path):
    from io import BytesIO

    from PIL import Image

    from contracts.validate import validate_session

    b = BytesIO()
    Image.new("RGB", (64, 48), (90, 120, 60)).save(b, "JPEG")
    s = make_source(tmp_path, mode="webxr", need_pose=True)
    rng = np.random.default_rng(2)
    for k in range(6):
        q = rng.normal(size=4)
        q /= np.linalg.norm(q)
        f = frame(k, t_ms=1000 + 333.3333 * k, pose={"p": list(rng.normal(size=3)), "q": list(q)},
                  projection=[float(v) for v in cv.intrinsics_to_webxr_projection(50 + 0.1 * k, 50, 31.7, 24.2, 64, 48)],
                  gps={"t_utc_ms": 1.8e12 + 1000 * k, "lat": 55.6, "lon": 13.0, "h_acc": 4.0})
        f.jpeg = b.getvalue()
        s.push(f, 6100 + 333.3333 * k)
    s.close()
    live = drain(s)
    d = s.rec.finalize()
    back = list(RecordedSource(d))
    assert [(p.frame_id, p.t, p.arrival) for p in live] == [(p.frame_id, p.t, p.arrival) for p in back]
    assert all(np.array_equal(a.device_c2w, c.device_c2w) and a.intrinsics == c.intrinsics for a, c in zip(live, back))
    rep = validate_session(d, check_parent=True)
    assert {i.code for i in rep.errors} == {"E_CONSENT", "E_PRIVACY_BLUR"}  # unblurred, no consent: refused, and only for that


# ---------------------------------------------------------------- link model
def test_bad_network_delay_bandwidth_and_cut():
    async def go():
        s, port = await _echo_server()
        n = BadNetwork(port, Link(delay_ms=60, mbps=8), Link(delay_ms=20))
        ws = await connect("127.0.0.1", await n.start())
        await ws.send(b"x")
        await ws.recv()
        t = time.perf_counter()
        await ws.send(b"x" * 100_000)  # 100 ms at 8 Mbit/s, + 60 + 20
        assert await ws.recv() == b"x" * 100_000
        dt = (time.perf_counter() - t) * 1000
        assert 178 <= dt < 400, dt
        n.cut()
        with pytest.raises(WsClosed):
            await ws.recv()
        await n.stop()
        s.close()

    asyncio.run(go())


def test_server_clock_is_monotonic_unix_time():
    a, b = server_ms(), server_ms()
    assert b >= a and abs(a / 1000 - time.time()) < 5
