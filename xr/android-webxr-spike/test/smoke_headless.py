#!/usr/bin/env python3
"""Headless Chrome smoke test of the built site (dist/), no phone needed.

  S1 start screen   : loads, shows the build id and the XR-support status (desktop: no immersive-ar)
  S2 viewer preview : non-XR viewer tier renders the splat scene (pixels change, fps > 0)
  S3 mock XR run    : ?mock=1&auto=1 drives the FULL participant pipeline in the browser
                      (Spark render, WebGL2 camera blit + PBO readback, JPEG worker,
                      IndexedDB, shutter/gain script, zip export) -> download ->
                      contracts/validate.py + upright-image check (red TOP band) +
                      HUD frame count == exported frames + no frame in shutter intervals
  S4 camera denied  : ?mock=1&mock_deny=camera -> guidance screen, 0 frames stored
  S5 motion denied  : ?mock=1&mock_deny=motion -> "걸음 감지 불가" banner, rest works

Usage: python3 test/smoke_headless.py   (after `npm run build`)
Artifacts (screenshots, downloaded zip, JSON log): test/smoke-out/
WebGL in headless Chrome uses SwiftShader (CPU), so fps here says nothing about the S23.
"""
from __future__ import annotations

import contextlib
import functools
import http.server
import io
import json
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DIST = ROOT / "dist"
OUT = HERE / "smoke-out"
REPO = ROOT.parents[1]
VALIDATOR = REPO / "contracts" / "validate.py"
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-webgl", "--no-sandbox"]
SETTINGS = {
    "region_id": "se-malmo",
    "area_slug": "",
    "start_point": "",
    "scene_code": "S9",
    "method_code": "M2",
    "pseudonym_id": "p-smoke0001",
    "device_id": "s23",
    "gps_enabled": False,
    "consent_recorded_utc": "2026-11-21T09:00:00.000Z",
}
N_SPLATS = 40000

results: dict[str, dict] = {}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@contextlib.contextmanager
def serve(directory: Path):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(directory)))
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


def new_page(browser, base, path, settings=True):
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, device_scale_factor=1, accept_downloads=True)
    if settings:
        ctx.add_init_script(f"localStorage.setItem('pw.t005.settings', {json.dumps(json.dumps(SETTINGS))});")
    page = ctx.new_page()
    logs: list[str] = []
    page.on("console", lambda m: logs.append(f"{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
    page.goto(base + path)
    page.wait_for_function("window.__t005 && window.__t005.ready === true", timeout=60000)
    return ctx, page, logs


def record(name, ok, **info):
    results[name] = {"ok": bool(ok), **info}
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {json.dumps(info, ensure_ascii=False)[:600]}")


def s1_start(browser, base):
    ctx, page, logs = new_page(browser, base, f"/?n={N_SPLATS}")
    page.wait_for_timeout(800)
    support = page.inner_text("#support")
    build = page.inner_text("[data-build]")
    page.screenshot(path=str(OUT / "s1_start.png"), full_page=True)
    ok = "WebXR" in support or "immersive-ar" in support
    ok &= build not in ("", "-")
    ok &= page.is_disabled("#btnAR")  # no immersive-ar on desktop
    errs = [l for l in logs if l.startswith(("error", "pageerror"))]
    record("S1 start screen", ok and not errs, support=support, build=build, errors=errs[:3])
    ctx.close()


def canvas_stats(page, name):
    png = page.screenshot(path=str(OUT / name))
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
    return float(a.std()), len(np.unique(a.reshape(-1, 3)[::97], axis=0))


def s2_viewer(browser, base):
    ctx, page, logs = new_page(browser, base, f"/?viewer=1&n={N_SPLATS}")
    page.wait_for_function("window.__t005.viewer.frames > 15", timeout=90000)
    page.wait_for_timeout(1500)
    std1, uniq1 = canvas_stats(page, "s2_viewer_path.png")
    hud = page.evaluate("({mode: document.getElementById('hMode').textContent, fps: document.getElementById('hFps').textContent, extra: document.getElementById('hExtra').textContent})")
    page.click("#btnMap")
    page.wait_for_timeout(1500)
    std2, uniq2 = canvas_stats(page, "s2_viewer_map.png")
    frames = page.evaluate("window.__t005.viewer.frames")
    errs = [l for l in logs if l.startswith(("error", "pageerror"))]
    ok = std1 > 10 and uniq1 > 50 and std2 > 10 and "관람자" in hud["mode"] and frames > 15 and not errs
    record("S2 viewer preview", ok, hud=hud, frames=frames, pixel_std=[round(std1, 1), round(std2, 1)], unique_colours=[uniq1, uniq2], errors=errs[:3])
    ctx.close()


def s3_mock(browser, base, dur=34):
    ctx, page, logs = new_page(browser, base, f"/?mock=1&auto=1&dur={dur}&n={N_SPLATS}&cap_hz=2&cap_scale=0.5")
    snaps = []
    t_end = time.time() + dur * 6 + 60
    with page.expect_download(timeout=(dur * 6 + 90) * 1000) as dl_info:
        while time.time() < t_end:
            st = page.evaluate("window.__t005.app.mode")
            if st == "participant":
                snaps.append(page.evaluate("window.__t005.hud()"))
                if len(snaps) == 3:
                    page.screenshot(path=str(OUT / "s3_mock_hud.png"))
                if snaps and snaps[-1].get("shutterClosed") and not (OUT / "s3_mock_seated.png").exists():
                    page.screenshot(path=str(OUT / "s3_mock_seated.png"))
            if page.evaluate("window.__t005.lastExport") is not None:
                break
            page.wait_for_timeout(500)
    dl = dl_info.value
    zpath = OUT / dl.suggested_filename
    dl.save_as(str(zpath))
    page.screenshot(path=str(OUT / "s3_mock_export.png"))
    last = page.evaluate("window.__t005.lastExport")
    errs = [l for l in logs if l.startswith(("error", "pageerror"))]
    checks = {}
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        meta_name = next(n for n in names if n.endswith("meta.json"))
        meta = json.loads(z.read(meta_name))
        sdir = meta_name.rsplit("/", 1)[0]
        imgs = sorted(n for n in names if n.startswith(sdir + "/rgb/"))
        poses = z.read(sdir + "/poses.csv").decode().strip().splitlines()[1:]
        # upright check: mock camera has a red band at the TOP and a blue band at the bottom
        upright = 0
        for n in imgs[:: max(1, len(imgs) // 12)]:
            im = np.asarray(Image.open(io.BytesIO(z.read(n))).convert("RGB")).astype(int)
            h = im.shape[0]
            top = im[: int(h * 0.03)].mean(axis=(0, 1))
            bot = im[-int(h * 0.03) :].mean(axis=(0, 1))
            upright += int(top[0] > 150 and top[2] < 100 and bot[2] > 150 and bot[0] < 100)
        checks["upright_sampled"] = f"{upright}/{len(imgs[:: max(1, len(imgs) // 12)])}"
        checks["upright_ok"] = upright == len(imgs[:: max(1, len(imgs) // 12)])
        t_dev = [float(l.split(",")[1]) for l in poses]
        iv = meta["capture"].get("shutter_closed_intervals", [])
        inside = [t for t in t_dev for a, b in iv if a <= t <= b]
        checks["frames"] = len(imgs)
        checks["poses"] = len(poses)
        checks["shutter_intervals"] = len(iv)
        checks["frames_inside_shutter"] = len(inside)
        checks["simulated_marked"] = meta["extensions"]["t005"]["simulated"] is True and meta["device"]["id"] == "mock" and meta["app"]["mode"] == "mock-xr"
        checks["mode_events"] = [e["type"] + (f":{e.get('value')}" if "value" in e else "") for e in meta["extensions"]["t005"].get("mode_events", [])][:8]
        checks["perf"] = meta["extensions"]["t005"].get("perf")
    # HUD count just before export vs exported frames
    hud_last = max((s["saved"] for s in snaps), default=-1)
    checks["hud_saved_max"] = hud_last
    checks["hud_seen_seated"] = any(s.get("mode") == "seated" for s in snaps)
    checks["hud_scales_seen"] = sorted({s.get("scale") for s in snaps if s.get("scale")})
    checks["hud_steps_max"] = max((s.get("steps", 0) for s in snaps), default=0)  # in-place walking segment 15-30 s
    checks["hud_fields"] = snaps[-1] if snaps else None
    # unpack and validate with the T-001 validator
    unpack = OUT / "sessions"
    shutil.rmtree(unpack, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(unpack)
    proc = subprocess.run([sys.executable, str(VALIDATOR), str(unpack / sdir)], capture_output=True, text=True)
    checks["validator"] = proc.stdout.strip().splitlines()[0] if proc.stdout else proc.stderr[-300:]
    ok = (
        proc.returncode == 0
        and checks["upright_ok"]
        and checks["frames"] == checks["poses"] == last["frames"]
        and checks["frames"] >= last["frames"] > 5
        and checks["frames_inside_shutter"] == 0
        and checks["shutter_intervals"] == 6
        and checks["simulated_marked"]
        and checks["hud_seen_seated"]
        and checks["hud_steps_max"] >= 8
        and not errs
    )
    record("S3 mock XR full pipeline -> zip -> validate.py", ok, zip=zpath.name, export=last, checks=checks, errors=errs[:5])
    ctx.close()


def s4_camera_denied(browser, base):
    ctx, page, logs = new_page(browser, base, f"/?mock=1&mock_deny=camera&n={N_SPLATS}")
    page.click("#btnMock")
    page.wait_for_selector("#denied:not(.hidden)", timeout=10000)
    text = page.inner_text("#denied")
    page.screenshot(path=str(OUT / "s4_camera_denied.png"), full_page=True)
    sessions = page.evaluate("window.__t005.app.store.listSessions().then(l => l.length)")
    ok = "카메라 권한이 필요합니다" in text and "저장된 프레임: 0" in text and sessions == 0
    page.click("#btnDeniedViewer")
    page.wait_for_function("window.__t005.viewer.frames > 5", timeout=60000)
    ok &= page.evaluate("window.__t005.app.mode") == "viewer"
    record("S4 camera denied -> guidance, 0 frames, viewer fallback", ok, sessions_created=sessions, text=text[:120])
    ctx.close()


def s5_motion_denied(browser, base):
    ctx, page, logs = new_page(browser, base, f"/?mock=1&mock_deny=motion&n={N_SPLATS}")
    page.click("#btnMock")
    page.wait_for_function("window.__t005.app.mode === 'participant' && window.__t005.app.recorder.saved > 2", timeout=90000)
    page.click("#btnWalk")
    page.wait_for_timeout(1200)
    hud = page.evaluate("window.__t005.hud()")
    page.screenshot(path=str(OUT / "s5_motion_denied.png"))
    ok = bool(hud.get("banner")) and "걸음 감지" in hud["banner"] and "불가" in hud["hSteps"] and hud["saved"] > 2
    page.click("#btnExit")
    record("S5 motion denied -> 걸음 감지 불가, recording continues", ok, banner=hud.get("banner"), steps=hud.get("hSteps"), saved=hud.get("saved"))
    ctx.close()


def main() -> int:
    if not (DIST / "index.html").exists():
        print("dist/ missing: run `npm run build` first")
        return 2
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    with serve(DIST) as base, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True, args=ARGS)
        print(f"chrome: {browser.version}  base: {base}")
        for fn in (s1_start, s2_viewer, s4_camera_denied, s5_motion_denied, s3_mock):
            try:
                fn(browser, base)
            except Exception as e:  # noqa: BLE001
                record(fn.__name__, False, exception=repr(e)[:500])
        browser.close()
    (OUT / "smoke_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    ok = all(r["ok"] for r in results.values())
    print("\nSMOKE", "PASS" if ok else "FAIL", f"({sum(r['ok'] for r in results.values())}/{len(results)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
