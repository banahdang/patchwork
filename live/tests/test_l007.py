"""L-007: keys and limits of the public server, broken input, late results, the tunnel wrapper, and the serve stage end to end.

Everything runs on this machine: a script stands in for cloudflared, a self-signed certificate for Cloudflare's, SYN-PTS for the
model. No real tunnel, phone or GPU.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from live.net import protocol as P
from live.net.fake_phone import FakePhone, session_frames, split_url
from live.net.replay import replay
from live.net.serve import URL_RE, Tunnel, TunnelError, fetch_health, write_public
from live.net.server import AuthGuard, LiveServer, ServerConfig
from live.net.ws import WsClosed, connect

REPO = Path(__file__).resolve().parents[2]
ENTRY = REPO / "tools" / "open_data" / "hf_job_entry.sh"


def with_server(synth, out, fn, **kw):
    async def go():
        srv = LiveServer(ServerConfig(out=out, truth=synth["truth"], **{"token": "k", **kw}))
        port = await srv.start()
        await asyncio.wait_for(srv.ready.wait(), 60)
        try:
            return await fn(srv, port)
        finally:
            await srv.stop()

    return asyncio.run(go())


async def refused(port, first) -> dict:
    ws = await connect("127.0.0.1", port)
    await ws.send(first)
    m = json.loads(await asyncio.wait_for(ws.recv(), 5))
    with pytest.raises(WsClosed):
        await asyncio.wait_for(ws.recv(), 5)
    return m


def hello(token="k", **kw):
    return P.dumps({**FakePhone("x", 0, token=token).hello(), **kw})


# ---------------------------------------------------------------- keys and limits (QA L-006 M1)
def test_key_is_checked_first_and_wrong_keys_are_counted(synth, tmp_path):
    async def go(srv, port):
        assert (await refused(port, hello("wrong")))["code"] == "token"
        assert (await refused(port, hello(None)))["code"] == "token"
        assert (await refused(port, '{"type":"nonsense"}'))["code"] == "token"  # no key: nothing else is told
        assert (await refused(port, '{"type":"hello","token":"\\ud800"}'))["code"] == "token"
        assert (await refused(port, hello("wrong")))["code"] == "too_many"  # 4 failures: not even read
        assert (await refused(port, hello("k")))["code"] == "too_many"
        assert srv.counts["auth_failed"] == 4 and srv.session is None
        srv.guard.fails.clear()  # a minute later
        assert (await FakePhone("127.0.0.1", port, token="k", realtime=False).run(session_frames(synth["session"], 6)))["final"]["n_frames"] == 6

    with_server(synth, tmp_path, go, auth_fails=4)
    g = AuthGuard(2, window_s=0.05)
    g.fail("a"), g.fail("a")
    assert g.blocked("a") and not g.blocked("b")
    time.sleep(0.06)
    assert not g.blocked("a") and not g.fails
    for k in range(2000):
        g.fail(str(k))
    assert len(g.fails) <= 1000


def test_before_the_hello_everything_is_small(synth, tmp_path):
    async def go(srv, port):
        assert (await refused(port, "[" * 9000))["code"] == "bad_hello"  # RecursionError inside the JSON parser
        for big in ("x" * 20_000, b"x" * 20_000):
            ws = await connect("127.0.0.1", port)
            await ws.send(big)
            with pytest.raises(WsClosed) as e:
                await asyncio.wait_for(ws.recv(), 5)
            assert e.value.code == 1009
        ws = await connect("127.0.0.1", port)  # endless empty fragments: no bytes, but not for ever
        ws.w.write(bytes([0x01, 0x80, 0, 0, 0, 0]) + bytes([0x00, 0x80, 0, 0, 0, 0]) * 3000)
        with pytest.raises(WsClosed) as e:
            await asyncio.wait_for(ws.recv(), 5)
        assert e.value.code in (1009, 1006)
        # connections that say nothing: at most max_pending wait, and only for a short time
        idle = [await connect("127.0.0.1", port) for _ in range(3)]
        await asyncio.sleep(0.1)
        assert (await refused(port, hello()))["code"] == "too_many"
        await asyncio.sleep(1.2)
        assert srv._n_pending == 0
        for w in idle:
            with pytest.raises(WsClosed):
                await asyncio.wait_for(w.recv(), 5)

    with_server(synth, tmp_path, go, max_pending=3, hello_timeout_s=1.0, token=None)


def test_connection_cap(synth, tmp_path):
    async def go(srv, port):
        held = [await asyncio.open_connection("127.0.0.1", port) for _ in range(5)]
        await asyncio.sleep(0.1)
        with pytest.raises((WsClosed, ConnectionError)):
            await connect("127.0.0.1", port)
        assert srv.counts["refused_tcp"] >= 1
        for _, w in held:
            w.close()
        await asyncio.sleep(0.2)
        assert (await fetch_health(f"http://127.0.0.1:{port}"))["instance"] == srv.instance

    with_server(synth, tmp_path, go, max_connections=5)


def test_frame_size_cap_after_the_hello(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k")
        await ph._open()
        await asyncio.wait_for(ph.up.wait(), 5)
        await ph.ws.send(b"x" * 200_000)
        await asyncio.wait_for(ph._reader, 5)
        assert ph.ws.closed and srv.session is not None  # the session waits for the phone to come back

    with_server(synth, tmp_path, go, max_message_bytes=100_000, resume_timeout_s=0.2)


@pytest.mark.parametrize("kw,why", [({"max_session_s": 1.0}, "limit_time"), ({"max_frames": 9}, "limit_frames"), ({"max_session_bytes": 60_000}, "limit_bytes"),
                                    ({"min_free_bytes": 2 ** 60}, "limit_disk")])
def test_session_limits_end_it_cleanly(synth, tmp_path, kw, why):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k")
        rep = await ph.run(session_frames(synth["session"], 24), timeout=60)
        return rep["final"]

    f = with_server(synth, tmp_path, go, **kw)
    assert f["stopped_by"] == why and not f["error"] and f["n_frames"] < 24


def test_a_phone_that_only_pings_is_ended(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k")
        await ph._open()
        t = asyncio.create_task(ph._pinger())
        await asyncio.wait_for(ph.finished.wait(), 20)
        t.cancel()
        assert ph.final["stopped_by"] == "no_frames" and ph.final["n_frames"] == 0
        assert (await FakePhone("127.0.0.1", port, token="k", realtime=False).run(session_frames(synth["session"], 6)))["final"]["n_frames"] == 6

    with_server(synth, tmp_path, go, no_frame_timeout_s=1.5)


# ---------------------------------------------------------------- broken input (QA L-006 L1-L3)
def test_bad_frames_and_messages_cost_only_themselves(synth, tmp_path):
    fr = session_frames(synth["session"], 20)
    good = fr[8]["jpeg"]
    fr[8] = {**fr[8], "jpeg": b"\xff\xd8\xff\xe0" + b"junk" * 100}
    fr[11] = {**fr[11], "jpeg": good[: len(good) // 2]}  # cut in the middle
    big = "1" + "0" * 400

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k")
        t = asyncio.create_task(ph.run(fr))
        await asyncio.wait_for(ph.up.wait(), 5)
        await asyncio.sleep(0.3)
        for m in ('{"type":"clock","samples":5}', '{"type":"clock","samples":{"a":1}}', '{"type":"shown","map_id":%s}' % big, '{"type":"ping"}', '{"type":"ping","t0":%s}' % big,
                  "[" * 100_000, "null", '{"type":"stop","last_seq":"x"}'):
            await ph.ws.send(m)
        for tc, ts in ((1e300, 1e300), (1e10, 1e10), (0.0, 0.0), (1e10, ph.now())):  # out of range, or a duplicate of frame 0
            await ph.ws.send(P.pack({"type": "frame", "seq": 0, "t_capture": tc, "t_send": ts, "w": fr[0]["w"], "h": fr[0]["h"]}, good))
        rep = await t
        return rep, ph, srv.last_result

    rep, ph, res = with_server(synth, tmp_path, go)
    assert rep["n_connects"] == 1 and rep["final"]["error"] is None and rep["final"]["n_frames"] == 18
    assert res["source"]["rejected"] == {"bad_image": 2} and res["source"]["lost"] == 0
    assert sum(e["event"] == "protocol_error" for e in res["events"]) >= 8
    assert (Path(res["session_dir"]) / "meta.json").is_file() and replay(res["session_dir"])["same"]


def test_wild_capture_times_are_dropped(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", realtime=False)
        await ph._open()
        await asyncio.wait_for(ph.up.wait(), 5)
        f, t = session_frames(synth["session"], 8), ph.now()
        for k, x in enumerate(f):
            tc = {2: 1e10, 3: 0.0, 5: 9e10}.get(k, t + 250 * k)
            await ph.ws.send(P.pack({"type": "frame", "seq": k, "t_capture": tc if k != 3 else -0.0, "t_send": tc if k != 3 else t, "w": x["w"], "h": x["h"]}, x["jpeg"]))
        await ph.ws.send(P.dumps({"type": "stop", "last_seq": 7}))
        await asyncio.wait_for(ph.finished.wait(), 30)
        return ph.final, srv.last_result

    # phone clock far from 0, so that 0.0 is a wild value too
    orig = FakePhone.__init__.__defaults__
    FakePhone.__init__.__defaults__ = (orig[0], 5e6) + orig[2:]
    try:
        final, res = with_server(synth, tmp_path, go)
    finally:
        FakePhone.__init__.__defaults__ = orig
    assert final["error"] is None and final["n_frames"] == 5 and res["source"]["rejected"] == {"bad_time": 3}
    assert (Path(res["session_dir"]) / "meta.json").is_file()


# ---------------------------------------------------------------- the result after a lost connection (QA L-006 M2)
def test_result_is_kept_for_a_phone_that_was_away(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", realtime=False)
        ph.last_seq = 11
        await ph._open()
        await asyncio.wait_for(ph.up.wait(), 5)
        t = ph.now()
        for k, x in enumerate(session_frames(synth["session"], 12)):
            await ph.ws.send(P.pack({"type": "frame", "seq": k, "t_capture": t + 250 * k, "t_send": t + 250 * k, "w": x["w"], "h": x["h"]}, x["jpeg"]))
        await ph.ws.send(P.dumps({"type": "stop", "last_seq": 11}))
        sess = srv.session
        while sess.stopped_by is None:
            await asyncio.sleep(0.01)
        ph.ws.abort()
        await asyncio.wait_for(sess.done.wait(), 30)
        assert srv.session is None
        await ph._wait_final(20)
        return ph

    ph = with_server(synth, tmp_path, go)
    assert ph.final["n_frames"] == 12 and ph.final["error"] is None and ph.n_connects == 2 and not ph.errors


# ---------------------------------------------------------------- T2 between the frames (SERVE_T2=1)
def test_segments_are_refined_while_no_frame_waits(synth, tmp_path):
    async def go(srv, port):
        rep = await FakePhone("127.0.0.1", port, token="k").run(session_frames(synth["session"]))
        return rep, srv.last_result

    rep, res = with_server(synth, tmp_path, go, t2=True, t2_backend="stub")
    t2 = res["t2_segments"]
    assert not rep["final"]["error"] and t2["segments"] and all(s["error"] is None and s["n_pieces"] > 1 for s in t2["segments"])
    assert replay(res["session_dir"])["same"]  # the live map does not depend on it


# ---------------------------------------------------------------- tunnel wrapper
FAKE_CF = r'''#!/usr/bin/env bash
echo "$* HF_TOKEN=${HF_TOKEN:-none}" >> "$(dirname "$0")/calls.txt"
n=$(wc -l < "$(dirname "$0")/calls.txt")
echo "2026-12-22T00:00:00Z INF Thank you for trying Cloudflare Tunnel." >&2
echo "2026-12-22T00:00:00Z INF Requesting new quick Tunnel on trycloudflare.com..." >&2
if [ "$n" = 1 ]; then echo '2026-12-22T00:00:01Z ERR failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel": 429' >&2; exit 1; fi
echo "2026-12-22T00:00:01Z INF +--------------------------------------------------------------+" >&2
echo "2026-12-22T00:00:01Z INF |  https://some-random-words-$n.trycloudflare.com              |" >&2
if [ "$n" = 2 ]; then sleep 60; fi   # address, but no connection (outgoing UDP blocked)
echo "2026-12-22T00:00:02Z INF Registered tunnel connection connIndex=0 connection=abc event=0 ip=198.41.200.1 location=arn01 protocol=http2" >&2
exec sleep 600
'''


def test_tunnel_address_retry_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "secret")
    cf = tmp_path / "cloudflared"
    cf.write_text(FAKE_CF)
    cf.chmod(0o755)
    lines = []

    async def go():
        t = Tunnel(str(cf), 8000, lines.append, tmp_path / "cf.txt", wait_s=1.5, pauses=(0, 0, 0))
        assert await t.start() == "https://some-random-words-3.trycloudflare.com"  # 1: refused, 2: never connected
        assert not t.dead()
        t.proc.kill()
        await t.proc.wait()
        assert t.dead()
        await t.stop()
        assert await t.start() == "https://some-random-words-4.trycloudflare.com"
        p = t.proc
        await t.stop()
        assert p.returncode is not None and t.dead()
        with pytest.raises(TunnelError, match="cannot run"):
            await Tunnel(str(tmp_path / "nothing"), 1, lines.append, tmp_path / "cf.txt", pauses=()).start()

    asyncio.run(go())
    calls = (tmp_path / "calls.txt").read_text()
    assert "--protocol auto --url http://127.0.0.1:8000 HF_TOKEN=none" in calls and "--protocol http2" in calls and "secret" not in calls
    assert any("429" in x for x in lines)  # the reason is in the job log
    assert not URL_RE.search('"https://api.trycloudflare.com/tunnel"')


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_wss_to_a_name_that_only_we_can_resolve(synth, tmp_path):
    """The self check's way when the local DNS does not know the new name yet: IP address + TLS name."""
    host = "some-random-words.trycloudflare.com"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}",
                    "-keyout", str(tmp_path / "k.pem"), "-out", str(tmp_path / "c.pem")], check=True, capture_output=True)

    async def go(srv, port):
        ph = FakePhone(host, port, token="k", ssl=ssl.create_default_context(cafile=str(tmp_path / "c.pem")), addr="127.0.0.1", realtime=False)
        return await ph.run(session_frames(synth["session"], 8))

    assert with_server(synth, tmp_path / "o", go, cert=tmp_path / "c.pem", key=tmp_path / "k.pem")["final"]["n_frames"] == 8
    assert split_url("https://a-b.trycloudflare.com/#t=x_-1") == ("a-b.trycloudflare.com", 443, True, "x_-1")


# ---------------------------------------------------------------- the whole stage
STUBS = r'''
FFPY="$(command -v python3)"; HUBPY="$FFPY"
s_env() { echo "env (stub)"; }
s_serve_base() { echo "base (stub)"; }
s_bootstrap() { echo "bootstrap ${BOOT_ARGS[*]} envs=$PW_BOOT_ENVS" >> "$PW_HOME/calls.txt"; }
'''


def entry(tmp: Path, env: dict, stubs=STUBS, wrap: str = "") -> subprocess.Popen:
    """``wrap``: the shell line of the job's command, with {} for the entry script."""
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "patchwork").symlink_to(REPO)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN", "LIVE_", "SERVE_", "PW_REPO", "PATCHWORK_PY", "DRY_", "RUN_", "CLOUDFLARED"))}
    e.update({"PW_HOME": str(home), "STAGE": "serve", "SERVE_MODE": "cpu", "NO_UPLOAD": "1", **env})
    if stubs:
        (tmp / "stubs.sh").write_text(stubs)
        e["PW_TEST_STUBS"] = str(tmp / "stubs.sh")
    return subprocess.Popen(["/bin/bash", "-c", wrap.format(ENTRY)] if wrap else ["bash", str(ENTRY)], env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


class Output:
    def __init__(self, p):
        self.p, self.lines = p, []
        threading.Thread(target=lambda: [self.lines.append(x.rstrip("\n")) for x in p.stdout], daemon=True).start()

    def wait(self, pattern: str, timeout: float = 90.0) -> str:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for x in list(self.lines):
                if re.search(pattern, x):
                    return x
            time.sleep(0.05)
        raise AssertionError(f"no line {pattern!r} in:\n" + "\n".join(self.lines[-60:]))


@pytest.mark.parametrize("mode", ["cpu", "gpu"])
def test_serve_stage_end_to_end_without_photos(synth, tmp_path, mode):
    """Self check, two phones, SIGTERM. gpu = the gpu mode's path (bootstrap stub, resident worker kept) with SYN-PTS on the cpu."""
    env = {"SERVE_PUBLIC": "local", "SERVE_MINUTES": "5"}
    if mode == "gpu":
        env.update(LIVE_METHOD="SYN-PTS", LIVE_DEVICE="cpu")
    p = entry(tmp_path, {"SERVE_MODE": mode, **env})
    o = Output(p)
    try:
        o.wait(r"^SELFCHECK=ok frames=24 ")
        i = next(k for k, x in enumerate(o.lines) if x.startswith("SELFCHECK=ok"))  # the key is told only after the check (L4)
        assert not any("#t=" in x for x in o.lines[:i]) and any(x.startswith("TUNNEL_URL=http://127.0.0.1:") for x in o.lines[:i])
        url = o.wait(r"^READY: ").split("PHONE_URL=")[1]
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/#t=[\w-]{16}", url)
        host, port, _, key = split_url(url)
        pub, live = tmp_path / "home" / "run" / "public", tmp_path / "home" / "run" / "live"
        for k in (1, 2):
            f = session_frames(synth["session"], 16)
            assert asyncio.run(FakePhone(host, port, token=key).run(f))["final"]["n_frames"] == 16
            line = o.wait(rf"^SESSION {k}: ")
            assert re.search(r"frames=16 e2e_newest_median=\d+ms uplink=-?\d+ms server=\d+ms downlink=-?\d+ms .*ended_by=phone error=None", line), line
        log = live / "_work" / "resident_worker.log"
        assert log.read_text().count("=== start") == 1  # one model load for all sessions
        if mode == "cpu":  # the third phone is still filming when the job is told to end
            def film():
                try:
                    asyncio.run(FakePhone(host, port, token=key).run(session_frames(synth["session"])))
                except (ConnectionError, OSError):
                    pass  # the server is gone, as intended

            threading.Thread(target=film, daemon=True).start()
            time.sleep(4)
        p.send_signal(signal.SIGTERM)
        assert p.wait(60) == 0
    finally:
        if p.poll() is None:
            p.kill()
    o.wait(r"^SERVE=ended\(ok, signal SIGTERM\) sessions=" + ("3" if mode == "cpu" else "2") + " photos_left_on_disk=0", 5)
    assert not live.exists() and not [q for q in (tmp_path / "home").glob("run/**/*.jpg")]
    names = {q.relative_to(pub).as_posix() for q in pub.rglob("*") if q.is_file()}
    want = {f"{d}/{f}" for d in ("selfcheck", "session_01", "session_02") for f in ("latency.json", "run.json", "clock.json", "map_points.npz", "timeline.html")}
    assert want <= names and {"MANIFEST.txt", "serve.log", "serve_status.json", "job/status.json"} <= names
    assert all(re.fullmatch(r"(session_0\d|selfcheck|job)/[\w.]+|MANIFEST\.txt|serve\.log|serve_status\.json", n) for n in names), names
    for n in names:  # no picture under any name, and not the key
        data = (pub / n).read_bytes()
        assert not data.startswith((b"\xff\xd8", b"\x89PNG")) and key.encode() not in data, n
    r = json.loads((pub / "session_01" / "latency.json").read_text())
    assert "session_dir" not in r and r["newest_frame"]["e2e_newest_median_ms"] > 0 and not r["error"]
    assert "session_01/map_points.npz" in (pub / "MANIFEST.txt").read_text() and json.loads((pub / "serve_status.json").read_text())["state"] == "ok"
    if mode == "gpu":
        assert "--no-weights envs=ff" in (tmp_path / "home" / "calls.txt").read_text()
    o.wait(r"done: ok", 5)


def test_what_a_phone_writes_about_itself_is_reduced_to_known_fields(synth, tmp_path):
    """QA L-007 M1: free values of the hello reached latency.json."""
    blob = "/9j/4AAQSkZJRgABAQ" * 60

    class Odd(FakePhone):
        def hello(self):
            h = super().hello()
            if "capture" in h:
                h["capture"].update(thumb=blob, reference_space=blob, quality=blob, long_side=[blob], fps=2)
                h["device"].update(ua="Mozilla/5.0 " + blob, model="SM-S911B \u0000\u00ff\ud55c" + blob, id=blob, platform=blob, extra={"a": blob})
                h["clock"]["note"], h["note"] = blob, blob
            return h

    async def go(srv, port):
        ph = Odd("127.0.0.1", port, token="k", realtime=False)
        t = asyncio.create_task(ph.run(session_frames(synth["session"], 8)))
        await asyncio.wait_for(ph.up.wait(), 5)
        for m in ({"type": "ping", "t0": blob}, {"type": "stop", "last_seq": blob}, {"type": blob}, {"type": "clock", "samples": [[blob, 1, 2, 3]]}):
            await ph.ws.send(P.dumps(m))
        await ph.ws.send(P.pack({"type": blob}, b"x"))
        await ph.ws.send(P.pack({"type": "frame", "seq": blob}, b"\xff\xd8\xff"))
        assert (await t)["final"]["n_frames"] == 8
        while srv.results.empty():
            await asyncio.sleep(0.01)
        return srv.results.get_nowait()

    sess, res = with_server(synth, tmp_path, go)
    assert set(res["device"]) == {"id", "model", "platform", "ua"} and set(res["capture"]) == {"mode", "fps", "long_side", "quality", "reference_space", "source", "pace"}  # the last two are names out of a fixed list (L-010)
    assert res["capture"]["fps"] == 2 and res["capture"]["quality"] is res["capture"]["reference_space"] is res["device"]["platform"] is None
    assert res["device"]["model"].startswith("SM-S911B") and len(res["device"]["model"]) <= 40 and len(res["device"]["ua"]) <= 200
    write_public(tmp_path / "public" / "session_01", sess, res)
    for p in (tmp_path / "public" / "session_01").iterdir():
        if p.suffix != ".npz":  # nowhere more than the start of a name
            assert blob[:220] not in p.read_text(encoding="utf-8"), p.name
    assert not any("/9j/" in str(e) for e in res["events"]) and len(res["events"]) >= 5
    long = write_public.__globals__["short_text"]({"error": "x" * 9000, "a": [("y" * 900, 1.5, None, True)]})
    assert len(long["error"]) == 400 and len(long["a"][0][0]) == 400 and long["a"][0][1:] == [1.5, None, True]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_to_the_outer_shell_of_the_job_command(synth, tmp_path, sig):
    """QA L-007 M3: the command of the job JSON (bash -c '...; ... && exec bash entry'); the platform knows only this process."""
    p = entry(tmp_path, {"SERVE_PUBLIC": "local", "SERVE_MINUTES": "5"}, wrap="set -e; true; mkdir -p /tmp && true && exec bash {}")
    o = Output(p)
    run = tmp_path / "home" / "run"
    try:
        host, port, _, key = split_url(o.wait(r"^READY: ").split("PHONE_URL=")[1])

        def film():
            try:
                asyncio.run(FakePhone(host, port, token=key).run(session_frames(synth["session"])))
            except (ConnectionError, OSError):
                pass

        threading.Thread(target=film, daemon=True).start()
        time.sleep(4)
        assert len(list((run / "live" / "zz-misc").rglob("*.jpg"))) >= 5  # photos are there while it films
        p.send_signal(sig)
        assert p.wait(60) == 0
    finally:
        if p.poll() is None:
            p.kill()
    o.wait(r"signal: ending", 5), o.wait(r"^SERVE=ended\(ok, signal SIGTERM\) sessions=1 photos_left_on_disk=0", 5), o.wait(r"done: ok", 5)
    assert not (run / "live").exists() and not list(run.rglob("*.jpg"))
    assert (run / "public" / "session_01" / "latency.json").is_file()
    assert subprocess.run(["pgrep", "-f", f"live.net.serve.*{run}"], capture_output=True).returncode == 1  # no server left behind


def test_photos_are_gone_before_the_upload(tmp_path, monkeypatch):
    """QA L-007 L1: numbers, then delete, then the (slow) upload; also when writing the numbers fails."""
    from types import SimpleNamespace

    from live.net import serve

    async def go():
        s = serve.Serve(serve.parse_args(["--mode", "cpu", "--run", str(tmp_path / "run"), "--tag", "serve-t"]))
        s.checked, seen = True, []
        s.srv = LiveServer(ServerConfig(out=s.run_dir / "live"))
        left = lambda: sorted(p.name for p in s.run_dir.rglob("*.jpg"))  # noqa: E731

        async def one(sess, res):
            seen.append(("numbers", left()))
            if res == "bad":
                raise RuntimeError("no numbers")

        async def upload(state="running"):
            seen.append(("upload", left()))

        s._one, s._upload = one, upload
        t = asyncio.create_task(s._sessions())
        for res in ("ok", "bad"):
            d = s.run_dir / "live" / "zz-misc" / res
            for q in (d / "rgb" / "1.jpg", s.run_dir / "live" / "_work" / "t2seg" / "2.jpg"):
                q.parent.mkdir(parents=True)
                q.write_bytes(b"x")
            sess = SimpleNamespace(rec=SimpleNamespace(dir=d), state=1, snap=1, cleaned=asyncio.Event(), derived_left=None)
            s.srv.results.put_nowait((sess, res))
            await asyncio.sleep(0.2)
            assert seen[-1][0] == "numbers"  # the upload waits for the server's own clean-up (L-009 F2)
            sess.derived_left = s.srv.clean_work()
            sess.cleaned.set()
            await asyncio.wait_for(s.srv.results.join(), 5)
        t.cancel()
        assert seen == [("numbers", ["1.jpg", "2.jpg"]), ("upload", [])] * 2 and s._photos() == 0

    asyncio.run(go())


def test_photos_are_deleted_when_the_server_itself_is_killed(synth, tmp_path):
    p = entry(tmp_path, {"SERVE_PUBLIC": "local", "SERVE_MINUTES": "5"})
    o = Output(p)
    live = tmp_path / "home" / "run" / "live"
    try:
        host, port, _, key = split_url(o.wait(r"^READY: ").split("PHONE_URL=")[1])

        def film():
            try:
                asyncio.run(FakePhone(host, port, token=key).run(session_frames(synth["session"])))
            except Exception:  # noqa: BLE001 - its server is killed
                pass

        threading.Thread(target=film, daemon=True).start()
        end = time.monotonic() + 20
        while not list((live / "zz-misc").rglob("*.jpg")) and time.monotonic() < end:
            time.sleep(0.05)
        subprocess.run(["pkill", "-9", "-f", f"live.net.serve.*{tmp_path}"], check=True)
        assert p.wait(60) == 1
    finally:
        if p.poll() is None:
            p.kill()
    assert not live.exists() and not any("PHOTOS=NOT" in x for x in o.lines)


def test_a_wrong_repo_stops_before_the_installation(tmp_path):
    hub = tmp_path / "fake" / "huggingface_hub"
    hub.mkdir(parents=True)
    (hub / "__init__.py").write_text("from . import errors\nclass HfApi:\n    def __init__(self, token=None): pass\n"
                                     "    def repo_info(self, *a, **k): raise errors.RepositoryNotFoundError()\n")
    (hub / "errors.py").write_text("class RepositoryNotFoundError(Exception): pass\n")
    p = entry(tmp_path, {"SERVE_MODE": "gpu", "PYTHONPATH": str(tmp_path / "fake")}, stubs=STUBS + "NO_UPLOAD=0; OUT_REPO=a/not-there\n")
    o = Output(p)
    assert p.wait(60) == 1
    o.wait(r"OUT_REPO=fail\(refused: dataset repo a/not-there does not exist", 5), o.wait(r"^SERVE=fail\(step base\)", 5)
    assert not (tmp_path / "home" / "calls.txt").exists()


@pytest.mark.parametrize("env,ok", [
    ({"SERVE_MODE": "gpu", "SPENT_USD": "29.5", "SERVE_MINUTES": "600", "JOB_TIMEOUT_MIN": "700"}, False),  # the QA's case
    ({"SERVE_MODE": "gpu", "SPENT_USD": "28.3"}, False), ({"SERVE_MODE": "gpu", "SPENT_USD": "28.2"}, True),  # 60 min x 1.80
    ({"SPENT_USD": "29.98"}, True), ({"SPENT_USD": "29.995"}, False)])  # cpu 0.01
def test_a_job_that_could_pass_the_cap_is_not_started(tmp_path, env, ok):
    p = entry(tmp_path, {"STAGE": "dry", "DRY_SERVE": "1", "BUDGET_CAP_USD": "30", **env}, stubs=None)
    out, _ = p.communicate(timeout=30)
    steps = (tmp_path / "home" / "run" / "timings.csv").read_text().splitlines()[1:]
    assert (p.returncode, bool(steps), "STOP: SPENT_USD=" in out) == ((0, True, False) if ok else (3, False, True)), out


def test_over_the_cap_nothing_runs(tmp_path):
    o = Output(p := entry(tmp_path, {"SERVE_MODE": "gpu", "SPENT_USD": "29"}))
    assert p.wait(30) == 3
    o.wait(r"done: stopped:budget_before_serve", 5)
    assert not (tmp_path / "home" / "calls.txt").exists() and not any("start env" in x for x in o.lines)


def test_one_address_cannot_take_all_waiting_places(synth, tmp_path):
    async def go(srv, port):
        idle = [await connect("127.0.0.1", port) for _ in range(3)]
        await asyncio.sleep(0.1)
        assert (await refused(port, hello()))["code"] == "too_many" and srv._n_pending == 3
        await asyncio.sleep(1.2)
        assert not srv._pending
        for w in idle:
            w.abort()

    with_server(synth, tmp_path, go, max_pending_client=3, hello_timeout_s=1.0)


def test_a_failing_download_stops_with_the_reason(tmp_path):
    good = tmp_path / "file"
    good.write_text("#!/bin/sh\necho cloudflared version test\n")
    for name, url, word in (("a", f"file://{good}", r"^CLOUDFLARED=fail\(sha256 "), ("b", "file:///does/not/exist", r"^CLOUDFLARED=fail\(download, curl exit 37")):
        o = Output(p := entry(tmp_path / name, {"SERVE_MODE": "gpu", "CLOUDFLARED_URL": url}))
        assert p.wait(60) == 1
        o.wait(word, 5), o.wait(r"^SERVE=fail\(step cloudflared\)", 5), o.wait(r"done: failed:cloudflared", 5)
        assert not (tmp_path / name / "home" / "calls.txt").exists()  # nothing was installed for money
        assert (tmp_path / name / "home" / "run" / "public" / "job" / "cloudflared.log").is_file()


def test_no_tunnel_is_a_clear_failure(tmp_path):
    cf = tmp_path / "cloudflared"
    cf.write_text("#!/bin/sh\n[ \"$1\" = --version ] && exit 0\necho 'ERR no way out' >&2\nexit 1\n")
    cf.chmod(0o755)
    p = entry(tmp_path, {"CLOUDFLARED_BIN": str(cf), "SERVE_MINUTES": "0"})
    o = Output(p)
    o.wait(r"^TUNNEL=failed\(try 1/5: cloudflared ended with code 1\)")
    o.wait(r"cloudflared\| ERR no way out", 5)
    p.send_signal(signal.SIGTERM)  # during the pauses between the tries
    assert p.wait(30) == 0
    o.wait(r"^SERVE=ended\(ok, signal SIGTERM\)", 5)


def test_the_job_ends_before_its_timeout(tmp_path):
    cf = tmp_path / "cloudflared"
    cf.write_text("#!/bin/sh\nexec sleep 600\n")
    cf.chmod(0o755)
    p = subprocess.run([sys.executable, "-m", "live.net.serve", "--mode", "cpu", "--run", str(tmp_path / "r"), "--tag", "serve-t", "--minutes", "0",
                        "--cloudflared", str(cf), "--hard-end", str(time.time() + 6)], cwd=str(REPO), capture_output=True, text=True, timeout=90)
    assert p.returncode == 6 and "SELFCHECK=fail(time" in p.stdout and "SERVE=ended(time" in p.stdout, p.stdout


@pytest.mark.parametrize("env,msg", [
    ({"SERVE_MODE": "tpu"}, "SERVE_MODE must be"), ({"SERVE_T2": "yes"}, "SERVE_T2 must be"), ({"SERVE_MINUTES": "x"}, "SERVE_MINUTES must be"),
    ({"JOB_TIMEOUT_MIN": "5"}, "JOB_TIMEOUT_MIN must be"), ({"SERVE_PUBLIC": "local", "NO_UPLOAD": "0", "OUT_REPO": "a/b", "HF_TOKEN": "t"}, "test path"),
    ({"RUN_TAG": "../x"}, "RUN_TAG"), ({"NO_UPLOAD": "0"}, "OUT_REPO"),
])
def test_serve_settings_are_checked(tmp_path, env, msg):
    p = entry(tmp_path, env, stubs=None)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 2 and msg in out, out


def test_serve_dry_plan(tmp_path):
    p = entry(tmp_path, {"STAGE": "dry", "DRY_SERVE": "1", "SERVE_MODE": "gpu"}, stubs=None)
    out, _ = p.communicate(timeout=30)
    steps = [x.split(",")[0] for x in (tmp_path / "home" / "run" / "timings.csv").read_text().splitlines()[1:]]
    assert p.returncode == 0 and steps == ["env", "unpack", "base", "cloudflared", "bootstrap", "live_weights", "serve"], out


def test_no_people_notice_is_on_the_page():
    page = (REPO / "live" / "net" / "web" / "index.html").read_text(encoding="utf-8")
    assert "사람이 없는 본인 공간만 찍어 주세요" in page and "가장 새 프레임" in page
