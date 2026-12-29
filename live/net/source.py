"""Camera frames from the network as a ``StreamSource``, recorded while they are used.

``NetworkSource`` is fed by the server (event-loop thread) and iterated by the pipeline (its own thread). Frames are
released strictly in ``seq`` order: a frame that arrives early waits until the missing ones are in, or until
``reorder_wait_s`` has passed (then the gap counts as lost). A frame that arrives after its place was given up is
discarded. So the released list is always increasing in id and capture time, which is the order ``ReplaySource``
gives, and every released frame is on disk before the pipeline sees it.

What depends on network timing: WHICH frames are released (lost / late ones) and their ``arrival``. Both are recorded.
Everything after that (late policy ``wait``) is a function of the released list: ``RecordedSource`` on the stored
session gives the same packets, so the same keyframes, windows, poses and map. Late policy ``drop`` also looks at the
measured compute time and is therefore not reproducible (as in L-002).
"""

from __future__ import annotations

import csv
import json
import queue
from dataclasses import replace
from pathlib import Path
from typing import Iterator, Optional

from live.net.protocol import FrameIn, ProtocolError
from live.net.recorder import SessionRecorder
from live.net.timing import ClockSync
from live.source import FramePacket, LinkDelay, ReplaySource, StreamSource


class NetworkSource(StreamSource):
    def __init__(self, recorder: SessionRecorder, clock: ClockSync, reorder_wait_s: float = 0.4, need_pose: bool = False,
                 t_hello: Optional[float] = None, pace: Optional[str] = None):
        """``pace`` (L-010): None = a camera; "real" / "max" = frames taken out of a file, their time is ``t_media``, the time inside the video."""
        self.pace = pace
        self.t_hello = t_hello  # server clock, ms, when the phone said hello: a rough clock until the first ping is in
        self.rec, self.clock, self.reorder_wait_s, self.need_pose = recorder, clock, float(reorder_wait_s), need_pose
        self.q: "queue.Queue" = queue.Queue()
        self.next_seq = 0
        self._buf: dict = {}  # seq -> (FrameIn, t_recv server ms)
        self._gap_since: Optional[float] = None
        self._last_t = self._last_arrival = -float("inf")
        self._end_seq: Optional[int] = None
        self._end_since = 0.0
        self.closed = False
        self.taken = 0  # by the pipeline
        self._first_t: Optional[float] = None
        self.idle = None  # called in the pipeline thread while no frame waits -> did it do something? (T2 pieces)
        self.link = LinkDelay()
        self.stalled_at = -float("inf")  # server ms of the last frame that came much later than usual
        self.stats = {"received": 0, "released": 0, "duplicate": 0, "late": 0, "lost": 0, "reordered": 0, "rejected": {}}
        self.lost: list = []

    # ------------------------------------------------------------------ server side (one thread)
    def push(self, f: FrameIn, t_recv: float) -> str:
        """Take one frame (``t_recv`` = server clock, ms). Returns what happened to it."""
        if self.closed:
            return "closed"
        if self.pace:
            if f.t_media is None and self.pace == "max":
                raise ProtocolError("t_media missing: at pace max a frame needs its time inside the film")
            f.t = float(f"{(f.t_media if f.t_media is not None else f.t_capture - self.rec.pair[0]) / 1000.0:.6f}")  # real pace: the page's clock runs like the film
        if f.seq in self._buf or f.seq in self.rec.stored:
            self.stats["duplicate"] += 1
            return "duplicate"  # resent after a reconnect
        why = self._bad_time(f, t_recv) or self.rec.why_not(f) or ("no_pose" if self.need_pose and f.pose is None else None)
        self.stats["received"] += 1
        if f.seq < self.next_seq:
            self.stats["late"] += 1
            return "late"
        if why:
            self.stats["rejected"][why] = self.stats["rejected"].get(why, 0) + 1
            self._buf[f.seq] = (None, t_recv)  # its place is settled: do not wait for it
        else:
            if f.seq != self.next_seq:
                self.stats["reordered"] += 1
            self._buf[f.seq] = (f, t_recv)
        self._drain(t_recv)
        return why or "ok"

    def _bad_time(self, f: FrameIn, t_recv: float) -> Optional[str]:
        """A time far off would order every later frame before this one (and break the dates in meta.json)."""
        off = self.clock.offset(f.t_send)
        if off is None and self.t_hello is not None:
            off = self.t_hello - self.rec.pair[0]
        ok = (self.rec.pair[0] - 60e3 <= f.t_capture <= f.t_send + 1.0 <= f.t_capture + 60e3
              and (off is None or f.t_capture <= t_recv - off + 600e3))
        return None if ok else "bad_time"

    def tick(self, now: float) -> None:
        """Give up on gaps that waited long enough (called a few times per second)."""
        while self._buf and self._gap_since is not None and now - self._gap_since >= self.reorder_wait_s * 1000.0:
            first = min(self._buf)
            self._lose(first)
            self._drain(now)
        if self._end_seq is not None and not self.closed:
            if self.next_seq <= self._end_seq and now - self._end_since >= self.reorder_wait_s * 1000.0 and not self._buf:
                self._lose(self._end_seq + 1)
            if self.next_seq > self._end_seq:
                self.close()

    def _lose(self, upto: int) -> None:
        gap = range(self.next_seq, upto)
        self.stats["lost"] += len(gap)
        self.lost += list(gap)[:1000]
        self.next_seq = upto

    def _drain(self, now: float) -> None:
        while self.next_seq in self._buf:
            f, t_recv = self._buf.pop(self.next_seq)
            self.next_seq += 1
            if f is not None:
                self._release(f, t_recv, now)
        if not self._buf:
            self._gap_since = None
        elif self._gap_since is None or min(self._buf) != self._gap_head:
            self._gap_since, self._gap_head = now, min(self._buf)

    @property
    def end_since(self) -> Optional[float]:
        """When the phone said stop (server clock, ms), or None."""
        return self._end_since or None

    _gap_head = -1

    def _release(self, f: FrameIn, t_recv: float, now: float) -> None:
        if f.t <= self._last_t:
            self.stats["rejected"]["time_order"] = self.stats["rejected"].get("time_order", 0) + 1
            return
        off = self.clock.offset(f.t_capture)
        if self.pace == "max":
            a = f.t  # no camera is waiting: the pipeline's clock is the video's, as if it had been filmed over a link without delay
        elif self.pace:
            a = f.t if off is None else f.t + (now - off - f.t_capture) / 1000.0  # in the video's time: shown on the page + transport
        else:
            a = f.t if off is None else (now - off) / 1000.0  # when the pipeline could have it, on the phone clock
        a = float(f"{max(a, f.t, self._last_arrival):.6f}")
        self._last_t, self._last_arrival = f.t, a
        self._first_t = f.t if self._first_t is None else self._first_t
        image = self.rec.store(f, a, t_recv, now)
        self.stats["released"] += 1
        p = FramePacket(f.seq, f.t, image, a, f.c2w(), f.intrinsics, {"t_recv_ms": t_recv})
        if self.link.add(p):
            self.stalled_at = now
        self.q.put(p)

    def finish(self, last_seq: Optional[int], now: float) -> None:
        """The phone said stop: close once every frame up to ``last_seq`` is in or given up."""
        self._end_seq = self.next_seq - 1 if last_seq is None else int(last_seq)
        self._end_since = now
        self.tick(now)

    def discard(self) -> None:
        """L-010: the client gave up. What waits is thrown away and the stream ends."""
        self._buf.clear()
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self.closed = True
        self.q.put(None)  # also when it was closed before: the end mark went with the rest

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.q.put(None)

    @property
    def media_s(self) -> float:
        """First to last released frame, seconds of the capture clock (of a film: its own time)."""
        return 0.0 if self._first_t is None else self._last_t - self._first_t

    @property
    def backlog(self) -> int:
        return self.q.qsize()

    # ------------------------------------------------------------------ pipeline side
    def __iter__(self) -> Iterator[FramePacket]:
        while True:
            if self.q.empty() and self.idle is not None and self.idle():
                continue  # one piece of other work was done; look for a frame again
            try:
                p = self.q.get(timeout=0.05 if self.idle else None)  # what does not fit now may fit in a moment (L-009)
            except queue.Empty:
                continue
            if p is None:
                return
            self.taken += 1
            yield p

    def describe(self) -> dict:
        return {"kind": "NetworkSource", "session_id": self.rec.session_id, "reorder_wait_s": self.reorder_wait_s,
                "clock": "phone clock; arrival = release time on the server converted with the ping offset" if not self.pace else
                         "time inside the video; arrival = " + ("the same (pace max: nobody waits)" if self.pace == "max" else "+ transport delay"), **self.stats}


class RecordedSource(ReplaySource):
    """A stored live session with its recorded arrival times (``net/frames.csv``): the live packets again.

    The contract validator is not run: a session recorded in this development stage is unblurred and has no consent
    record, and the contract rejects it on purpose (``recorder.py``)."""

    def __init__(self, session_dir, **kw):
        from recon.eval.session import load_session

        d = Path(session_dir)
        with open(d / "net" / "frames.csv", newline="", encoding="utf-8") as f:
            self._net = {int(r["frame_id"]): r for r in csv.DictReader(f)}
        self._intr = {}
        if (d / "intrinsics_frames.csv").is_file():
            with open(d / "intrinsics_frames.csv", newline="", encoding="utf-8") as f:
                self._intr = {int(r["frame_id"]): {k: float(r[k]) for k in ("fx", "fy", "cx", "cy")} for r in csv.DictReader(f)}
        super().__init__(load_session(d, validate=False), **kw)

    def _make_plan(self) -> list:
        return [replace(p, arrival=float(self._net[p.frame_id]["arrival"]), intrinsics=self._intr.get(p.frame_id, p.intrinsics))
                for p in super()._make_plan()]

    def describe(self) -> dict:
        return {**super().describe(), "kind": "RecordedSource", "arrival": "recorded (net/frames.csv)"}


def read_run_record(session_dir) -> dict:
    return json.loads((Path(session_dir) / "net" / "run.json").read_text(encoding="utf-8"))
