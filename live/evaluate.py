"""Live vs offline ("batch") on the same session: how much does windowing cost?

* **batch** = the same keyframes in ONE wrapper call, then the same map rules (same voxel rule,
  same agreement neighbourhood = window - 1 keyframes, same filters).
* **trajectory**: ATE (Sim3, ``recon.eval.metrics.pose.ate``) of live and batch keyframe
  poses against the session's reference poses (evaluation-only SfM registration if
  present, else the reference SfM, else device poses), computed by the harness function
  ``recon.eval.metrics.pose.pose_metrics``: ``ate_pct`` = ATE RMSE / reference PATH LENGTH x 100
  (the p0_eval definition). Up to L-002 this file divided by the reference SPREAD (RMS distance
  to the centroid); that number is kept as ``ate_spread_pct`` (= ate_pct x path_over_spread).
* **points** (synthetic truth only): map -> truth world by the Sim3 of the keyframe poses
  to the true poses, then accuracy (median nearest-truth distance, % within tau) and
  completeness (% of truth points seen by a keyframe with a map point within tau),
  via ``recon.eval.metrics.geometry``.

``loss`` holds the "real-time loss" numbers: live minus / over batch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from contracts import conventions as cv
from live.pipeline import LiveState, apply_window
from live.window import WindowCaller
from recon.eval.metrics.geometry import completeness, point_to_point
from recon.eval.metrics.pose import pose_metrics, umeyama

BATCH_INDEX = 9999
TAUS_M = (0.10, 0.25)


def reference_poses(session) -> tuple[Optional[str], dict]:
    for name, ref in list(session.sfm_eval.items()) + [(k, v) for k, v in session.sfm.items() if k.startswith("sfm_")]:
        return name, ref.pose_of()
    if session.device_T is not None:
        return "device_poses", {f: T for f, T in zip(session.frame_ids, session.device_T)}
    return None, {}


def min_spread_of(session, ref_name: Optional[str], ref: dict, ids) -> float:
    """The harness's degenerate-baseline rule (``run_all.placement_min_spread``) for these frames."""
    from recon.eval.run_all import placement_min_spread

    r = session.sfm_eval.get(ref_name) or session.sfm.get(ref_name)
    return placement_min_spread(ref, None if r is None else r.points, ref_name == "device_poses", ids)


def session_path_length(session, ref: dict) -> Optional[float]:
    """Reference path length over ALL session frames: one denominator for runs that keep different keyframes."""
    from recon.eval.metrics.pose import path_length

    ids = [f for _, f in sorted(zip(session.t, session.frame_ids)) if f in ref]
    return path_length(np.stack([ref[f][:3, 3] for f in ids])) if len(ids) > 1 else None


def run_batch(live: LiveState, caller: WindowCaller, only: Optional[list] = None) -> LiveState:
    """``only`` (L-009): these keyframes of the live map instead of all."""
    b = LiveState(live.settings, keep_points=live.keep_points and only is None)
    # L-005 (QA L-004 L1): exactly the keyframes the live map holds. After a failed window the live run has fewer than it picked;
    # with all of them the offline path would start from more frames than the live one
    b.keyframes = [p for p in live.keyframes if p.frame_id in live.glob_c2w and (only is None or p.frame_id in only)]
    n_win = live.settings.window.window
    fp0 = caller.frame_points_max
    caller.frame_points_max = int(np.ceil(fp0 / n_win)) * len(b.keyframes)  # same per-frame point budget as the live calls
    try:
        res = caller.call(b.keyframes, BATCH_INDEX)
    finally:
        caller.frame_points_max = fp0
    b.windows.append({"index": BATCH_INDEX, "status": res.status, "timing_s": res.timing, "n_frames": len(b.keyframes)})
    if res.status != "OK":
        b.failures = 1
        return b
    # same voxel RULE (voxel_frac x median camera-point distance), in the batch call's own world units: the model
    # world of one call has its own arbitrary scale, so the live voxel length cannot be reused here
    info = apply_window(b, res, b.keyframes, 0, voxel=None, integrate_all=True)
    b.windows[-1].update({k: v for k, v in info.items() if k not in ("align", "map")})
    return b


def trajectory_metrics(glob: dict, ref: dict, min_spread: float = 0.0, session_path: Optional[float] = None) -> Optional[dict]:
    """Estimated poses vs reference poses with the harness's own ``pose_metrics`` (same alignment, RMSE, denominator)."""
    ids = sorted(set(glob) & set(ref))
    if len(ids) < 3:
        return None
    m = pose_metrics(np.stack([glob[f] for f in ids]), np.stack([ref[f] for f in ids]), min_spread=min_spread)
    e, L, sp = m["ate_sim3"], m["path_length"], m["spread"]
    return {"n": len(ids), "ate_sim3": e, "ate_pct": m["ate_pct"],
            "ate_pct_session_path": 100.0 * e / session_path if session_path else None,
            "ate_spread_pct": 100.0 * e / sp if sp > 0 else None, "path_length": L, "spread": sp,
            "path_over_spread": L / sp if sp > 0 else None, "sim3_scale": m["sim3_scale"], "are_deg": m["are_deg"],
            "rpe_1f": m["rpe_1f"], "degenerate": m["degenerate"],
            "definition": "recon.eval.metrics.pose.pose_metrics: ate_pct = ATE RMSE / reference path length x 100; "
                          "ate_spread_pct = the live definition up to L-002 (/ reference spread)"}


def visible_truth(means: np.ndarray, Ts: np.ndarray, K: dict, w: int, h: int, max_range: float = 40.0) -> np.ndarray:
    vis = np.zeros(len(means), bool)
    for T in Ts:
        Tcv = np.linalg.inv(cv.gl_c2w_to_cv_c2w(T))
        pc = means @ Tcv[:3, :3].T + Tcv[:3, 3]
        z = pc[:, 2]
        ok = (z > 0.1) & (z < max_range)
        uv = cv.project_points_canonical(T, K["fx"], K["fy"], K["cx"], K["cy"], means[ok])
        inside = (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
        idx = np.flatnonzero(ok)[inside]
        vis[idx] = True
    return vis


def _points_vs_truth(state: LiveState, truth: dict, vis_idx: np.ndarray, conf_min: float, min_views: int) -> Optional[dict]:
    ids = sorted(f for f in state.glob_c2w if f < len(truth["c2w"]))
    if len(ids) < 3 or state.gmap is None:
        return None
    src = np.stack([state.glob_c2w[f][:3, 3] for f in ids])
    dst = truth["c2w"][ids][:, :3, 3]
    s, R, t = umeyama(src, dst, True)
    out = {}
    for label, (cm, mv) in {"all": (0.0, 1), "filtered": (conf_min, min_views)}.items():
        ex = state.gmap.export(cm, mv)
        P = s * ex["points"] @ R.T + t if len(ex["points"]) else ex["points"]
        if len(P) == 0:
            out[label] = {"n_points": 0}
            continue
        d = point_to_point(P, truth["means"])
        ref = truth["means"][vis_idx]
        out[label] = {"n_points": int(len(P)), "accuracy_median_m": float(np.median(d)),
                      **{f"accuracy_within_{tau:.2f}m_pct": float(100 * np.mean(d <= tau)) for tau in TAUS_M},
                      **{f"completeness_{tau:.2f}m_pct": completeness(ref, P, tau) for tau in TAUS_M}}
    out["align_scale"] = float(s)
    return out


def compare(live: LiveState, batch: LiveState, session, truth_path: Optional[Path] = None) -> dict:
    ref_name, ref = reference_poses(session)
    ms, sp = (min_spread_of(session, ref_name, ref, sorted(live.glob_c2w)), session_path_length(session, ref)) if ref else (0.0, None)
    miss = [int(p.frame_id) for p in live.keyframes if p.frame_id not in live.glob_c2w]
    out = {"reference_poses": ref_name,
           "frames": {"live": len(live.glob_c2w), "batch": len(batch.glob_c2w), "same": sorted(live.glob_c2w) == sorted(batch.glob_c2w),
                      "keyframes_not_in_live_map": miss,
                      "note": "the batch call gets the keyframes of the live map; keyframes lost with a failed window are in neither" if miss else None},
           "trajectory": {"live": trajectory_metrics(live.glob_c2w, ref, ms, sp) if ref else None,
                          "batch": trajectory_metrics(batch.glob_c2w, ref, ms, sp) if ref else None},
           "points": None, "batch_status": batch.windows[-1]["status"] if batch.windows else None,
           "batch_n_points": len(batch.gmap) if batch.gmap is not None else 0,
           "batch_timing_s": batch.windows[-1].get("timing_s") if batch.windows else None}
    if truth_path and Path(truth_path).is_file():
        z = np.load(truth_path)
        truth = {"means": z["means"], "c2w": z["c2w"], "K": dict(zip(("fx", "fy", "cx", "cy"), map(float, z["K"])))}
        w, h = session.image_size()
        kf = sorted(live.glob_c2w)
        vis = np.flatnonzero(visible_truth(truth["means"], truth["c2w"][kf], truth["K"], w, h))
        mp = live.settings.map
        out["points"] = {"truth": "synthetic scene (recon.eval.synth_scene); metres", "n_truth_visible": int(len(vis)),
                         "live": _points_vs_truth(live, truth, vis, mp.conf_min, mp.min_views),
                         "batch": _points_vs_truth(batch, truth, vis, mp.conf_min, mp.min_views)}
    out["loss"] = loss_numbers(out)
    return out


def loss_numbers(c: dict) -> dict:
    L = {}
    tl, tb = (c["trajectory"] or {}).get("live"), (c["trajectory"] or {}).get("batch")
    if tl and tb:
        L["ate_pct_live"], L["ate_pct_batch"] = tl["ate_pct"], tb["ate_pct"]
        L["ate_spread_pct_live"], L["ate_spread_pct_batch"] = tl["ate_spread_pct"], tb["ate_spread_pct"]
        L["ate_pct_delta"] = tl["ate_pct"] - tb["ate_pct"]
        L["ate_ratio_live_over_batch"] = tl["ate_sim3"] / tb["ate_sim3"] if tb["ate_sim3"] > 0 else None
        if tl.get("are_deg") is not None and tb.get("are_deg") is not None:
            L["are_deg_live"], L["are_deg_batch"] = tl["are_deg"], tb["are_deg"]
    p = c.get("points")
    if p and p.get("live") and p.get("batch"):
        for label in ("all", "filtered"):
            a, b = p["live"].get(label, {}), p["batch"].get(label, {})
            if a.get("n_points") and b.get("n_points"):
                L[f"accuracy_median_m_{label}_live"] = a["accuracy_median_m"]
                L[f"accuracy_median_m_{label}_batch"] = b["accuracy_median_m"]
                L[f"completeness_0.10m_pct_{label}_delta_pp"] = a["completeness_0.10m_pct"] - b["completeness_0.10m_pct"]
                L[f"accuracy_within_0.10m_pct_{label}_delta_pp"] = a["accuracy_within_0.10m_pct"] - b["accuracy_within_0.10m_pct"]
                L[f"accuracy_within_0.25m_pct_{label}_delta_pp"] = a["accuracy_within_0.25m_pct"] - b["accuracy_within_0.25m_pct"]
    L["note"] = "delta = live - batch (negative completeness / accuracy delta = loss from windowing); ATE ratio > 1 = live worse"
    return L


# ---------------------------------------------------------------------------------------------- L-002: real-data metrics
MAP_TAUS_PCT = (1.0, 2.0, 5.0)
MAP_CAP = 200_000


def _every(P: np.ndarray, cap: int) -> np.ndarray:
    return P[:: max(1, int(np.ceil(len(P) / cap)))] if len(P) else P


def map_agreement(live: LiveState, batch: LiveState, conf_min: float = 0.0, min_views: int = 1, cap: int = MAP_CAP) -> Optional[dict]:
    """Live map vs batch map (no geometric truth needed): live map -> batch world by the Sim3 of the shared keyframe
    centres (Umeyama), then nearest-neighbour distances both ways as % of the scene size (= median camera-point
    distance of the batch call, the same rule as the voxel size). Agreement with the batch, NOT accuracy."""
    if live.gmap is None or batch.gmap is None:
        return None
    ids = sorted(set(live.glob_c2w) & set(batch.glob_c2w))
    if len(ids) < 3:
        return None
    src = np.stack([live.glob_c2w[f][:3, 3] for f in ids])
    dst = np.stack([batch.glob_c2w[f][:3, 3] for f in ids])
    s, R, t = umeyama(src, dst, True)
    size = float(batch.scene_scale or 0.0)
    if size <= 0:
        return None
    resid = s * src @ R.T + t - dst
    out = {"scene_size": size, "scene_size_rule": "median camera-point distance of the batch call (batch world units)",
           "align": "Sim3 of the shared keyframe centres (Umeyama), live -> batch", "n_shared_keyframes": len(ids),
           "align_rmse_pct": 100.0 * float(np.sqrt((resid ** 2).sum(1).mean())) / size,
           "note": "agreement of the live map with the one-call batch map of the same keyframes; DL3DV has no geometric truth",
           "reading": "the median's floor is about half the voxel and a nearest-neighbour distance hardly sees a shift along a surface: "
                      "differences of 1-2 points in the within-2 % share or of a few tenths of a voxel in the median mean nothing; read "
                      "the p90 / p99 tail and the trajectory error for partial misalignment"}
    for label, (cm, mv) in {"all": (0.0, 1), "filtered": (conf_min, min_views)}.items():
        el, eb = live.gmap.export(cm, mv)["points"], batch.gmap.export(cm, mv)["points"]
        if len(el) == 0 or len(eb) == 0:
            out[label] = {"n_live": int(len(el)), "n_batch": int(len(eb))}
            continue
        Pl = _every(s * el @ R.T + t, cap)
        Pb = _every(eb, cap)
        d_lb = 100.0 * point_to_point(Pl, Pb) / size
        d_bl = 100.0 * point_to_point(Pb, Pl) / size
        out[label] = {"n_live": int(len(el)), "n_batch": int(len(eb)), "n_used_live": int(len(Pl)), "n_used_batch": int(len(Pb)),
                      "live_to_batch_median_pct": float(np.median(d_lb)), "batch_to_live_median_pct": float(np.median(d_bl)),
                      **{f"{n}_p{q}_pct": float(np.percentile(d, q)) for n, d in (("live_to_batch", d_lb), ("batch_to_live", d_bl)) for q in (90, 99)},
                      **{f"live_within_{tau:g}pct": float(100 * np.mean(d_lb <= tau)) for tau in MAP_TAUS_PCT},
                      **{f"batch_within_{tau:g}pct": float(100 * np.mean(d_bl <= tau)) for tau in MAP_TAUS_PCT}}
    return out


KEEP_UP_OK, KEEP_UP_MAX = 0.9, 1.0


def keep_up_state(ratio: Optional[float], wait_max: Optional[float], budget_s: Optional[float]) -> tuple[Optional[str], str]:
    """yes: load ratio < 0.9 and no call waited longer than one update budget; behind: ratio > 1.0 (the queue must grow);
    marginal: everything between (0.9-1.0, or < 0.9 with a long queue, e.g. after a transport stall)."""
    if ratio is None:
        return None, "fewer than two keyframes or no successful call"
    if ratio > KEEP_UP_MAX:
        return "behind", f"load ratio {ratio:.2f} > {KEEP_UP_MAX}"
    if ratio >= KEEP_UP_OK:
        return "marginal", f"load ratio {ratio:.2f} in {KEEP_UP_OK}-{KEEP_UP_MAX}"
    if wait_max is not None and budget_s and wait_max > budget_s:
        return "marginal", f"load ratio {ratio:.2f}, but a call waited {wait_max:.1f} s (> one budget {budget_s:.1f} s)"
    return "yes", f"load ratio {ratio:.2f} < {KEEP_UP_OK}"


def load_report(live: LiveState, last: int = 0) -> dict:
    """How busy the lane is and what was left out to keep up (L-008). ``last`` > 0: only the last so many updates (shown while filming).
    ``load`` = median compute per window / (stride x median keyframe interval), as ``budget_ratio``; above 1 the windows cannot keep up.
    ``lane_load`` = all calls, previews too, / stream time so far."""
    u, S = live.telemetry.updates, live.settings.window.stride
    dt = np.diff(live.kf_times[-(last * S + 1):] if last else live.kf_times)
    comp = [x["compute_s"] for x in (u[-last:] if last else u)]
    need = S * float(np.median(dt)) if len(dt) else 0.0
    dur = live.kf_times[-1] - live.kf_times[0] if live.kf_times else 0.0
    busy = sum(x["compute_s"] for x in u) + sum(p["compute_s"] for p in live.previews)
    late = live.late
    return {"load": float(np.median(comp)) / need if comp and need else None, "lane_load": busy / dur if dur else None, "late_policy": late.get("policy"),
            "skipped_windows": late.get("n_windows_skipped", 0), "dropped_keyframes": late.get("n_keyframes_dropped", 0),
            "dropped_late_frames": late.get("n_frames_dropped_late", 0), "late_link_keyframes": late.get("n_keyframes_late_link", 0)}


def keyframe_report(live: LiveState) -> dict:
    """L-010: how many frames became keyframes and why the others did not. The screen is updated once per ``stride`` keyframes, so a camera that hardly moves
    (``image_still``) gives fewer updates."""
    s, dt = live.keyframe_summary, np.diff(live.kf_times)
    return {"seen": s["n_seen"], "chosen": s["n_keyframes"], "reasons": s["reasons"], "interval_median_s": float(np.median(dt)) if len(dt) else None, "updates": len(live.windows)}


def timing_metrics(live: LiveState, telemetry: dict, input_fps: Optional[float] = None) -> dict:
    """Time numbers for the real-data comparison (from the run telemetry and the window records)."""
    ok = [w for w in live.windows if w.get("status") == "OK"]
    infer = [w["timing_s"].get("infer", 0.0) for w in ok]
    comp = [w["telemetry"]["compute_s"] for w in live.windows if "telemetry" in w]
    tk = np.array(live.kf_times or [p.t for p in live.keyframes])  # capture times, dropped ones too: the input rate (arrivals bunch up behind delayed frames)
    kf_dt = float(np.median(np.diff(tk))) if len(tk) > 1 else None
    S = live.settings.window.stride
    gm = []
    for w in live.windows:
        g = (w.get("worker") or {}).get("gpu_mem_peak_gib") or {}
        gm += [v for k, v in g.items() if k in ("torch", "nvml") and isinstance(v, (int, float))]
    lat = telemetry.get("latency_s", {})
    need = S * kf_dt if kf_dt else None
    med_comp = float(np.median(comp)) if comp else None
    ratio = (med_comp / need) if (med_comp and need) else None
    # the last call may be the end-of-stream flush (fewer than S new keyframes): it waits behind the previous call by
    # construction, so it says nothing about keeping up
    body = [w for w in live.windows if "telemetry" in w]
    if len(body) > 1 and len(body[-1].get("new_frames", [])) < S:
        body = body[:-1]
    waits = [w["telemetry"]["queue_wait_s"] for w in body]
    state, why = keep_up_state(ratio, max(waits) if waits else None, need)
    return {
        "first_map_s": (telemetry.get("first_map_s") or {}).get("virtual"),
        "latency_median_s": lat.get("median"), "latency_p90_s": lat.get("p90"), "latency_max_s": lat.get("max"),
        "infer_per_window_s": {"first": infer[0] if infer else None, "median": float(np.median(infer)) if infer else None,
                               "median_after_first": float(np.median(infer[1:])) if len(infer) > 1 else None,
                               "max": float(np.max(infer)) if infer else None},
        "compute_per_update_median_s": med_comp,
        "keyframe_interval_median_s": kf_dt,
        "time_budget_per_update_s": need,
        "budget_ratio": ratio,
        "keep_up_state": state, "keep_up_reason": why,
        "queue_wait_max_s_without_flush": max(waits) if waits else None,
        "input_fps": input_fps,
        "keeps_up": telemetry.get("keeps_up"),
        "lag_at_end_s": telemetry.get("lag_at_end_s"),
        "gpu_mem_peak_gib": max(gm) if gm else None,
        "note": "budget_ratio = median compute per update / (stride x median keyframe capture interval); < 1 = the lane keeps up with "
                "the input on average. Times are measurements on the machine that ran this (virtual clock, one lane). "
                "keep_up_state (L-003) replaces keeps_up for judging; keeps_up (lag of the LAST update after the stream end < "
                "max(2 s, 10 %)) mostly shows whether an end-of-stream flush call had to wait, and flips between equal runs.",
    }
