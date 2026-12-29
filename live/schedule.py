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

import sys
import time
from dataclasses import asdict, dataclass, field, replace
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
    real: Optional[dict] = None  # L-009, live server: ms on its clock, steps given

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

    def _piece(self, seg: Segment, chunk: Optional[int] = None) -> dict:
        extra = 0.0
        if self._running is not seg:
            self.worker.begin(self.job(seg))
            self._running, extra = seg, seg.handover_s
        r = self.worker.step(chunk) if chunk else self.worker.step()
        a, b = self.tel.refine(seg.closed, r["s"] + extra)
        seg.pieces.append((a, b, r.get("step")))
        if r["done"]:
            self.queue.pop(0)
            self._running = None
            seg.ready = b if r.get("ok") else None
            seg.error = None if r.get("ok") else str(r.get("error"))
            seg.info = {k: v for k, v in r.items() if k in ("n_gaussians", "refine", "gpu_mem_peak_gib", "gpu_mem_reserved_gib", "backend")}
        return r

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


class BudgetScheduler(IdleScheduler):
    """L-009, the live server: T2 only in what T1 leaves over, measured on the real clock.

    * **Pieces fit the gap.** The next keyframe is expected one keyframe interval after the last one. A piece gets as many steps as
      fit before it (``MIN_CHUNK`` to ``chunk``); if fewer fit, nothing runs. The set-up of a segment cannot be cut: it only has to fit
      before the next WINDOW, or, when there is no such gap, may delay T1 once every ``SETUP_EVERY_S``.
    * **Budget follows the load.** ``load()`` = share of the time that windows and previews take. Less than ``MIN_ROOM`` left: no segment is
      started while somebody films. Otherwise a segment gets the steps that fit into the idle time until the next one closes (fewer than
      ``MIN_STEPS``: it waits for the end of the stream). While segments wait, the next ones are made longer (up to ``MAX_GROW`` times), so there are fewer of them.
    * **After the stream** the rest is worked off within ``after_s`` seconds, again with fewer steps if there are many; what still does
      not fit is left out and counted (``left_out``).
    * A worker that died is not restarted while somebody films (that would stop T1 for the whole start-up).
    * **A worker that hangs**: T1 waits for a running piece, so while somebody films a piece may take ``piece_s`` seconds at most. After
      that its process is killed and T2 stays off for the rest of the session (``switched_off`` in the summary). After the stream nobody
      waits: a piece may then use what is left of ``after_s`` (not more than ``END_PIECE_S``).

    ``clock`` = milliseconds. Its pieces (``spans``) are compared with what T1 waited for in ``live.net.timing.t2_delay``."""

    MIN_CHUNK, MIN_STEPS, MIN_ROOM, MAX_GROW, SLACK_S, SETUP_EVERY_S = 5, 150, 0.2, 2, 0.05, 8.0
    END_PIECE_S = 20.0
    USABLE = 0.6  # of the idle time; the rest is gaps too short for a piece (assumption, simulated)
    GUESS = {"setup": 0.4, "step": 0.013, "end": 0.2}  # s, until the first pieces are measured (L-005: 300 steps in 2.8-5.2 s)

    def __init__(self, cfg: SegmentSettings, st, worker, write: Callable, job: Callable, modelled: bool, clock: Callable, load: Callable,
                 after_s: float = 30.0, on_ready: Optional[Callable] = None, stop: Callable = lambda: False,
                 piece_s: float = 1.0):
        super().__init__(cfg, st.telemetry, worker, write, job, modelled)
        self.st, self.clock, self.lane_load, self.after_s, self.on_ready, self.stop = st, clock, load, after_s, on_ready, stop
        self.piece_s = piece_s
        self.spans: list = []  # [start ms, end ms, segment, setup | steps | end]
        self.seen = {"setup": [], "step": [], "end": []}
        self.held_back = 0
        self.after = False
        self.left_out: list = []
        self.stream_end_ms: Optional[float] = None
        self._tried_at, self._held_at = -np.inf, -1
        self._broken: Optional[str] = None

    # ------------------------------------------------------------------ an error of T2 does not stop T1 (a hanging piece holds it up for ``piece_s``)
    def _give_up(self, exc) -> None:
        self._broken = exc if isinstance(exc, str) else f"{type(exc).__name__}: {str(exc)[:200]}"
        print(f"[t2] off for the rest of this session: {self._broken}", file=sys.stderr, flush=True)

    def on_update(self, new_frames: list, update: int, arrivals: dict) -> None:
        if not self._broken:
            try:
                self._add(new_frames, update, arrivals)
            except Exception as exc:  # noqa: BLE001 - e.g. the disk is full
                self._give_up(exc)

    def idle(self) -> bool:
        try:
            return self._idle()
        except Exception as exc:  # noqa: BLE001
            self._give_up(exc)
            return False

    def finish(self, update: int, arrivals: dict) -> None:
        self.after, self.stream_end_ms = True, self.clock()
        self.after_s = self.after_s() if callable(self.after_s) else self.after_s  # L-010: may depend on how long the stream took
        try:
            self._finish(update, arrivals)
        except Exception as exc:  # noqa: BLE001
            self._give_up(exc)
            self._leave_out(self._broken)

    # ------------------------------------------------------------------ segments
    def _add(self, new_frames: list, update: int, arrivals: dict) -> None:
        base = self.cfg
        k = min(self.MAX_GROW, 1 + len(self.queue))
        self.cfg = replace(base, keyframes=base.keyframes * k, max_s=base.max_s * k)
        try:
            super().on_update(new_frames, update, arrivals)
        finally:
            self.cfg = base

    def _close(self, update: int, arrivals: dict) -> None:
        n = len(self.segments)
        super()._close(update, arrivals)
        if len(self.segments) > n:
            self.segments[-1].real = {"closed": self.clock(), "started": None, "ready": None, "steps": None, "after_stream": False}

    # ------------------------------------------------------------------ how long things take
    def _s(self, what: str) -> float:
        v = self.seen[what][-9:]
        return float(np.median(v)) if v else self.GUESS[what]

    def work_of(self, steps: int) -> float:
        return self._s("setup") + steps * self._s("step") + self._s("end")

    def steps_for(self, seconds: float) -> int:
        return min(self.cfg.steps, int((seconds - self._s("setup") - self._s("end")) / self._s("step")))

    def pace(self) -> float:
        t = self.st.kf_times[-6:]
        return float(np.median(np.diff(t))) if len(t) > 1 else 0.5

    def gaps(self) -> tuple[float, float]:
        """-> seconds until the next keyframe / until the keyframe that starts the next window."""
        kf, pace, now = self.st.keyframes, self.pace(), self.clock()
        if not kf:
            return 0.0, 0.0
        due = (kf[-1].meta.get("t_recv_ms", now) - now) / 1000.0 + pace
        if due < -0.5 * pace:  # it did not come (camera held still, transport): it can come any moment
            due = 0.5 * pace
        w = self.st.settings.window
        waiting = sum(p.frame_id not in self.st.glob_c2w for p in kf[-w.stride:])
        return due, due + max(0, w.stride - waiting - 1) * pace

    # ------------------------------------------------------------------ while somebody films
    def _idle(self) -> bool:
        if not self.queue or self._broken:
            return False
        if not self.worker.alive:
            self._broken = "the refinement worker is gone"
            return False
        seg, (next_kf, next_win) = self.queue[0], self.gaps()
        if self._running is seg:
            left = seg.real["steps"] - (seg.pieces[-1][2] or 0)
            fit = int((next_kf + self.SLACK_S) / self._s("step"))
            if left - min(fit, self.cfg.chunk or fit) < self.MIN_CHUNK:  # the last piece also writes the result
                ends = (next_kf + self.SLACK_S) >= left * self._s("step") + self._s("end")
                fit = left if left <= max(self.cfg.chunk, 2 * self.MIN_CHUNK) and (ends or self._may_push()) else min(fit, left - self.MIN_CHUNK)
            if fit < self.MIN_CHUNK:
                return self._hold()
            self._run(seg, fit if fit == left else min(fit, self.cfg.chunk or fit))
            return True
        room = 1.0 - self.lane_load()
        until_next = self.cfg.keyframes * min(self.MAX_GROW, 1 + len(self.queue)) - len(self.pending)  # keyframes until the next segment closes
        steps = self.steps_for(self.USABLE * room * until_next * self.pace())
        if room < self.MIN_ROOM or steps < self.MIN_STEPS or (self._s("setup") > next_win + self.SLACK_S and not self._may_push()):
            return self._hold()
        seg.real["steps"] = steps
        self._run(seg, None)
        return True

    def _hold(self) -> bool:
        n = len(self.st.kf_times)  # asked many times between two keyframes: count once
        self.held_back += n != self._held_at
        self._held_at = n
        return False

    def _may_push(self) -> bool:
        """A piece that does not fit may delay T1, but rarely."""
        if self.clock() - self._tried_at < 1000.0 * self.SETUP_EVERY_S:
            return False
        self._tried_at = self.clock()
        return True

    def _run(self, seg: Segment, chunk: Optional[int]) -> None:
        a, before = self.clock(), seg.pieces[-1][2] if seg.pieces else None
        if before is None:
            seg.real["started"] = a
        limit = self.piece_s
        if self.after:
            limit = max(limit, min(self.END_PIECE_S, self.after_s - (a - self.stream_end_ms) / 1000.0))
        self.worker.timeout_s = limit
        r = self._piece(seg, chunk)
        b = self.clock()
        if r["done"] and not r.get("ok") and str(r.get("error")).startswith("TIMEOUT"):
            self._give_up(f"a piece of segment {seg.index} gave no answer within {limit:.1f} s, its process was killed ({'after the stream' if self.after else 'while filming'})")
        what = "setup" if before is None and not r["done"] else "end" if r["done"] else "step"
        if r["done"]:
            if r.get("ok"):
                self.seen["end"].append(max(0.0, r["s"] - (seg.real["steps"] - (before or 0)) * self._s("step")))
                seg.real.update(ready=b, after_stream=self.after)
                if self.on_ready:
                    self.on_ready(seg)
        elif what == "step":
            self.seen["step"].append(r["s"] / max(1, r["step"] - before))
        else:
            self.seen["setup"].append(r["s"])
        self.spans.append([a, b, seg.index, what])

    # ------------------------------------------------------------------ after the stream
    def _finish(self, update: int, arrivals: dict) -> None:
        if self.pending and not self._broken:
            self._close(update, arrivals)
        end = self.stream_end_ms + 1000.0 * self.after_s
        while self.queue:
            seg, left = self.queue[0], (end - self.clock()) / 1000.0
            if self._running is not seg:
                seg.real["steps"] = min(self.cfg.steps, self.steps_for(left / len(self.queue)))  # the same share for each; few steps are better than none
                if seg.real["steps"] < self.MIN_STEPS:
                    seg.real["steps"] = self.steps_for(left)
            why = ("the server stops" if self.stop() else self._broken or (None if self.worker.alive else "the refinement worker is gone")
                   or ("no time left" if left <= 0 or (self._running is not seg and seg.real["steps"] < self.MIN_STEPS) else None))
            if why:
                return self._leave_out(why)
            self._run(seg, self.cfg.chunk or None)

    def _leave_out(self, why: str) -> None:
        self.worker.abort()
        self._running = None
        for s in self.queue:
            s.error = f"left out: {why}"
        self.left_out, self.queue = [s.index for s in self.queue], []

    def progress(self) -> tuple[int, int]:
        """-> segments finished / closed so far."""
        return sum(s.ready is not None for s in self.segments), len(self.segments)

    def report(self, stream_end: float) -> dict:
        d = super().report(stream_end)
        for s, row in zip(self.segments, d["segments"]):
            q = s.real
            sec = lambda a, b: None if a is None or b is None else (b - a) / 1000.0  # noqa: E731
            row.update(steps=q["steps"], after_stream=q["after_stream"], ready_before_stream_end=s.ready is not None and not q["after_stream"],
                       t2_latency_s=sec(q["closed"], q["ready"]), waited_s=None if q["ready"] is None else sec(q["closed"], q["ready"]) - s.work_s,
                       n_new=len(s.new_ids))
        ok = [r for r in d["segments"] if r["t2_latency_s"] is not None]
        lat = [r["t2_latency_s"] for r in ok]
        d.update(clock="server clock, measured (t2_latency_s); the *_v fields, load, lane and t1_delay are the virtual lane of the replay",
                 summary={"closed": len(self.segments), "ready": len(ok), "ready_in_stream": sum(not r["after_stream"] for r in ok), "left_out": len(self.left_out),
                          "failed": sum(s.ready is None for s in self.segments) - len(self.left_out), "keyframes_refined": sum(r["n_new"] for r in ok),
                          "latency_median_s": float(np.median(lat)) if lat else None, "latency_max_s": max(lat, default=None),
                          "steps": [r["steps"] for r in ok], "switched_off": self._broken, "pieces_held_back": self.held_back,
                          "after_stream_s": None if self.stream_end_ms is None else max([(s.real["ready"] - self.stream_end_ms) / 1000.0 for s in self.segments if s.real["ready"] and s.real["after_stream"]], default=0.0),
                          "seconds_per": {k: self._s(k) for k, v in self.seen.items() if v}})
        return d


def job_of(root: Path, cfg: SegmentSettings, source: str = "live") -> Callable:
    return lambda seg: {"id": f"{source}{seg.index}", "init": str(root / source / f"seg{seg.index}" / "init"), "train": str(root / source / f"seg{seg.index}" / "train"),
                        "out": str(root / source / f"seg{seg.index}" / "out"), "steps": (seg.real or {}).get("steps") or cfg.steps, "chunk": cfg.chunk}
