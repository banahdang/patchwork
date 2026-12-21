"""Live vs offline ("batch") on the same session: how much does windowing cost?

* **batch** = the same keyframes in ONE wrapper call, then the same map rules (same voxel rule,
  same agreement neighbourhood = window - 1 keyframes, same filters).
* **trajectory**: ATE (Sim3, ``recon.eval.metrics.pose.ate``) of live and batch keyframe
  poses against the session's reference poses (evaluation-only SfM registration if
  present, else the reference SfM, else device poses). ``ate_pct`` = ATE / reference
  spread x 100 (the reference world has arbitrary scale).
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
from recon.eval.metrics.pose import ate, spread, umeyama

BATCH_INDEX = 9999
TAUS_M = (0.10, 0.25)


def reference_poses(session) -> tuple[Optional[str], dict]:
    for name, ref in list(session.sfm_eval.items()) + [(k, v) for k, v in session.sfm.items() if k.startswith("sfm_")]:
        return name, ref.pose_of()
    if session.device_T is not None:
        return "device_poses", {f: T for f, T in zip(session.frame_ids, session.device_T)}
    return None, {}


def run_batch(live: LiveState, caller: WindowCaller) -> LiveState:
    b = LiveState(live.settings)
    b.keyframes = list(live.keyframes)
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


def _ate(glob: dict, ref: dict) -> Optional[dict]:
    ids = sorted(set(glob) & set(ref))
    if len(ids) < 3:
        return None
    Te, Tr = np.stack([glob[f] for f in ids]), np.stack([ref[f] for f in ids])
    e, a = ate(Te, Tr, "sim3")
    sp = spread(Tr[:, :3, 3])
    return {"n": len(ids), "ate_sim3": e, "ate_pct": 100.0 * e / sp if sp > 0 else None, "sim3_scale": float(a.s)}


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
    out = {"reference_poses": ref_name, "trajectory": {"live": _ate(live.glob_c2w, ref) if ref else None,
                                                       "batch": _ate(batch.glob_c2w, ref) if ref else None},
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
        L["ate_pct_delta"] = tl["ate_pct"] - tb["ate_pct"]
        L["ate_ratio_live_over_batch"] = tl["ate_sim3"] / tb["ate_sim3"] if tb["ate_sim3"] > 0 else None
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
