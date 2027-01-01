"""F-002 / F-003a: the pages of live/app against the engine's own server on this machine (CPU stand-in method SYN: the 3D is a made-up
building, the transport is real), in headless Chrome. Not Safari, not a phone, not a GPU.

    python3 -m pytest -q live/app/tests/test_real.py          PW_SHOTS=<folder> also writes the screenshots

The server is as it is, the security headers included. ``Old`` is the server of the commit before protocol 0.2, out of git, with live/app added to the
files it hands out.
"""

import asyncio
import io
import json
import re
import shutil
import subprocess
import sys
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
KEY = "key-1"


OLD = "1746efd"  # the last commit that speaks 0.1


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


class Old:
    """The 0.1 server as its own process, with live/app beside its old page."""

    def __init__(self, tmp, truth):
        tar = subprocess.run(["git", "-C", str(APP.parents[1]), "archive", OLD, "--format=tar"], capture_output=True)
        if tar.returncode:
            pytest.skip(f"commit {OLD} is not in this clone")
        root = tmp / "old"
        root.mkdir()
        subprocess.run(["tar", "-x", "-C", str(root)], input=tar.stdout, check=True)
        go = f"""import sys
from pathlib import Path
from live.net import server as S
T = {{".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}}
A = Path({str(APP)!r})
S.STATIC = {{**S.STATIC, "/app/": (str(A / "index.html"), T[".html"]), **{{f"/app/{{p.name}}": (str(p), T[p.suffix]) for p in A.iterdir() if p.suffix in T}}}}
sys.exit(S.main(sys.argv[1:]))"""
        self.p = subprocess.Popen([sys.executable, "-c", go, "--out", str(tmp / "out"), "--truth", str(truth), "--port", "0", "--token", KEY], cwd=root, stdout=subprocess.PIPE, text=True)
        self.url = re.search(r"http://[^/]+", self.p.stdout.readline())[0]
        while "model ready" not in self.p.stdout.readline():
            assert self.p.poll() is None

    def stop(self):
        self.p.terminate()
        self.p.wait(30)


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
    e = Engine(tmp_path / "out", world["truth"], **FULL, price_per_h=1.8, started_at=time.time() - 600)
    e.srv.ends_at = time.time() + 1499
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.real && LIVE.engine.server.state === 'on'")
            home = p.inner_text("#server")
            assert "서버 켜짐" in home and "꺼지는 시각" in home and "$1.80" in home and "켤 때의 기본값은 10분" in home and "아직 알 수 없음" not in home, home
            left, spent = p.inner_text("#left"), float(p.inner_text("#spent")[1:])
            assert re.fullmatch(r"2[34]:\d\d", left) and 0.29 < spent < 0.32, (left, spent)  # 25 min to go, 10 min at 1.80 behind it: the server's own values
            until(p, f"document.getElementById('left').textContent !== {json.dumps(left)}", 10)  # it counts down; how soon the next second shows depends on the machine
            for s in ("home", "upload", "capture", "records"):  # before anything is sent, on every screen
                p.click(f"nav [data-go={s}]")
                assert "이 서버는 시험용 모델입니다. 3D는 예시 건물입니다" in p.inner_text("#band") and p.inner_text("#fake") == "시험 모델 (가짜 3D)"
            p.click("nav [data-go=home]")
            assert KEY not in p.url and p.evaluate("location.hash") == ""  # not in the address bar either
            tidy(p)
            shot(p, "진짜1_시작")
            p.click(".choices [data-kind=video]")
            p.set_input_files("#file", str(world["films"] / "마당.mp4"))
            p.wait_for_selector("#picked .facts")
            assert "약 24장" in p.inner_text("#picked")
            until(p, "document.querySelectorAll('.thumbs canvas').length === 4")
            assert "예시 건물이 3D로" in p.inner_text("#opts") and p.inner_text("#upgo") == "시험 모델로 시작" and "서버에는 파일을 보관하지 않습니다" in p.inner_text("#picked")
            tidy(p)
            shot(p, "진짜2_올리기")
            go(p)
            until(p, "LIVE.A.run.events.some(e => e.buf)")
            assert "예시 건물입니다" in p.inner_text("#mocknote") and p.inner_text("#fake") == "시험 모델 (가짜 3D)"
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
            assert "실시간과 한꺼번에 계산의 차이" in t and "올라가는 길" in t and "미터가 아닙니다" in t
            n = p.evaluate("(() => { const c = new Live3D.Cloud(); for (const e of LIVE.A.run.events) if (e.buf) c.apply(e.buf); let k = 0; for (let i = 0; i < c.n; i++) if (c.col[4 * i + 3]) k++; return [k, c.refN, c.provN, c.alive]; })()")
            assert n[0] == n[3] > 1000 and n[1] > 0
            until(p, "LIVE.A.run.bundle && LIVE.A.run.bundle.state === 'have'", 10)
            assert r["f"]["input"]["pace"] == "real" and e.srv.last_result and "모든 점" in p.inner_text("#downloads")
            for key, suffix in (("map", ".ply"), ("all", ".all"), ("json", ".json"), ("html", ".html")):
                with p.expect_download() as d:
                    p.click(f"[data-d={key}]")
                d.value.save_as(tmp_path / (key + suffix))
                assert d.value.suggested_filename.startswith("시험모델_마당")
            head, body = (tmp_path / "map.ply").read_bytes().split(b"end_header\n", 1)
            assert f"element vertex {n[0]}".encode() in head and len(body) == 15 * n[0]  # exactly what is on the screen
            most, sure = server_ply((tmp_path / "all.all").read_bytes(), e)
            print("POINTS on the screen", n[0], "in the server's file", most, "of these with the map's own filter", sure)
            assert sure == n[0] <= most
            assert int(re.sub(r"\D", "", p.inner_text("#layers [data-l=map] b"))) == n[0]
            j = json.loads((tmp_path / "json.json").read_text())
            assert j["fake"] is False and j["server"]["method"].startswith("SYN-") and len(j["delay_drawn"]) >= 5 and KEY not in json.dumps(j) and j["mode"] == "stand" and j["server_numbers"]["digest"] == j["final"]["digest"]
            # the same file again: no choosing, no second extraction, the very same bytes
            first = {f.name: f.read_bytes() for f in next((tmp_path / "out" / "zz-misc").iterdir()).joinpath("rgb").iterdir()}
            p.evaluate("window.before = LIVE.SRC.get(LIVE.A.run.id).source")
            p.click("[data-d=again]")
            until(p, "LIVE.engine.job && LIVE.engine.job.src === window.before && LIVE.engine.job.sent > 2")
            until(p, "!LIVE.A.run.live", 90)
            second = sorted((tmp_path / "out" / "zz-misc").iterdir())[1] / "rgb"
            assert first == {f.name: f.read_bytes() for f in second.iterdir()} and len(first) == 24
            until(p, "LIVE.A.run.bundle.state === 'getting' ? !document.getElementById('saving').hidden : true", 10)
            until(p, "LIVE.A.run.bundle.state === 'have'", 30)  # with a model in it this takes a moment; closed before that, the record has no files
            assert p.is_hidden("#saving")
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
            assert p.evaluate("LIVE.A.run.bundle.state") == "have" and "모든 점" in p.inner_text("#downloads")  # kept on this device
            assert p.locator("[data-d=again]").count() == 0 and "파일을 다시 고르세요" in p.inner_text("#downloads")
    finally:
        e.stop()


def server_ply(data, e, preset="preview"):
    """map.ply of the server -> (all its points, those the page shows: the filter of live.publish.map_snapshot)."""
    head, body = data.split(b"end_header\n", 1)
    a = np.frombuffer(body, [("p", "<f4", 3), ("c", "u1", 3), ("conf", "<f4"), ("views", "<i4")])
    assert f"element vertex {len(a)}".encode() in head
    m = {**{e.cfg.settings.preset: e.cfg.settings}, **e.cfg.presets}[preset].map  # each preset has its own
    return len(a), int(((a["conf"] >= m.conf_min) & (a["views"] >= m.min_views)).sum())


def decode(jpeg):
    a = np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), float)
    assert a.shape == (640, 360)
    return sum(1 << b for b in range(10) if a[64 * b + 16: 64 * b + 48].mean() > 128)


@pytest.mark.parametrize("name, how", [("code.mp4", "codec"), ("turned.mp4", "codec"), ("code.mp4", "seek"), ("code.webm", "seek"), ("turned.mp4", "seek"), ("code.mp4", "play"), ("code.webm", "play")])
def test_pictures_are_the_right_ones(world, name, how):
    """Each picture is the one of the time it is said to be from, also with B-frames, a rotation note, or when seeking is given up."""
    with page_at((APP / "index.html").as_uri(), quiet=False) as p:
        p.evaluate("(() => { const i = document.createElement('input'); i.type = 'file'; i.id = 'probe'; document.body.append(i); })()")
        p.set_input_files("#probe", str(world["films"] / name))
        r = p.evaluate("""async (how) => { const s = new LiveFrames.Source('video', [...document.getElementById('probe').files], { ways: [how] });
            await s.run(); if (s.error) throw s.error; const out = [];
            for (const f of s.list) { const a = new Uint8Array(await f.blob.arrayBuffer()); let t = ''; for (const x of a) t += String.fromCharCode(x); out.push([f.ts, f.w, f.h, btoa(t)]); }
            return { how: s.how, took: s.took, list: out }; }""", how)
    import base64

    got = [(ts, decode(base64.b64decode(b))) for ts, _, _, b in r["list"]]
    off = [k - ts * 30 for ts, k in got]
    print("EXTRACT", name, r["how"], len(got), f"{r['took']:.2f} s", "picture - time:", min(off), max(off))
    assert r["how"] == how and max(abs(v) for v in off) <= 1.01, got
    if how != "play":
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
            assert "예시 건물 (찍은 장소가 아님)" in p.inner_text("#maptag")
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
            until(p, "LIVE.engine.server.badKey")
            assert "접속 열쇠가 틀립니다" in p.inner_text("#server")
            tidy(p)
            shot(p, "오류_열쇠틀림")
            p.wait_for_timeout(1500)
            p.click("[data-s=check]")
            p.wait_for_timeout(500)
            assert e.srv.counts["auth_failed"] == 1  # a wrong key is not tried again and again: that would lock the address
            p.click("nav [data-go=upload]")
            p.set_input_files("#file", str(world["films"] / "마당.mp4"))
            p.wait_for_selector("#picked .facts")
            p.click("#upgo")
            p.wait_for_selector("#dlg >> text=접속 열쇠가 틀립니다")
            p.click("#dlg [data-act=no]")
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
            assert "여기까지만 하고 끝내기" in p.inner_text("#dlg") and "바로 그만두기" in p.inner_text("#dlg")
            shot(p, "그만두기")
            p.click("[data-act=y]")
            until(p, "!LIVE.A.run.live")
            assert "그만두어" in p.inner_text("#resstate")
            until(p, "LIVE.A.run.saved === true", 10)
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
            assert "서버에 닿지 않습니다" in p.inner_text("#resstate")
            until(p, "LIVE.A.run.saved === true", 10)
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


def test_the_end_is_shown_before_it_is_saved_and_nothing_late_changes_it(world, tmp_path):
    """A slow store (QA int2, 7): the page said "still working" until the record was written. And what the server still sends after "stop now" is not heard."""
    e = Engine(tmp_path / "out", world["truth"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}", PHONE) as p:
            until(p, "LIVE.engine.choices")
            p.evaluate("(() => { const put = LiveStore.put; LiveStore.put = async (r) => { await new Promise((ok) => { window.write = ok; }); return put(r); }; })()")
            pick_and_go(p, world)
            until(p, "LIVE.A.run && LIVE.A.run.events.some(e => e.buf)")
            p.evaluate("(() => { const j = LIVE.engine.job, hear = j.ws.onmessage, map = LIVE.A.run.events.find((e) => e.buf).buf; window.late = () => { hear({ data: JSON.stringify({ type: 'status', tracking: 'waiting', received: 1, after: 'save', rejected: {} }) }); hear({ data: map }); j.setPhase('refine'); }; })()")
            p.click("#rescancel")
            p.click("[data-act=y]")
            until(p, "!LIVE.A.run.live", 10)
            seen = "[document.getElementById('resstate').textContent, LIVE.A.run.events.length, LIVE.A.run.phase, document.getElementById('steps').hidden]"
            first = p.evaluate(seen)
            assert p.evaluate("LIVE.A.run.saved") is None and "그만두어" in first[0] and first[2:] == ["done", True]  # not written yet, but said
            assert p.evaluate("document.getElementById('resput').disabled")
            p.evaluate("window.late()")
            p.wait_for_timeout(1500)
            assert p.evaluate(seen) == first
            p.click("nav [data-go=home]")  # gone on meanwhile: not pulled back when the writing is done
            p.evaluate("window.write()")
            until(p, "LIVE.A.run.saved === true", 10)
            p.wait_for_timeout(300)
            assert p.is_visible("#home") and p.evaluate("LiveStore.all().then((a) => a.length)") == 1
    finally:
        e.stop()


async def stop_listening(e):
    e.srv._srv.close()


def test_server_ends_the_session_and_busy(world, tmp_path):
    """The server's own limits and a second page while one is served."""
    e = Engine(tmp_path / "out", world["truth"], max_session_s=8.0)
    try:
        with page_at(f"{e.url}/app/#t={KEY}", quiet=False) as p:
            ready(p, "마당.mp4", world)
            assert "8초까지" in p.inner_text("#picked")  # the server's own limit, said before the start
            p.click("[data-p=cut]")
            p.evaluate("LIVE.engine.plan = () => ({ fps: 2, side: 640, first_s: 300 })")  # and if more is sent all the same
            p.evaluate("LIVE.engine.limits.session_s = 300")
            go(p)
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 1")
            q = p.context.new_page()
            q.goto(f"{e.url}/app/#t={KEY}")
            q.wait_for_selector("#app", state="visible")
            until(q, "LIVE.engine.server.state === 'busy'")
            ready(q, "마당.mp4", world)
            q.click("[data-p=cut]")
            go(q)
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
            assert p.evaluate("LIVE.engine.real") is not True and p.input_value("#addr") == e.url and "받아 두었습니다" in p.inner_text("#addrkey") and KEY not in p.inner_text("#dlg")
            shot(p, "주소넣기")
            p.click("[data-act=go]")
            p.wait_for_selector("#dlg >> text=서버에 닿았습니다")
            shot(p, "주소옮기기")
            p.click("[data-act=stay]")
            until(p, "LIVE.engine.real && LIVE.engine.server.state === 'reachable'")
            assert p.inner_text("#fake") == "모델 모름"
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


def ready(p, name, world):
    p.click("nav [data-go=upload]")
    p.click(".seg [data-kind=video]")
    p.set_input_files("#file", str(world["films"] / name))
    p.wait_for_selector("#picked .facts")


def test_fast_and_options(world, tmp_path):
    """As fast as possible: no delay anywhere, a speed instead, every picture arrives; and the settings of the run are the chosen ones."""
    two = {k: from_preset(k, warm_start=3, preview=4) for k in ("balanced",)}
    e = Engine(tmp_path / "out", world["truth"], **FULL, presets=two)
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            ready(p, "마당.mp4", world)
            names = p.evaluate("[...document.querySelectorAll('#opts [name=preset]')].map(x => x.value)")
            assert names == ["preview", "balanced"] and p.locator("#opts [name=refine]").is_checked() and p.locator("#opts [name=compare]").is_checked()  # only what is offered, set as the server is
            p.click("#opts [value=balanced]")
            p.click("#opts [name=compare]")
            p.click("#opts [value=max]")
            tidy(p)
            shot(p, "최대1_올리기")
            go(p)
            until(p, "LIVE.A.run.phase === 'map' && LIVE.A.run.n > 0", 30)
            shot(p, "최대2_진행")
            until(p, "!LIVE.A.run.live", 90)
            until(p, "LIVE.A.run.bundle.state === 'have'", 10)
            r = p.evaluate("({f: LIVE.A.run.final, w: LIVE.A.run.server, page: LIVE.A.run.page})")
            f = r["f"]
            assert f["options"] == {"preset": "balanced", "refine": True, "compare": False, "result": True, "mesh": "print", "mesh_mm": 100.0} and r["w"]["window"] == 15 and f["accuracy"] is None
            assert f["n_frames"] == r["page"]["sent"] == 24 and r["page"]["dropped"] == 0
            assert f["input"]["source"] == "video" and f["input"]["pace"] == "max" and abs(f["input"]["media_s"] - 11.5) < 0.1 and f["total_newest_frame_ms"] is None
            assert r["page"]["shown_ms"] is None and r["page"]["first_ms"] is None
            t = p.inner_text("#stats")
            assert f"{f['input']['speed_x']:.1f}" in t and "배" in t and "촬영→화면" not in t and "처리 속도" in p.inner_text("#cap1")
            p.click("#numbers summary")
            assert "처리 속도" in p.inner_text("#numbers") and "촬영에서 화면까지" not in p.inner_text("#numbers")
            print("MAX", json.dumps(f["input"]))
            tidy(p)
            shot(p, "최대3_끝")
            n = int(re.sub(r"\D", "", p.inner_text("#layers [data-l=map] b")))
            with p.expect_download() as d:
                p.click("[data-d=all]")
            assert server_ply(Path(d.value.path()).read_bytes(), e, "balanced")[1] == n
            # the same file at its real speed: chosen on the upload screen, the pictures are not taken out again
            p.evaluate("window.before = LIVE.SRC.get(LIVE.A.run.id).source")
            p.click("nav [data-go=upload]")
            p.click("#opts [value=real]")
            go(p)
            until(p, "LIVE.engine.job && LIVE.engine.job.src === window.before && LIVE.engine.job.t > 9")
            p.click("#rescancel")
            p.click("[data-act=end]")  # stop: the last numbers and the files still come
            until(p, "!LIVE.A.run.live", 60)
            until(p, "LIVE.A.run.bundle.state === 'have'", 10)
            r = p.evaluate("({f: LIVE.A.run.final, cut: LIVE.A.run.cut, state: document.getElementById('resstate').innerText})")
            assert r["cut"] is False and r["f"]["stopped_by"] == "phone" and r["f"]["n_frames"] < 24 and "여기까지만 하고 끝냈습니다" in r["state"]
            p.click("nav [data-go=records]")
            until(p, "document.querySelectorAll('.rec').length === 2")
            assert "처리 속도" in p.inner_text("#reclist") and "시험 모델" in p.inner_text("#reclist")
            for c in p.query_selector_all(".rec input"):
                c.check()
            p.click("#cmpgo")
            p.wait_for_selector("#cmptable td")
            assert "서로 견줄 수 없습니다" in p.inner_text("#cmptable") and "촬영에서 화면까지" in p.inner_text("#cmptable") and "처리 속도" in p.inner_text("#cmptable")
            tidy(p)
    finally:
        e.stop()


def test_cancel_frees_the_server(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], **FULL)
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            pick_and_go(p, world)
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 4")
            p.click("#rescancel")
            p.click("[data-act=y]")
            t0 = time.monotonic()
            until(p, "!LIVE.A.run.live")
            go(p) if p.locator("#upgo").is_visible() else p.click("[data-d=again]")
            until(p, "LIVE.engine.job && LIVE.engine.job.welcome", 20)
            took = time.monotonic() - t0
            first = e.srv.last_result
            assert first is not None
            until(p, "!LIVE.A.run.live", 60)
            assert p.evaluate("LIVE.A.run.final.n_frames") == 24 and e.srv.last_result is not first
            print("CANCEL to the next session's welcome:", round(took, 2), "s")
            assert took < 8
            # after everything is sent, while the rest is worked out: only the hard end is offered
            p.click("[data-d=again]")
            until(p, "LIVE.engine.job && LIVE.engine.job.stopped", 40)
            p.click("#rescancel")
            assert p.locator("[data-act=end]").count() == 0
            p.click("[data-act=y]")
            until(p, "!LIVE.A.run.live")
            for _ in range(100):
                if e.srv.session is None:
                    break
                p.wait_for_timeout(50)
            assert e.srv.session is None and KEY not in p.content()
    finally:
        e.stop()


def test_old_server(world, tmp_path):
    """0.1: works as before; what it cannot do is not shown. The same from another address, where its version is found out by asking."""
    from live.app.build_single import build

    e = Old(tmp_path, world["truth"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.server.state === 'on'")
            assert "예전 버전의 서버" in p.inner_text("#server") and "꺼지는 시각" not in p.inner_text("#server") and p.inner_text("#fake") == "모델 모름"
            tidy(p)
            shot(p, "옛서버_시작")
            ready(p, "마당.mp4", world)
            assert p.locator("#opts [name]").count() == 0 and "실제 속도로만" in p.inner_text("#opts")
            go(p)
            until(p, "LIVE.A.run.server")
            assert p.inner_text("#fake") == "시험 모델 (가짜 3D)"
            until(p, "!LIVE.A.run.live", 60)
            r = p.evaluate("({f: LIVE.A.run.final, page: LIVE.A.run.page, w: LIVE.A.run.server})")
            assert r["w"]["v"] == "0.1" and r["f"]["n_frames"] == 24 == r["page"]["sent"] and r["f"]["total_newest_frame_ms"]["median"] > 0
            assert "이 화면이 받은" not in p.inner_text("#downloads") and p.locator("[data-d=map]").count() == 1
            p.click("[data-d=again]")
            until(p, "LIVE.engine.job && LIVE.engine.job.t > 3")
            p.click("#rescancel")
            assert "하던 계산을 마저" in p.inner_text("#dlg")
            p.click("[data-act=y]")
            until(p, "!LIVE.A.run.live")
        f = tmp_path / "LIVE.html"
        f.write_text(build(), encoding="utf-8")
        with page_at(f.as_uri(), quiet=False) as p:
            p.click("[data-s=connect]")
            p.fill("#addr", f"{e.url}/#t={KEY}")
            p.click("[data-act=go]")
            p.click("[data-act=stay]")
            p.click("nav [data-go=upload]")
            p.click(".seg [data-kind=photos]")
            p.set_input_files("#file", [str(x) for x in sorted(world["films"].glob("s0[01]*"))])
            p.wait_for_selector("#picked .facts")
            go(p)
            until(p, "!LIVE.A.run.live", 90)
            r = p.evaluate("({f: LIVE.A.run.final, o: LIVE.A.run.opts, v: LIVE.engine.server.v})")
            assert r["v"] == "0.1" and r["o"]["pace"] == "real" and r["f"]["n_frames"] == 20, r
    finally:
        e.stop()


def test_change_to_another_server(world, tmp_path):
    """F5: out of the page of one server to the next one, by its address; the key is not on the screen."""
    a, b = Engine(tmp_path / "a", world["truth"]), Engine(tmp_path / "b", world["truth"])
    try:
        with page_at(f"{a.url}/app/#t={KEY}", PHONE) as p:
            until(p, "LIVE.engine.choices")
            p.click("[data-s=connect]")
            assert p.input_value("#addr") == a.url
            p.fill("#addr", f"{b.url}/#t={KEY}")
            p.locator("#addr").blur()
            assert p.input_value("#addr") == b.url and "받아 두었습니다" in p.inner_text("#addrkey")
            p.click("[data-act=go]")
            p.wait_for_selector("[data-act=move]")
            tidy(p)
            p.click("[data-act=stay]")  # stays here: a live connection only
            until(p, "LIVE.engine.server.state === 'reachable'")
            p.click("[data-s=connect]")
            p.click("[data-act=go]")
            p.click("[data-act=move]")
            until(p, f"location.origin === {json.dumps(b.url)} && window.LIVE && LIVE.engine && LIVE.engine.choices")
            assert KEY not in p.url and p.evaluate("LIVE.engine.same") is True
    finally:
        a.stop()
        b.stop()


def test_asking_stops_when_nobody_is_there(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    asked = []
    say = e.srv.about
    e.srv.about = lambda: (asked.append(time.monotonic()), say())[1]
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            p.wait_for_timeout(21500)
            gaps = np.diff(asked)
            assert len(asked) == 3 and ((gaps > 9) & (gaps < 11.5)).all(), gaps
            p.evaluate("LIVE.engine.used -= 121000")
            p.wait_for_timeout(12000)
            assert len(asked) == 3 and "확인을 멈췄습니다" in p.inner_text("#server")
            p.click("#title")
            p.wait_for_timeout(1500)
            assert len(asked) == 4
    finally:
        e.stop()


def test_a_real_model_says_so(world, tmp_path):
    """The third state. There is no real model here: only what the page makes of the server's words is checked."""
    e = Engine(tmp_path / "out", world["truth"])
    say = e.srv.about
    e.srv.about = lambda: {**say(), "stand_in": False, "method": "DA3-SMALL"}
    try:
        with page_at(f"{e.url}/app/#t={KEY}", PHONE) as p:
            until(p, "LIVE.engine.choices")
            for s in ("home", "upload", "capture", "records"):
                p.click(f"nav [data-go={s}]")
                assert "진짜 서버입니다" in p.inner_text("#band") and p.inner_text("#fake") == "진짜 서버" and "시험" not in p.inner_text("#band")
                tidy(p)
            p.click("nav [data-go=upload]")
            shot(p, "진짜서버_폰_올리기")
    finally:
        e.stop()


def test_refused_option_is_explained(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"])
    say = e.srv.about
    e.srv.about = lambda: (lambda a: {**a, "choices": {**a["choices"], "refine": [False, True]}})(say())  # the refiner died after the page asked
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            ready(p, "마당.mp4", world)
            p.click("#opts [name=refine]")
            go(p)
            until(p, "!LIVE.A.run.live")
            t = p.inner_text("#resstate")
            assert "다듬기" in t and "쓸 수 있는 것: 끔" in t
    finally:
        e.stop()
