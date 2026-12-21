"""L0 live loop: source -> keyframes -> window call -> alignment -> map update (+ telemetry, snapshots).

Window schedule (same as ``live.window.plan_windows``): the first call fires when N keyframes
exist, then every S new keyframes on the last N; at the end of the stream one more call
covers the keyframes not yet integrated. With fewer than N keyframes in total there is a
single call at the end.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from live.controls import Settings
from live.keyframes import KeyframeSelector
from live.map import GlobalMap, agreement, align_window, frame_ranges, window_new_frames
from live.source import FramePacket, StreamSource
from live.telemetry import Telemetry, coverage_cells
from live.window import WindowCaller, WindowResult

SNAPSHOT_POINTS = 12_000


@dataclass
class LiveState:
    settings: Settings
    keyframes: list = field(default_factory=list)  # FramePacket
    glob_c2w: dict = field(default_factory=dict)  # frame_id -> canonical 4x4, global (first window) world
    gmap: Optional[GlobalMap] = None
    scene_scale: Optional[float] = None
    cell: Optional[float] = None
    windows: list = field(default_factory=list)
    snapshots: list = field(default_factory=list)
    telemetry: Telemetry = field(default_factory=Telemetry)
    failures: int = 0
    frame_range: dict = field(default_factory=dict)  # frame_id -> median point range in global units (alignment scale cue)


def scene_scale_of(res: WindowResult) -> float:
    if len(res.points) == 0:
        return 1.0
    d = []
    for f, T in res.c2w.items():
        m = res.frame == f
        if m.any():
            d.append(np.linalg.norm(res.points[m] - T[:3, 3], axis=1))
    d = np.concatenate(d) if d else np.linalg.norm(res.points - np.mean([T[:3, 3] for T in res.c2w.values()], 0), axis=1)
    return float(np.median(d))


def apply_window(state: LiveState, res: WindowResult, frames: list, update: int, voxel: Optional[float] = None,
                 integrate_all: bool = False) -> dict:
    """Align one window result into the map and integrate its new frames. Returns per-stage times and info."""
    s = state.settings
    t0 = time.perf_counter()
    if not state.glob_c2w:
        from recon.eval.metrics.pose import Alignment

        a = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False)
        ainfo = {"n_shared": 0, "scale": 1.0, "degenerate": False, "rmse_centres": 0.0, "note": "first window defines the global frame"}
        state.scene_scale = scene_scale_of(res)
        v = voxel if voxel is not None else s.map.voxel_frac * state.scene_scale
        state.gmap = GlobalMap(v, s.map.max_points, s.map.overflow)
        state.cell = 4.0 * v
    else:
        a, ainfo = align_window(res.c2w, state.glob_c2w, mode=s.map.align, win_range=frame_ranges(res.points, res.frame, res.c2w),
                                glob_range=state.frame_range)
    ids = sorted(res.c2w)
    Tw = a.apply_poses(np.stack([res.c2w[f] for f in ids]))
    c2w_g = {f: T for f, T in zip(ids, Tw)}
    P = a.apply_points(res.points) if len(res.points) else res.points
    t_align = time.perf_counter() - t0
    t1 = time.perf_counter()
    score = agreement(P, res.frame, c2w_g, s.map.consistency_tol_pct, neighbours=max(1, s.window.window - 1))
    new = ids if integrate_all else window_new_frames(ids, state.glob_c2w)
    m = np.isin(res.frame, new) | (res.frame < 0)
    info = state.gmap.integrate(P[m], res.colors[m], res.frame[m], score[m], update)
    info["n_rejected_agreement_window"] = int((score == 0).sum())
    rng_g = frame_ranges(P, res.frame, {f: c2w_g[f] for f in new})
    for f in new:
        state.glob_c2w[f] = c2w_g[f]
        if f in rng_g:
            state.frame_range[f] = rng_g[f]
    t_map = time.perf_counter() - t1
    return {"align": t_align, "map": t_map, "alignment": ainfo, "new_frames": [int(f) for f in new], **info}


def snapshot(state: LiveState, update: int, cap: int = SNAPSHOT_POINTS) -> dict:
    ex = state.gmap.export()
    n = len(ex["points"])
    step = max(1, int(np.ceil(n / cap)))
    ids = sorted(state.glob_c2w)
    return {"update": update, "n_points": n, "step": step, "points": ex["points"][::step].astype(np.float32),
            "colors": ex["colors"][::step], "conf": ex["conf"][::step].astype(np.float32), "n_views": ex["n_views"][::step],
            "cam_ids": ids, "cam_c2w": np.stack([state.glob_c2w[f] for f in ids]).astype(np.float32)}


def run_live(source: StreamSource, settings: Settings, caller: WindowCaller, snapshot_cap: int = SNAPSHOT_POINTS) -> LiveState:
    st = LiveState(settings)
    sel = KeyframeSelector(settings.keyframes)
    N, S = settings.window.window, settings.window.stride
    next_end, last_end = N, 0
    last_arrival = None

    def do_update(end: int, trigger: FramePacket) -> None:
        nonlocal last_end
        frames = st.keyframes[max(0, end - N): end]
        idx = len(st.windows)
        res = caller.call(frames, idx)
        stages = dict(res.timing)
        rec = {"index": idx, "frame_ids": [int(p.frame_id) for p in frames], "status": res.status, "points_source": res.points_source,
               "timing_s": res.timing}
        if res.status == "OK":
            info = apply_window(st, res, frames, idx)
            stages.update(align=info.pop("align"), map=info.pop("map"))
            rec.update(info)
        else:
            st.failures += 1
            rec["error"] = res.error
        last_end = end
        gm = st.gmap
        npts = len(gm) if gm else 0
        cov = coverage_cells(gm.points(), st.cell) if gm and npts else 0
        rec["telemetry"] = st.telemetry.update(idx, trigger.arrival, stages, npts, cov, gm.nbytes if gm else 0,
                                               {"map_peak_mib": (gm.peak_bytes if gm else 0) / 2 ** 20})
        st.windows.append(rec)
        if gm is not None and npts:
            st.snapshots.append(snapshot(st, idx, snapshot_cap))

    for p in source:
        t = time.perf_counter()
        d = sel.decide(p)
        st.telemetry.packet(p.t, time.perf_counter() - t)
        last_arrival = p.arrival
        if d.keep:
            st.keyframes.append(p)
            if len(st.keyframes) == next_end:
                do_update(next_end, p)
                next_end += S
    n = len(st.keyframes)
    if n and n > last_end and (n >= 2 or last_end == 0):
        do_update(n, st.keyframes[-1] if last_arrival is None else _end_packet(st.keyframes[-1], last_arrival))
    st.keyframe_summary = sel.summary()
    st.stream_end = last_arrival if last_arrival is not None else 0.0
    return st


def _end_packet(p: FramePacket, arrival: float) -> FramePacket:
    """The flush call is triggered when the stream ends (last packet's arrival), not at the last keyframe."""
    return FramePacket(p.frame_id, p.t, p.image, max(p.arrival, arrival), p.device_c2w, p.intrinsics, p.meta)
