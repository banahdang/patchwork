"""The F-001 draft in headless Chrome, as one file from file://: every screen to the end, 0 page errors, 0 requests to the outside;
and the stand-in's 3D messages read by the engine's own ``live.net.protocol`` (skipped without playwright / Chrome).

    python3 -m pytest -q live/app/tests/test_app.py          PW_SHOTS=<folder> also writes the screenshots
"""

import base64
import json
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest

from live.app.build_single import build
from live.net import protocol as P

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

CHROME = next((p for p in (shutil.which("google-chrome"), shutil.which("chromium"), "/opt/pw-browsers/chromium") if p and Path(p).is_file()), None)
pytestmark = pytest.mark.skipif(sync_playwright is None or CHROME is None, reason="needs playwright and Chrome")
FLAGS = ["--no-sandbox", "--disable-background-networking", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--no-proxy-server"]  # the browser itself reaches nothing outside either
CAMERA = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]
PHONE, DESK = {"width": 380, "height": 780}, {"width": 1280, "height": 800}
SHOTS = os.environ.get("PW_SHOTS")


@pytest.fixture(scope="module")
def page_file(tmp_path_factory):
    f = tmp_path_factory.mktemp("app") / "LIVE.html"
    f.write_text(build(), encoding="utf-8")
    return f


@contextmanager
def opened(url, size=PHONE, flags=(), speed=4):
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROME, args=FLAGS + list(flags))
        ctx = b.new_context(viewport=size, device_scale_factor=2 if size is PHONE else 1, has_touch=size is PHONE, is_mobile=size is PHONE, locale="ko-KR", accept_downloads=True)
        page, errors, outside = ctx.new_page(), [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("request", lambda r: outside.append(r.url) if re.match(r"(https?|wss?):", r.url) else None)
        page.goto(url)
        page.evaluate(f"LIVE.engine.speed = {speed}")
        yield page
        assert errors == [] and page.evaluate("LIVE.A.errors") == []
        assert outside == []
        b.close()


def wide(page):  # nothing sticks out to the side; every visible button is at least 44 px high
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    assert page.evaluate("[...document.querySelectorAll('button, select')].filter(b => b.offsetParent && b.getBoundingClientRect().height < 43.5).map(b => b.outerHTML)") == []
    assert page.locator("#fake").is_visible() and "가짜 자료" in page.inner_text("#fake")  # "made-up data" is always on the screen
    assert "예시 건물" in page.inner_text("#mocknote") if page.locator("#mocknote").is_visible() else page.locator("#band").is_visible() or page.locator("#caplive").is_visible()


def shot(page, name):
    if SHOTS:
        page.wait_for_timeout(500)
        page.screenshot(path=f"{SHOTS}/캡처_{name}.png")


def dev(page, key):
    page.click("#fake")
    page.click(f"[data-k={key}]")


def finished(page, timeout=60000):
    page.wait_for_function("LIVE.A.run && !LIVE.A.run.live", timeout=timeout)
    page.wait_for_selector("#downloads button", timeout=5000)


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    d = tmp_path_factory.mktemp("film")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=15:duration=14", "-c:v", "libvpx", "-b:v", "500k", str(d / "마당.webm")], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(d / "마당.webm"), "-vf", "fps=2", str(d / "p%02d.jpg")], check=True)
    return d


def test_upload_to_records(page_file, film, tmp_path):
    with opened(page_file.as_uri()) as p:
        assert "서버 꺼짐" in p.inner_text("#server")
        shot(p, "검토_꺼짐")
        p.click("#fake")
        shot(p, "검토_상황")
        p.click("#dlg >> text=닫기")
        wide(p)
        p.click("[data-s=on]")
        p.wait_for_selector("#server .prep")
        p.wait_for_function("LIVE.engine.server.state === 'on'")
        shot(p, "폰1_시작")
        wide(p)
        p.click(".choices [data-kind=video]")
        assert p.locator("#upgo").is_disabled()
        p.set_input_files("#file", str(film / "마당.webm"))
        p.wait_for_selector("#picked .facts")
        t = p.inner_text("#picked")
        assert "0:14" in t and "360 × 640" in t and "약 28장" in t
        p.wait_for_function("document.querySelectorAll('.thumbs canvas').length === 4")
        wide(p)
        shot(p, "폰2_올리기")
        for v in ("precise", "max", "balanced", "real"):
            p.click(f"#opts [value={v}]")
        p.click("#upgo")
        p.wait_for_selector("#steps li.now")
        p.wait_for_function("document.querySelectorAll('#layers b').length === 3 && LIVE.A.run.events.some(e => e.buf)")
        wide(p)
        finished(p)
        assert "끝났습니다" in p.inner_text("#resstate")
        wide(p)
        n = lambda k: int(re.sub(r"\D", "", p.inner_text(f"#layers [data-l={k}] b")))  # noqa: E731
        end = n("map"), n("ref")
        assert end[0] > 5000 and end[1] > 2000
        p.evaluate("(() => { const s = document.getElementById('seek'); s.value = 5; s.oninput(); })()")
        assert n("map") < end[0]
        p.click("#play")
        p.wait_for_function("!LIVE.A.playing")
        assert (n("map"), n("ref")) == end
        for key, suffix in (("map", ".ply"), ("ref", ".ply"), ("json", ".json"), ("html", ".html")):
            with p.expect_download() as d:
                p.click(f"[data-d={key}]")
            f = tmp_path / (key + suffix)
            d.value.save_as(f)
            assert d.value.suggested_filename.startswith("가짜_") and d.value.suggested_filename.endswith(suffix)
        ply = (tmp_path / "map.ply").read_bytes()
        head, body = ply.split(b"end_header\n", 1)
        assert f"element vertex {end[0]}".encode() in head and len(body) == 15 * end[0]
        assert json.loads((tmp_path / "json.json").read_text())["fake"] is True
        p.click("nav [data-go=records]")
        p.wait_for_selector(".rec")
        assert "마당" in p.inner_text(".rec") and "균형" in p.inner_text(".rec")
        p.reload()  # still there after closing the page
        p.click("nav [data-go=records]")
        p.wait_for_selector(".rec")
        p.click("[data-r=edit]")
        p.fill("#memo", "흐린 날")
        p.click("[data-act=save]")
        p.wait_for_selector(".rec b")
        p.click("[data-r=edit]")
        p.click("[data-act=del]")
        p.click("[data-act=y]")
        p.wait_for_selector("text=저장된 기록이 없습니다")
        wide(p)


def test_photos_and_wrong_files(page_file, film, tmp_path):
    with opened(page_file.as_uri(), DESK) as p:
        p.click(".choices [data-kind=photos]")
        p.set_input_files("#file", [str(f) for f in sorted(film.glob("p*.jpg"))])
        p.wait_for_selector("#picked .facts")
        assert "360 × 640" in p.inner_text("#picked") and re.search(r"2[789]장", p.inner_text("#picked"))
        assert "언제나 최대 속도" in p.inner_text("#opts")
        shot(p, "책상1_올리기")
        p.click("#upgo")  # the server is off: asked, then started by itself
        p.click("[data-act=on]")
        p.wait_for_selector("#server .prep")
        finished(p)
        assert "처리 속도" in p.inner_text("#cap1") and "장/초" in p.inner_text("#stats") and p.locator("#chart1 path").count() > 2
        (tmp_path / "a.pdf").write_bytes(b"%PDF")
        (tmp_path / "broken.mp4").write_bytes(b"not a film")
        p.click("nav [data-go=upload]")
        p.click(".seg [data-kind=video]")
        p.set_input_files("#file", str(tmp_path / "a.pdf"))
        p.wait_for_selector(".badbox")
        assert p.locator("#upgo").is_disabled()
        p.set_input_files("#file", str(tmp_path / "broken.mp4"))
        p.wait_for_selector(".warnbox")
        dev(p, "long")
        assert p.locator("#upgo").is_disabled()
        shot(p, "검토_긴영상")
        p.click("[data-p=cut]")
        assert p.locator("#upgo").is_enabled()


@pytest.mark.parametrize("cam", [False, True])
def test_capture(page_file, cam):
    with opened(page_file.as_uri(), flags=CAMERA if cam else ()) as p:
        dev(p, "on")
        p.click("nav [data-go=capture]")
        wide(p)
        p.click("#capgo")
        p.wait_for_selector("#caplive")
        assert p.evaluate("!!document.getElementById('video').srcObject") is cam
        p.wait_for_function("LIVE.engine.job && LIVE.engine.job.t > 13")
        if not cam:
            p.evaluate("LIVE.engine.speed = 1")
            p.wait_for_timeout(600)
            shot(p, "폰3_촬영")
            p.evaluate("LIVE.engine.speed = 4")
        assert p.locator("#camnote").is_visible() is not cam and ("가짜 카메라" in p.inner_text("#camtag")) is not cam
        wide(p)
        p.click("nav [data-go=home]")  # not lost by a slip
        p.click("[data-act=no]")
        p.click("#capstop")
        assert p.evaluate("document.getElementById('video').srcObject") is None
        finished(p)
        assert "촬영" in p.inner_text("#resname")


def test_trouble(page_file):
    with opened(page_file.as_uri()) as p:
        dev(p, "fail")
        p.wait_for_selector("text=서버 켜지 못함")
        dev(p, "low")
        p.wait_for_selector("text=2분 안에 꺼집니다")
        dev(p, "cut")
        p.wait_for_selector("text=다시 잇는 중", timeout=20000)
        p.wait_for_function("LIVE.A.run.conn === 'ok'")
        dev(p, "gone")
        p.wait_for_selector("text=돌아오지 않아", timeout=20000)
        finished(p)
        dev(p, "slow")
        p.wait_for_selector("text=밀리고 있습니다", timeout=20000)
        dev(p, "error")
        p.wait_for_selector("text=일부러 낸 오류")
        shot(p, "검토_오류")
        wide(p)
        dev(p, "on")
        p.click("#sample")
        p.wait_for_function("LIVE.engine.job && LIVE.engine.job.t > 6")
        p.click("#rescancel")
        shot(p, "검토_그만두기")
        p.click("[data-act=end]")  # stop: still the last numbers
        finished(p)
        assert p.evaluate("LIVE.A.run.cut") is False and "여기까지만" not in p.inner_text("#steps") and p.evaluate("LIVE.A.run.final.n_frames") < 40
        dev(p, "on")
        p.click("#sample")
        p.wait_for_function("LIVE.engine.job && LIVE.engine.job.t > 5")
        p.click("nav [data-go=home]")
        p.click("[data-s=off]")
        p.click("[data-act=off]")
        p.wait_for_function("!LIVE.A.run.live && LIVE.engine.server.state === 'off'")
        dev(p, "clear")
        p.wait_for_selector("text=저장된 기록이 없습니다")


def test_result_and_compare(page_file):
    for size, name in ((PHONE, "폰"), (DESK, "책상")):
        with opened(page_file.as_uri(), size) as p:
            dev(p, "on")
            p.click("#sample")
            p.wait_for_function("LIVE.engine.job && LIVE.engine.job.t > 20.7")
            p.evaluate("LIVE.engine.speed = 0")
            shot(p, "폰4_진행" if size is PHONE else "책상2_진행")
            wide(p)
            p.evaluate("LIVE.engine.speed = 4")
            finished(p)
            p.click("#solid")
            p.evaluate("(() => { const s = document.getElementById('seek'); s.value = 14.7; s.oninput(); })()")
            shot(p, "검토_결과_" + name)
            p.evaluate("scrollTo(0, 640)")
            shot(p, "검토_결과아래_" + name)
            dev(p, "seed")
            p.wait_for_selector("#cmpgo:enabled")
            wide(p)
            shot(p, "검토_목록_" + name)
            p.click("#cmpgo")
            p.wait_for_selector("#cmptable td")
            shot(p, "폰5_비교" if size is PHONE else "책상3_비교")
            wide(p)


def test_separate_files():  # the same page as separate files (how a server will send it)
    with opened((Path(__file__).resolve().parents[1] / "index.html").as_uri(), DESK) as p:
        dev(p, "ok")
        assert p.locator("#upgo").is_enabled()


def test_messages_are_the_protocol(page_file):
    """What the stand-in sends is what the server will send: decoded by the engine's own code, same points as in the page."""
    js = """() => { const s = LiveFake.simulate({kind:'camera', preset:'preview', refine:true, pace:'real', seconds:20}), c = new Live3D.Cloud();
      for (const e of s.events) if (e.buf) c.apply(e.buf);
      const b64 = (b) => { let t = ''; for (const x of new Uint8Array(b)) t += String.fromCharCode(x); return btoa(t); };
      return { msgs: s.events.map(e => e.buf ? b64(e.buf) : e.msg), n: c.n, pos: Array.from(c.pos.subarray(0, 3 * c.n)), ref: c.refN, prov: c.provN }; }"""
    with opened(page_file.as_uri()) as p:
        r = p.evaluate(js)
    m, kinds, ref = P.MapMirror(), set(), 0
    for x in r["msgs"]:
        if isinstance(x, dict):
            kinds.add(x["type"])
            continue
        h, body = P.unpack(base64.b64decode(x))
        kinds.add(h["type"])
        if h["type"] == "map":
            m.apply(h, body)
        elif h["type"] == "preview":
            m.apply_preview(h, body)
        else:
            ref += len(P.decode_refined(h, body)["points"])
    assert kinds == {"map", "preview", "refined", "status", "final"}
    assert m.points().shape == (r["n"], 3) and ref == r["ref"] and r["prov"] == 0
    np.testing.assert_allclose(m.points(), np.array(r["pos"]).reshape(-1, 3), atol=1e-4)
