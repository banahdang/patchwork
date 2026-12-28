"""F-002 / F-003a: the pages of live/app against the engine's own server on this machine (CPU stand-in method SYN: the 3D is a made-up
building, the transport is real), in headless Chrome. Not Safari, not a phone, not a GPU.

    python3 -m pytest -q live/app/tests/test_real.py          PW_SHOTS=<folder> also writes the screenshots

The server only hands out the old phone page today. The tests add live/app to its list of files IN THE TEST PROCESS (``app_files``): the
one change the engine needs (엔진_요청.md, 1). Everything else, the security headers included, is the server as it is.
"""

import asyncio
import io
import json
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from live.app.tests.test_app import CAMERA, CHROME, DESK, FLAGS, PHONE, SHOTS, sync_playwright
from live.controls import from_preset
from live.net import server as S
from live.net.serve import synthetic
from live.refiner import STUB_MODEL

pytestmark = pytest.mark.skipif(sync_playwright is None or CHROME is None or not shutil.which("ffmpeg"), reason="needs playwright, Chrome and ffmpeg")
APP = Path(__file__).resolve().parents[1]
CTYPE = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
KEY = "key-1"


def app_files():
    return {"/app/": (str(APP / "index.html"), CTYPE[".html"]), **{f"/app/{p.name}": (str(p), CTYPE[p.suffix]) for p in APP.iterdir() if p.suffix in CTYPE}}


class Engine:
    """The real LiveServer in its own thread and loop."""

    def __init__(self, out, truth, port=0, **kw):
        self.cfg = S.ServerConfig(out=out, truth=truth, token=KEY, port=port, **kw)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.srv = self.do(self._make())

    async def _make(self):
        s = S.LiveServer(self.cfg)
        await s.start()
        await s.ready.wait()
        return s

    def do(self, coro, timeout=120):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def cut(self):  # the network drops every open connection
        async def go():
            for ws in list(self.srv._conns):
                ws.abort()
        self.do(go())

    def stop(self):
        self.do(self.srv.stop())

    @property
    def url(self):
        return f"http://127.0.0.1:{self.srv.port}"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("world")
    syn = synthetic(root, 2000)
    d = root / "films"
    d.mkdir()
    rgb = sorted(next(root.rglob("rgb")).iterdir())
    for k, p in enumerate(rgb[:48]):
        shutil.copy(p, d / f"s{k:03d}{p.suffix}")
    ff = ["ffmpeg", "-loglevel", "error", "-y"]
    subprocess.run(ff + ["-framerate", "4", "-i", str(d / f"s%03d{rgb[0].suffix}"), "-r", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "마당.mp4")], check=True)
    # every picture of this film carries its own number as 10 black / white bars
    n = np.arange(300)
    raw = np.zeros((300, 640, 360), np.uint8)
    for b in range(10):
        raw[:, 64 * b: 64 * (b + 1)] = np.where((n >> b) & 1, 235, 20)[:, None, None]
    enc = ff + ["-f", "rawvideo", "-pix_fmt", "gray", "-s", "360x640", "-r", "30", "-i", "-"]
    subprocess.run(enc + ["-c:v", "libx264", "-g", "120", "-bf", "2", "-pix_fmt", "yuv420p", str(d / "code.mp4")], input=raw.tobytes(), check=True)
    subprocess.run(enc + ["-c:v", "libvpx", "-b:v", "1M", str(d / "code.webm")], input=raw.tobytes(), check=True)
    side = np.rot90(raw, 1, axes=(1, 2))  # stored lying on its side + a rotation note, as phones do
    subprocess.run(ff + ["-f", "rawvideo", "-pix_fmt", "gray", "-s", "640x360", "-r", "30", "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "side.mp4")], input=side.tobytes(), check=True)
    subprocess.run(ff + ["-display_rotation", "-90", "-i", str(d / "side.mp4"), "-c", "copy", str(d / "turned.mp4")], check=True)
    return {"truth": syn["truth"], "films": d}


@pytest.fixture(autouse=True)
def served(monkeypatch):
    monkeypatch.setattr(S, "STATIC", {**S.STATIC, **app_files()})


@contextmanager
def page_at(url, size=DESK, flags=(), quiet=True):
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROME, args=FLAGS + list(flags))
        ctx = b.new_context(viewport=size, device_scale_factor=2 if size is PHONE else 1, has_touch=size is PHONE, is_mobile=size is PHONE, locale="ko-KR", accept_downloads=True)
        page, errors, asked = ctx.new_page(), [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("request", lambda r: asked.append(r.url) if re.match(r"(https?|wss?):", r.url) else None)
        page.goto(url)
        page.wait_for_selector("#app", state="visible")
        yield page
        assert page.evaluate("LIVE.A.errors") == []
        assert not quiet or errors == [], errors
        assert all("127.0.0.1" in u and KEY not in u for u in asked)  # nothing leaves this machine, the key is in no request line
        b.close()


def until(page, expr, timeout=60.0):
    """Polled from outside: the server's content policy forbids the eval that ``wait_for_function`` needs."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if page.evaluate(expr):
            return
        page.wait_for_timeout(100)
    raise TimeoutError(f"{expr}; page says: {page.evaluate('document.body.innerText')[:1500]}")


def shot(page, name):
    if SHOTS:
        page.wait_for_timeout(500)
        page.screenshot(path=f"{SHOTS}/캡처_{name}.png")


def tidy(page):
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    assert page.evaluate("[...document.querySelectorAll('button, select')].filter(b => b.offsetParent && b.getBoundingClientRect().height < 43.5).map(b => b.outerHTML)") == []


FULL = dict(settings=from_preset("preview", warm_start=3, preview=4), runner="resident", t2=True, t2_model=STUB_MODEL, accuracy=True)


def test_film_to_record(world, tmp_path):
    """The whole way: film -> pictures -> the real server -> 3D -> last numbers -> downloads -> record -> the same file again."""
    e = Engine(tmp_path / "out", world["truth"], **FULL)
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.real && LIVE.engine.server.state === 'on'")
            home = p.inner_text("#server")
            assert "서버 켜짐" in home and home.count("아직 알 수 없음") == 2 and "10분" in home
            tidy(p)
            shot(p, "진짜1_시작")
            p.click(".choices [data-kind=video]")
            p.set_input_files("#file", str(world["films"] / "마당.mp4"))
            p.wait_for_selector("#picked .facts")
            assert "약 24장" in p.inner_text("#picked")
            until(p, "document.querySelectorAll('.thumbs canvas').length === 4")
            tidy(p)
            shot(p, "진짜2_올리기")
            go(p)
            until(p, "LIVE.A.run.events.some(e => e.buf)")
            assert "연결 시험용" in p.inner_text("#mocknote") and p.inner_text("#fake") == "연결 시험용 서버"
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 8")
            tidy(p)
            shot(p, "진짜3_진행")
            until(p, "!LIVE.A.run.live", 90)
            p.wait_for_selector("#downloads button")
            tidy(p)
            shot(p, "진짜4_끝")
            r = p.evaluate("({f: LIVE.A.run.final, cut: LIVE.A.run.cut, page: LIVE.A.run.page, taken: LIVE.A.run.taken, how: LIVE.A.run.how, state: document.getElementById('resstate').innerText})")
            assert r["cut"] is False and r["f"]["error"] is None and r["f"]["stopped_by"] == "phone" and r["state"] == "끝났습니다", r
            assert r["f"]["n_frames"] == r["page"]["sent"] == 24 and r["page"]["dropped"] == 0
            np.testing.assert_allclose(np.diff(r["taken"]), 0.5, atol=0.035)  # the film's own times, to one of its pictures
            assert r["f"]["total_newest_frame_ms"]["n"] >= 5 and 0 < r["f"]["total_newest_frame_ms"]["median"] < 5000
            assert r["f"]["t2"]["ready"] >= 1 and r["f"]["accuracy"]["status"] == "OK"
            print("NUMBERS", json.dumps({"page": r["page"], "how": r["how"], "newest": r["f"]["total_newest_frame_ms"], "load": r["f"]["lane"]["load"], "t2": r["f"]["t2"]["ready"]}, ensure_ascii=False))
            p.click("#numbers summary")
            t = p.inner_text("#numbers")
            assert "라이브와 한꺼번에 계산의 차이" in t and "올라가는 길" in t and "미터가 아닙니다" in t
            n = p.evaluate("(() => { const c = new Live3D.Cloud(); for (const e of LIVE.A.run.events) if (e.buf) c.apply(e.buf); let k = 0; for (let i = 0; i < c.n; i++) if (c.col[4 * i + 3]) k++; return [k, c.refN, c.provN]; })()")
            assert n[0] > 1000 and n[1] > 0
            for key, suffix in (("map", ".ply"), ("json", ".json"), ("html", ".html")):
                with p.expect_download() as d:
                    p.click(f"[data-d={key}]")
                d.value.save_as(tmp_path / (key + suffix))
                assert d.value.suggested_filename.startswith("연결시험_마당")
            head, body = (tmp_path / "map.ply").read_bytes().split(b"end_header\n", 1)
            assert f"element vertex {n[0]}".encode() in head and len(body) == 15 * n[0]
            j = json.loads((tmp_path / "json.json").read_text())
            assert j["fake"] is False and j["server"]["method"].startswith("SYN-") and len(j["delay_drawn"]) >= 5 and KEY not in json.dumps(j)
            # the same file again: no choosing, no second extraction, the very same bytes
            first = {f.name: f.read_bytes() for f in next((tmp_path / "out" / "zz-misc").iterdir()).joinpath("rgb").iterdir()}
            p.evaluate("window.before = LIVE.SRC.get(LIVE.A.run.id).source")
            p.click("[data-d=again]")
            until(p, "LIVE.engine.job && LIVE.engine.job.src === window.before && LIVE.engine.job.sent > 2")
            until(p, "!LIVE.A.run.live", 90)
            second = sorted((tmp_path / "out" / "zz-misc").iterdir())[1] / "rgb"
            assert first == {f.name: f.read_bytes() for f in second.iterdir()} and len(first) == 24
            p.click("nav [data-go=records]")
            until(p, "document.querySelectorAll('.rec').length === 2")
            tidy(p)
            p.reload()
            p.wait_for_selector("#app", state="visible")
            p.click("nav [data-go=records]")
            p.wait_for_selector(".rec")
            for c in p.query_selector_all(".rec input"):
                c.check()
            p.click("#cmpgo")
            p.wait_for_selector("#cmptable td")
            shot(p, "진짜5_비교")
            p.click("#cmpback")
            p.click(".rec [data-r=open]")
            until(p, "!document.getElementById('resbody').hidden")
            assert p.locator("[data-d=again]").count() == 0 and "파일을 다시 고르세요" in p.inner_text("#downloads")
    finally:
        e.stop()


def decode(jpeg):
    a = np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), float)
    assert a.shape == (640, 360)
    return sum(1 << b for b in range(10) if a[64 * b + 16: 64 * b + 48].mean() > 128)


@pytest.mark.parametrize("name, how", [("code.mp4", "seek"), ("code.webm", "seek"), ("turned.mp4", "seek"), ("code.mp4", "play")])
def test_pictures_are_the_right_ones(world, name, how):
    """Each picture is the one of the time it is said to be from, also with B-frames, a rotation note, or when seeking is given up."""
    with page_at((APP / "index.html").as_uri(), quiet=False) as p:
        p.evaluate("(() => { const i = document.createElement('input'); i.type = 'file'; i.id = 'probe'; document.body.append(i); })()")
        p.set_input_files("#probe", str(world["films"] / name))
        r = p.evaluate("""async (how) => { const s = new LiveFrames.Source('video', [...document.getElementById('probe').files]);
            if (how === 'play') s.bySeeking = async () => { throw Object.assign(new Error('test'), { code: 'time' }); };
            await s.run(); if (s.error) throw s.error; const out = [];
            for (const f of s.list) { const a = new Uint8Array(await f.blob.arrayBuffer()); let t = ''; for (const x of a) t += String.fromCharCode(x); out.push([f.ts, f.w, f.h, btoa(t)]); }
            return { how: s.how, took: s.took, list: out }; }""", how)
    import base64

    got = [(ts, decode(base64.b64decode(b))) for ts, _, _, b in r["list"]]
    off = [k - ts * 30 for ts, k in got]
    print("EXTRACT", name, r["how"], len(got), f"{r['took']:.2f} s", "picture - time:", min(off), max(off))
    assert r["how"] == how and max(abs(v) for v in off) <= 1.01, got
    if how == "seek":
        assert [k for _, k in got] == [15 * i for i in range(20)]
    else:
        assert 18 <= len(got) <= 20


def test_photos(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}", PHONE) as p:
            odd = tmp_path / "s005b.jpg"
            Image.new("RGB", (300, 300), "red").save(odd)
            p.click(".choices [data-kind=photos]")
            p.set_input_files("#file", [str(f) for f in sorted(world["films"].glob("s0[01]*"))] + [str(odd)])
            p.wait_for_selector("#picked .facts")
            tidy(p)
            go(p)
            until(p, "!LIVE.A.run.live")
            r = p.evaluate("({f: LIVE.A.run.final, how: LIVE.A.run.how})")
            assert r["f"]["n_frames"] == 20 and r["how"]["skipped"]["size"] == 1
            tidy(p)
            shot(p, "진짜_폰_끝")
    finally:
        e.stop()


def test_camera(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], settings=from_preset("preview", warm_start=3, preview=4))
    try:
        with page_at(f"{e.url}/app/#t={KEY}", PHONE, CAMERA) as p:
            p.click("nav [data-go=capture]")
            assert "서버로 전송됩니다" in p.inner_text("#capintro") and "시안" not in p.inner_text("#capintro")
            p.click("#capgo")
            until(p, "LIVE.engine.job && LIVE.engine.job.first.length >= 6")
            tidy(p)
            assert "연결 시험용 가짜 3D" in p.inner_text("#maptag")
            shot(p, "진짜_폰_촬영")
            p.click("#capstop")
            assert p.evaluate("document.getElementById('video').srcObject") is None
            until(p, "!LIVE.A.run.live")
            r = p.evaluate("({f: LIVE.A.run.final, page: LIVE.A.run.page})")
            assert r["f"]["n_frames"] == r["page"]["sent"] >= 8 and r["f"]["first_points"]["session"]["total_ms"] > 0 and r["page"]["first_ms"] > 0
            print("CAMERA", json.dumps({"page": r["page"], "newest": r["f"]["total_newest_frame_ms"], "first": r["f"]["first_points"]["session"]["total_ms"]}))
    finally:
        e.stop()


def pick_and_go(p, world, name="마당.mp4"):
    p.click("nav [data-go=upload]")
    p.click(".seg [data-kind=video]")
    p.set_input_files("#file", str(world["films"] / name))
    p.wait_for_selector("#picked .facts, #picked .warnbox")
    go(p)


def go(p):
    old = p.evaluate("LIVE.A.run && LIVE.A.run.id")
    p.click("#upgo")
    until(p, f"LIVE.A.run && LIVE.A.run.id !== {json.dumps(old)}")


def test_cut_and_back(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}", quiet=False) as p:
            pick_and_go(p, world)
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 4")
            e.cut()
            until(p, "LIVE.A.run.conn === 'lost' || LIVE.engine.job.tries > 0 || LIVE.A.run.events.filter(x => x.buf && x.head.reset).length > 1", 5)
            until(p, "!LIVE.A.run.live")
            r = p.evaluate("({f: LIVE.A.run.final, page: LIVE.A.run.page, cut: LIVE.A.run.cut})")
            assert r["cut"] is False and r["f"]["n_frames"] == 24 == r["page"]["sent"]  # nothing lost
            assert e.srv.last_result["n_connections"] == 2
    finally:
        e.stop()


def test_wrong_key_no_key_and_server_gone(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    port = e.srv.port
    try:
        with page_at(f"{e.url}/app/#t=wrong", PHONE, quiet=False) as p:
            pick_and_go(p, world)
            until(p, "!LIVE.A.run.live")
            assert "접속 열쇠가 틀립니다" in p.inner_text("#resstate")
            tidy(p)
            shot(p, "오류_열쇠틀림")
            p.click("#fake")  # the right address, pasted
            p.fill("#addr", "ftp://x")
            p.click("[data-act=go]")
            assert "https" in p.inner_text("#addrbad")
            p.fill("#addr", f"{e.url}/#t={KEY}")
            p.click("[data-act=go]")
            until(p, "LIVE.engine.server.state === 'on' && LIVE.engine.key === 'key-1'")
            pick_and_go(p, world)
            until(p, "LIVE.A.run.events.some(e => e.buf)")
            p.click("#rescancel")
            shot(p, "그만두기")
            p.click("[data-act=y]")
            until(p, "!LIVE.A.run.live")
            assert "그만두어" in p.inner_text("#resstate") and p.evaluate("LIVE.A.run.saved") is True
        with page_at(f"{e.url}/app/", PHONE, quiet=False) as p:  # the address was cut off before '#'
            until(p, "LIVE.engine.real")
            until(p, "LIVE.engine.server.needsKey")
            assert "접속 열쇠가 없습니다" in p.inner_text("#server")
            for _ in range(600):  # the cancelled session above is finished by the server on its own
                if e.srv.session is None:
                    break
                p.wait_for_timeout(100)
            assert e.srv.session is None
        with page_at(f"{e.url}/app/#t={KEY}", PHONE, quiet=False) as p:
            pick_and_go(p, world)
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 4")
            e.cut()
            e.do(stop_listening(e))  # the machine is gone, without a word
            until(p, "LIVE.A.run.conn === 'lost'")
            p.wait_for_timeout(300)
            shot(p, "오류_다시잇는중")
            until(p, "!LIVE.A.run.live", 60)
            assert "서버에 닿지 않습니다" in p.inner_text("#resstate") and p.evaluate("LIVE.A.run.saved") is True
            shot(p, "오류_서버꺼짐")
            p.click("nav [data-go=home]")
            until(p, "LIVE.engine.server.state === 'off'")
            assert "서버에 닿지 않음" in p.inner_text("#server")
            tidy(p)
            shot(p, "오류_시작화면")
            p.click("nav [data-go=upload]")
            p.set_input_files("#file", str(world["films"] / "마당.mp4"))
            p.wait_for_selector("#picked .facts")
            p.click("#upgo")
            p.wait_for_selector("#dlg >> text=서버에 닿지 않습니다")
    finally:
        assert port
        e.stop()


async def stop_listening(e):
    e.srv._srv.close()


def test_server_ends_the_session_and_busy(world, tmp_path):
    """The server's own limits and a second page while one is served."""
    e = Engine(tmp_path / "out", world["truth"], max_session_s=8.0)
    try:
        with page_at(f"{e.url}/app/#t={KEY}", quiet=False) as p:
            pick_and_go(p, world)
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 1")
            q = p.context.new_page()
            q.goto(f"{e.url}/app/#t={KEY}")
            q.wait_for_selector("#app", state="visible")
            until(q, "LIVE.engine.server.state === 'busy'")
            pick_and_go(q, world)
            until(q, "LIVE.A.run.conn === 'waiting'")
            assert "다른 세션이 진행 중" in q.inner_text("#resstate")
            until(q, "!LIVE.A.run.live", 90)  # its turn came by itself
            until(p, "!LIVE.A.run.live")
            for x in (p, q):
                assert "시간" in x.inner_text("#resstate") and x.evaluate("LIVE.A.run.final.n_frames") < 24
    finally:
        e.stop()


def test_from_another_address(world, tmp_path):
    """The one-file page (no server of its own) with a pasted address, and an address out of a link: asked first."""
    from live.app.build_single import build

    f = tmp_path / "LIVE.html"
    f.write_text(build(), encoding="utf-8")
    e = Engine(tmp_path / "out", world["truth"], send_format="compact")
    try:
        with page_at(f"{f.as_uri()}?server={e.url}#t={KEY}", quiet=False) as p:
            assert p.evaluate("LIVE.engine.real") is not True and p.input_value("#addr") == f"{e.url}/#t={KEY}"
            shot(p, "주소넣기")
            p.click("[data-act=go]")
            until(p, "LIVE.engine.real && LIVE.engine.server.state === 'reachable'")
            pick_and_go(p, world)
            until(p, "!LIVE.A.run.live")
            r = p.evaluate("(() => { const c = new Live3D.Cloud(); for (const e of LIVE.A.run.events) if (e.buf) c.apply(e.buf); const s = [0, 0, 0]; for (let i = 0; i < c.n; i++) for (let d = 0; d < 3; d++) s[d] = Math.max(s[d], Math.abs(c.pos[3 * i + d])); return { f: LIVE.A.run.final, n: c.n, s, fmt: LIVE.A.run.events.find(e => e.buf).head.fmt }; })()")
            assert r["fmt"] == "compact" and r["f"]["n_frames"] == 24 and r["n"] > 1000 and max(r["s"]) < 1000
    finally:
        e.stop()


def test_unreadable_film(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    try:
        (tmp_path / "broken.mp4").write_bytes(b"not a film")
        with page_at(f"{e.url}/app/#t={KEY}", quiet=False) as p:
            pick_and_go(p, {"films": tmp_path}, "broken.mp4")
            until(p, "!LIVE.A.run.live")
            assert "이 브라우저가 영상을 읽지 못했습니다" in p.inner_text("#resstate") and e.srv.session is None
    finally:
        e.stop()


def test_slow_link_leaves_pictures_out_and_says_so(world, tmp_path):
    from live.net.sim import BadNetwork, Link

    e = Engine(tmp_path / "out", world["truth"])
    net = BadNetwork(e.srv.port, Link(delay_ms=80, mbps=0.1), Link(delay_ms=80))
    try:
        port = e.do(net.start())
        with page_at(f"http://127.0.0.1:{port}/app/#t={KEY}", quiet=False) as p:
            pick_and_go(p, world)
            until(p, "!LIVE.A.run.live", 90)
            r = p.evaluate("({f: LIVE.A.run.final, page: LIVE.A.run.page})")
            print("SLOW", json.dumps(r["page"]))
            assert r["page"]["dropped"] > 0 and r["page"]["sent"] + r["page"]["dropped"] == 24 and r["f"]["n_frames"] == r["page"]["sent"]
            assert "건너뛰었습니다" in p.inner_text("#resstate") and r["page"]["rtt_median_ms"] > 150
    finally:
        e.do(net.stop())
        e.stop()
