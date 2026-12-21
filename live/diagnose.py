"""Where does the live trajectory error come from? Evaluation only: runs after the stream, on the stored window results.

All numbers are ATE % with the harness definition (``evaluate.trajectory_metrics``: RMSE / reference path length).

1. **Oracle stitching** (``oracle``): every window is aligned to the REFERENCE poses by its own Sim3, then each keyframe is
   taken from the window that integrated it, as in the live map. This removes the window -> map chain.
   live - oracle = loss of the chained alignment. A Sim3 per window also hides slow drift *inside* the reach of one window,
   so the oracle can be below the one-call batch; ``batch_piecewise`` gives the batch poses the same per-window Sim3 on the
   same partition, and oracle - batch_piecewise is the fair "small window" model loss.
2. **Per-window errors** (``windows``): error of the window's own frames, scale of the map against the reference and its
   change from the previous window, rotation change, alignment residual, error of the new frames in the final map.
3. **Alignment replay** (``align_replay``): the SAME stored window results chained again with every alignment rule
   (``live.map.ALIGN_MODES``), no model calls. ``ref_scale`` / ``ref_rotation`` = the run's own rule with only the
   scale / only the rotation of each step taken from the reference: shows which part of the chain drifts.
4. **Harness-equivalent call** (``harness_equivalent``): one call on exactly the harness's input frames (30 s split, held-out
   frames left out) at the wrapper's own resolution: directly comparable with ``results.csv`` ate_pct of recon.eval.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from live.evaluate import min_spread_of, reference_poses, session_path_length, trajectory_metrics
from live.map import ALIGN_MODES, align_window, grid_by_frame
from recon.eval.metrics.pose import Alignment, align, angles_deg, chordal_rotation

HARNESS_INDEX = 9998
MODES = ALIGN_MODES


def _to_ref(c2w: dict, ids, ref: dict) -> Optional[Alignment]:
    use = [f for f in ids if f in ref]
    if len(use) < 2:
        return None
    return align(np.stack([c2w[f] for f in use]), np.stack([ref[f] for f in use]), "sim3")


def stitch(raw: list, ref: dict, source: Optional[dict] = None) -> dict:
    """Keyframe poses with one reference Sim3 per window. ``source``: poses to cut into the same windows (the batch call)."""
    out = {}
    for w in raw:
        src = w["c2w"] if source is None else {f: source[f] for f in w["ids"] if f in source}
        a = _to_ref(src, [f for f in w["ids"] if f in src], ref)
        if a is None:
            continue
        for f in w["new"]:
            if f in src:
                out[f] = a.apply_poses(src[f][None])[0]
    return out


def replay(raw: list, mode: str, ref: Optional[dict] = None, use_ref: str = "") -> tuple[dict, list]:
    """Chain the stored windows again with alignment rule ``mode`` -> (global poses, per-window info).
    ``use_ref`` = "scale" | "rotation": that part of every step comes from the reference."""
    glob, rng, grid, infos, first = {}, {}, {}, [], None
    for w in raw:
        ids = w["ids"]
        if not glob:
            a, info = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False), {}
            first = _first_frame(w, ref) if use_ref else None
        else:
            wg = grid_by_frame(w["grid"], ids) if mode == "points" else None
            a, info = align_window(w["c2w"], glob, mode=mode, win_range=w["ranges"], glob_range=rng, win_grid=wg, glob_grid=grid)
            cur = _first_frame(w, ref) if use_ref else None
            if first and cur:
                s = cur[0] / first[0] if use_ref == "scale" else a.s
                R = first[1].T @ cur[1] if use_ref == "rotation" else a.R
                sh = [f for f in ids if f in glob]
                t = np.mean([glob[f][:3, 3] - s * R @ w["c2w"][f][:3, 3] for f in sh], axis=0)
                a = Alignment(s, R, t, f"{a.mode}+ref_{use_ref}", False)
        T = a.apply_poses(np.stack([w["c2w"][f] for f in ids]))
        for f, Tf in zip(ids, T):
            if f in glob:
                continue
            glob[f] = Tf
            if f in w["ranges"]:
                rng[f] = a.s * w["ranges"][f]
            if mode == "points":
                grid.update(grid_by_frame(w["grid"], [f], a))
        infos.append(info)
    return glob, infos


def _first_frame(w: dict, ref: dict):
    """(scale, rotation) window world -> reference world."""
    ids = [f for f in w["ids"] if f in ref]
    a = _to_ref(w["c2w"], ids, ref)
    if a is None:
        return None
    return a.s, chordal_rotation(np.stack([w["c2w"][f][:3, :3] for f in ids]), np.stack([ref[f][:3, :3] for f in ids]))


def window_table(live, ref: dict, session_path: Optional[float]) -> list:
    rows, prev = [], None
    ids = [f for f in sorted(live.glob_c2w) if f in ref]
    if len(ids) < 3:
        return rows
    g = align(np.stack([live.glob_c2w[f] for f in ids]), np.stack([ref[f] for f in ids]), "sim3")
    ok = [w for w in live.windows if w.get("status") == "OK"]
    L = session_path or 1.0
    for w, rec in zip(live.raw, ok):
        use = [f for f in w["ids"] if f in ref]
        row = {"index": rec["index"], "n_frames": len(w["ids"]), "n_new": len(w["new"])}
        m = trajectory_metrics({f: w["c2w"][f] for f in use}, ref, 0.0, session_path)
        if m:
            row.update(own_ate_pct_session_path=m["ate_pct_session_path"], own_ate_pct_window_path=m["ate_pct"], own_are_deg=m["are_deg"])
        fr = _first_frame(w, ref)
        if fr:
            s_map = fr[0] / w["align"].s  # map world -> reference scale as seen by this window
            R_map = fr[1] @ w["align"].R.T
            row["map_scale_vs_ref"] = s_map / g.s
            if prev:
                row["scale_ratio_to_prev"] = s_map / prev[0]
                row["rotation_change_deg"] = float(angles_deg((prev[1].T @ R_map)[None])[0])
            prev = (s_map, R_map)
        al = rec.get("alignment") or {}
        row["n_shared"] = al.get("n_shared")
        row["align_rmse_centres_pct_scene"] = 100.0 * al.get("rmse_centres", 0.0) / live.scene_scale if live.scene_scale else None
        if al.get("points"):
            row["align_points"] = al["points"]
        new = [f for f in w["new"] if f in ref]
        if new:
            d = g.apply_points(np.stack([live.glob_c2w[f][:3, 3] for f in new])) - np.stack([ref[f][:3, 3] for f in new])
            row["new_frames_error_pct_session_path"] = 100.0 * float(np.sqrt((d ** 2).sum(1).mean())) / L
        rows.append(row)
    return rows


def harness_equivalent(session, caller, ref_name, ref: dict, duration_s: int = 30) -> dict:
    from live.source import FramePacket
    from recon.eval import splits

    sp = splits.make_split(session.frame_ids, session.t, session.manual, duration_s)
    fr = [FramePacket(int(f), 0.0, session.rgb[f], 0.0) for f in sp.input_ids]
    keep = (caller.frame_points_max, caller.input_long_side, caller.frame_grid_max)
    caller.frame_points_max, caller.input_long_side, caller.frame_grid_max = 1000 * len(fr), 0, 0
    try:
        res = caller.call(fr, HARNESS_INDEX)
    finally:
        caller.frame_points_max, caller.input_long_side, caller.frame_grid_max = keep
    out = {"duration_s": duration_s, "n_input": len(fr), "status": res.status, "error": res.error, "timing_s": res.timing,
           "note": "the harness's own input frames (every 8th held out), one call, wrapper default resolution"}
    if res.status == "OK":
        out["trajectory"] = trajectory_metrics(res.c2w, ref, min_spread_of(session, ref_name, ref, res.frame_ids), session_path_length(session, ref))
    return out


def diagnose(live, batch, session, caller=None) -> Optional[dict]:
    ref_name, ref = reference_poses(session)
    if not ref or not live.raw:
        return None
    sp = session_path_length(session, ref)
    ms = min_spread_of(session, ref_name, ref, sorted(live.glob_c2w))

    def pct(poses) -> Optional[dict]:
        m = trajectory_metrics(poses, ref, ms, sp)
        return m and {k: m[k] for k in ("n", "ate_pct", "ate_spread_pct", "are_deg")}

    out = {"reference_poses": ref_name, "ate_definition": "recon.eval pose_metrics: RMSE / reference path length x 100",
           "live": pct(live.glob_c2w), "batch": pct(batch.glob_c2w) if batch is not None else None,
           "oracle": pct(stitch(live.raw, ref)), "batch_piecewise": pct(stitch(live.raw, ref, batch.glob_c2w)) if batch is not None else None}
    v = {k: (out[k] or {}).get("ate_pct") for k in ("live", "batch", "oracle", "batch_piecewise")}

    def diff(a, b):
        return None if v[a] is None or v[b] is None else v[a] - v[b]

    out["loss_split"] = {"chain_alignment_pp": diff("live", "oracle"), "small_window_pp": diff("oracle", "batch"),
                         "small_window_same_partition_pp": diff("oracle", "batch_piecewise"), "total_pp": diff("live", "batch"),
                         "note": "percentage points of ATE %; chain = live - oracle, small window = oracle - batch (can be negative: the "
                                 "oracle has one reference Sim3 per window) and oracle - batch_piecewise (same freedom on both sides)"}
    rep = {}
    has_grid = all(w["grid"] is not None for w in live.raw)
    for m in MODES:
        if m == "points" and not has_grid:
            rep[m] = {"skipped": "no pixel-lattice points in the window results"}
            continue
        glob, infos = replay(live.raw, m)
        pi = [i["points"] for i in infos if i.get("points")]
        cues = [i["scale_cues"]["picked"] for i in infos if i.get("scale_cues")]
        rep[m] = {**(pct(glob) or {}), "is_run_mode": m == live.settings.map.align}
        if cues:
            rep[m]["scale_picked"] = {k: cues.count(k) for k in sorted(set(cues))}
        if pi:
            rep[m]["points"] = {"median_pairs": float(np.median([p["n_pairs"] for p in pi])), "fallbacks": sum("fallback" in p for p in pi),
                                "median_inlier_frac": float(np.median([p["inlier_frac"] for p in pi if "inlier_frac" in p] or [0.0])),
                                "median_residual_pct_range": float(np.median([p["residual_median_pct_range"] for p in pi if "residual_median_pct_range" in p] or [0.0]))}
    for part in ("scale", "rotation"):
        rep[f"ref_{part}"] = {**(pct(replay(live.raw, live.settings.map.align, ref, part)[0]) or {}), "base": live.settings.map.align}
    out["align_replay"] = rep
    out["windows"] = window_table(live, ref, sp)
    if caller is not None:
        out["harness_equivalent"] = harness_equivalent(session, caller, ref_name, ref)
    return out
