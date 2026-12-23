"""Run telemetry: per-stage latency, time to first map, update rate, map growth, memory.

Two clocks are kept side by side:

* **virtual** (session seconds): packets arrive at ``FramePacket.arrival``; one processing
  lane (single worker) starts an update at max(arrival of the window's last keyframe,
  lane free) and is busy for the *measured* wall-clock compute of that update. So
  "latency" = when the update would be ready if this machine processed the stream live.
  The T2 refinement (L-005) shares that lane: ``refine`` puts its pieces between the updates.
* **wall** (``time.perf_counter`` from run start): what actually happened in this process.

Timings are measurements on the machine that ran the replay; they are not deterministic
and are excluded from the determinism hash.
"""

from __future__ import annotations

import resource
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

STAGES = ("keyframe", "stage", "load", "preprocess", "infer", "postprocess", "overhead", "align", "map")


def max_rss_mib() -> dict:
    scale = 1.0 / 1024 if sys.platform != "darwin" else 1.0 / (1024 * 1024)  # Linux: KiB, macOS: bytes
    return {"self": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale,
            "children": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale}


def _q(a, q):
    a = np.asarray([x for x in a if x is not None], float)
    return float(np.quantile(a, q)) if len(a) else None


@dataclass
class Telemetry:
    t0_wall: float = field(default_factory=time.perf_counter)
    stream_t0: Optional[float] = None
    lane_free: float = -np.inf
    lane_free_t1: float = -np.inf  # L-005: the same lane without the T2 work (what the T1 latency would have been)
    kf_wall_pending: float = 0.0
    n_packets: int = 0
    updates: list = field(default_factory=list)

    def packet(self, t_capture: float, kf_wall: float) -> None:
        if self.stream_t0 is None:
            self.stream_t0 = t_capture  # virtual origin = capture time of the first received frame
        self.n_packets += 1
        self.kf_wall_pending += kf_wall

    def update(self, index: int, trigger_arrival: float, stages: dict, n_points: int, coverage_cells: int, map_bytes: int,
               extra: Optional[dict] = None) -> dict:
        st = {k: float(stages.get(k, 0.0)) for k in STAGES}
        st["keyframe"] = self.kf_wall_pending
        self.kf_wall_pending = 0.0
        compute = sum(v for k, v in st.items() if k != "keyframe") + st["keyframe"]
        start = max(trigger_arrival, self.lane_free)
        ready = start + compute
        self.lane_free = ready
        ready_t1 = max(trigger_arrival, self.lane_free_t1) + compute
        self.lane_free_t1 = ready_t1
        rec = {"index": index, "trigger_arrival_v": trigger_arrival - self.stream_t0, "start_v": start - self.stream_t0,
               "ready_v": ready - self.stream_t0, "queue_wait_s": start - trigger_arrival, "latency_s": ready - trigger_arrival,
               "latency_without_t2_s": ready_t1 - trigger_arrival, "t2_delay_s": ready - ready_t1,
               "compute_s": compute, "stages_s": st, "wall_done_s": time.perf_counter() - self.t0_wall,
               "n_points": int(n_points), "coverage_cells": int(coverage_cells), "map_mib": map_bytes / 2 ** 20, **(extra or {})}
        self.updates.append(rec)
        return rec

    def refine(self, available: float, seconds: float) -> tuple[float, float]:
        """L-005: one indivisible piece of T2 work on the same lane -> (start, end) in absolute virtual time."""
        start = max(available, self.lane_free)
        self.lane_free = start + seconds
        return start, self.lane_free

    preview = refine  # L-008: a preview call is other work on the same lane; ``t2_delay_s`` of an update then holds both

    def summary(self, stream_end: float) -> dict:
        u = self.updates
        if not u:
            return {"n_updates": 0}
        ready = [r["ready_v"] for r in u]
        dur = stream_end - self.stream_t0
        gaps = np.diff(ready) if len(ready) > 1 else np.array([])
        lat = [r["latency_s"] for r in u]
        per_stage = {k: {"median": _q([r["stages_s"][k] for r in u], 0.5), "max": _q([r["stages_s"][k] for r in u], 1.0)} for k in STAGES}
        return {
            "n_packets": self.n_packets,
            "n_updates": len(u),
            "stream_duration_s": dur,
            "first_map_s": {"virtual": ready[0], "wall": u[0]["wall_done_s"],
                            "note": "virtual = from the capture time of the first received frame; wall = from run start (includes setup)"},
            "update_rate_hz": {"virtual": (len(u) - 1) / (ready[-1] - ready[0]) if len(u) > 1 and ready[-1] > ready[0] else None},
            "update_interval_s": {"median": _q(gaps, 0.5), "max": _q(gaps, 1.0)},
            "latency_s": {"median": _q(lat, 0.5), "p90": _q(lat, 0.9), "max": _q(lat, 1.0)},
            "queue_wait_s": {"median": _q([r["queue_wait_s"] for r in u], 0.5), "max": _q([r["queue_wait_s"] for r in u], 1.0)},
            "lag_at_end_s": ready[-1] - dur,  # last update ready minus stream end (< 0: finished before the stream ended)
            "keeps_up": bool(ready[-1] - dur < max(2.0, 0.1 * dur)),
            "stages_s": per_stage,
            "wall_total_s": time.perf_counter() - self.t0_wall,
            "memory": {"max_rss_mib": max_rss_mib(), "map_peak_mib": max(r.get("map_peak_mib", r["map_mib"]) for r in u)},
            "clock_note": "compute times measured on this machine (wall); virtual = replay schedule + those times on one lane",
        }


def coverage_cells(points: np.ndarray, cell: float) -> int:
    if len(points) == 0:
        return 0
    c = np.floor(points / cell)
    lo = c.min(0)
    size = c.max(0) - lo + 1
    if np.isfinite(size).all() and size.prod() < 2 ** 53:  # one number per cell: the same count, about 10 x faster (L-008)
        k = c - lo
        return int(len(np.unique((k[:, 0] * size[1] + k[:, 1]) * size[2] + k[:, 2])))
    return int(len(np.unique(np.floor(points / cell).astype(np.int64), axis=0)))
