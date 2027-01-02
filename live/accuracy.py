"""Live against batch at the end of a phone session (L-009): the same keyframes once more in ONE call, compared with the live result.

**This is self-consistency, not accuracy.** A phone session has no reference poses. The batch call sees all frames at once, so it has no
errors from joining windows, but it is the same model on the same pictures: an error both make (scale, a bent path, a surface in the
wrong place) does not show. The number says how far joining the windows moved the result, not how right it is. On the three scenes of
L-005, where a reference existed, the batch itself was 0.17 to 0.31 % of the path length off.

* ``ate_pct``: camera centres live -> batch by one Sim3, RMS distance / length of the batch path x 100 (``pose_metrics``, batch as reference)
* ``are_deg``: camera rotations after one common rotation, RMS
* ``map``: nearest-neighbour distances between the two point maps, % of the scene size (``live.evaluate.map_agreement``)

* ``where`` (L-010): where the two come apart, see ``live.disagree``
* ``repeat`` (L-010): the batch once more on every second of its frames, compared with the batch itself. If the batch disagrees with itself about as much as with the
  live run, the pictures do not determine the camera path well enough (little movement, few details), and joining the windows is not to blame. Only when there is time left.

* ``reference_stable`` (L-011): may the disagreement be read at all? True only if ``repeat`` ran and the batch agrees with itself within ``STABLE``; False = the reference itself
  moves too much (``reference_check`` says which number); None = not measured. The limits are chosen, not measured: well below the 1.1 to 1.5 % and 2.2 to 2.8 degrees
  of the sessions of 12-28, above the 0.4 degrees of a steady model in the simulation of L-010. False does not say that the live map is right or wrong. The second batch
  call has only every second picture, so with a fast turning camera it is the harder one of the two: the check is on the strict side.
* ``repeat.rotation_deg``: the RMS ``are_deg`` is ruled by single frames (one camera of 30 turned by 163 degrees alone gives 29.8); median, p90, max and ``rows`` tell one flipped camera
  from a path that is off everywhere.

More than ``max_frames`` keyframes: an even sample for the batch (first and last included); the map comparison then reads batch -> live only.
"""

from __future__ import annotations

import time
from typing import Optional

import numpy as np

SCHEMA = "live-accuracy/0.1"
NOTE = "라이브와 배치(같은 모델, 같은 사진을 한 번에 계산)의 불일치다. 기준값과 비교한 정확도가 아니다. 둘이 같이 틀리면 드러나지 않는다."
MIN_FRAMES = 5
STABLE = {"ate_pct": 0.5, "ate_pct_of_scene": 5.0, "are_deg": 2.0}  # batch against itself, at most
FLIPPED_DEG = 30.0


def sample(ids: list, n: int) -> list:
    if len(ids) <= n:
        return list(ids)
    return [ids[i] for i in np.unique(np.linspace(0, len(ids) - 1, n).round().astype(int))]


def per_frame(a: dict, b: dict, scene: float) -> dict:
    """Two sets of poses of the same frames, camera by camera: angle after one common rotation (the median-based one: a few flipped cameras do not turn the others) and
    distance after one Sim3."""
    from recon.eval.metrics.pose import align, angles_deg, chordal_rotation

    ids = sorted(set(a) & set(b))
    A, B = np.stack([a[f] for f in ids]), np.stack([b[f] for f in ids])
    keep = np.ones(len(ids), bool)
    for _ in range(5):
        R = chordal_rotation(A[keep, :3, :3], B[keep, :3, :3])
        ang = angles_deg(np.einsum("nji,njk->nik", np.einsum("ij,njk->nik", R, A[:, :3, :3]), B[:, :3, :3]))
        keep = ang <= max(3.0 * float(np.median(ang)), 1e-3)
    d = np.linalg.norm(align(A, B, "sim3").apply_points(A[:, :3, 3]) - B[:, :3, 3], axis=1)
    pct = 100.0 * d / scene if scene else np.zeros(len(d))
    return {"rotation_deg": {"median": float(np.median(ang)), "p90": float(np.percentile(ang, 90)), "max": float(ang.max()), "n_over_30": int((ang > FLIPPED_DEG).sum())},
            "columns": ["frame_id", "rotation_deg", "centre_pct_scene"], "rows": [[int(f), round(float(x), 2), round(float(y), 2)] for f, x, y in zip(ids, ang, pct)]}


def reference_check(repeat: dict) -> tuple:
    """-> (True | False | None, details)."""
    if repeat.get("status") != "OK" or repeat.get("ate_pct") is None:
        return None, {"limits": STABLE, "over": None, "why": "not measured: " + str(repeat.get("why") or repeat.get("status"))}
    over = [k for k, v in STABLE.items() if repeat.get(k) is None or repeat[k] > v]
    return not over, {"limits": STABLE, "over": over, "why": "the batch does not agree with itself on these pictures" if over else "the batch agrees with itself"}


def compare(st, caller, max_frames: int = 60, limit_s: float = 0.0, keep: Optional[dict] = None) -> dict:
    """``limit_s``: whoever calls gives up after so many seconds; the second batch call only runs if it should be done by then (0 = no limit).
    ``st``: a finished ``LiveState``; ``caller``: its window caller (the model that is already loaded). Numbers only.
    ``keep`` (L-012): gets the batch call's poses and lattice under ``first``: ``live.final`` need not make that call again."""
    from live.disagree import where
    from live.evaluate import map_agreement, run_batch, trajectory_metrics

    t0 = time.perf_counter()
    out = {"schema": SCHEMA, "status": "OK", "note": NOTE, "reference": "batch = one call of the same model on the same frames (NOT ground truth)"}
    ids = sorted(st.glob_c2w) if st is not None else []
    if len(ids) < MIN_FRAMES:
        return {**out, "status": "SKIPPED", "reference_stable": None, "why": f"fewer than {MIN_FRAMES} keyframes in the map"}
    accel, caller.accel = caller.accel, ""  # as the batch of live.run: the plain wrapper
    n, tries = max_frames, []
    try:
        while True:
            use = sample(ids, n)
            b = run_batch(st, caller, use)
            status = b.windows[-1]["status"]
            tries.append({"n_frames": len(use), "status": status})
            if status != "OOM" or len(use) <= 10:
                break
            n = len(use) // 2  # out of memory: an even sample of half as many
    finally:
        caller.accel = accel
    out.update(n_keyframes=len(ids), n_batch=len(use), sampled=len(use) < len(ids), tries=tries, batch_timing_s=b.windows[-1].get("timing_s"))
    if keep is not None and status == "OK" and b.raw[-1]["grid"] is not None:
        keep["first"] = {"ids": list(use), "c2w": b.raw[-1]["c2w"], "grid": b.raw[-1]["grid"]}
        caller.frame_grid_max = 0  # the second call is only looked at for its poses
    if status != "OK":
        return {**out, "status": "FAILED", "why": f"batch call: {status}", "reference_stable": None, "seconds": time.perf_counter() - t0}
    m = trajectory_metrics({f: st.glob_c2w[f] for f in use}, b.glob_c2w)
    scene = float(b.scene_scale or 0.0)
    out["trajectory"] = None if m is None else {
        "ate_pct": m["ate_pct"], "are_deg": m["are_deg"], "n": m["n"], "ate_pct_of_scene": 100.0 * m["ate_sim3"] / scene if scene else None,
        "path_over_scene": m["path_length"] / scene if scene else None, "sim3_scale": m["sim3_scale"],
        "definition": "live -> batch by Sim3; RMS distance of the camera centres / length of the batch path x 100; rotations: RMS after one common rotation"}
    if m and scene and m["path_length"] < 0.1 * scene:
        out["warning"] = "카메라가 거의 움직이지 않아 경로 길이 %가 과장된다"
    mp = st.settings.map
    g = map_agreement(st, b, mp.conf_min, mp.min_views)
    f = (g or {}).get("filtered") or {}
    keys = ["batch_to_live_median_pct", "batch_to_live_p90_pct", "batch_within_2pct"] + ([] if out["sampled"] else ["live_to_batch_median_pct", "live_to_batch_p90_pct", "live_within_2pct"])
    out["map"] = None if not f else {**{k: f.get(k) for k in ["n_live", "n_batch", *keys]}, "unit": "% of the scene size (median camera-point distance)"}
    try:
        out["where"] = where(st, b)
    except Exception as exc:  # noqa: BLE001 - an extra: the numbers above stand without it
        out["where"] = {"error": type(exc).__name__}
    used, call = time.perf_counter() - t0, sum((b.windows[-1].get("timing_s") or {}).get(k) or 0.0 for k in ("wall",))
    half = use[::2]
    if len(half) >= MIN_FRAMES and (not limit_s or used + 1.5 * call < 0.7 * limit_s):  # half the frames take less than the first call
        caller.accel = ""
        try:
            r = run_batch(st, caller, half)
        finally:
            caller.accel = accel
        m2 = trajectory_metrics(r.glob_c2w, b.glob_c2w) if r.windows[-1]["status"] == "OK" else None
        lv = trajectory_metrics({f: st.glob_c2w[f] for f in half}, b.glob_c2w)
        out["repeat"] = {"status": r.windows[-1]["status"], "n": len(half), **({} if m2 is None or lv is None else {
            "ate_pct": m2["ate_pct"], "ate_pct_of_scene": 100.0 * m2["ate_sim3"] / scene if scene else None, "are_deg": m2["are_deg"], **per_frame(r.glob_c2w, b.glob_c2w, scene), "live_same_frames": {"ate_pct": lv["ate_pct"], "are_deg": lv["are_deg"]}}),
            "definition": "batch on every second frame against the batch on all of them, at the common frames; live_same_frames = the live run at these frames"}
    else:
        out["repeat"] = {"status": "SKIPPED", "why": "too few frames" if len(half) < MIN_FRAMES else "no time left"}
    out["reference_stable"], out["reference_check"] = reference_check(out["repeat"])
    out["seconds"] = time.perf_counter() - t0
    return out


def line(name: str, r: dict) -> str:
    """For the job log."""
    if r.get("status") != "OK":
        return f"{name} accuracy: {str(r.get('status')).lower()}({r.get('why')})"
    f = lambda v, d=2: "-" if v is None else f"{v:.{d}f}"  # noqa: E731
    t, m, w, rp = r.get("trajectory") or {}, r.get("map") or {}, r.get("where") or {}, r.get("repeat") or {}
    sp, sc = w.get("split") or {}, w.get("scale") or {}
    return (f"{name} accuracy: live_vs_batch ate={f(t.get('ate_pct'), 3)}%path are={f(t.get('are_deg'))}deg frames={r['n_batch']}/{r['n_keyframes']} "
            f"map_median={f(m.get('batch_to_live_median_pct'))}%scene map_p90={f(m.get('batch_to_live_p90_pct'))}% within_2%scene={f(m.get('batch_within_2pct'), 0)}% "
            f"path/scene={f(t.get('path_over_scene'))} batch_vs_itself={f(rp.get('ate_pct'), 3)}%/{f(rp.get('are_deg'))}deg without_joins={f((sp.get('without_joins') or {}).get('ate_pct'), 3)}%/{f((sp.get('without_joins') or {}).get('are_deg'))}deg "
            f"scale_drift_depth/path={f(sc.get('depth_drift_pct'), 1)}/{f(sc.get('path_drift_pct'), 1)}% "
            f"reference_stable={r.get('reference_stable')} batch_rotation_median/max={f((rp.get('rotation_deg') or {}).get('median'))}/{f((rp.get('rotation_deg') or {}).get('max'))}deg took={f(r.get('seconds'), 1)}s (disagreement of live and batch, NOT an error against ground truth)")
