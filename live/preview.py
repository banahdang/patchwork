"""Quick preview between two windows (L-008): show new keyframes before their window is full.

A small call = the ``anchors`` newest keyframes of the map + the newest keyframes that no window has taken yet (``preview`` frames in
all). It is aligned on the anchors, and its points are **provisional**: they live in ``LiveState.provisional``, never in the map,
and disappear with the next window, which holds the same keyframes and gives the confirmed points. So keyframes, poses and map
(the digest) are those of a run without previews (late policy ``wait``; ``drop`` looks at the lane time).

**Before the first window** (``preview_first``, L-009) there is no map to align to: the first keyframes are shown in the small call's own
world, which is not exactly the map's (scale, a few percent of position). They go when the first window is there. The map is not affected.

One lane (one GPU). Priorities: window > preview > T2 refinement.

* No preview starts while enough keyframes for a window are waiting.
* A preview that has started is finished, so a window can wait for it. It therefore only starts when it should be done at most
  ``SLACK_S`` after the next window is due (keyframe pace so far, median duration of the last previews).
* When the lane is busy, the newest waiting keyframes are taken when it becomes free; older ones are left to the window.

Replay: the seconds go on the virtual lane like every other call. With a camera (a source with an ``idle`` hook) a preview runs in
the pipeline thread while no frame waits. WHICH keyframes get a preview depends on measured time in both cases.
"""

from __future__ import annotations

import time
from typing import Callable, Optional

import numpy as np

from live.map import agreement, align_window, frame_ranges, grid_by_frame, voxel_keys
from live.telemetry import STAGES

PREVIEW_INDEX = 100_000  # call numbers of previews: never those of windows or of the batch call
SLACK_S = 0.1


def align_preview(st, res, new: list) -> tuple[dict, dict, float, float]:
    """One small call -> ({frame_id: points, colours, confidence, pose} in the map's frame, alignment, seconds align, seconds points).
    Reads the state only."""
    s = st.settings
    t0 = time.perf_counter()
    use_grid = s.map.align == "points"
    a, info = align_window(res.c2w, st.glob_c2w, mode=s.map.align, win_range=frame_ranges(res.points, res.frame, res.c2w), glob_range=st.frame_range,
                           win_grid=grid_by_frame(res.grid, sorted(res.c2w)) if use_grid else None, glob_grid=st.frame_grid if use_grid else None)
    ids = sorted(res.c2w)
    c2w = dict(zip(ids, a.apply_poses(np.stack([res.c2w[f] for f in ids]))))
    P = a.apply_points(res.points) if len(res.points) else res.points
    t1 = time.perf_counter()
    score = agreement(P, res.frame, c2w, s.map.consistency_tol_pct, neighbours=len(ids), only=new)
    conf = 0.125 + 0.5 * score  # as in the map, for one view: 0.5 x 1/4 + 0.5 x agreement
    layer = {}
    for f in new:
        m = (res.frame == f) & (score > 0) & (conf >= s.map.conf_min)
        p, k = P[m], voxel_keys(P[m], st.gmap.voxel) if m.any() else np.zeros(0, np.int64)
        _, i = np.unique(k, return_index=True)  # one point per voxel of the map, none where the map already has one
        i = np.sort(i[~np.isin(k[i], st.gmap.keys)]) if len(i) else i
        layer[int(f)] = {"points": p[i], "colors": res.colors[m][i], "conf": conf[m][i], "c2w": c2w[f]}
    return layer, info, t1 - t0, time.perf_counter() - t1


def first_layer(st, res, new: list) -> tuple[dict, float]:
    """The same for a call before the first window: nothing to align on, the call's own world stays."""
    from live.pipeline import scene_scale_of  # it imports this module

    s, t = st.settings, time.perf_counter()
    conf = 0.125 + 0.5 * agreement(res.points, res.frame, res.c2w, s.map.consistency_tol_pct, neighbours=len(res.c2w), only=new)
    voxel, layer = s.map.voxel_frac * scene_scale_of(res), {}
    for f in new:
        m = (res.frame == f) & (conf > 0.125) & (conf >= s.map.conf_min)
        i = np.sort(np.unique(voxel_keys(res.points[m], voxel), return_index=True)[1]) if m.any() else np.zeros(0, int)
        layer[int(f)] = {"points": res.points[m][i], "colors": res.colors[m][i], "conf": conf[m][i], "c2w": res.c2w[f]}
    return layer, time.perf_counter() - t


class Previewer:
    def __init__(self, st, caller, budget: Callable, realtime: bool = False, model_s: Optional[float] = None, on_preview: Optional[Callable] = None,
                 publisher=None):
        """``budget(n_frames)`` = points per call; ``model_s``: modelled seconds of a full window (tests), scaled by the frames."""
        self.st, self.caller, self.budget, self.realtime, self.model_s = st, caller, budget, realtime, model_s
        self.on_preview, self.publisher = on_preview, publisher
        self.tried: set = set()
        self.seen: dict = {}  # frame_id -> clock when the pipeline took it (camera)
        self.held_back = 0
        self._held: tuple = ()

    # ------------------------------------------------------------------ when
    def took(self, p) -> None:
        if self.realtime:
            self.seen[p.frame_id] = time.perf_counter()

    def window_done(self) -> None:
        """A window has taken every waiting keyframe: into the map, or, if it failed, out for good."""
        self.tried.clear()
        self.seen.clear()
        self.st.provisional = {}

    def _expect_s(self) -> float:
        st, k = self.st, self.st.settings.window.preview
        done = [r["compute_s"] / len(r["frame_ids"]) for r in st.previews[-5:] if r["status"] == "OK"]
        if not done:
            done = [u["compute_s"] / w["n_frames"] for u, w in zip(st.telemetry.updates[-1:], st.windows[-1:])]
        return k * float(np.median(done)) if done else 0.0

    def poll(self, pend: list, need: int, until: float = np.inf) -> bool:
        """Run a preview if one is due and would start before ``until`` (the next packet). True = one was run."""
        st, w = self.st, self.st.settings.window
        if not pend or len(pend) >= need or sum(p.frame_id not in self.tried for p in pend) < w.preview_every:
            return False
        if not st.glob_c2w and (not w.preview_first or len(pend) < w.preview_first or st.windows):
            return False
        last = pend[-1].arrival
        start = last + time.perf_counter() - self.seen.get(pend[-1].frame_id, time.perf_counter()) if self.realtime else max(st.telemetry.lane_free, last)
        if start >= until:
            return False
        t = [p.arrival for p in st.keyframes[-6:]]
        pace = float(np.median(np.diff(t))) if len(t) > 1 else 0.0
        if start + self._expect_s() > last + (need - len(pend)) * pace + SLACK_S:
            key = tuple(p.frame_id for p in pend)
            self.held_back += key != self._held
            self._held = key
            return False
        self._run(pend)
        return True

    # ------------------------------------------------------------------ one call
    def _run(self, pend: list) -> None:
        st, w = self.st, self.st.settings.window
        self.tried |= {p.frame_id for p in pend}
        begin = not st.glob_c2w
        new = pend[-w.preview:] if begin else pend[-(w.preview - w.preview_anchors):]
        frames = [p for p in st.keyframes if p.frame_id in st.glob_c2w][-w.preview_anchors:] + new
        ids = [int(p.frame_id) for p in new]
        fp0, self.caller.frame_points_max = self.caller.frame_points_max, self.budget(len(frames))
        g0 = self.caller.frame_grid_max
        if st.settings.map.align != "points":
            self.caller.frame_grid_max = 0  # L-011: the depth for a mesh comes from the windows only
        try:
            res = self.caller.call(frames, PREVIEW_INDEX + len(st.previews))
        finally:
            self.caller.frame_points_max, self.caller.frame_grid_max = fp0, g0
        rec = {"index": len(st.previews), "after_update": len(st.windows) - 1, "frame_ids": [int(p.frame_id) for p in frames], "new_frames": ids,
               "status": res.status, "timing_s": res.timing}
        stages = {k: float(res.timing.get(k, 0.0)) for k in STAGES}
        layer = None
        if res.status == "OK" and begin:
            rec["before_first_window"] = True
            layer, stages["map"] = first_layer(st, res, ids)
        elif res.status == "OK":
            try:
                layer, rec["alignment"], stages["align"], stages["map"] = align_preview(st, res, ids)
            except (ValueError, np.linalg.LinAlgError) as exc:
                rec["status"], res.error = "ALIGN_FAILED", f"{type(exc).__name__}: {exc}"
        if self.model_s is not None:
            stages = {**dict.fromkeys(STAGES, 0.0), "infer": self.model_s * len(frames) / w.window}
        compute, t0, last = sum(stages.values()), st.telemetry.stream_t0, new[-1].arrival
        start, ready = st.telemetry.preview(last, compute)
        rec.update(start_v=start - t0, ready_v=ready - t0, queue_wait_s=start - last, latency_s=ready - last, compute_s=compute, stages_s=stages,
                   fill_wait_s=[last - p.arrival for p in new], error=res.error)
        st.previews.append(rec)
        if layer is None:
            return
        rec["n_points"] = int(sum(len(v["points"]) for v in layer.values()))
        rec["shown_frames"] = [f for f, v in layer.items() if len(v["points"])]  # a frame without a point is not "first points"
        st.provisional = {**{f: v for f, v in st.provisional.items() if f not in layer}, **layer}
        for f, v in ({} if begin else layer).items():
            st.first_c2w.setdefault(f, v["c2w"])
        if self.publisher:
            rec["publish"] = self.publisher.preview(st.provisional)
        if self.on_preview:
            self.on_preview(st, rec)


def quality(st, reference: Optional[dict] = None, metric: Optional[Callable] = None) -> dict:
    """How far the provisional version was off: camera centres first shown against the confirmed ones, and the trajectory error of the
    poses as first shown (provisional where there was a preview) with ``metric(poses, reference)``."""
    both = [f for f in st.first_c2w if f in st.glob_c2w]
    d = np.array([np.linalg.norm(st.first_c2w[f][:3, 3] - st.glob_c2w[f][:3, 3]) for f in both]) / (st.scene_scale or 1.0) * 100.0
    out = {"n_previews": len(st.previews), "n_failed": sum(r["status"] != "OK" for r in st.previews), "n_keyframes_previewed": len(both),
           "centre_jump_median_pct_scene": float(np.median(d)) if len(d) else None, "centre_jump_p90_pct_scene": float(np.quantile(d, 0.9)) if len(d) else None}
    if reference and metric:
        out["trajectory_first_shown"] = metric({**st.glob_c2w, **{f: st.first_c2w[f] for f in both}}, reference)
    return out
