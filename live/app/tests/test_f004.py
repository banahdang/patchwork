"""F-004: how the pictures come out of a film (which way, and the way back), the wait for the browser kept out of the delays, the speed as the person waited for it,
the 3D model to download, and the width of the result screen. Headless Chrome, CPU stand-in: not Firefox, not Safari, not a GPU.

    python3 -m pytest -q live/app/tests/test_f004.py          PW_SHOTS=<folder> also writes the screenshots
"""

import io
import json
import subprocess
import zipfile
from collections import Counter

import numpy as np
import pytest

from live.app.build_single import build
from live.app.tests.test_app import DESK, PHONE, dev, finished, opened, shot, wide
from live.app.tests.test_real import APP, FULL, KEY, Engine, go, page_at, pytestmark, ready, tidy, until, world  # noqa: F401
from live.net import server as S

SLOW = """(ms) => { const f = LiveFrames.Source.prototype.add; LiveFrames.Source.prototype.add = async function (...a) { if (this.list.length >= 8) await new Promise((ok) => setTimeout(ok, ms)); return f.apply(this, a); }; }"""
TAKE = """async (o) => { if (o.no) for (const k of o.no) if (k === 'codec') delete window.VideoDecoder; else LiveFrames.Source.prototype[k] = async function () { for (let i = 0; i < (o.after || 0); i++) await this.jumpAndAdd(i); throw Object.assign(new Error('test'), { code: 'time' }); };
  LiveFrames.Source.prototype.jumpAndAdd = async function (i) { this.list.push({ blob: new Blob(['x']), w: 1, h: 1, ts: i / 2 }); this.at.push(performance.now()); };
  const s = new LiveFrames.Source('video', [...document.getElementById('probe').files]); await s.run(); return { how: s.how, tried: s.tried.map((x) => [x.how, x.why]), ts: s.list.map((f) => f.ts), total: s.total, error: s.error && s.error.message }; }"""


def probe(p, path):
    p.evaluate("(() => { const i = document.createElement('input'); i.type = 'file'; i.id = 'probe'; document.body.append(i); })()")
    p.set_input_files("#probe", str(path))


@pytest.mark.parametrize("name, no, how, tried", [
    ("code.mp4", [], "codec", []),
    ("code.webm", [], "play", [["codec", "container"]]),
    ("code.mp4", ["codec"], "play", [["codec", "no_webcodecs"]]),
    ("code.mp4", ["codec", "byPlaying"], "seek", [["codec", "no_webcodecs"], ["play", "time"]]),
])
def test_the_way_is_chosen_and_given_up(world, name, no, how, tried):
    with page_at((APP / "index.html").as_uri(), quiet=False) as p:
        probe(p, world["films"] / name)
        r = p.evaluate(TAKE, {"no": no, "after": 5 if "byPlaying" in no else 0})
    assert r["error"] is None and r["how"] == how and r["tried"] == tried, r
    d = np.diff(r["ts"])  # after giving up in the middle: goes on where it was, nothing twice, nothing missing
    assert 19 <= len(r["ts"]) == r["total"] <= 20 and (d > 0.25).all() and (d < 0.8).all(), r


def test_a_film_with_one_key_picture(world, tmp_path):
    """The user's case, most likely: every jump decodes from the start. Decoding once in order does not care."""
    f = tmp_path / "one.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=20", "-c:v", "libx264", "-g", "9999", "-sc_threshold", "0", "-pix_fmt", "yuv420p", str(f)], check=True)
    with page_at((APP / "index.html").as_uri(), quiet=False) as p:
        probe(p, f)
        r = p.evaluate("""async () => { const f = [...document.getElementById('probe').files], out = { keys: (await LiveFrames.readMp4(f[0])).keys };
            for (const w of ['codec', 'seek']) { const s = new LiveFrames.Source('video', f, { ways: [w] }); await s.run(); out[w] = [s.took, s.list.map((x) => x.ts)]; } return out; }""")
    print("ONE KEY PICTURE codec", round(r["codec"][0], 2), "s, seek", round(r["seek"][0], 2), "s")
    assert r["keys"] == 1 and np.allclose(r["codec"][1], r["seek"][1], atol=1e-3) and r["codec"][0] < r["seek"][0]


def test_waiting_for_the_browser_is_not_a_delay(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], settings=FULL["settings"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            p.evaluate(f"({SLOW})(1200)")  # a picture every 1.2 s, the film needs one every 0.5 s
            p.evaluate("Object.defineProperty(LiveFrames.Source.prototype, 'left', { value: () => 0 })")  # and nobody saw it coming
            ready(p, "마당.mp4", world)
            p.click("#opts [value=real]")
            go(p)
            until(p, "document.getElementById('resstate').innerText.includes('실제 속도를 못 맞추고 있습니다')", 30)
            tidy(p)
            shot(p, "느린브라우저_진행")
            until(p, "!LIVE.A.run.live", 90)
            r = p.evaluate("({f: LIVE.A.run.final, slips: LIVE.A.run.slips, wait: LIVE.A.run.wait, taken: LIVE.A.run.taken})")
            assert r["f"]["n_frames"] == 24 and r["wait"]["slip_s"] > 5 and r["wait"]["stalls"] > 5 and (np.diff(r["slips"]) >= 0).all(), r
            assert r["f"]["legs_ms"]["capture_to_send"]["max"] < 500 and r["f"]["total_newest_frame_ms"]["max"] < 5000  # the server's numbers are clean as well
            np.testing.assert_allclose(np.diff(np.array(r["taken"]) - np.array(r["slips"])), 0.5, atol=0.04)  # without the waits: the film's own times
            assert "멈춰 기다렸고" in p.inner_text("#waitnote") and "브라우저 대기 뺌" in p.inner_text("#stats") and "브라우저 대기를 더하면" in p.inner_text("#stats")
            p.click("#numbers summary")
            assert "브라우저 대기를 더하면" in p.inner_text("#numbers")
            tidy(p)
            shot(p, "느린브라우저_끝")
            with p.expect_download() as d:
                p.click("[data-d=json]")
            j = json.loads(open(d.value.path(), encoding="utf-8").read())
            last = j["delay_drawn"][-1]
            assert last["all"] - last["v"] == pytest.approx(r["wait"]["slip_s"], abs=0.1) and j["pictures"]["how"] == "codec"
            # the same pictures again, as fast as possible: nothing to take out any more, and it says so
            p.click("nav [data-go=upload]")
            p.click("#opts [value=max]")
            go(p)
            until(p, "!LIVE.A.run.live", 90)
            assert p.evaluate("LIVE.A.run.wait.reused") is True and "다시 씀" in p.inner_text("#stats")
    finally:
        e.stop()


def test_speed_is_what_the_person_waited_for(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], settings=FULL["settings"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            p.evaluate(f"({SLOW})(900)")
            ready(p, "마당.mp4", world)
            p.click("#opts [value=max]")
            go(p)
            until(p, "!LIVE.A.run.live", 90)
            r = p.evaluate("({i: LIVE.A.run.final.input, w: LIVE.A.run.wait, how: LIVE.A.run.how})")
            v, server = r["i"]["media_s"] / r["w"]["total_s"], r["i"]["speed_x"]
            assert r["how"]["took_s"] > 13 and v < 1 < server and r["w"]["total_s"] > r["how"]["took_s"] + r["i"]["wall_s"] - 0.3, r
            big = p.inner_text("#stats div:nth-child(1)")
            assert f"{v:.2f}" in big and "실제보다 느림" in big and "기다린 전체 시간 기준" in big
            assert "사진 뽑기" in p.inner_text("#stats div:nth-child(2)") and f"{server:.1f}" in p.inner_text("#stats div:nth-child(3)") and "서버 계산만" in p.inner_text("#stats div:nth-child(3)")
            tidy(p)
            shot(p, "정직한속도")
            p.click("nav [data-go=records]")
            until(p, "document.querySelectorAll('.rec').length === 1")
            assert f"처리 속도 {v:.2f} 배" in p.inner_text(".rec") and "서버 계산만" in p.inner_text(".rec")
    finally:
        e.stop()


def test_records_of_before(world, tmp_path):
    """Records made before F-004 (as the ones of 12-31) have neither the waits nor the total: said, or put together from what is there."""
    old = {"kind": "video", "at": 1, "cut": False, "why": "", "memo": "", "fake": False, "real": True, "page": {"sent": 84}, "taken": [0, 0.5, 1.0], "events": [{"t": 17, "msg": {"type": "status", "taken": 84, "received": 84, "load": 0.39}}],
           "server": {"stand_in": False, "preset": "preview", "window": 10, "stride": 2}, "how": {"how": "seek", "took_s": 140.493, "total": 84, "skipped": {"size": 0, "unread": 0, "same": 0}}}
    opts = {"kind": "video", "preset": "preview", "refine": True, "compare": True, "fps": 2, "side": 640}
    with page_at((APP / "index.html").as_uri(), quiet=False) as p:
        p.evaluate("(a) => Promise.all(a.map((r) => LiveStore.put(r)))", [
            {**old, "id": "a", "name": "최대", "opts": {**opts, "pace": "max"}, "final": {"n_frames": 84, "n_keyframes": 84, "input": {"media_s": 41.5, "wall_s": 17.056, "speed_x": 2.433}}},
            {**old, "id": "b", "name": "실제", "opts": {**opts, "pace": "real"}, "final": {"n_frames": 84, "n_keyframes": 84, "legs_ms": {"capture_to_send": {"median": 4.5, "max": 53778}}, "server_ms": {"median": 420}, "total_newest_frame_ms": {"median": 1538}}}])
        p.click("nav [data-go=records]")
        p.click("[data-r=open][data-id=a]")
        p.wait_for_selector("#stats dd")
        t = p.inner_text("#stats")
        assert "0.26 배" in t and "157.5 초" in t and "140.5초" in t and "2.4 배" in t, t
        p.click("nav [data-go=records]")
        p.click("[data-r=open][data-id=b]")
        p.wait_for_selector("#waitnote")
        assert "서버가 느린 것이 아닙니다" in p.inner_text("#waitnote") and "최대 54초" in p.inner_text("#waitnote") and "0.42초" in p.inner_text("#waitnote")


def stl_edges(data):
    n = int(np.frombuffer(data, "<u4", 1, 80)[0])
    a = np.frombuffer(data, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n, 84)["v"]
    assert len(data) == 84 + 50 * n
    c = Counter()
    for t in np.round(a, 3):
        q = [tuple(x) for x in t]
        for i in range(3):
            c[(q[i], q[(i + 1) % 3])] += 1
    return a, c


def test_model_in_the_draft(tmp_path):
    f = tmp_path / "LIVE.html"
    f.write_text(build(), encoding="utf-8")
    for size, name in ((PHONE, "폰"), (DESK, "책상")):
        with opened(f.as_uri(), size) as p:
            dev(p, "ok")
            assert "3D 모델 만들기 (프린트용)" in p.inner_text("#opts") and p.locator("#opts [name=mesh][value=print]").is_checked()
            shot(p, f"모델_올리기_{name}")
            dev(p, "on")
            p.click("#sample")
            finished(p)
            p.wait_for_selector("[data-d=stl]")
            t = p.inner_text("#downloads")
            assert "100 mm" in t and "슬라이서" in t and "근사" in t and "예시 건물입니다" in t
            wide(p)
            with p.expect_download() as d:
                p.click("[data-d=stl]")
            assert d.value.suggested_filename == "가짜_예시_건물_프린트용.stl"
            a, edges = stl_edges(open(d.value.path(), "rb").read())
            assert all(edges[(b, a_)] == n == 1 for (a_, b), n in edges.items()) and np.ptp(a.reshape(-1, 3), axis=0).max() == pytest.approx(100)  # closed, 100 mm
            with p.expect_download() as d:
                p.click("[data-d=print-obj]")
            z = zipfile.ZipFile(io.BytesIO(open(d.value.path(), "rb").read()))
            assert z.testzip() is None and sorted(z.namelist()) == ["model_print.mtl", "model_print.obj", "model_print_texture.png"]
            assert b"FAKE" in z.read("model_print.obj") and "가짜" in z.read("model_print.mtl").decode() and z.read("model_print_texture.png")[:4] == b"\x89PNG"
            before = p.evaluate("LIVE.A.run.id")
            p.click("#modelbar [data-m=print]")
            p.wait_for_function("LIVE.A.model === 'print'")
            p.evaluate("scrollTo(0, 0)")
            shot(p, f"모델_보기_{name}")
            wide(p)
            p.click("#modelbar [data-m='']")
            p.evaluate("document.getElementById('downloads').scrollIntoView()")
            shot(p, f"모델_내려받기_{name}")
            p.reload()  # kept on this device, with its files
            p.click("nav [data-go=records]")
            p.click(f"[data-r=open][data-id={before}]")
            p.wait_for_selector("[data-d=stl]")
            dev(p, "nomesh")
            finished(p)
            p.wait_for_selector("[data-d=surface-obj]")
            t = p.inner_text("#downloads")
            assert "프린트용 파일이 없습니다" in t and "사유: 구멍이나" in t and p.locator("[data-d=stl]").count() == 0
            p.evaluate("document.getElementById('downloads').scrollIntoView()")
            shot(p, f"모델_실패_{name}")
            dev(p, "ok")
            p.click("#opts [value=off]")
            p.click("#upgo")
            finished(p)
            assert p.locator("#modelbar").is_hidden() and p.locator("[data-d=map]").count() == 1 and "3D 모델 만들기" in p.inner_text("#downloads")


def test_a_server_without_models(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], settings=FULL["settings"])
    if hasattr(e.cfg, "mesh"):
        e.stop()
        e = Engine(tmp_path / "out2", world["truth"], settings=FULL["settings"], mesh=False)
    asked = []
    choose = e.srv.choose
    e.srv.choose = lambda h: (asked.append(h.get("options")), choose(h))[1]
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            ready(p, "마당.mp4", world)
            assert p.locator("#opts [name=mesh]").count() == 0 and "지원하지 않습니다" in p.inner_text("#opts")
            p.click("#opts [value=max]")
            go(p)
            until(p, "!LIVE.A.run.live", 90)
            until(p, "LIVE.A.run.bundle.state === 'have'", 10)
            assert "mesh" not in asked[0] and p.locator("[data-d=stl], [data-d=surface-obj]").count() == 0 and "지원하지 않는 서버" in p.inner_text("#downloads")
    finally:
        e.stop()


@pytest.mark.skipif(not hasattr(S.ServerConfig, "mesh"), reason="this engine makes no models yet (L-011)")
def test_model_of_a_server(world, tmp_path):
    e = Engine(tmp_path / "out", world["truth"], settings=FULL["settings"])
    try:
        with page_at(f"{e.url}/app/#t={KEY}") as p:
            until(p, "LIVE.engine.choices")
            ready(p, "마당.mp4", world)
            assert p.locator("#opts [name=mesh][value=print]").is_checked()
            p.click("#opts [value=max]")
            go(p)
            until(p, "!LIVE.A.run.live", 150)
            until(p, "LIVE.A.run.bundle.state === 'have'", 20)
            print("MESH", json.dumps(p.evaluate("LIVE.A.run.final.mesh"), ensure_ascii=False), p.inner_text("#downloads"))
            tidy(p)
            if p.evaluate("LIVE.A.run.final.mesh.status") == "OK":
                for k in p.evaluate("[...document.querySelectorAll('#modelbar [data-m]')].map((b) => b.dataset.m).filter(Boolean)"):
                    p.click(f"#modelbar [data-m={k}]")
                    until(p, f"LIVE.A.model === {json.dumps(k)}", 30)
                    shot(p, f"모델_서버_{k}")
                for b in p.evaluate("[...document.querySelectorAll('#downloads [data-d$=obj]')].map((b) => b.dataset.d)"):
                    with p.expect_download() as d:
                        p.click(f"[data-d={b}]")
                    assert zipfile.ZipFile(d.value.path()).testzip() is None
    finally:
        e.stop()


def test_nothing_sticks_out_at_any_width(tmp_path):
    f = tmp_path / "LIVE.html"
    f.write_text(build(), encoding="utf-8")
    with opened(f.as_uri(), {"width": 1290, "height": 760}) as p:
        dev(p, "on")
        p.click("#sample")
        finished(p)
        p.wait_for_selector("[data-d=stl]")
        p.click("#numbers summary")
        for w in (900, 1000, 1100, 1200, 1290, 1400, 1660, 1800):
            p.set_viewport_size({"width": w, "height": 760})
            p.wait_for_timeout(150)
            out = p.evaluate("""() => { const r = innerWidth - 8; return [...document.querySelectorAll('#side *, #stage *, header *')].filter((e) => e.offsetParent && !e.closest('svg') && e.getBoundingClientRect().right > r).map((e) => e.outerHTML.slice(0, 120)); }""")
            side = p.evaluate("(() => { const s = document.getElementById('side'); return [s.scrollWidth, s.clientWidth, s.getBoundingClientRect().right]; })()")
            assert out == [] and side[0] <= side[1] and p.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, (w, out, side)
            if w == 1290:
                p.evaluate("document.getElementById('downloads').scrollIntoView()")
                shot(p, "폭1290_결과")
