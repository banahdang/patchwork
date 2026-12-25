"""Frame stream sources.

``StreamSource`` is the interface a live camera source will implement later (L4). L0 has
``ReplaySource``: a recorded contract session folder is replayed in ``frames.csv`` /
``poses.csv`` time order. Each packet carries the frame id, its capture time ``t``
(session seconds), the image path, and the device pose / intrinsics when the session has
them (A path: ARKit / ARCore).

Time runs on a **virtual clock** by default: ``arrival`` = capture time + injected delay,
nothing sleeps (tests, determinism). With ``realtime=True`` the iterator sleeps so packets
are released at wall-clock pace.

Fault injection (seeded, deterministic): ``drop`` = fraction of frames lost,
``spike_prob`` / ``spike_s`` = fraction of frames delayed by ``spike_s`` seconds
(packets stay in arrival order, i.e. a spike also holds back the frames behind it, as a
blocked transport would).
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional, Sequence

import numpy as np


@dataclass
class FramePacket:
    frame_id: int
    t: float  # capture time, session seconds (device clock)
    image: Path
    arrival: float  # virtual arrival time (t + transport delay)
    device_c2w: Optional[np.ndarray] = None  # canonical 4x4 (contracts.conventions), A path only
    intrinsics: Optional[dict] = None
    meta: dict = field(default_factory=dict)


class LinkDelay:
    """Did a frame come much later than frames usually do (the transport stood still), judged by its arrival at the server (L-009)?
    Usual = the shortest transport delay of the last ``KEEP`` frames, so a link that is always slow is not a stall."""

    LATE_S, KEEP = 0.5, 60

    def __init__(self):
        self.delays: deque = deque(maxlen=self.KEEP)
        self.excess = 0.0  # s, of the newest frame
        self.n_stalls = 0

    def add(self, p: FramePacket) -> bool:
        was = self.excess > self.LATE_S
        self.delays.append(p.arrival - p.t)
        self.excess = self.delays[-1] - min(self.delays)
        self.n_stalls += self.excess > self.LATE_S and not was
        return self.excess > self.LATE_S


class StreamSource:
    """Iterable of :class:`FramePacket` in arrival order. ``describe()`` goes into the result JSON."""

    def __iter__(self) -> Iterator[FramePacket]:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"kind": type(self).__name__}


class ReplaySource(StreamSource):
    def __init__(self, session, drop: float = 0.0, spike_prob: float = 0.0, spike_s: float = 0.0, seed: int = 0,
                 realtime: bool = False, speed: float = 1.0, max_frames: Optional[int] = None, hold_out: Sequence[int] = ()):
        """``session``: a loaded ``recon.eval.session.Session`` or a session folder path. ``hold_out`` (L-004): frame ids the
        stream never emits (evaluation views of the T2 comparison)."""
        if not isinstance(session, (str, Path)):
            self.session = session
        else:
            from recon.eval.session import load_session

            self.session = load_session(Path(session))
        if not 0.0 <= drop < 1.0 or not 0.0 <= spike_prob <= 1.0 or spike_s < 0:
            raise ValueError("drop in [0,1), spike_prob in [0,1], spike_s >= 0")
        self.drop, self.spike_prob, self.spike_s, self.seed = float(drop), float(spike_prob), float(spike_s), int(seed)
        self.realtime, self.speed, self.max_frames = bool(realtime), float(speed), max_frames
        self.hold_out = frozenset(int(f) for f in hold_out)
        self._plan = self._make_plan()

    def _make_plan(self) -> list[FramePacket]:
        s = self.session
        order = np.argsort(s.t, kind="stable")
        ids = [s.frame_ids[i] for i in order]
        t = np.asarray(s.t, float)[order]
        if self.max_frames:
            ids, t = ids[: self.max_frames], t[: self.max_frames]
        rng = np.random.default_rng(self.seed)
        u_drop = rng.uniform(size=len(ids))
        u_spike = rng.uniform(size=len(ids))
        kept, arrival, last = [], [], -np.inf
        for k, (fid, tk) in enumerate(zip(ids, t)):
            if int(fid) in self.hold_out:
                continue
            if u_drop[k] < self.drop and k > 0:  # never drop the very first frame
                continue
            a = tk + (self.spike_s if u_spike[k] < self.spike_prob else 0.0)
            a = max(a, last)  # in-order transport: a late frame holds back the next ones
            last = a
            kept.append((fid, tk, a))
        intr = None
        if s.intrinsics:
            intr = {k: float(s.intrinsics[k]) for k in ("fx", "fy", "cx", "cy") if k in s.intrinsics}
        devT = {}
        if s.device_T is not None:
            devT = {fid: T for fid, T in zip(s.frame_ids, s.device_T)}
        return [FramePacket(int(fid), float(tk), s.rgb[fid], float(a), devT.get(fid), intr) for fid, tk, a in kept]

    def __len__(self) -> int:
        return len(self._plan)

    def __iter__(self) -> Iterator[FramePacket]:
        t0_wall = time.monotonic()
        t0 = self._plan[0].arrival if self._plan else 0.0
        for p in self._plan:
            if self.realtime:
                wait = (p.arrival - t0) / self.speed - (time.monotonic() - t0_wall)
                if wait > 0:
                    time.sleep(wait)
            yield p

    def describe(self) -> dict:
        s = self.session
        n_all = len(s.frame_ids) if not self.max_frames else min(len(s.frame_ids), self.max_frames)
        return {"kind": "ReplaySource", "session_id": s.session_id, "session_path": s.path.name, "pose_source": s.pose_source,
                "has_device_poses": s.device_T is not None, "n_frames_session": n_all, "n_frames_emitted": len(self._plan),
                "n_dropped": n_all - len(self._plan) - len(self.hold_out.intersection(s.frame_ids)), "held_out_frames": sorted(self.hold_out), "drop": self.drop, "spike_prob": self.spike_prob, "spike_s": self.spike_s,
                "n_spiked": int(sum(1 for p in self._plan if p.arrival > p.t + 1e-9)), "seed": self.seed,
                "clock": "realtime" if self.realtime else "virtual", "speed": self.speed}
