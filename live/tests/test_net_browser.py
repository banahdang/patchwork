"""The phone page in headless Chrome with a fake camera: page -> server -> page (skipped without playwright / Chrome).

Not a phone: a desktop browser engine with phone-sized window; the WebXR test uses a stand-in for ``navigator.xr``.
"""

import asyncio
import shutil
from pathlib import Path

import numpy as np
import pytest

from live.net.replay import replay
from live.net.server import LiveServer, ServerConfig
from live.net.sim import BadNetwork, Link

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

CHROME = next((p for p in (shutil.which("google-chrome"), shutil.which("chromium"), "/opt/pw-browsers/chromium") if p and Path(p).is_file()), None)
pytestmark = pytest.mark.skipif(async_playwright is None or CHROME is None, reason="needs playwright and Chrome")
FLAGS = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--no-sandbox", "--disable-background-networking", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def write_y4m(session, path, fps=4):
    """The synthetic session as the fake camera's film (4:2:0)."""
    from PIL import Image

    files = sorted((Path(session) / "rgb").iterdir())
    with open(path, "wb") as f:
        for k, p in enumerate(files):
            a = Image.open(p).convert("YCbCr")
            if k == 0:
                f.write(f"YUV4MPEG2 W{a.width} H{a.height} F{fps}:1 Ip A1:1 C420jpeg\n".encode())
            y, cb, cr = a.split()
            half = (a.width // 2, a.height // 2)
            f.write(b"FRAME\n" + np.asarray(y).tobytes() + np.asarray(cb.resize(half)).tobytes() + np.asarray(cr.resize(half)).tobytes())
    return path


async def until(page, expr, timeout=60.0):
    """Poll from outside: the page's own content policy forbids eval, which ``wait_for_function`` needs."""
    for _ in range(int(timeout / 0.1)):
        if await page.evaluate(expr):
            return
        await asyncio.sleep(0.1)
    raise TimeoutError(f"{expr}; page says: {await page.evaluate('document.body.innerText')}")


async def page_session(synth, out, film, seconds, mode="gum", init_js=None, shot=None, fps="4", finish_shot=None, link=None, intro_shot=None, server_kw=None):
    srv = LiveServer(ServerConfig(out=out, truth=synth["truth"], token="k1", **(server_kw or {})))
    port = await srv.start()
    await srv.ready.wait()
    net = BadNetwork(port, *link) if link else None
    if net:
        port = await net.start()
    async with async_playwright() as pw:
        b = await pw.chromium.launch(executable_path=CHROME, args=FLAGS + [f"--use-file-for-fake-video-capture={film}"])
        ctx = await b.new_context(viewport={"width": 360, "height": 780}, device_scale_factor=2, is_mobile=True, has_touch=True, locale="ko-KR", permissions=["camera"])
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)
        if init_js:
            await page.add_init_script(init_js)
        await page.goto(f"http://127.0.0.1:{port}/#t=k1")
        assert "사람이 없는 본인 공간만" in await page.inner_text("#intro")
        if intro_shot:
            await page.screenshot(path=intro_shot)
        await page.click("#opt0")
        await page.select_option("#fps", fps)
        if mode != "gum":
            await page.select_option("#mode", mode)
        await page.click("#setclose")
        await page.click("#go0")
        await until(page, "window.liveNet.maps >= 1")
        await asyncio.sleep(seconds)
        if shot:
            await page.screenshot(path=shot)
        clock = await page.inner_text("#camtag")
        drawn = await page.evaluate("""() => new Promise((ok) => requestAnimationFrame(() => { const c = document.getElementById('map'); const t = document.createElement('canvas');
            t.width = c.width; t.height = c.height; window.dispatchEvent(new Event('resize')); requestAnimationFrame(() => { const g = t.getContext('2d'); g.drawImage(c, 0, 0);
            const d = g.getImageData(0, 0, t.width, t.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++; ok(n); }); }))""")
        await page.click("#go")
        await until(page, "window.liveNet.final !== null")
        if finish_shot:
            await page.screenshot(path=finish_shot)
        info = await page.evaluate("({sent: liveNet.sent, dropped: liveNet.dropped, maps: liveNet.maps, src: liveNet.cameraTimeSource, text: document.getElementById('msg').textContent, done: document.getElementById('done').innerText,"
                                   " newest: liveNet.lasts.length, refined: liveNet.refined, clock})".replace("clock", f"clock: {clock!r}"))
        await b.close()
    await srv.stop()
    if net:
        await net.stop()
    return srv.last_result, info, errors, drawn


def test_page_round_trip_with_fake_camera(synth, tmp_path):
    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    res, info, errors, drawn = asyncio.run(page_session(synth, tmp_path / "out", film, 4.0))
    assert not errors, errors
    assert res["error"] is None and info["maps"] >= 2 and res["source"]["released"] == info["sent"] >= 10
    lat = res["latency"]
    assert lat["n_shown"] == lat["n_keyframes"] >= 3 and lat["total_ms"]["median"] > 0 and lat["clock"]["n_pings"] >= 5
    assert abs(lat["legs_ms"]["uplink"]["median"]) < 60 and drawn > 500  # localhost; points really on the canvas
    assert "계산을 마쳤습니다" in info["text"] and "가장 새 프레임" in info["text"]
    assert f"{info['sent']}장" in info["done"] and "다시 찍기" in info["done"] and "가짜 건물" in info["done"] and info["newest"] >= 2
    assert "/ 5:00" in info["clock"]  # running time and limit
    assert replay(res["session_dir"])["same"]


def test_page_shows_previews_and_reads_compact_messages(synth, tmp_path):
    """L-008: provisional points reach the page before their window, and the 9-byte points give the same picture."""
    from live.controls import from_preset

    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    kw = {"settings": from_preset("preview", warm_start=3, preview=4, kf_interval_s=0.25), "send_format": "compact"}
    res, info, errors, drawn = asyncio.run(page_session(synth, tmp_path / "out", film, 5.0, server_kw=kw, shot=tmp_path / "page.png"))
    assert not errors, errors
    lat = res["latency"]
    assert res["error"] is None and drawn > 500 and lat["previews"]["n_shown"] >= 2 and info["maps"] >= 2
    assert lat["first_seen_ms"]["all_keyframes"]["median"] < lat["total_ms"]["median"]
    assert "첫 점까지" in info["done"] and "노란 잠정 점" in info["done"] and "서버 부하율" in info["done"] and "건너뛴 계산 0번" in info["done"]
    assert f"{res['lane']['load']:.2f}" in info["done"]
    assert replay(res["session_dir"])["same"]


def test_page_shows_refined_segments_and_the_comparison(synth, tmp_path):
    """L-009: first points before the first map, green points of the refined segments, and what the last screen says about them."""
    from live.controls import from_preset

    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    kw = {"settings": from_preset("preview", warm_start=3, preview=4, preview_first=2, kf_interval_s=0.25), "t2": True, "t2_backend": "stub", "t2_model": "0.1,2,0.05", "accuracy": True}
    res, info, errors, drawn = asyncio.run(page_session(synth, tmp_path / "out", film, 7.0, server_kw=kw, finish_shot=tmp_path / "end.png"))
    assert not errors, errors
    assert res["error"] is None and drawn > 500 and res["previews"][0]["before_first_window"]
    s, fp = res["t2_segments"]["summary"], res["latency"]["first_points"]["session"]
    assert s["ready"] == s["closed"] >= 1 and f"{s['ready']} / {s['closed']}곳" in info["done"] and "초록 점으로 표시" in info["done"]
    assert fp["from"] == "tap on start" and fp["via"] == "preview" and fp["parts_ms"]["camera_open"] > 0 and "시작에서 첫 점까지" in info["done"]
    assert f"{res['accuracy']['trajectory']['ate_pct']:.2f} %" in info["done"] and "실제 정확도가 아닙니다" in info["done"]
    assert "늦어서 쓰지 않은" not in info["done"] and info["refined"] == s["closed"]


def test_page_tells_about_photos_that_came_too_late(synth, tmp_path):
    """QA L-008 E2, with a server that only says so: the page's own part."""
    from live.net import server as srv_mod

    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    real = srv_mod.LiveSession.save

    def save(self):
        r = real(self)
        r["lane"]["dropped_late_frames"] = 13
        return r

    mp = pytest.MonkeyPatch()
    mp.setattr(srv_mod.LiveSession, "save", save)
    try:
        _, info, errors, _ = asyncio.run(page_session(synth, tmp_path / "out", film, 1.0))
    finally:
        mp.undo()
    assert not errors and "늦어서 쓰지 않은 사진" in info["done"] and "13장" in info["done"] and "너무 늦어 쓰지 않음" in info["done"]


def test_page_skips_frames_on_a_slow_uplink(synth, tmp_path):
    """4 fps of about 12 kB need 0.4 Mbit/s; the link has 0.2: the page sends fewer frames instead of falling behind."""
    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    res, info, errors, _ = asyncio.run(page_session(synth, tmp_path / "out", film, 5.0, link=(Link(20, mbps=0.2), Link(20))))
    assert not errors and res["error"] is None
    assert info["dropped"] >= 3 and res["source"]["lost"] == 0 and res["source"]["released"] == info["sent"]
    assert res["latency"]["legs_ms"]["uplink"]["max"] < 6000


FAKE_XR = """
(() => { // stand-in for an ARCore phone: camera image = red on top, blue below; the camera moves along +x
  const P = [1.5, 0, 0, 0, 0, 2.0, 0, 0, 0.02, -0.01, -1.0002, -1, 0, 0, -0.20002, 0];
  class Session extends EventTarget {
    updateRenderState(s) { this.renderState = s; } requestReferenceSpace(t) { return Promise.resolve({ t }); }
    requestAnimationFrame(f) { return requestAnimationFrame((t) => { const x = t / 1000; f(t, { getViewerPose: () => ({ emulatedPosition: false, views: [{ camera: { width: 320, height: 240 },
      projectionMatrix: new Float32Array(P), transform: { position: { x, y: 1.5, z: 0 }, orientation: { x: 0, y: 0, z: 0, w: 1 } } }] }) }); }); }
    end() { this.dispatchEvent(new Event('end')); return Promise.resolve(); }
  }
  Object.defineProperty(navigator, 'xr', { value: { isSessionSupported: async () => true, requestSession: async () => { const s = new Session(); s.renderState = {}; return s; } } });
  WebGL2RenderingContext.prototype.makeXRCompatible = async () => {};
  window.XRWebGLLayer = class { constructor() { this.framebuffer = null; } };
  window.XRWebGLBinding = class { constructor(s, gl) { this.gl = gl; } getCameraImage() { const gl = this.gl; if (!this.t) { this.t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, this.t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 2, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([0, 0, 255, 255, 255, 0, 0, 255])); // GL rows: bottom first
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); } return this.t; } };
})();
"""


def test_webxr_path_sends_pose_and_intrinsics(synth, tmp_path):
    from PIL import Image

    from contracts import conventions as cv
    from recon.eval.session import load_session

    film = write_y4m(synth["session"], tmp_path / "cam.y4m")
    res, info, errors, _ = asyncio.run(page_session(synth, tmp_path / "out", film, 2.0, mode="webxr", init_js=FAKE_XR))
    assert not errors, errors
    assert res["error"] is None and res["capture"]["mode"] == "webxr" and info["src"] == "xr_frame"
    s = load_session(res["session_dir"], validate=False)
    assert s.pose_source == "arcore" and s.meta["world_frame"]["type"] == "webxr_local_floor"
    assert np.allclose(s.device_T[:, 1, 3], 1.5) and (np.diff(s.device_T[:, 0, 3]) > 0).all()
    P = [1.5, 0, 0, 0, 0, 2.0, 0, 0, 0.02, -0.01, -1.0002, -1, 0, 0, -0.20002, 0]
    K = cv.webxr_projection_to_intrinsics(P, 320, 240)
    assert all(abs(s.intrinsics[k] - K[k]) < 1e-3 for k in K)
    a = np.asarray(Image.open(s.rgb[s.frame_ids[0]]).convert("RGB"))
    assert a.shape == (240, 320, 3) and a[20, 160, 0] > 200 and a[220, 160, 2] > 200  # upright
    assert replay(res["session_dir"])["same"]


def test_page_says_what_is_wrong_and_fetches_a_late_result(synth, tmp_path):
    """L-007: no key, wrong key, network gone right after "stop" (QA L-006 M2: this used to say "could not start"), film again."""
    film = write_y4m(synth["session"], tmp_path / "cam.y4m")

    async def go():
        srv = LiveServer(ServerConfig(out=tmp_path / "out", truth=synth["truth"], token="k1"))
        port = await srv.start()
        await srv.ready.wait()
        net = BadNetwork(port)
        far = await net.start()
        out = {}
        async with async_playwright() as pw:
            b = await pw.chromium.launch(executable_path=CHROME, args=FLAGS + [f"--use-file-for-fake-video-capture={film}"])
            ctx = await b.new_context(viewport={"width": 360, "height": 780}, permissions=["camera"], locale="ko-KR")
            for name, frag in (("none", ""), ("wrong", "#t=nope")):
                page = await ctx.new_page()
                await page.goto(f"http://127.0.0.1:{port}/{frag}")
                await page.click("#go0")
                await until(page, "document.getElementById('warn').textContent !== '' && window.liveNet.phase === 'idle'")
                out[name] = await page.inner_text("#warn")
                out[name + "_camera"] = await page.evaluate("document.getElementById('video').srcObject === null")
                await page.close()
            page = await ctx.new_page()
            await page.goto(f"http://127.0.0.1:{far}/#t=k1")
            await page.click("#go0")
            await until(page, "window.liveNet.maps >= 1")
            sess = srv.session
            net.target = ("127.0.0.1", 1)  # nothing gets through any more
            await page.click("#go")
            net.cut()
            sess.src.finish(None, 0)  # what the server had is all it gets
            await asyncio.wait_for(sess.done.wait(), 60)
            net.target = ("127.0.0.1", port)
            await until(page, "window.liveNet.final !== null")
            out["late"] = await page.inner_text("#donehead")
            await page.click("#again")
            await until(page, "window.liveNet.phase === 'running' && window.liveNet.maps >= 1")
            await page.click("#go")
            await until(page, "window.liveNet.final !== null")
            out["again"] = await page.inner_text("#donehead")
            # server gone: a clear message, not an endless "connecting"
            await srv.stop()
            await page.click("#again")
            await until(page, "document.getElementById('intro').classList.contains('open') && window.liveNet.phase === 'idle'")
            out["gone"] = await page.inner_text("#warn")
            await b.close()
        await net.stop()
        return out

    out = asyncio.run(go())
    assert "주소가 잘렸습니다" in out["none"] and "열쇠가 틀립니다" in out["wrong"] and out["none_camera"] and out["wrong_camera"]
    assert out["late"] == out["again"] == "끝났습니다"
    assert "새 주소를 받으세요" in out["gone"]
