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

L-008: the three server legs are also split into the parts of ``live.breakdown`` (``server_parts_ms``, the fields of the replay). Preview
messages (provisional points) have their own stamps; ``first_seen_ms`` = captured -> first drawn, provisional or confirmed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from live import breakdown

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


def t2_delay(updates: dict, frames: dict, spans: list, previews: dict) -> dict:
    """L-009: how long T1 calls waited for T2 work that was already running. ``spans`` = [start, end, ...] of the T2 pieces (server clock, ms); a
    call was due when its newest frame was there. Overlap of [due, start] with the pieces = the wait T2 caused, ms."""
    def wait(due, start):
        return sum(max(0.0, min(start, s[1]) - max(due, s[0])) for s in spans)

    def due(new, more=None):
        return max([frames[f]["t_recv"] for f in new if f in frames] + ([more] if more else []), default=None)

    out = {}
    for name, calls in (("windows", [(due(u["new"], u["due"]), u["start"]) for u in updates.values()]),
                        ("previews", [(due(p["new"]), p["start"]) for p in previews.values()])):
        w = [wait(a, b) for a, b in calls if a is not None]
        out[name] = {"n": len(w), "n_delayed": sum(x > 1.0 for x in w), "median_ms": float(np.median(w)) if w else None, "mean_ms": float(np.mean(w)) if w else None,
                     "max_ms": max(w, default=None)}
    out["definition"] = "time between 'due' (newest frame at the server) and the start of the call during which a T2 piece was running"
    return out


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
        self.phone: dict = {}  # L-009: t_tap, t_camera, t_welcome on the phone clock
        self.previews: dict = {}  # preview id -> {new, start, ready, parts, t_send, n, bytes, t_recv, t_shown}

    def frame(self, seq: int, t_capture: float, t_send: float, t_recv: float, nbytes: int) -> None:
        self.frames.setdefault(seq, {"t_capture": t_capture, "t_send": t_send, "t_recv": t_recv, "bytes": nbytes})

    def update(self, index: int, new: list, start: float, ready: float, parts: Optional[dict] = None, build_s: float = 0.0, due: Optional[float] = None) -> None:
        """``parts``: seconds from ``breakdown.compute_parts``; ``build_s``: copying the shown points; ``due``: when the window was complete
        if not with its newest frame (end of the stream), server clock."""
        self.updates[index] = {"new": [int(f) for f in new], "start": start, "ready": ready, "parts": parts or {}, "build": build_s, "due": due}

    def sent(self, map_id: int, covers: int, t_send: float, n: int, nbytes: int, encode_s: float = 0.0) -> None:
        self.sends.append({"map_id": map_id, "covers": covers, "t_send": t_send, "n": n, "bytes": nbytes, "encode": encode_s, "t_recv": None, "t_shown": None})

    def preview(self, k: int, new: list, start: float, ready: float) -> None:
        self.previews[k] = {"new": [int(f) for f in new], "start": start, "ready": ready, "t_send": None, "t_shown": None}

    def preview_sent(self, k: int, t_send: float, n: int, nbytes: int) -> None:
        if k in self.previews:
            self.previews[k].update(t_send=t_send, n=n, bytes=nbytes)

    def preview_shown(self, k: int, t_recv: float, t_shown: float) -> bool:
        p = self.previews.get(k)
        if p is None or p["t_send"] is None or p["t_shown"] is not None:
            return False
        p.update(t_recv=t_recv, t_shown=t_shown)
        return True

    def _parts(self, fr: dict, u: dict, s: Optional[dict]) -> dict:
        """The server legs of one frame, ms; the sum is server_wait + server_process (+ server_send_wait)."""
        due = max([self.frames[f]["t_recv"] for f in u["new"] if f in self.frames] + ([u["due"]] if u["due"] else []))
        due = min(max(due, fr["t_recv"]), u["start"])
        p = {"fill_wait": due - fr["t_recv"], "queue_wait": u["start"] - due, **{k: 1000.0 * v for k, v in u["parts"].items()}}
        p["other"] = u["ready"] - u["start"] - sum(1000.0 * v for k, v in u["parts"].items() if k != "other")
        if s is not None:
            p["publish"] = 1000.0 * (u["build"] + s["encode"])
            p["send_wait"] = s["t_send"] - u["ready"] - p["publish"]
        return p

    def shown(self, map_id: int, t_recv: float, t_shown: float) -> bool:
        for s in reversed(self.sends):
            if s["map_id"] == map_id and s["t_shown"] is None:
                s["t_recv"], s["t_shown"] = t_recv, t_shown
                return True
        return False

    def rows(self) -> list:
        out = []
        upd = {f: (k, u) for k, u in self.updates.items() for f in u["new"]}
        seen = sorted((p for p in self.previews.values() if p["t_shown"] is not None), key=lambda p: p["t_shown"])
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
                row["server_parts_ms"] = self._parts(fr, u, s)
            if self.previews:
                p = next((p for p in seen if seq in p["new"]), None)
                row["preview_ms"] = None if p is None else p["t_shown"] - fr["t_capture"]
                both = [x for x in (row["preview_ms"], row["total_ms"]) if x is not None]
                row["first_seen_ms"] = min(both) if both else None
            out.append(row)
        return out

    def _legs(self, f: int, start: float, ready: float, t_send: float, t_recv: float, t_shown: float) -> dict:
        """Captured -> drawn of one frame through one message (map or preview); the same legs as ``rows``."""
        fr = self.frames[f]
        o = self.clock.offset(fr["t_send"]) or 0.0
        return {"capture_to_send": fr["t_send"] - fr["t_capture"], "uplink": fr["t_recv"] - o - fr["t_send"], "server_wait": start - fr["t_recv"], "server_process": ready - start,
                "server_send_wait": t_send - ready, "downlink": t_recv - (t_send - o), "display": t_shown - t_recv}

    def events(self) -> list:
        """Every message that put frames on the screen for the first time, in the order it was drawn: {via, new, legs of its newest one}."""
        ev = [("preview", p["t_shown"], p["new"], p["start"], p["ready"], p) for p in self.previews.values() if p["t_shown"] is not None and p["new"]]
        done = [s for s in self.sends if s["t_shown"] is not None]
        for k, u in self.updates.items():
            s = min((s for s in done if s["covers"] >= k), key=lambda s: s["t_shown"], default=None)
            if s is not None and u["new"]:
                ev.append(("window", s["t_shown"], u["new"], u["start"], u["ready"], s))
        seen, out = set(), []
        for via, shown, new, start, ready, s in sorted(ev, key=lambda e: e[1]):
            fresh = [f for f in new if f not in seen and f in self.frames]
            seen.update(fresh)
            if fresh:
                f = max(fresh)
                out.append({"via": via, "frame": f, "fresh": fresh, "t_shown": shown, "legs_ms": self._legs(f, start, ready, s["t_send"], s["t_recv"], shown)})
        return out

    def first_points(self) -> Optional[dict]:
        """L-009: what "first points" consists of. ``session`` = from the tap on Start to the first points on the screen, one number per
        part; ``steady`` = per message after that, separately for keyframes that a preview showed first and those that came with their window."""
        ev = self.events()
        if not ev:
            return None
        a, first = ev[0], min(self.frames)
        cap = lambda f: self.frames[f]["t_capture"]  # noqa: E731
        order = sorted(self.frames)
        n = len(a["fresh"])
        kth = order[min(n, len(order)) - 1]  # the frame that would have completed the set if every frame had become a keyframe
        ph = self.phone
        parts = {"camera_open": ph["t_camera"] - ph["t_tap"], "connect": ph["t_welcome"] - ph["t_camera"], "first_capture": cap(first) - ph["t_welcome"]} if len(ph) == 3 else {}
        parts.update(frames_wait=cap(kth) - cap(first), keyframe_wait=cap(a["frame"]) - cap(kth), **a["legs_ms"])
        steady = {}
        for via in ("preview", "window"):
            e = [x for x in ev[1:] if x["via"] == via]
            if e:
                steady[via] = {"n": len(e), "total_ms": _stats([sum(x["legs_ms"].values()) for x in e]), "legs_ms": {k: _stats([x["legs_ms"][k] for x in e]) for k in LEGS}}
        return {"session": {"total_ms": sum(parts.values()), "from": "tap on start" if len(ph) == 3 else "first capture", "via": a["via"], "n_keyframes": n, "parts_ms": parts},
                "steady": steady,
                "definition": {"frames_wait": "waiting until as many frames were taken as the first call needs", "keyframe_wait": "further waiting because some of them were not chosen as keyframes",
                               "others": "legs of the newest frame of the first message, see legs_ms"}}

    def result(self) -> dict:
        rows = self.rows()
        full = [r for r in rows if r["total_ms"] is not None]
        newest: dict = {}
        for r in full:
            newest[r["update"]] = r  # rows are in seq order: the last one is the newest frame of the update
        sec = lambda rs: [{k: v / 1000.0 for k, v in r["server_parts_ms"].items()} for r in rs]  # noqa: E731
        extra = {}
        if self.previews:
            pv = [p for p in self.previews.values() if p["t_shown"] is not None]
            fresh: dict = {}  # message -> its newest frame that was not on the screen before
            for r in rows:
                if r.get("first_seen_ms") is not None:
                    fresh[round(r["first_seen_ms"] + self.frames[r["seq"]]["t_capture"], 3)] = r["first_seen_ms"]
            extra = {"first_seen_ms": {"all_keyframes": _stats([r.get("first_seen_ms") for r in rows]), "newest_frame": _stats(fresh.values()),
                                       "definition": "captured -> first drawn, provisional or confirmed"},
                     "previews": {"n": len(self.previews), "n_shown": len(pv), "server_process_ms": _stats([p["ready"] - p["start"] for p in pv]),
                                  "send_wait_ms": _stats([p["t_send"] - p["ready"] for p in pv]), "bytes": _stats([p["bytes"] for p in pv])}}
        return {
            "definition": "legs of the frames whose points were integrated (keyframes), ms; they add up to total_ms",
            "legs_ms": {k: _stats([r["legs_ms"][k] for r in (rows if k in LEGS[:2] else full)]) for k in LEGS},
            "total_ms": _stats([r["total_ms"] for r in full]),
            "total_newest_frame_ms": _stats([r["total_ms"] for r in newest.values()]),
            "server_newest_frame_ms": _stats([r["legs_ms"]["server_wait"] + r["legs_ms"]["server_process"] + r["legs_ms"]["server_send_wait"] for r in newest.values()]),
            "server_breakdown": {"unit": "s", "clock": "server clock, measured", "parts": list(breakdown.PARTS), "newest_frame": breakdown.summary(sec(newest.values())),
                                 "all_keyframes": breakdown.summary(sec(full))},
            **extra,
            "first_points": self.first_points(),
            "transport_ms": _stats([r["legs_ms"]["uplink"] + r["legs_ms"]["downlink"] for r in full if r["legs_ms"]["uplink"] is not None]),
            "n_frames": len(rows), "n_keyframes": sum(r["keyframe"] for r in rows), "n_shown": len(full),
            "bytes": {"frame": _stats([r["bytes"] for r in rows]), "map_message": _stats([s["bytes"] for s in self.sends]),
                      "up_total": int(sum(r["bytes"] for r in rows)), "down_total": int(sum(s["bytes"] for s in self.sends))},
            "clock": self.clock.summary(),
            "frames": rows,
        }

    @staticmethod
    def without_live(lat: dict) -> dict:
        """L-010, a film sent as fast as possible: "captured -> on the screen" has no meaning there (a picture waits in the queue because it was sent early), so these
        numbers are taken out. What stays under ``queued_ms`` is the time from handing a picture over to seeing it, waiting included. The parts of the calls stay valid."""
        out = {**lat, "live": False, "queued_ms": {"total_ms": lat["total_ms"], "total_newest_frame_ms": lat["total_newest_frame_ms"],
                                                   "definition": "picture handed to the page's sender -> drawn, waiting in the queue included; NOT a live latency"}}
        for k in ("total_ms", "total_newest_frame_ms", "server_newest_frame_ms", "first_seen_ms", "first_points", "legs_ms"):
            if k in out:
                out[k] = None
        return out
