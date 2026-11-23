"""Frame selection, duration cuts and the held-out rule (p0_eval rc3 4.2).

* Candidate grid t_k = t0 + 0.5 k. Interval/continuous capture (D1-V video frames,
  D2 spike): the frame nearest to t_k within +-0.1 s is candidate k, otherwise k is a gap.
  For D1-V extracted at 4 fps this gives k = j / 2 (even j); at 2 fps every frame.
* Manual capture (D1-N, NeRFCapture taps): candidate k = position in frame_id order
  (frame_id follows the zip file number, HD-13).
* Duration cut D in {15, 30, 60} s -> k = 0 .. 2D - 1.
* Held-out: k mod 8 == 4 (15 s: 4/26, 30 s: 7/53, 60 s: 15/105). Neighbours k-1, k+1 are
  always inputs. Held-out frames are never given to any method nor to the reference SfM.
* Reference SfM (S path): every extracted frame of the first 60 s except the held-out
  candidates (4 fps: 240 - 15 = 225 frames).
* :func:`assert_no_leak` stops a run if a held-out frame (by id or by file content)
  is in a method's input (QA A10 canary).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

import numpy as np

GRID_S = 0.5
HOLDOUT_EVERY = 8
HOLDOUT_PHASE = 4
GRID_TOL_S = 0.1
DURATIONS = (15, 30, 60)
INPUT_CAP = 105

SPLIT_PARAMS = {
    "grid_s": GRID_S,
    "grid_tol_s": GRID_TOL_S,
    "holdout": f"k mod {HOLDOUT_EVERY} == {HOLDOUT_PHASE}",
    "durations_s": list(DURATIONS),
    "input_cap": INPUT_CAP,
    "manual_capture": "k = order of frame_id (zip file number, HD-13)",
    "subsample": "round(numpy.linspace(0, n-1, m)) for the OOM fallback 64 -> 48 -> 32 (secondary only)",
}


class LeakError(AssertionError):
    """A held-out frame reached a method input (p0_eval 4.2-4, QA A10)."""


@dataclass
class Split:
    duration_s: int
    input_ids: list[int]
    heldout_ids: list[int]
    candidate_k: dict[int, int] = field(default_factory=dict)  # frame_id -> k
    gaps: list[int] = field(default_factory=list)  # k without a frame
    neighbours: dict[int, tuple[int, int]] = field(default_factory=dict)  # heldout id -> (prev input id, next input id)

    def as_dict(self) -> dict:
        return {
            "duration_s": self.duration_s,
            "n_input": len(self.input_ids),
            "n_heldout": len(self.heldout_ids),
            "input_ids": self.input_ids,
            "heldout_ids": self.heldout_ids,
            "gaps_k": self.gaps,
        }


def candidates(frame_ids: Sequence[int], t: Sequence[float], manual: bool, tol: float = GRID_TOL_S,
               max_k: Optional[int] = None) -> tuple[dict[int, int], list[int]]:
    """Map candidate index k -> frame_id. Returns (k_to_id, gap_ks)."""
    ids = np.asarray(frame_ids, int)
    order = np.argsort(ids)
    ids = ids[order]
    if manual:
        k_to_id = {k: int(f) for k, f in enumerate(ids)}
        if max_k is not None:
            k_to_id = {k: f for k, f in k_to_id.items() if k <= max_k}
        return k_to_id, []
    tt = np.asarray(t, float)[order]
    t0 = float(tt[0])
    last_k = int(np.floor((tt[-1] - t0) / GRID_S + 1e-9))
    if max_k is not None:
        last_k = min(last_k, max_k)
    k_to_id, gaps, used = {}, [], set()
    for k in range(last_k + 1):
        tk = t0 + GRID_S * k
        j = int(np.argmin(np.abs(tt - tk)))
        if abs(tt[j] - tk) <= tol and j not in used:
            k_to_id[k] = int(ids[j])
            used.add(j)
        else:
            gaps.append(k)
    return k_to_id, gaps


def is_heldout(k: int) -> bool:
    return k % HOLDOUT_EVERY == HOLDOUT_PHASE


def make_split(frame_ids, t, manual: bool, duration_s: int) -> Split:
    kmax = int(round(duration_s / GRID_S)) - 1
    k_to_id, gaps = candidates(frame_ids, t, manual, max_k=kmax)
    held = [f for k, f in sorted(k_to_id.items()) if is_heldout(k)]
    inp = [f for k, f in sorted(k_to_id.items()) if not is_heldout(k)]
    nb = {}
    for k, f in k_to_id.items():
        if is_heldout(k):
            a, b = k_to_id.get(k - 1), k_to_id.get(k + 1)
            if a is not None and b is not None:
                nb[f] = (a, b)
    if len(inp) > INPUT_CAP:
        raise ValueError(f"{len(inp)} inputs exceed the cap {INPUT_CAP}")
    split = Split(duration_s, inp, held, {f: k for k, f in k_to_id.items()}, gaps, nb)
    assert_no_leak(split.input_ids, split.heldout_ids)
    return split


def reference_sfm_frames(frame_ids, t, manual: bool, horizon_s: float = 60.0) -> list[int]:
    """All frames of the first ``horizon_s`` seconds except the 60 s held-out candidates."""
    ids = np.asarray(frame_ids, int)
    held = set(make_split(frame_ids, t, manual, int(horizon_s)).heldout_ids)
    if manual:
        keep = sorted(ids)[: int(round(horizon_s / GRID_S))]
    else:
        tt = np.asarray(t, float)
        t0 = tt[np.argmin(ids)] if len(tt) else 0.0
        keep = sorted(int(f) for f, ti in zip(ids, tt) if ti - t0 < horizon_s - 1e-9)
    return [f for f in keep if f not in held]


def subsample(ids: Sequence[int], m: int) -> list[int]:
    ids = list(ids)
    if m >= len(ids):
        return ids
    idx = np.round(np.linspace(0, len(ids) - 1, m)).astype(int)
    return [ids[i] for i in idx]


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def assert_no_leak(input_ids: Iterable[int], heldout_ids: Iterable[int],
                   input_files: Optional[Sequence[Path]] = None, heldout_files: Optional[Sequence[Path]] = None) -> None:
    """Raise LeakError if a held-out frame is part of the input, by id or by identical bytes."""
    both = set(map(int, input_ids)) & set(map(int, heldout_ids))
    if both:
        raise LeakError(f"held-out frame(s) {sorted(both)} are in the method input")
    if input_files is not None and heldout_files is not None:
        hi = {_sha(Path(p)): Path(p).name for p in heldout_files}
        for p in input_files:
            h = _sha(Path(p))
            if h in hi:
                raise LeakError(f"input file {Path(p).name} has the same bytes as held-out frame {hi[h]}")
