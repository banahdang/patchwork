"""S-001: the entrance page and the switch for the GPU, in headless Chrome. The entrance and the "GPU" are two real servers (live.net.space, two
addresses, both with the CPU stand-in: the 3D is made up); the Hugging Face Hub is made up too (live/tests/hub_stub.py). Not Safari, not a real Space."""

import json
import re
import time

import pytest

from live.app.tests.test_app import CHROME, PHONE, SHOTS, sync_playwright
from live.app.tests.test_real import page_at, shot, tidy, until, world  # noqa: F401 - world is a fixture
from live.tests.hub_stub import FakeHub
from live.tests.test_s001 import KEY, TOKEN, Proc, free_port

pytestmark = pytest.mark.skipif(sync_playwright is None or CHROME is None, reason="needs playwright and Chrome")


@pytest.fixture
def door(tmp_path):
    hub = FakeHub()
    hub.after_restart = "BUILDING"
    gpu_port = free_port()
    p = Proc(tmp_path, LIVE_HUB_TOKEN=TOKEN, LIVE_GPU_SPACE="me/gpu", LIVE_GPU_URL=f"http://127.0.0.1:{gpu_port}", LIVE_HUB_ENDPOINT=hub.url)
    more = []

    def gpu():
        q = Proc(tmp_path, PORT=str(gpu_port), LIVE_ROLE="engine", LIVE_HUB_TOKEN=TOKEN, SPACE_ID="me/gpu", LIVE_HUB_ENDPOINT=hub.url, LIVE_ENTRANCE=p.url)
        q.url = f"http://127.0.0.1:{gpu_port}"
        more.append(q)
        return q

    p.until("SPACE=ready")
    yield p, hub, gpu, gpu_port
    for x in [*more, p]:
        x.stop()
    hub.stop()


def run_film(p, world):  # noqa: F811
    p.click("nav [data-go=home]")
    p.click(".choices [data-kind=video]")
    p.set_input_files("#file", str(world["films"] / "마당.mp4"))
    p.wait_for_selector("#picked .facts")
    p.click("input[name=pace][value=max]")
    p.click("#upgo")
    until(p, "LIVE.A.run && !LIVE.A.run.live && LIVE.A.run.final", 120)
    p.wait_for_selector("#downloads button")


def test_door_and_gpu(world, door):  # noqa: F811
    d, hub, gpu, gpu_port = door
    asked = []
    with page_at(d.url + "/", size=PHONE, quiet=False) as p:  # the plain address, as from a bookmark
        p.on("request", lambda r: asked.append((r.method, r.url)))
        p.wait_for_selector("#keyin")
        assert "접속 열쇠가 필요합니다" in p.inner_text("#server") and p.is_hidden("#gpu")
        tidy(p)
        shot(p, "입구1_열쇠")
        p.fill("#keyin", KEY)
        p.click("#keyform button")
        until(p, "LIVE.engine.server.info && document.getElementById('gpu').innerText.includes('GPU 꺼짐')")
        assert p.inner_text("#fake") == "시험 모델 (가짜 3D)" and "과금되지 않습니다" in p.inner_text("#gpu") and "$1.80" in p.inner_text("#gpu") and "길어도 60분" in p.inner_text("#gpu")
        tidy(p)
        shot(p, "입구2_꺼짐")
        # the free test model, the whole way
        run_film(p, world)
        assert "예시 건물입니다" in p.inner_text("#mocknote")
        shot(p, "입구3_시험모델_끝")
        # a reload, every screen, the dialog closed again: nothing is switched on, and the GPU's address is not touched
        p.reload()
        until(p, "LIVE.engine.server.info && LIVE.engine.server.info.gpu_switch")
        for s in ("upload", "capture", "records", "home"):
            p.click(f"nav [data-go={s}]")
        p.wait_for_selector("[data-g=on]")
        p.click("[data-g=on]")
        t = p.inner_text("#dlgbody")
        assert "켜면 과금됩니다. 시간당 $1.80, 10분에 약 $0.30" in t and "길어도 60분" in t
        shot(p, "입구4_켜기_확인")
        p.click("[data-act=no]")
        p.wait_for_timeout(500)
        assert hub.asked("restart") == 0 and not [u for m, u in asked if m == "POST" or f":{gpu_port}" in u]
        # now really
        p.click("[data-g=on]")
        p.click("[data-act=on]")
        until(p, "document.getElementById('gpu').innerText.includes('이미지를 만들고')")
        assert hub.asked("restart") == 1 and "이 동안은 과금되지 않습니다" in p.inner_text("#gpu")
        shot(p, "입구5_켜는중")
        hub.stage = "APP_STARTING"
        until(p, "document.getElementById('gpu').innerText.includes('지금부터 과금')")
        assert not [u for m, u in asked if f":{gpu_port}" in u]
        g = gpu()
        hub.stage = "RUNNING"
        until(p, "LIVE.engine.linked && LIVE.engine.server.state === 'on'", 90)
        p.wait_for_timeout(1200)
        t = p.inner_text("#home")
        assert "GPU 켜짐" in t and "이번에 켜진 시간" in t and "꺼지는 시각" in t and f"127.0.0.1:{gpu_port}" in t and p.is_visible("[data-g=off]")
        until(p, "LIVE.engine.left != null && LIVE.engine.left <= 600", 25)  # until its self check is over it only knows the longest time
        p.wait_for_timeout(1200)
        assert re.fullmatch(r"\d:\d\d", p.inner_text("#left"))
        tidy(p)
        shot(p, "입구6_GPU켜짐")
        # a film through the other address, its files too; the record stays with the entrance
        run_film(p, world)
        r = p.evaluate("({base: LIVE.engine.base, error: LIVE.A.run.final.error, res: !!LIVE.A.run.final.result, dl: document.getElementById('downloads').innerText})")
        assert r["base"] == g.url and r["error"] is None and r["res"] and "받을 수 없습니다" not in r["dl"], r
        shot(p, "입구7_GPU_끝")
        assert "SESSION 1:" in g.log and p.url.startswith(d.url) and p.evaluate("LiveStore.all().then(a => a.length)") == 2
        # a reload while it is on: back to it without another start
        p.reload()
        until(p, "LIVE.engine.linked && LIVE.engine.server.state === 'on'", 60)
        assert hub.asked("restart") == 1
        # it fell asleep: the page must not touch its address any more, that would wake it
        hub.stage = "RUNTIME_ERROR"
        until(p, "!LIVE.engine.linked", 60)
        n = len([u for m, u in asked if f":{gpu_port}" in u])
        hub.stage = "RUNNING"
        until(p, "document.querySelector('[data-g=use]')", 60)
        assert len([u for m, u in asked if f":{gpu_port}" in u]) == n  # somebody else's, or an old one: not used unasked
        p.click("[data-g=use]")
        until(p, "LIVE.engine.linked && LIVE.engine.server.state === 'on'", 60)
        p.click("[data-g=off]")
        until(p, "!LIVE.engine.linked && document.getElementById('gpu').innerText.includes('GPU 꺼짐')", 60)
        assert hub.stage == "PAUSED" and hub.asked("restart") == 1
        assert p.evaluate("LiveStore.all().then(a => a.length)") == 2
        # a refused start says why
        hub.fail = {"restart": 402}
        p.click("[data-g=on]")
        p.click("[data-act=on]")
        until(p, "document.getElementById('dlgbody').innerText.includes('되지 않았습니다')")
        assert "크레딧이나 요금제" in p.inner_text("#dlgbody")


def test_sleeping_gpu_is_never_touched_by_an_open_page(door):
    """The page is linked to the GPU, which falls asleep behind its back: the next look goes to the entrance first."""
    d, hub, gpu, gpu_port = door
    gpu()
    hub.stage = "RUNNING"
    with page_at(f"{d.url}/#t={KEY}", quiet=False) as p:
        p.wait_for_selector("[data-g=use]")
        p.click("[data-g=use]")
        until(p, "LIVE.engine.linked && LIVE.engine.server.state === 'on'", 90)
        hub.stage = "SLEEPING"
        time.sleep(9)  # what the page knows is old now
        seen = []
        p.on("request", lambda r: seen.append(r.url))
        p.evaluate("LIVE.engine.check()")
        p.wait_for_timeout(3000)
        until(p, "!LIVE.engine.linked", 30)
        late = [i for i, u in enumerate(seen) if f":{gpu_port}" in u]
        door_first = next(i for i, u in enumerate(seen) if u.endswith("/api/gpu"))
        assert not [i for i in late if i > door_first], json.dumps(seen)
        assert KEY not in p.url and p.evaluate("localStorage.length") == 0  # opened with a link: kept only if asked for
        p.click("nav [data-go=home]")
        p.check("#keepkey")
        assert p.evaluate("localStorage.getItem('live-key')") == KEY
        p.uncheck("#keepkey")
        assert p.evaluate("localStorage.length") == 0
