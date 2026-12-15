#!/usr/bin/env python3
"""T-012: screenshots (390 px wide) of the test mode, taken from the mock XR (NOT a real phone).

  python3 test/shots_testmode.py --out DIR
Writes 1_start.png (start screen + test-mode list), 2_progress.png (a scenario in progress, inside AR),
3_result.png (result summary), 4_question.png (a question with the saved-image thumbnail).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_testmode import ARGS, CHROME, DIST, Profile, serve  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with serve(DIST) as base, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True, args=ARGS)
        prof = Profile(browser, out, "shots")
        # 1) start screen with the test-mode button, then the scenario list
        pg = prof.ctx.new_page()
        pg.goto(f"{base}/?mock=1&n=20000")
        pg.wait_for_function("window.__t005 && window.__t005.ready === true", timeout=60000)
        pg.screenshot(path=str(out / "1a_start_screen.png"))
        pg.click("#btnTest")
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(out / "1_test_mode_start.png"))
        pg.close()
        # 2) in progress: rendered simulated run of ST-04 (slow in software GL, so the screenshot is taken at the first 'turn' phase)
        pg = prof.ctx.new_page()
        pg.goto(f"{base}/?mock=1&sim=1&test=1&sim_render=1&n=20000&cap_hz=2&cap_scale=0.5&sim_run=ST-04")
        pg.wait_for_function("window.__t005 && window.__t005.ready === true", timeout=60000)
        pg.wait_for_function("window.__t005.test.engine.cur?.phase?.def.id === 'turn_l1'", timeout=240000, polling=100)
        pg.wait_for_timeout(2500)
        pg.screenshot(path=str(out / "2_scenario_in_progress.png"))
        pg.close()
        # 3/4) question and result summary: unrendered simulated run (fast), polled until the status appears
        pg = prof.ctx.new_page()
        pg.goto(f"{base}/?mock=1&sim=1&test=1&n=20000&cap_hz=2&cap_scale=0.5&sim_run=ST-04")
        pg.wait_for_function("window.__t005 && window.__t005.ready === true", timeout=60000)
        pg.wait_for_function("window.__t005.test.engine.status === 'asking'", timeout=120000, polling=10)
        pg.screenshot(path=str(out / "4_question.png"))
        pg.wait_for_function("window.__t005.test.engine.status === 'result'", timeout=120000, polling=10)
        pg.screenshot(path=str(out / "3_result_summary.png"))
        pg.close()
        print("shots ok")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
