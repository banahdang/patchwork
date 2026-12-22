"""Latency split over simulated links, on this machine (synthetic scene, SYN-PTS stand-in, fake phone).

    python3 -m live.net.bench --out <json> [--duration 20] [--runner inproc|resident]

Real sockets on localhost; the links are ``live.net.sim`` models with made-up numbers, not measured networks. The
compute time is that of the stand-in on this CPU, not of a reconstruction model on a GPU.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from live.net.fake_phone import FakePhone, session_frames
from live.net.replay import replay
from live.net.server import LiveServer, ServerConfig
from live.net.sim import BadNetwork, Link
from live.net.timing import LEGS, server_ms

SKEW_MS = 1.234e6
SCENARIOS = {
    "loopback": (Link(), Link()),
    "wifi_model": (Link(10, 10, 40.0, 0.0), Link(10, 10, 80.0, 0.0)),
    "lte_model": (Link(35, 30, 10.0, 0.002), Link(35, 30, 30.0, 0.002)),
    "far_server_model": (Link(75, 15, 20.0, 0.001), Link(75, 15, 50.0, 0.001)),
    "asymmetric_model": (Link(100, 0), Link(20, 0)),
    "slow_uplink_model": (Link(40, 40, 1.5, 0.01), Link(40, 40, 10.0, 0.01)),
}


async def one(name, session, truth, out: Path, runner: str, pad_to: int) -> dict:
    srv = LiveServer(ServerConfig(out=out / name, truth=truth, runner=runner))
    port = await srv.start()
    await srv.ready.wait()
    net = BadNetwork(port, *SCENARIOS[name])
    ph = FakePhone("127.0.0.1", await net.start(), skew_ms=SKEW_MS, encode_ms=20, draw_ms=16, pad_to=pad_to)
    await ph.run(session_frames(session))
    off = server_ms() - ph.now()
    await srv.stop()
    await net.stop()
    r = srv.last_result
    lat = r["latency"]
    rp = replay(r["session_dir"], runner="inproc")
    return {"link_model": net.describe(), "injected": {"clock_skew_true_ms": off, "encode_ms": 20, "draw_ms": 16},
            "clock_error_ms": lat["clock"]["offset_ms"] - off, "clock_uncertainty_ms": lat["clock"]["uncertainty_ms"],
            "legs_median_ms": {k: (lat["legs_ms"][k] or {}).get("median") for k in LEGS}, "legs_ms": lat["legs_ms"],
            "total_ms": lat["total_ms"], "total_newest_frame_ms": lat["total_newest_frame_ms"], "transport_ms": lat["transport_ms"], "bytes": lat["bytes"],
            "n_frames": lat["n_frames"], "n_keyframes": lat["n_keyframes"], "n_shown": lat["n_shown"], "lost": r["source"]["lost"],
            "replay_same_digest": rp["same"], "example_frames": [f for f in lat["frames"] if f["total_ms"] is not None][:12]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m live.net.bench")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--duration", type=float, default=20.0)
    ap.add_argument("--runner", default="resident", choices=("inproc", "resident"))
    ap.add_argument("--frame-bytes", type=int, default=60_000, help="pad the small synthetic JPEGs to this size (a 640 px photo, assumed)")
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    a = ap.parse_args(argv)
    from recon.eval import synth_scene

    res = {"schema": "live-net-bench/0.1", "what": "localhost sockets + simulated links + SYN-PTS stand-in on a CPU; no phone, no GPU, no real network",
           "runner": a.runner, "frame_bytes": a.frame_bytes, "scenarios": {}}
    with tempfile.TemporaryDirectory(prefix="live_net_bench_") as tmp:
        b = synth_scene.build(Path(tmp) / "syn", duration_s=a.duration, fps=4.0)
        for name in a.scenarios.split(","):
            r = res["scenarios"][name] = asyncio.run(one(name, b["session"], b["truth"], Path(tmp), a.runner, a.frame_bytes))
            m = r["legs_median_ms"]
            print(f"{name:18s} " + " ".join(f"{k}={m[k]:.0f}" for k in LEGS) + f" | total={r['total_ms']['median']:.0f} newest={r['total_newest_frame_ms']['median']:.0f}"
                  f" clock_err={r['clock_error_ms']:+.1f}+-{r['clock_uncertainty_ms']:.0f} replay_same={r['replay_same_digest']}", flush=True)
    a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
