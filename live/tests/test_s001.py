"""S-001: the server inside a Hugging Face Space, and the switch for the GPU. The Hub is made up (hub_stub): what the real one answers is NOT tested here."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from live.net import server as S
from live.net import space
from live.net.fake_phone import FakePhone, session_frames
from live.net.gpu import GpuSwitch, Hub, HubError, space_url
from live.tests.hub_stub import FakeHub

REPO = Path(__file__).resolve().parents[2]
KEY = "a-fixed-key-0123456789"
TOKEN = "hub-token-of-the-test"


@pytest.fixture
def hub():
    h = FakeHub()
    yield h
    h.stop()


def ask(url, verb="GET", key=KEY, body=None, raw=None, headers=None):
    """-> (status, headers, body)"""
    h = {**({"Authorization": f"Bearer {key}"} if key else {}), **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})}

    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    rq = urllib.request.Request(url, method=verb, headers=h, data=raw if raw is not None else json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), Stay()).open(rq, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Proc:
    """``python -m live.net.space`` as the Dockerfile starts it."""

    def __init__(self, tmp, **env):
        self.port = free_port()
        self.run, self.out = tmp / f"run{self.port}", tmp / f"log{self.port}.txt"
        e = {k: v for k, v in os.environ.items() if not k.startswith(("LIVE_", "SPACE_", "HF_"))}
        e.update({"PORT": str(self.port), "LIVE_RUN": str(self.run), "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(REPO), "LIVE_KEY": KEY, **env})
        self.p = subprocess.Popen([sys.executable, "-m", "live.net.space"], env=e, cwd=REPO, stdout=open(self.out, "w"), stderr=subprocess.STDOUT)
        self.url = f"http://127.0.0.1:{self.port}"

    @property
    def log(self):
        return self.out.read_text()

    def until(self, text, timeout=120):
        end = time.monotonic() + timeout
        while text not in self.log:
            assert time.monotonic() < end and self.p.poll() is None, self.log[-3000:]
            time.sleep(0.1)
        return self

    def stop(self):
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGTERM)
        return self.p.wait(60)


# ---------------------------------------------------------------------------------------------- settings
@pytest.mark.parametrize("env, says", [({}, "LIVE_KEY"), ({"LIVE_KEY": "short"}, "LIVE_KEY"), ({"LIVE_KEY": KEY + " x"}, "LIVE_KEY"), ({"LIVE_KEY": KEY, "LIVE_ROLE": "x"}, "LIVE_ROLE"),
                                       ({"LIVE_KEY": KEY, "LIVE_MAX_MIN": "sixty"}, "LIVE_MAX_MIN"), ({"LIVE_KEY": KEY, "LIVE_IDLE_MIN": "nan"}, "LIVE_IDLE_MIN"), ({"LIVE_KEY": KEY, "LIVE_ENGINE": "FF-VG"}, "LIVE_ENGINE"),
                                       ({"LIVE_KEY": KEY, "LIVE_GPU_SPACE": "a/b", "LIVE_GPU_URL": "https://x.hf.space/evil; script-src *"}, "LIVE_GPU_URL"), ({"LIVE_KEY": KEY, "LIVE_ROLE": "engine", "LIVE_ENTRANCE": "*"}, "LIVE_ENTRANCE")])
def test_bad_settings_do_not_start(env, says):
    with pytest.raises(ValueError, match=says):
        space.Settings(env)


def test_without_a_key_the_program_ends(tmp_path):
    p = Proc(tmp_path, LIVE_KEY="")
    assert p.p.wait(60) == space.EXIT_SETTINGS and "LIVE_KEY" in p.log


def test_address_of_a_space():
    assert space_url("banahdang/patchwork-live") == "https://banahdang-patchwork-live.hf.space"
    for bad in ("x", "a/b/c", "../x", "a/b?c", ""):
        with pytest.raises(ValueError):
            Hub(bad, TOKEN)
    with pytest.raises(ValueError):
        Hub("a/b", TOKEN, "http://example.com")


# ---------------------------------------------------------------------------------------------- the switch
def switch(hub, can=True, t=None, **kw):
    lines = []
    s = GpuSwitch(Hub("me/gpu", TOKEN, hub.url), "https://me-gpu.hf.space", can, log=lines.append, **({"clock": lambda: t[0]} if t else {}), **kw)
    s.lines = lines
    return s


def test_only_on_restarts(hub):
    async def go():
        t = [1000.0]
        s = switch(hub, t=t)
        for stage in ("PAUSED", "SLEEPING", "STOPPED", "RUNTIME_ERROR", "NEW_WORD", "RUNNING", "BUILDING"):  # looking and watching, in every state
            hub.stage = stage
            t[0] += 100
            await s.status()
            await s.step()
        assert hub.asked("restart") == 0
        hub.stage = "PAUSED"
        t[0] += 100
        code, o = await s.on()
        assert code == 200 and o["state"] == "starting" and o["billed"] is True and hub.asked("restart") == 1
        for stage in ("BUILDING", "APP_STARTING", "RUNNING"):  # asked for twice: a running session is not restarted
            hub.stage = stage
            t[0] += 10
            assert (await s.on())[0] == 200
        assert hub.asked("restart") == 1
        t[0] += 600
        o = await s.status()
        assert o["state"] == "on" and o["spent_usd"] == pytest.approx(1.8 * o["billed_s"] / 3600)
        assert (await s.off())[1]["state"] == "off" and hub.stage == "PAUSED"
        assert TOKEN not in " ".join(s.lines)
    asyncio.run(go())


def test_the_hub_is_slow_to_show_it(hub):
    async def go():
        t = [1000.0]
        s = switch(hub, t=t)
        hub.after_restart = "PAUSED"
        assert (await s.on())[1]["state"] == "asked"
        assert (await s.on())[1]["state"] == "asked" and hub.asked("restart") == 1
        t[0] += 130
        assert (await s.status())["state"] == "off"  # it never came: say so
    asyncio.run(go())


def test_not_switched_on_when_something_is_wrong(hub):
    async def go():
        code, o = await switch(hub, can=False).on()
        assert code == 503 and "토큰" in o["message"]
        hub.hardware = "l40sx8"  # 23.50 an hour instead of 1.80
        code, o = await switch(hub).on()
        assert code == 409 and "l40sx8" in o["message"]
        hub.hardware = "l40sx1"
        hub.sleep_s, hub.fail = None, {"sleeptime": 403}  # no net below it
        code, o = await switch(hub).on()
        assert code == 502 and "권한" in o["message"] and TOKEN not in json.dumps(o)
        assert hub.asked("restart") == 0
        hub.fail = {}
        assert (await switch(hub).on())[0] == 200 and hub.sleep_s == 600
        for status in (307, 402, 500):  # a redirect is not followed: the token stays here
            hub.stage, hub.fail = "PAUSED", {"restart": status}
            code, o = await switch(hub).on()
            assert code == 502 and o["state"] == "off" and "secret" not in json.dumps(o)
        hub.fail = {"runtime": 500}
        o = await switch(hub).status()
        assert o["state"] == "unknown" and o["billed"] is None and o["known"] is False
    asyncio.run(go())


def test_the_watch_pauses(hub):
    async def go():
        t = [1000.0]
        s = switch(hub, t=t, max_min=60, start_min=25)
        for stage in ("SLEEPING", "STOPPED"):  # any visitor would wake it
            hub.stage = stage
            await s.step()
            assert hub.stage == "PAUSED"
            t[0] += 5
        hub.stage = "RUNNING"
        await s.step()
        t[0] += 64 * 60
        await s.step()
        assert hub.stage == "RUNNING"
        t[0] += 2 * 60
        await s.step()
        assert hub.stage == "PAUSED"  # longer than the longest time
        hub.stage = "APP_STARTING"
        t[0] += 5
        await s.step()
        t[0] += 26 * 60
        await s.step()
        assert hub.stage == "PAUSED" and hub.asked("restart") == 0
        hub.stage = "BUILDING"  # costs nothing: left alone
        t[0] += 5
        await s.step()
        t[0] += 7200
        await s.step()
        assert hub.stage == "BUILDING"
    asyncio.run(go())


# ---------------------------------------------------------------------------------------------- over the network
def test_entrance_as_a_process(tmp_path, hub, synth):
    """Fixed port and key, the page at /, the switch only by POST with the key, a session, nothing left on the disk, nothing secret in the log."""
    p = Proc(tmp_path, LIVE_HUB_TOKEN=TOKEN, LIVE_GPU_SPACE="me/gpu", LIVE_GPU_URL="https://me-gpu.hf.space", LIVE_HUB_ENDPOINT=hub.url)
    try:
        p.until("SPACE=ready")
        code, h, _ = ask(p.url + "/?x=1", key=None)
        assert code == 302 and h["Location"] == "/app/"
        code, h, page = ask(p.url + "/app/", key=None)
        csp = h["Content-Security-Policy"]
        assert code == 200 and b'id="gpu"' in page and "connect-src 'self' https://me-gpu.hf.space ws: wss:" in csp and "frame-ancestors 'self' https://huggingface.co;" in csp
        hz = json.loads(ask(p.url + "/healthz", key=None)[2])
        assert hz["space"] == "entrance" and hz["needs_key"] is True
        about = json.loads(ask(p.url + "/api/server")[2])
        assert about["stand_in"] is True and about["uploads"] == "none" and about["gpu_switch"] is True and about["ends_at"] is None and about["price_per_h"] is None

        # nothing but the one request switches it on
        on, u = {"action": "on", "confirm": True}, p.url + "/api/gpu"
        for path in ("/", "/app/", "/healthz", "/api/server", "/api/gpu", "/api/gpu?action=on&confirm=true"):
            ask(p.url + path)
        assert ask(u, "POST", key=None, body=on)[0] == 401 and ask(u, "POST", key="wrong-key-0123456789", body=on)[0] == 401
        assert ask(u, "HEAD")[0] == 405 and ask(u, "PUT", body=on)[0] == 405 and ask(u, "OPTIONS", headers={"Origin": "https://evil.example"})[0] == 405
        for body in ({"action": "on"}, {"action": "on", "confirm": "true"}, {"action": "ON", "confirm": True}, {}, [1], "on"):
            assert ask(u, "POST", body=body)[0] == 400
        assert ask(u, "POST", raw=b"action=on&confirm=true", headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 400
        assert ask(u, "POST", raw=b"{" + b" " * 2000, headers={"Content-Type": "application/json"})[0] == 400
        assert hub.asked("restart") == 0 and hub.stage == "PAUSED"
        assert ask(u, "POST", body=on)[0] == 200 and hub.asked("restart") == 1
        assert json.loads(ask(u)[2])["state"] == "starting"
        assert ask(u, "POST", body={"action": "off"})[0] == 200 and hub.stage == "PAUSED"

        # everybody has the proxy's address: a stranger's wrong keys do not shut out the owner, and a made-up header does not help the stranger
        codes = [ask(u, key="wrong-key-0123456789", headers={"CF-Connecting-IP": f"9.9.9.{k}"})[0] for k in range(14)]
        assert codes[-1] == 429 and ask(u)[0] == 200

        async def film():
            ph = FakePhone("127.0.0.1", p.port, token=KEY, realtime=False)
            return await asyncio.wait_for(ph.run(session_frames(synth["session"])[:24], timeout=90), 120)
        rep = asyncio.run(film())
        assert rep["final"]["error"] is None and rep["final"]["n_frames"] == 24
        p.until("SESSION 1 disk: photos_left=0 derived_left=0")
        time.sleep(0.5)
        assert not [f for f in p.run.rglob("*") if f.is_file() and f.suffix not in (".log", ".pid", ".npz")], list(p.run.rglob("*"))
        assert not (p.run / "public").exists()
        procs = subprocess.run(["ps", "axeww"], capture_output=True, text=True).stdout  # the worker processes did not inherit them
        mine = [ln for ln in procs.splitlines() if "live.resident" in ln and str(p.run) in ln]
        assert mine and "PATH=" in mine[0] and not [ln for ln in mine if KEY in ln or TOKEN in ln]
    finally:
        code = p.stop()
    assert code == 0 and KEY not in p.log and TOKEN not in p.log and "UPLOAD" not in p.log


def test_engine_pauses_itself_when_not_used(tmp_path, hub):
    hub.stage = "RUNNING"
    p = Proc(tmp_path, LIVE_ROLE="engine", LIVE_HUB_TOKEN=TOKEN, SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_IDLE_MIN="0.12", LIVE_ENTRANCE="https://me-door.hf.space")
    try:
        p.until("SPACE=ready")
        i = json.loads(ask(p.url + "/api/server")[2])
        assert i["price_per_h"] == 1.8 and 0 < i["left_s"] <= 7.2 and i["gpu_switch"] is False
        # the entrance's page may read the answers, no other one
        for origin, ok in (("https://me-door.hf.space", True), ("https://evil.example", False), ("null", False)):
            code, h, _ = ask(p.url + "/api/server", "OPTIONS", key=None, headers={"Origin": origin})
            assert (code == 200 and "authorization" in h["Access-Control-Allow-Headers"]) if ok else (h["Access-Control-Allow-Origin"] is None and code == 405)
            assert ask(p.url + "/api/server", headers={"Origin": origin})[1]["Access-Control-Allow-Origin"] == (origin if ok else None)
        assert ask(p.url + "/api/gpu", "POST", body={"action": "on", "confirm": True})[0] in (404, 405)
        for _ in range(3):  # asking is not using
            ask(p.url + "/api/server")
            time.sleep(1)
        p.until("SPACE=paused itself", 40)
        assert hub.stage == "PAUSED" and hub.asked("restart") == 0 and "not used for" in p.log
    finally:
        p.stop()
    assert KEY not in p.log and TOKEN not in p.log


def test_engine_in_use_is_not_paused_but_has_a_longest_time(tmp_path, hub, synth):
    hub.stage = "RUNNING"
    p = Proc(tmp_path, LIVE_ROLE="engine", LIVE_HUB_TOKEN=TOKEN, SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_IDLE_MIN="0.07")
    try:
        p.until("SPACE=ready")

        async def film():
            ph = FakePhone("127.0.0.1", p.port, token=KEY)  # 12 s at its own pace, longer than the idle time
            return await asyncio.wait_for(ph.run(session_frames(synth["session"]), timeout=90), 120)
        assert asyncio.run(film())["final"]["n_frames"] == 48
        p.until("SPACE=paused itself", 40)
    finally:
        p.stop()
    hub.stage = "RUNNING"
    q = Proc(tmp_path, LIVE_ROLE="engine", LIVE_HUB_TOKEN=TOKEN, SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_MAX_MIN="0.02")  # the end comes while it is still getting ready
    try:
        q.until("SPACE=paused itself", 60)
        assert hub.stage == "PAUSED"
    finally:
        q.stop()


def test_engine_that_may_not_pause(tmp_path, hub):
    """A refused pause ends the program with an error (a failing Space is suspended); without a token it stays, and says so; a signal pauses nothing."""
    hub.fail = {"pause": 403}
    p = Proc(tmp_path, LIVE_ROLE="engine", LIVE_HUB_TOKEN=TOKEN, SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_IDLE_MIN="0.02")
    q = Proc(tmp_path, LIVE_ROLE="engine", SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_IDLE_MIN="0.02")
    try:
        assert p.p.wait(120) == space.EXIT_NOT_PAUSED and hub.asked("pause") == 3
        q.until("SPACE=ready")
        time.sleep(3)
        assert q.p.poll() is None and "cannot pause itself" in q.log
    finally:
        p.stop()
        assert q.stop() == 0
    assert hub.asked("pause") == 3


def test_a_server_as_before_has_none_of_this(tmp_path, synth):
    async def go():
        srv = S.LiveServer(S.ServerConfig(out=tmp_path, truth=synth["truth"], token=KEY))
        port = await srv.start()
        await srv.ready.wait()
        g = lambda *a, **k: asyncio.get_running_loop().run_in_executor(None, lambda: ask(f"http://127.0.0.1:{port}{a[0]}", *a[1:], **k))  # noqa: E731
        code, h, body = await g("/", key=None)
        assert code == 200 and b"<video" in body and h["Content-Security-Policy"] in S.HEADERS and "frame-ancestors" not in h["Content-Security-Policy"]
        assert (await g("/api/gpu"))[0] == 404 and (await g("/api/gpu", "POST", body={"action": "on", "confirm": True}))[0] == 405
        assert "space" not in json.loads((await g("/healthz", key=None))[2])
        await srv.stop()
    asyncio.run(go())


def test_hub_errors_say_nothing_secret(hub):
    async def go():
        hub.fail = {"runtime": 500}
        with pytest.raises(HubError) as e:
            await Hub("me/gpu", TOKEN, hub.url).runtime()
        assert TOKEN not in str(e.value) and "secret" not in str(e.value)
    asyncio.run(go())


def test_pages_at_a_fixed_address_may_read_the_answers(tmp_path):
    """F-005: LIVE_ORIGINS works for a Space too, next to LIVE_ENTRANCE."""
    from live.net.space import Settings, SpaceServe

    def made(**more):
        return SpaceServe(Settings({"LIVE_KEY": KEY, "LIVE_RUN": str(tmp_path / "r"), **more}))._net()["origins"]

    assert made() == () and made(LIVE_ORIGINS="https://a.netlify.app") == ("https://a.netlify.app",)
    assert made(LIVE_ENTRANCE="https://me-door.hf.space", LIVE_ORIGINS="https://a.netlify.app, https://me-door.hf.space") == ("https://me-door.hf.space", "https://a.netlify.app")
    with pytest.raises(ValueError, match="LIVE_ORIGINS"):
        made(LIVE_ORIGINS="*")
