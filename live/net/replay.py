"""Run a recorded live session again and compare with what the live run produced.

    python3 -m live.net.replay <session folder> [--out <json>] [--truth <npz>] [--runner inproc|resident] [--device cpu|cuda]

Settings, method and truth come from ``net/run.json``. Same keyframes, poses and map (digest) are expected for late
policy ``wait``; on a GPU the model itself may not be bit-reproducible, then the digest can differ (not tested).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Optional

from live.controls import KeyframeSettings, MapSettings, Settings, WindowSettings
from live.net.source import RecordedSource, read_run_record
from live.pipeline import run_live
from live.run import run_digest
from live.window import WindowCaller


def settings_from_dict(d: dict) -> Settings:
    return Settings(d["sensitivity"], d["degree"], d["preset"], KeyframeSettings(**d["keyframes"]), MapSettings(**d["map"]),
                    WindowSettings(**d["window"]), d.get("placeholders", {}))


def replay(session_dir, truth: Optional[str] = None, runner: Optional[str] = None, device: Optional[str] = None, work: Optional[Path] = None) -> dict:
    session_dir = Path(session_dir)
    rec = read_run_record(session_dir)
    cfg = settings_from_dict(rec["settings"])
    src = RecordedSource(session_dir)
    tmp = Path(work) if work else Path(tempfile.mkdtemp(prefix="live_net_replay_"))
    m = rec["method"]
    caller = WindowCaller(m["code"], tmp, truth=truth or m.get("truth"), runner=runner or m["runner"], device=device or m["device"],
                          frame_points_max=cfg.window.frame_points_max, weights=m.get("weights"), input_long_side=cfg.window.input_long_side,
                          frame_grid_max=m.get("frame_grid_max", 0))
    try:
        caller.open()
        st = run_live(src, cfg, caller)
    finally:
        caller.close()
        if work is None:
            shutil.rmtree(tmp, ignore_errors=True)
    dg = run_digest(st)
    return {"session": session_dir.name, "source": src.describe(), "digest_live": rec["digest"], "digest_replay": dg, "same": dg == rec["digest"],
            "late_policy": cfg.window.late_policy, "n_keyframes": len(st.keyframes), "n_updates": len(st.windows), "telemetry": st.telemetry.summary(st.stream_end)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m live.net.replay")
    ap.add_argument("session", type=Path)
    ap.add_argument("--truth")
    ap.add_argument("--runner", choices=("worker", "resident", "inproc"))
    ap.add_argument("--device")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    r = replay(a.session, a.truth, a.runner, a.device)
    if a.out:
        a.out.write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"[replay] {r['session']}: {r['n_keyframes']} keyframes, {r['n_updates']} updates, "
          + ("same result as live" if r["same"] else f"DIFFERENT from live ({r['digest_live'][:12]} / {r['digest_replay'][:12]})"))
    return 0 if r["same"] else 1


if __name__ == "__main__":
    sys.exit(main())
