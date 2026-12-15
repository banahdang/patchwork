#!/usr/bin/env python3
"""T-012: run the test-mode scenarios in headless Chrome with a SIMULATED participant.

  - mock XR source + virtual 60 Hz clock (?mock=1&sim=1): a scripted body and scripted button
    presses go through the real engine / UI / recorder / exporter (NOT a real phone)
  - the same browser profile is reused between "days" so the progress storage is exercised
  - defect runs (?fault=...) show that the self-checks FAIL when something is wrong

Usage:  python3 test/sim_testmode.py [--out DIR] [--only day1,day2,day3,denied,motion,faults]
Needs dist/ (npm run build). Output: per run a test_report.json + the exported session zip(s).
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DIST = ROOT / "dist"
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-webgl", "--no-sandbox"]
SETTINGS = {
    "region_id": "se-malmo", "area_slug": "", "start_point": "", "scene_code": "S9", "method_code": "M2",
    "pseudonym_id": "p-simrun001", "device_id": "s23", "gps_enabled": False,
    "consent_recorded_utc": "2026-12-15T09:00:00.000Z",
}
N_SPLATS = 20000


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@contextlib.contextmanager
def serve(directory: Path):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(directory)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


class Profile:
    """One browser context = one phone profile (localStorage / IndexedDB persist across pages)."""

    def __init__(self, browser, out: Path, name: str):
        self.out = out
        self.name = name
        self.ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1, accept_downloads=True)
        self.ctx.add_init_script(
            "if (!localStorage.getItem('pw.t005.settings')) localStorage.setItem('pw.t005.settings', %s);" % json.dumps(json.dumps(SETTINGS))
        )
        self.zips: list[Path] = []
        self.logs: list[str] = []

    def run(self, params: str, timeout_s: float, label: str, shot_at: dict[str, str] | None = None, deny_ok=False) -> dict:
        """Open the page with ?mock=1&sim=1&test=1&sim_run=..., wait until the simulated user is done."""
        page = self.ctx.new_page()
        page.on("console", lambda m: self.logs.append(f"[{label}] {m.type}: {m.text}") if m.type in ("error",) else None)
        page.on("pageerror", lambda e: self.logs.append(f"[{label}] pageerror: {e}"))
        downloads: list = []
        page.on("download", lambda d: downloads.append(d))
        t0 = time.time()
        page.goto(f"{self.base}/?mock=1&sim=1&test=1&n={N_SPLATS}&cap_hz=2&cap_scale=0.5&{params}")
        page.wait_for_function("window.__t005 && window.__t005.ready === true", timeout=60000)
        shots = dict(shot_at or {})
        last_status = ""
        while time.time() - t0 < timeout_s:
            st = page.evaluate("({s: window.__t005.test.engine.status, id: window.__t005.test.engine.cur?.def.id ?? null, ph: window.__t005.test.engine.cur?.phase?.def.id ?? null, done: window.__t005.sim.user.finished === true, mode: window.__t005.app.mode, frames: window.__t005.sim.frames, res: window.__t005.sim.user.results})")
            tag = f"{st['id']}/{st['ph']}"
            if tag in shots:
                page.wait_for_timeout(400)
                page.screenshot(path=str(self.out / shots.pop(tag)))
            line = f"{st['s']} {tag} frames={st['frames']} results={len(st['res'])}"
            if line != last_status and (time.time() - t0) > 0:
                last_status = line
            if st["done"]:
                break
            page.wait_for_timeout(500)
        else:
            print(f"  TIMEOUT {label}: {last_status}")
        # download test_report.json through the real UI path
        with page.expect_download(timeout=20000) as dl:
            page.evaluate("window.__t005.test.ui.act('download')")
        rep_path = self.out / f"test_report_{label}.json"
        dl.value.save_as(str(rep_path))
        # session zips produced by ST-09 (downloads started by the app)
        for d in downloads:
            if d.suggested_filename.endswith(".zip"):
                zp = self.out / f"{label}__{d.suggested_filename}"
                d.save_as(str(zp))
                self.zips.append(zp)
        res = page.evaluate("window.__t005.sim.user.results")
        errs = page.evaluate("window.__t005.errors")
        page.close()
        print(f"  {label}: {len(res)} scenarios in {time.time()-t0:.0f}s -> " + ", ".join(f"{r['scenario']}={r['verdict']}" for r in res))
        return {"report": rep_path, "results": res, "errors": errs, "seconds": time.time() - t0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "sim-out"))
    ap.add_argument("--only", default="day1,day2,day3,denied,motion")
    ap.add_argument("--fault", default="", help="run the fault variant instead: shutter_save|fps_drop|track_loss|scale_jump|step_blind")
    ap.add_argument("--scenarios", default="", help="override scenario list for a single run")
    ap.add_argument("--name", default="run")
    ap.add_argument("--shots", action="store_true", help="take screenshots during the run")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {}
    with serve(DIST) as base, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True, args=ARGS)
        prof = Profile(browser, out, args.name)
        prof.base = base
        only = [x for x in args.only.split(",") if x]
        if args.scenarios:
            fault = f"&fault={args.fault}" if args.fault else ""
            summary["custom"] = prof.run(f"sim_run={args.scenarios}{fault}", 2400, args.name)
        else:
            plan = {
                "day1": ("sim_run=ST-01,ST-04,ST-05,ST-06,ST-07", 900),
                "day2": ("sim_run=ST-02,ST-03,ST-06", 600),
                "day3": ("sim_run=ST-07,ST-08,ST-09", 2400),
                "denied": ("sim_run=ST-10&mock_deny=camera", 300),
                "motion": ("sim_run=ST-10b&mock_deny=motion", 300),
            }
            for key in only:
                params, to = plan[key]
                summary[key] = prof.run(params, to, f"{args.name}_{key}")
        browser.close()
    for l in prof.logs[:20]:
        print(l)
    (out / f"summary_{args.name}.json").write_text(json.dumps({k: {**v, "report": str(v["report"])} for k, v in summary.items()}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
