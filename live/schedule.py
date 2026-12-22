"""Segments of the stream and the T1 / T2 scheduler (L-005).

* **Segment**: when a map update leaves ``keyframes`` or more keyframes that belong to no segment yet, or keyframes that span
  ``max_s`` seconds or more, they close as one segment (so segments end at window boundaries); the rest closes at the stream end. A segment also gets the last ``overlap``
  keyframes of the segment before it: its border views then have geometry on both sides, and the two refined versions can be
  compared on the same frames.
* **Scheduler**: one GPU lane (``live.telemetry``). A window call (T1) always goes first; refinement (T2) pieces of ``chunk``
  steps run only when the lane is idle and no window is waiting. A piece that has started is finished, so a window waits for
  at most one piece. Pieces are not cut to fit the gap: the scheduler does not know when the next window comes. Segments are
  refined in order, one at a time; nothing is dropped, a refinement that does not fit into the idle time ends later.
* The replay runs the pieces and the windows one after the other for real and puts their seconds on the virtual lane, so WHAT is
  refined never depends on the timing (every segment is a copy of the map's points and poses at closing). WHEN it is ready
  does: these are measured seconds, except with the stub's modelled ones.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

MIN_FRAMES = 3


@dataclass(frozen=True)
class SegmentSettings:
    keyframes: int = 20
    overlap: int = 2
    steps: int = 300
    max_s: float = 12.0  # also close when the segment spans this many seconds (slow camera: few keyframes); 0 = off
    chunk: int = 25  # steps between two hand-backs of the GPU; 0 = a refinement is never interrupted

    def __post_init__(self):
        if self.keyframes < MIN_FRAMES or not 0 <= self.overlap < self.keyframes or self.steps < 1 or self.chunk < 0 or self.max_s < 0:
            raise ValueError(f"bad segment settings {asdict(self)} (keyframes >= {MIN_FRAMES}, 0 <= overlap < keyframes, steps >= 1, chunk >= 0)")


@dataclass
class Segment:
    index: int
    new_ids: list
    overlap_ids: list
    closed_by_update: int
    closed: float  # absolute virtual time: the update that completed the segment is in the map
    first_arrival: float
    last_arrival: float  # arrival of the segment's last keyframe
    handover_s: float = 0.0
    pieces: list = field(default_factory=list)  # [start, end, steps done before it]
    ready: Optional[float] = None
    error: Optional[str] = None
    info: dict = field(default_factory=dict)

    @property
    def ids(self) -> list:
        return sorted(self.overlap_ids + self.new_ids)

    @property
    def work_s(self) -> float:
        return float(sum(b - a for a, b, _ in self.pieces))


class SegmentScheduler:
    """``write(segment)`` hands the segment's data over (called at closing), ``job(segment)`` = the request for the worker."""

    def __init__(self, cfg: SegmentSettings, telemetry, worker, write: Callable, job: Callable, modelled: bool = False,
                 on_closed: Optional[Callable] = None):
        self.cfg, self.tel, self.worker, self.write, self.job, self.modelled = cfg, telemetry, worker, write, job, modelled
        self.on_closed = on_closed  # evaluation only (map at closing time), not on the clock
        self.segments: list[Segment] = []
        self.queue: list[Segment] = []
        self.pending: list = []
        self.skipped: list = []
        self._running: Optional[Segment] = None

    # ------------------------------------------------------------------ segments
    def on_update(self, new_frames: list, update: int, arrivals: dict) -> None:
        self.pending += [int(f) for f in new_frames]
        span = max(arrivals[f] for f in self.pending) - min(arrivals[f] for f in self.pending) if self.pending else 0.0
        if len(self.pending) >= self.cfg.keyframes or (self.cfg.max_s and len(self.pending) >= MIN_FRAMES and span >= self.cfg.max_s):
            self._close(update, arrivals)

    def finish(self, update: int, arrivals: dict) -> None:
        """End of the stream: close the rest and work off the queue."""
        if self.pending:
            self._close(update, arrivals)
        self.advance(np.inf)

    def _close(self, update: int, arrivals: dict) -> None:
        prev = self.segments[-1].new_ids[-self.cfg.overlap:] if self.segments and self.cfg.overlap else []
        if len(self.pending) + len(prev) < MIN_FRAMES:
            self.skipped = list(self.pending)  # one or two frames without a neighbour segment: nothing to optimise
            self.pending = []
            return
        t = [arrivals[f] for f in self.pending]
        seg = Segment(len(self.segments), sorted(self.pending), sorted(prev), update, self.tel.lane_free, min(t), max(t))
        self.pending = []
        t0 = time.perf_counter()
        self.write(seg)
        seg.handover_s = 0.0 if self.modelled else time.perf_counter() - t0
        if self.on_closed:
            self.on_closed(seg)
        self.segments.append(seg)
        self.queue.append(seg)

    # ------------------------------------------------------------------ lane
    def advance(self, until: float) -> None:
        """Run the T2 pieces that would START before ``until`` (= the next window call or packet) on the idle lane."""
        while self.queue:
            seg = self.queue[0]
            if max(self.tel.lane_free, seg.closed) >= until:
                return
            self._piece(seg)

    def _piece(self, seg: Segment) -> None:
        extra = 0.0
        if self._running is not seg:
            self.worker.begin(self.job(seg))
            self._running, extra = seg, seg.handover_s
        r = self.worker.step()
        a, b = self.tel.refine(seg.closed, r["s"] + extra)
        seg.pieces.append((a, b, r.get("step")))
        if r["done"]:
            self.queue.pop(0)
            self._running = None
            seg.ready = b if r.get("ok") else None
            seg.error = None if r.get("ok") else str(r.get("error"))
            seg.info = {k: v for k, v in r.items() if k in ("n_gaussians", "refine", "gpu_mem_peak_gib", "gpu_mem_reserved_gib", "backend")}

    # ------------------------------------------------------------------ result
    def report(self, stream_end: float) -> dict:
        t0 = self.tel.stream_t0 or 0.0
        rows = []
        for s in self.segments:
            longest = max((b - a for a, b, _ in s.pieces), default=0.0)
            rows.append({"index": s.index, "new_ids": s.new_ids, "overlap_ids": s.overlap_ids, "closed_by_update": s.closed_by_update,
                         "closed_v": s.closed - t0, "last_keyframe_arrival_v": s.last_arrival - t0,
                         "started_v": s.pieces[0][0] - t0 if s.pieces else None, "ready_v": None if s.ready is None else s.ready - t0,
                         "t2_latency_s": None if s.ready is None else s.ready - s.closed,
                         "from_last_keyframe_s": None if s.ready is None else s.ready - s.last_arrival,
                         "from_first_keyframe_s": None if s.ready is None else s.ready - s.first_arrival,
                         "work_s": s.work_s, "waited_s": None if s.ready is None else s.ready - s.closed - s.work_s, "handover_s": s.handover_s,
                         "n_pieces": len(s.pieces), "longest_piece_s": longest,
                         "setup_s": s.pieces[0][1] - s.pieces[0][0] if len(s.pieces) > 1 else None,
                         "ready_before_stream_end": s.ready is not None and s.ready <= stream_end, "error": s.error, **s.info})
        return {"settings": asdict(self.cfg), "segments": rows, "skipped_frames": self.skipped, "load": self.load(stream_end),
                "t1_delay": self.t1_delay(), "seconds_are": "modelled (stub)" if self.modelled else "measured on this machine",
                "definitions": {
                    "t2_latency_s": "segment closed (its last keyframes are in the live map) -> refined version ready",
                    "t2_delay_s": "T1 latency of an update minus its latency on the same lane without any T2 work (same measured call times)",
                    "content": "independent of the timing: every segment is a copy of points and poses at closing"},
                "lane": self.lane()}

    def t1_delay(self) -> dict:
        u = self.tel.updates
        d = np.array([r["t2_delay_s"] for r in u]) if u else np.zeros(0)
        q = lambda k, f: float(f([r[k] for r in u])) if u else None  # noqa: E731
        return {"median_s": float(np.median(d)) if len(d) else None, "mean_s": float(d.mean()) if len(d) else None,
                "max_s": float(d.max()) if len(d) else None, "n_updates_delayed": int((d > 1e-6).sum()), "n_updates": len(u),
                "latency_median_s": q("latency_s", np.median), "latency_median_without_t2_s": q("latency_without_t2_s", np.median),
                "latency_max_s": q("latency_s", np.max), "latency_max_without_t2_s": q("latency_without_t2_s", np.max)}

    def load(self, stream_end: float) -> dict:
        """Shares of the stream time: what T1 and T2 ask for, and how busy the lane was before the stream ended."""
        t0 = self.tel.stream_t0 or 0.0
        dur = stream_end - t0
        if dur <= 0:
            return {}
        clip = lambda a, b: max(0.0, min(b, stream_end) - min(a, stream_end))  # noqa: E731
        t1 = sum(r["compute_s"] for r in self.tel.updates)
        t2 = sum(s.work_s for s in self.segments)
        busy1 = sum(clip(r["start_v"] + t0, r["ready_v"] + t0) for r in self.tel.updates)
        busy2 = sum(clip(a, b) for s in self.segments for a, b, _ in s.pieces)
        return {"stream_s": dur, "t1_work_s": t1, "t2_work_s": t2, "asked_t1": t1 / dur, "asked_t2": t2 / dur, "asked_total": (t1 + t2) / dur,
                "busy_t1_in_stream": busy1 / dur, "busy_t2_in_stream": busy2 / dur, "busy_total_in_stream": (busy1 + busy2) / dur,
                "t2_finished_after_stream_s": max([s.ready - stream_end for s in self.segments if s.ready is not None], default=None),
                "note": "asked = work / stream time; asked_total > 1: the refinement cannot keep up and the rest is done after the stream"}

    def lane(self) -> dict:
        t0 = self.tel.stream_t0 or 0.0
        t2 = []
        for s in self.segments:
            for a, b, _ in s.pieces:
                if t2 and t2[-1][2] == s.index and a - t0 - t2[-1][1] < 1e-3:
                    t2[-1][1] = round(b - t0, 4)
                else:
                    t2.append([round(a - t0, 4), round(b - t0, 4), s.index])
        return {"t1": [[round(r["start_v"], 4), round(r["ready_v"], 4), r["index"]] for r in self.tel.updates], "t2": t2}


class IdleScheduler(SegmentScheduler):
    """For a real camera (``live.net``, L-007): pieces run when the pipeline has no frame to work on (``idle``), not on the virtual
    clock; what is left is worked off when the stream ends. A frame that arrives during a piece waits for that piece."""

    def advance(self, until: float) -> None:
        if until == np.inf:
            super().advance(until)

    def idle(self) -> bool:
        """Run one piece; False = nothing to do."""
        if not self.queue:
            return False
        self._piece(self.queue[0])
        return True


def job_of(root: Path, cfg: SegmentSettings, source: str = "live") -> Callable:
    return lambda seg: {"id": f"{source}{seg.index}", "init": str(root / source / f"seg{seg.index}" / "init"), "train": str(root / source / f"seg{seg.index}" / "train"),
                        "out": str(root / source / f"seg{seg.index}" / "out"), "steps": cfg.steps, "chunk": cfg.chunk}
