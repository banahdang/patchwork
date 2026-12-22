"""Clocks and the per-frame latency split.

Phone clock (``performance.now()``, ms) and server clock (unix ms, monotonic) differ by an unknown offset. It is
estimated as NTP does: ping (t0 phone) -> server (t1 receive, t2 reply) -> phone (t3); offset = ((t1-t0)+(t2-t3))/2 =
server - phone, round trip = (t3-t0)-(t2-t1). Of the pings near a moment the one with the smallest round trip is used
(least queueing). What this cannot see: a constant difference between the up and the down path. The error is half that
difference and at most half the round trip (``uncertainty_ms``). It moves time between ``uplink`` and ``downlink`` only:
their sum and the total (first and last stamp both on the phone clock) do not depend on the offset.

Legs of a frame whose points were integrated (keyframes), adding up to ``total`` exactly:

    capture_to_send   phone   captured -> handed to the socket (JPEG encoding, waiting)
    uplink            link    -> the server has the whole frame
    server_wait       server  -> the window call that contains it starts (window filling up + queue)
    server_process    server  -> the map holds its points (model + alignment + map update)
    server_send_wait  server  -> map message handed to the socket (difference encoding, waiting for the previous one)
    downlink          link    -> the phone has the whole message
    display           phone   -> drawn (next animation frame after the draw call)
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

LEGS = ("capture_to_send", "uplink", "server_wait", "server_process", "server_send_wait", "downlink", "display")
_UNIX0, _PERF0 = time.time(), time.perf_counter()


def server_ms() -> float:
    """Unix milliseconds that never step back (anchored once per process)."""
    return (_UNIX0 + (time.perf_counter() - _PERF0)) * 1000.0


@dataclass
class ClockSync:
    samples: list = field(default_factory=list)  # (t0, t1, t2, t3)
    window_ms: float = 60_000.0  # pings this close to a moment compete (limits clock drift)

    def add(self, t0: float, t1: float, t2: float, t3: float) -> bool:
        if t3 < t0 or t2 < t1 or (t3 - t0) - (t2 - t1) < -1.0:
            return False
        self.samples.append((float(t0), float(t1), float(t2), float(t3)))
        return True

    def best(self, t_phone: Optional[float] = None) -> Optional[tuple]:
        """-> (offset ms, round trip ms) or None without pings."""
        s = np.asarray(self.samples, float).reshape(-1, 4)
        if not len(s):
            return None
        if t_phone is not None:
            near = np.abs(s[:, 0] - t_phone) <= self.window_ms
            s = s[near] if near.any() else s[[int(np.argmin(np.abs(s[:, 0] - t_phone)))]]
        rtt = (s[:, 3] - s[:, 0]) - (s[:, 2] - s[:, 1])
        k = int(np.argmin(rtt))
        return float(((s[k, 1] - s[k, 0]) + (s[k, 2] - s[k, 3])) / 2.0), float(max(rtt[k], 0.0))

    def offset(self, t_phone: Optional[float] = None) -> Optional[float]:
        b = self.best(t_phone)
        return None if b is None else b[0]

    def summary(self) -> dict:
        b = self.best()
        if b is None:
            return {"n_pings": 0, "offset_ms": None}
        s = np.asarray(self.samples)
        rtt = (s[:, 3] - s[:, 0]) - (s[:, 2] - s[:, 1])
        return {"n_pings": len(s), "offset_ms": b[0], "offset_is": "server clock - phone clock", "rtt_min_ms": b[1],
                "rtt_median_ms": float(np.median(rtt)), "uncertainty_ms": b[1] / 2.0,
                "note": "a constant up/down asymmetry d shifts the offset by d/2 and cannot be seen; uplink+downlink and total are unaffected"}


def _stats(v) -> Optional[dict]:
    a = np.asarray([x for x in v if x is not None], float)
    if not len(a):
        return None
    return {"n": len(a), "median": float(np.median(a)), "p90": float(np.quantile(a, 0.9)), "min": float(a.min()), "max": float(a.max())}


class LatencyLog:
    """Stamps of every frame and every map update of a session; ``result()`` = the ``live-net/0.1`` latency part."""

    def __init__(self, clock: ClockSync):
        self.clock = clock
        self.frames: dict = {}  # seq -> {t_capture, t_send (phone), t_recv (server), bytes}
        self.updates: dict = {}  # update -> {new, start, ready, status (server)}
        self.sends: list = []  # {covers, t_send, n, bytes, t_recv, t_shown}

    def frame(self, seq: int, t_capture: float, t_send: float, t_recv: float, nbytes: int) -> None:
        self.frames.setdefault(seq, {"t_capture": t_capture, "t_send": t_send, "t_recv": t_recv, "bytes": nbytes})

    def update(self, index: int, new: list, start: float, ready: float) -> None:
        self.updates[index] = {"new": [int(f) for f in new], "start": start, "ready": ready}

    def sent(self, map_id: int, covers: int, t_send: float, n: int, nbytes: int) -> None:
        self.sends.append({"map_id": map_id, "covers": covers, "t_send": t_send, "n": n, "bytes": nbytes, "t_recv": None, "t_shown": None})

    def shown(self, map_id: int, t_recv: float, t_shown: float) -> bool:
        for s in reversed(self.sends):
            if s["map_id"] == map_id and s["t_shown"] is None:
                s["t_recv"], s["t_shown"] = t_recv, t_shown
                return True
        return False

    def rows(self) -> list:
        out = []
        upd = {f: (k, u) for k, u in self.updates.items() for f in u["new"]}
        done = sorted((s for s in self.sends if s["t_shown"] is not None), key=lambda s: s["t_shown"])
        for seq in sorted(self.frames):
            fr = self.frames[seq]
            o = self.clock.offset(fr["t_send"])
            legs: dict = dict.fromkeys(LEGS)
            legs["capture_to_send"] = fr["t_send"] - fr["t_capture"]
            legs["uplink"] = None if o is None else fr["t_recv"] - o - fr["t_send"]
            row = {"seq": seq, "bytes": fr["bytes"], "keyframe": seq in upd, "update": None, "legs_ms": legs, "total_ms": None}
            if seq in upd:
                k, u = upd[seq]
                row["update"] = k
                legs["server_wait"] = u["start"] - fr["t_recv"]
                legs["server_process"] = u["ready"] - u["start"]
                s = next((s for s in done if s["covers"] >= k), None)  # first message on screen that holds this update
                if s is not None:
                    legs["server_send_wait"] = s["t_send"] - u["ready"]
                    legs["downlink"] = None if o is None else s["t_recv"] - (s["t_send"] - o)
                    legs["display"] = s["t_shown"] - s["t_recv"]
                    row["total_ms"] = s["t_shown"] - fr["t_capture"]  # both stamps on the phone clock
            out.append(row)
        return out

    def result(self) -> dict:
        rows = self.rows()
        full = [r for r in rows if r["total_ms"] is not None]
        newest: dict = {}
        for r in full:
            newest[r["update"]] = r["total_ms"]  # rows are in seq order: the last one is the newest frame of the update
        return {
            "definition": "legs of the frames whose points were integrated (keyframes), ms; they add up to total_ms",
            "legs_ms": {k: _stats([r["legs_ms"][k] for r in (rows if k in LEGS[:2] else full)]) for k in LEGS},
            "total_ms": _stats([r["total_ms"] for r in full]),
            "total_newest_frame_ms": _stats(newest.values()),
            "transport_ms": _stats([r["legs_ms"]["uplink"] + r["legs_ms"]["downlink"] for r in full if r["legs_ms"]["uplink"] is not None]),
            "n_frames": len(rows), "n_keyframes": sum(r["keyframe"] for r in rows), "n_shown": len(full),
            "bytes": {"frame": _stats([r["bytes"] for r in rows]), "map_message": _stats([s["bytes"] for s in self.sends]),
                      "up_total": int(sum(r["bytes"] for r in rows)), "down_total": int(sum(s["bytes"] for s in self.sends))},
            "clock": self.clock.summary(),
            "frames": rows,
        }
