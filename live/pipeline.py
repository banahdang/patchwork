"""L0 live loop: source -> keyframes -> window call -> alignment -> map update (+ telemetry, snapshots).

Window schedule (late policy ``wait``, same as ``live.window.plan_windows``): the first call fires when N keyframes
exist (warm start: ``first`` keyframes, the window then grows by S to N), then every S new keyframes on the last N;
at the end of the stream one more call covers the keyframes not yet integrated. With fewer than N (``first``)
keyframes in total there is a single call at the end.

Late policy ``drop`` (L-002): the single processing lane of the virtual clock (``Telemetry.lane_free``) decides.
A frame whose transport delay (arrival - capture) exceeds ``late_frame_s`` is discarded before keyframe selection.
When S new keyframes are pending and the lane is free, the call runs on the anchor (last N-S integrated keyframes)
+ the newest S; if the lane was busy and more than S piled up, the older pending keyframes are dropped (never
integrated) instead of queued. Because the lane time is the measured compute time, ``drop`` decisions depend on
the machine's timing: a drop run is not bit-reproducible across machines (``wait`` is).
Not every pile means a slow server (L-009, QA L-008 E1): when the transport stopped and then delivered everything at once
(``live.source.LinkDelay``: arrivals much later than usual), a server whose load is below 1 works the pile off soon, so nothing is dropped
and the windows run in order. At a load of 1 or more only keyframes that arrived on time are dropped. ``late_frame_s`` still applies.

T2 beside the stream (L-005): with a ``live.schedule.SegmentScheduler`` the closed segments are refined on the same lane between
the window calls. The live map never reads the refined segments, so keyframes, poses and map are those of the run without T2
(policy ``wait``; with ``drop`` the lane time decides which keyframes are dropped, T2 pieces included).

Failed calls (L-005): a window that fails leaves its new keyframes out of the map. When the next window would then share no
keyframe with the map (overlap <= stride, e.g. 10/5), it is built as in the drop policy: the last N-S keyframes of the map + the
newest S. The keyframes in between stay out (``windows[].recovery``). A window that cannot be aligned counts as failed.

Previews (L-008, ``--preview K``): ``live.preview`` runs small calls on waiting keyframes between the windows. Their points are
provisional and never enter the map; the digest is that of a run without them (policy ``wait``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from live import anchors as anc
from live import mesh
from live.controls import Settings
from live.keyframes import KeyframeSelector
from live.map import GlobalMap, agreement, align_window, frame_ranges, grid_by_frame, window_new_frames
from live.preview import Previewer
from live.source import FramePacket, LinkDelay, StreamSource
from live.telemetry import Telemetry, coverage_cells
from live.window import WindowCaller, WindowResult

SNAPSHOT_POINTS = 12_000


class AlignError(ValueError):
    """The window cannot be put into the map; raised before anything in the state has changed."""


@dataclass
class LiveState:
    settings: Settings
    keyframes: list = field(default_factory=list)  # FramePacket
    kf_times: list = field(default_factory=list)  # capture time of every keyframe chosen, also of those dropped later (the pace of the input)
    glob_c2w: dict = field(default_factory=dict)  # frame_id -> canonical 4x4, global (first window) world
    gmap: Optional[GlobalMap] = None
    scene_scale: Optional[float] = None
    cell: Optional[float] = None
    windows: list = field(default_factory=list)
    snapshots: list = field(default_factory=list)
    telemetry: Telemetry = field(default_factory=Telemetry)
    failures: int = 0
    frame_range: dict = field(default_factory=dict)  # frame_id -> median point range in global units (alignment scale cue)
    late: dict = field(default_factory=dict)  # late policy counters (L-002)
    frame_grid: dict = field(default_factory=dict)  # frame_id -> pixel-lattice points in the global frame (align mode "points")
    intrinsics: dict = field(default_factory=dict)  # frame_id -> K of the window that integrated it (full-frame pixels)
    anchor_pts: dict = field(default_factory=dict)  # L-005, anchors only: frame_id -> a few of its map points
    keep_points: bool = False  # L-004: keep the integrated per-frame points (global frame) for the T2 refinement
    kept: list = field(default_factory=list)  # {points, colors, frame, radius} per window
    scheduler: Optional[object] = None  # L-005: live.schedule.SegmentScheduler of the run
    previews: list = field(default_factory=list)  # L-008: one record per preview call (live.preview)
    provisional: dict = field(default_factory=dict)  # frame_id -> points not confirmed by a window yet; replaced, never changed in place
    first_c2w: dict = field(default_factory=dict)  # frame_id -> pose of its first preview
    keep_depth: bool = False  # L-011: keep the depth lattice of every keyframe for a mesh after the stream (live.mesh); the map never reads it
    depth: dict = field(default_factory=dict)  # frame_id -> {z, cam} in the global frame
    raw: list = field(default_factory=list)  # L-003: per window {ids, new, c2w, ranges, grid, align}: evaluation only (live.diagnose)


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
    win_range = None
    if not state.glob_c2w:
        from recon.eval.metrics.pose import Alignment

        a = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False)
        ainfo = {"n_shared": 0, "scale": 1.0, "degenerate": False, "rmse_centres": 0.0, "note": "first window defines the global frame"}
        state.scene_scale = scene_scale_of(res)
        v = voxel if voxel is not None else s.map.voxel_frac * state.scene_scale
        state.gmap = GlobalMap(v, s.map.max_points, s.map.overflow)
        state.cell = 4.0 * v
    else:
        win_range = frame_ranges(res.points, res.frame, res.c2w)
        use_grid = s.map.align == "points"
        try:
            a, ainfo = align_window(res.c2w, state.glob_c2w, mode=s.map.align, win_range=win_range, glob_range=state.frame_range,
                                    win_grid=grid_by_frame(res.grid, sorted(res.c2w)) if use_grid else None,
                                    glob_grid=state.frame_grid if use_grid else None)
        except (ValueError, np.linalg.LinAlgError) as exc:
            raise AlignError(f"{type(exc).__name__}: {exc}") from exc
    ids = sorted(res.c2w)
    Tw = a.apply_poses(np.stack([res.c2w[f] for f in ids]))
    c2w_g = {f: T for f, T in zip(ids, Tw)}
    P = a.apply_points(res.points) if len(res.points) else res.points
    t_align = time.perf_counter() - t0
    t1 = time.perf_counter()
    new = ids if integrate_all else window_new_frames(ids, state.glob_c2w)
    score = agreement(P, res.frame, c2w_g, s.map.consistency_tol_pct, neighbours=max(1, s.window.window - 1), only=new)
    m = np.isin(res.frame, new) | (res.frame < 0)
    info = state.gmap.integrate(P[m], res.colors[m], res.frame[m], score[m], update)
    rng_g = frame_ranges(P, res.frame, {f: c2w_g[f] for f in new})
    for f in new:
        state.glob_c2w[f] = c2w_g[f]
        state.intrinsics[f] = res.intrinsics.get(f)
        if f in rng_g:
            state.frame_range[f] = rng_g[f]
    if s.map.align == "points":
        state.frame_grid.update(grid_by_frame(res.grid, new, a))
    if state.keep_depth:
        state.depth.update(mesh.take(res.grid, new, res.c2w, a))
        if s.map.align != "points":
            res.grid = None  # large, and ``raw`` below would keep every window's
    if s.window.anchors:
        ok = m & (score > 0)
        for f in new:
            state.anchor_pts[f] = anc.sample(P[ok & (res.frame == f)])
    if state.keep_points:
        k = m & (score > 0) & (res.frame >= 0)
        if k.any() and res.radius is None:
            raise ValueError("T2 needs per-frame points with a pixel footprint (frame_points.npz); this wrapper gives none")
        if k.any():
            state.kept.append({"points": P[k].astype(np.float32), "colors": res.colors[k], "frame": res.frame[k],
                               "radius": (a.s * res.radius[k]).astype(np.float32)})
    t_map = time.perf_counter() - t1
    state.raw.append({"ids": ids, "new": [int(f) for f in new], "c2w": res.c2w, "ranges": win_range if win_range is not None else rng_g,
                      "grid": res.grid, "align": a})  # references only, read after the stream by live.diagnose
    return {"align": t_align, "map": t_map, "alignment": ainfo, "new_frames": [int(f) for f in new], **info}


def snapshot(state: LiveState, update: int, cap: int = SNAPSHOT_POINTS) -> dict:
    ex = state.gmap.export()
    n = len(ex["points"])
    step = max(1, int(np.ceil(n / cap)))
    ids = sorted(state.glob_c2w)
    return {"update": update, "n_points": n, "step": step, "points": ex["points"][::step].astype(np.float32),
            "colors": ex["colors"][::step], "conf": ex["conf"][::step].astype(np.float32), "n_views": ex["n_views"][::step],
            "cam_ids": ids, "cam_c2w": np.stack([state.glob_c2w[f] for f in ids]).astype(np.float32)}


def window_frames(st: LiveState, end: int) -> tuple[list, dict]:
    """The frames of the window that ends at keyframe ``end``: the last N, or, after a failed call, a window
    that still touches the map; with ``anchors`` some older keyframes instead of the oldest ones. Second value: notes for the record."""
    ws, kf = st.settings.window, st.keyframes[:end]
    N, S = ws.window, ws.stride
    frames = kf[max(0, end - N):]
    if not st.glob_c2w:
        return frames, {}
    if not any(p.frame_id in st.glob_c2w for p in frames):
        inmap = [p for p in kf if p.frame_id in st.glob_c2w][-(N - S):]
        out = [p for p in kf if p.frame_id not in st.glob_c2w]
        return inmap + out[-S:], {"recovery": {"reason": "no keyframe shared with the map after a failed call",
                                               "left_out": [int(p.frame_id) for p in out[:-S]]}}
    if ws.anchors and end >= N:
        A = ws.anchors
        ids, info = anc.pick([p.frame_id for p in kf], N - A, S, A, st.anchor_pts, st.glob_c2w, st.intrinsics)
        keep = N - len(ids)
        recent = kf[end - keep:]
        if ids and any(p.frame_id in st.glob_c2w for p in recent):
            by = {p.frame_id: p for p in kf}
            return [by[f] for f in ids] + recent, {"anchors": {"ids": ids, **info}}
        return frames, {"anchors": {"ids": [], **info}}
    return frames, {}


def run_live(source: StreamSource, settings: Settings, caller: WindowCaller, snapshot_cap: int = SNAPSHOT_POINTS,
             keep_points: bool = False, scheduler=None, t1_model_s: Optional[float] = None, on_update=None,
             on_preview=None, publisher=None, keep_depth: bool = False) -> LiveState:
    """``scheduler``: called with the LiveState -> SegmentScheduler (T2 beside the stream). ``t1_model_s``: tests and examples
    only: a full window costs this many MODELLED seconds on the virtual clock instead of the measured time. ``on_update(state, index)``
    (L-007) is called in this thread after every update that leaves a non-empty map (map, record and snapshot are in the state); it must only read. ``on_preview(state, record)`` (L-008): the same after every preview,
    the provisional points are in ``state.provisional``. ``publisher`` (``live.publish.Publisher``) builds the messages of the replay.
    ``keep_depth`` (L-011): keep what ``live.mesh`` needs; the caller must be asked for a pixel lattice (``frame_grid_max``)."""
    st = LiveState(settings, keep_points=keep_points, keep_depth=keep_depth)
    sel = KeyframeSelector(settings.keyframes)
    sched = scheduler(st) if scheduler else None
    st.scheduler = sched
    ws = settings.window
    caller.use_accel(ws.accel)
    camera = hasattr(source, "idle")  # a source that waits for frames: work in the pauses instead of on the virtual clock
    N, S = ws.window, ws.stride
    first = ws.warm_start or N
    drop = ws.late_policy == "drop"
    next_end, last_end = first, 0
    last_arrival = None
    link = LinkDelay()
    held_up: set = set()  # drop: frame ids of keyframes that a transport stall delivered late
    st.late = {"policy": ws.late_policy, "late_frame_s": ws.late_frame_s if drop else None, "n_frames_dropped_late": 0,
               "n_keyframes_dropped": 0, "n_windows_skipped": 0, "dropped_keyframe_ids": [], "n_deferred_triggers": 0,
               "n_keyframes_late_link": 0, "n_link_stalls": 0}

    def call_budget(n_frames: int) -> int:
        fp = ws.frame_points_max
        if ws.warm_start and n_frames < N:  # warm start: the same per-frame point budget as a full window
            return int(np.ceil(fp / N)) * n_frames
        return fp

    pv = Previewer(st, caller, lambda n: int(np.ceil(ws.frame_points_max / N)) * n, camera, t1_model_s, on_preview, publisher) if ws.preview else None

    def do_update(frames: list, trigger_arrival: float, plan: Optional[dict] = None, flush: bool = False, end: Optional[int] = None) -> None:
        nonlocal last_end
        idx = len(st.windows)
        if sched:
            sched.advance(trigger_arrival)  # T2 pieces that start before this window is asked for
        fp0 = caller.frame_points_max
        caller.frame_points_max = call_budget(len(frames))
        try:
            res = caller.call(frames, idx)
        finally:
            caller.frame_points_max = fp0
        stages = dict(res.timing)
        rec = {"index": idx, "frame_ids": [int(p.frame_id) for p in frames], "status": res.status, "points_source": res.points_source,
               "timing_s": res.timing, "n_frames": len(frames)}
        if res.model_input:
            rec["model_input"] = res.model_input
        if res.info:
            rec["worker"] = res.info
        if plan:
            rec.update(plan)
        if flush:
            rec["flush"] = True
        info = None
        if res.status == "OK":
            try:
                info = apply_window(st, res, frames, idx)
            except AlignError as exc:
                rec["status"], res.error = "ALIGN_FAILED", str(exc)
        if info is not None:
            stages.update(align=info.pop("align"), map=info.pop("map"))
            rec.update(info)
        else:
            st.failures += 1
            rec["error"] = res.error
        if t1_model_s is not None:
            stages = {"infer": t1_model_s * len(frames) / N}
            st.telemetry.kf_wall_pending = 0.0
        last_end = len(st.keyframes) if end is None else end
        if pv:
            pv.window_done()
        t_book = time.perf_counter()
        gm = st.gmap
        npts = len(gm) if gm else 0
        cov = coverage_cells(gm.points(), st.cell) if gm and npts else 0
        rec["telemetry"] = st.telemetry.update(idx, trigger_arrival, stages, npts, cov, gm.nbytes if gm else 0,
                                               {"map_peak_mib": (gm.peak_bytes if gm else 0) / 2 ** 20})
        if info is not None:
            arr = {p.frame_id: p.arrival for p in frames}
            rec["fill_wait_s"] = [max(0.0, trigger_arrival - arr[f]) for f in rec["new_frames"]]
        st.windows.append(rec)
        t_book = time.perf_counter() - t_book
        if gm is not None and npts:
            t = time.perf_counter()
            st.snapshots.append(snapshot(st, idx, snapshot_cap))
            rec["book_s"] = 0.0 if t1_model_s is not None else t_book + time.perf_counter() - t
            if publisher:
                rec["publish"] = publisher.update(st, idx)
            if on_update:
                on_update(st, idx)
        if sched and info is not None:  # after the map has been handed out (L-009): writing a closed segment's points takes tens of ms
            sched.on_update(rec["new_frames"], idx, {p.frame_id: p.arrival for p in st.keyframes})

    def fire_wait(end: int, trigger: FramePacket, flush: bool = False) -> None:
        frames, plan = window_frames(st, end)
        do_update(frames, trigger.arrival, plan, flush)

    catching_up = False

    def fire_drop(trigger_arrival: Optional[float] = None, flush: bool = False) -> None:
        """drop policy: anchor = the last N-S integrated keyframes, new = the newest S pending ones; older pending
        keyframes are dropped (never integrated). Before the first map: the newest ``first`` keyframes. After a transport stall: see above."""
        from live.evaluate import load_report  # it imports this module

        nonlocal catching_up
        pend, k = st.keyframes[last_end:], first if last_end == 0 else S
        late = catching_up or any(p.frame_id in held_up for p in pend)
        if late and (load_report(st, 5)["load"] or 0.0) < 1.0:
            keep_new = pend  # the pile came from the transport: in order, nothing dropped
        else:
            keep_new = [p for i, p in enumerate(pend) if i >= len(pend) - k or p.frame_id in held_up]
        catching_up = late and len(keep_new) > k  # until nothing of the pile is left
        kept = {p.frame_id for p in keep_new}
        gone = [p for p in pend if p.frame_id not in kept]
        if gone:
            st.late["n_keyframes_dropped"] += len(gone)
            st.late["n_windows_skipped"] += int(np.ceil(len(gone) / S))  # calls the policy "wait" would have made for them
            st.late["dropped_keyframe_ids"] += [int(p.frame_id) for p in gone]
            st.keyframes = st.keyframes[:last_end] + keep_new
        n = last_end + min(k, len(keep_new))
        frames, plan = (keep_new[:k], None) if last_end == 0 else window_frames(st, n)
        do_update(frames, st.keyframes[n - 1].arrival if trigger_arrival is None else trigger_arrival, plan, flush and n == len(st.keyframes), n)

    def lane_busy_at(t: float) -> bool:
        return st.telemetry.lane_free > t + 1e-9

    def pending() -> int:
        return len(st.keyframes) - last_end

    def need() -> int:
        return first if last_end == 0 else S

    def in_a_pause() -> bool:
        """Camera, no frame is waiting: the next thing to do, most urgent first. False = nothing."""
        if drop and pending() >= need():
            fire_drop()  # the keyframes that piled up during the last call, without waiting for another frame
            return True
        if pv and pv.poll(st.keyframes[last_end:], need()):
            return True
        return bool(sched and hasattr(sched, "idle") and sched.idle())

    if camera and (drop or pv or sched):
        source.idle = in_a_pause

    for p in source:
        if pv and not camera:
            pv.poll(st.keyframes[last_end:], need(), p.arrival)
        if (drop or pv) and sched:
            sched.advance(p.arrival)
        if drop and not camera and pending() >= need() and not lane_busy_at(p.arrival):
            fire_drop()  # the lane freed up before this packet: process the newest keyframes that were waiting
        t = time.perf_counter()
        stalled = link.add(p)
        if drop and p.arrival - p.t > ws.late_frame_s:
            st.late["n_frames_dropped_late"] += 1
            st.telemetry.packet(p.t, time.perf_counter() - t)
            last_arrival = p.arrival
            continue
        d = sel.decide(p, ws.start_fast and not st.glob_c2w)
        st.telemetry.packet(p.t, time.perf_counter() - t)
        last_arrival = p.arrival
        if d.keep:
            st.keyframes.append(p)
            st.kf_times.append(p.t)
            if stalled:
                held_up.add(p.frame_id)
                st.late["n_keyframes_late_link"] += 1
            if pv:
                pv.took(p)
            if not drop:
                if len(st.keyframes) == next_end:
                    fire_wait(next_end, p)
                    next_end += S
            elif pending() >= need() and not camera:  # camera: in_a_pause starts it as soon as no newer frame is waiting
                if lane_busy_at(p.arrival):
                    st.late["n_deferred_triggers"] += 1
                else:
                    fire_drop()
    n = len(st.keyframes)
    if n and n > last_end and (n >= 2 or last_end == 0):
        end_pkt = st.keyframes[-1] if last_arrival is None else _end_packet(st.keyframes[-1], last_arrival)
        if not drop:
            fire_wait(n, end_pkt, True)
        else:
            while last_end == 0 or pending() > S:
                fire_drop(end_pkt.arrival, True)  # backlog at the end: the newest keyframes, the stale ones dropped
        if drop and pending():
            frames, plan = window_frames(st, len(st.keyframes))
            do_update(frames, end_pkt.arrival, plan, True)
    st.late["n_link_stalls"] = link.n_stalls
    if sched:
        sched.finish(len(st.windows) - 1, {p.frame_id: p.arrival for p in st.keyframes})
    st.keyframe_summary = sel.summary()
    st.stream_end = last_arrival if last_arrival is not None else 0.0
    return st


def _end_packet(p: FramePacket, arrival: float) -> FramePacket:
    """The flush call is triggered when the stream ends (last packet's arrival), not at the last keyframe."""
    return FramePacket(p.frame_id, p.t, p.image, max(p.arrival, arrival), p.device_c2w, p.intrinsics, p.meta)
