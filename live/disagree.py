"""Where do the live result and the batch come apart (L-010)? Numbers only, from what the session has already computed; no model call.

The batch is the reference here. It is not the truth: see ``live.accuracy``.

* ``curve``: per keyframe of the batch: time, distance of the two camera centres (% of the path and % of the scene, after one Sim3), angle between the two cameras
  (after one common rotation), ratio of the two depth scales and of the local size of the two paths (1 = the same). One bad place shows as a step, an accumulating error as a slope or a bow.
* ``spans``: the same disagreement between cameras 1, 2, 5, 10, ... keyframes apart (rotation; translation in % of the scene). Flat = every camera is a bit
  off by itself; growing with the distance = it accumulates.
* ``split``: the live chain again from the stored window results, with the batch deciding a part of it. ``without_joins`` = every window laid on the batch
  by its own Sim3: what is left is inside the windows (the model on 10 frames against the model on all). ``batch_scale`` / ``batch_rotation`` = only the scale /
  only the rotation of every join from the batch. The one that comes closest to ``without_joins`` is the part that drifts. Needs a batch of (nearly) all keyframes.
* ``joins``: per window: residuals on the keyframes it shares with the map (rotation, centres, spread of the depth ratios) and the scale step.
* ``scale``: last quarter against the first quarter, %: of the depth ratios (the live joins are made on these) and of the path ratios.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from live.map import align_window
from recon.eval.metrics.pose import Alignment, align, angles_deg, chordal_rotation

SPANS = (1, 2, 5, 10, 20, 40)
MAX_JOINS = 150
MIN_SHARED = 3  # batch frames in a window, below that its own Sim3 means nothing


def _r(v, d: int = 3) -> Optional[float]:
    return None if v is None or not np.isfinite(v) else round(float(v), d)


def _pct(poses: dict, ref: dict) -> Optional[dict]:
    from live.evaluate import trajectory_metrics

    m = trajectory_metrics(poses, ref)
    return m and {"ate_pct": _r(m["ate_pct"]), "are_deg": _r(m["are_deg"])}


def joins(st) -> list:
    """Residuals of every window on the keyframes it shares with the map as it was then."""
    rows, glob, rng = [], {}, {}
    ok = [w for w in st.windows if w.get("status") == "OK"]
    for w, rec in zip(st.raw, ok):
        a, ids = w["align"], w["ids"]
        T = dict(zip(ids, a.apply_poses(np.stack([w["c2w"][f] for f in ids]))))
        sh = [f for f in ids if f in glob]
        if sh:
            A, B = np.stack([T[f] for f in sh]), np.stack([glob[f] for f in sh])
            ang = angles_deg(np.einsum("nji,njk->nik", A[:, :3, :3], B[:, :3, :3]))
            d = np.linalg.norm(A[:, :3, 3] - B[:, :3, 3], axis=1) / (st.scene_scale or 1.0)
            q = [rng[f] / (a.s * w["ranges"][f]) for f in sh if f in rng and w["ranges"].get(f)]
            base = np.ptp(B[:, :3, 3], axis=0)
            rows.append([rec["index"], int(max(w["new"], default=ids[-1])), len(sh), _r(np.sqrt((ang ** 2).mean())), _r(100 * np.sqrt((d ** 2).mean())),
                         _r(100 * np.std(np.log(q))) if len(q) > 1 else None, _r(100 * np.linalg.norm(base) / (st.scene_scale or 1.0), 2)])
        for f in w["new"]:
            glob[f] = T[f]
            if w["ranges"].get(f):
                rng[f] = a.s * w["ranges"][f]
    return rows


def spans(L: np.ndarray, B: np.ndarray, s: float, scene: float, step: float) -> list:
    """[[keyframes apart, rotation deg RMS, translation % of the scene RMS], ...]; ``step`` = keyframes from one batch frame to the next."""
    out = []
    for k in SPANS:
        j = max(1, int(round(k / step)))
        if j >= len(L) or (out and round(j * step) <= out[-1][0]):
            continue
        rel = lambda T: (np.einsum("nji,njk->nik", T[:-j, :3, :3], T[j:, :3, :3]), np.einsum("nji,nj->ni", T[:-j, :3, :3], T[j:, :3, 3] - T[:-j, :3, 3]))  # noqa: E731
        (Ra, ta), (Rb, tb) = rel(L), rel(B)
        ang = angles_deg(np.einsum("nji,njk->nik", Ra, Rb))
        out.append([int(round(j * step)), _r(np.sqrt((ang ** 2).mean())), _r(100 * np.sqrt(((s * ta - tb) ** 2).sum(1).mean()) / scene)])
    return out


def split(st, ref: dict, ref_range: dict) -> dict:
    """The joins are made as in the live run (``align_window``: rotation = mean over the cameras, scale from the depths): on a short baseline a Sim3 through the
    camera centres alone (``live.diagnose``) has no stable rotation."""
    n = [sum(f in ref for f in w["ids"]) for w in st.raw]
    if not n or np.median(n) < MIN_SHARED:
        return {"skipped": "the batch has too few frames of each window"}
    mode = st.settings.map.align if st.settings.map.align in ("pose", "auto") else "centres+depth"
    on_ref = [align_window(w["c2w"], ref, mode=mode, win_range=w["ranges"], glob_range=ref_range)[0] if k else None for w, k in zip(st.raw, n)]
    free = {}
    for w, a in zip(st.raw, on_ref):
        free.update({f: a.apply_poses(w["c2w"][f][None])[0] for f in w["new"] if a is not None and f in ref})
    out = {"live": _pct({f: st.glob_c2w[f] for f in ref if f in st.glob_c2w}, ref), "without_joins": _pct(free, ref)}
    for part in ("scale", "rotation"):
        out[f"batch_{part}"] = _pct(_chain(st, on_ref, mode, part), ref)
    return out


def _chain(st, on_ref: list, mode: str, part: str) -> dict:
    """The live chain with the scale or the rotation of every join taken from the batch."""
    glob, rng, first = {}, {}, None
    for w, b in zip(st.raw, on_ref):
        ids = w["ids"]
        if not glob:
            a, first = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False), b
        else:
            a, _ = align_window(w["c2w"], glob, mode=mode, win_range=w["ranges"], glob_range=rng)
            if first is not None and b is not None:
                s, R = (b.s / first.s, a.R) if part == "scale" else (a.s, first.R.T @ b.R)
                t = np.mean([glob[f][:3, 3] - s * R @ w["c2w"][f][:3, 3] for f in ids if f in glob], axis=0)
                a = Alignment(s, R, t, "batch " + part, False)
        T = a.apply_poses(np.stack([w["c2w"][f] for f in ids]))
        for f, x in zip(ids, T):
            if f not in glob:
                glob[f] = x
                if w["ranges"].get(f):
                    rng[f] = a.s * w["ranges"][f]
    return glob


def _path_ratio(L: np.ndarray, B: np.ndarray, s: float, k: int = 5) -> np.ndarray:
    """Local size of the camera path, live / batch, in a neighbourhood of 2 k + 1 cameras."""
    out = np.full(len(L), np.nan)
    size = lambda c: np.sqrt(((c - c.mean(0)) ** 2).sum())  # noqa: E731
    for i in range(len(L)):
        c = slice(max(0, i - k), i + k + 1)
        b = size(B[c, :3, 3])
        if b > 0:
            out[i] = s * size(L[c, :3, 3]) / b
    return out


def where(st, batch) -> Optional[dict]:
    ids = sorted(set(batch.glob_c2w) & set(st.glob_c2w))
    if len(ids) < 5:
        return None
    L, B = np.stack([st.glob_c2w[f] for f in ids]), np.stack([batch.glob_c2w[f] for f in ids])
    a = align(L, B, "sim3")
    path, scene = float(np.linalg.norm(np.diff(B[:, :3, 3], axis=0), axis=1).sum()) or 1.0, float(batch.scene_scale or 1.0)
    d = np.linalg.norm(a.apply_points(L[:, :3, 3]) - B[:, :3, 3], axis=1)
    R = chordal_rotation(L[:, :3, :3], B[:, :3, :3])
    ang = angles_deg(np.einsum("nji,njk->nik", np.einsum("ij,njk->nik", R, L[:, :3, :3]), B[:, :3, :3]))
    ratio = [st.frame_range[f] / batch.frame_range[f] if f in st.frame_range and batch.frame_range.get(f) else np.nan for f in ids]
    ratio = np.asarray(ratio) / (np.nanmedian(ratio) if np.isfinite(ratio).any() else 1.0)
    t = {p.frame_id: p.t for p in st.keyframes}
    order = {f: i for i, f in enumerate(sorted(st.glob_c2w))}
    step = float(np.median(np.diff([order[f] for f in ids])))
    q = max(2, len(ids) // 4)
    walk = _path_ratio(L, B, a.s)
    drift = lambda x: _r(100 * (np.nanmedian(x[-q:]) / np.nanmedian(x[:q]) - 1), 2) if np.isfinite(x[:q]).any() and np.isfinite(x[-q:]).any() else None  # noqa: E731
    j = joins(st)
    cut = j[:: max(1, -(-len(j) // MAX_JOINS))]
    return {"reference": "the batch, NOT the truth",
            "curve": {"columns": ["frame_id", "t_s", "centre_pct_path", "centre_pct_scene", "rotation_deg", "depth_scale_ratio", "path_scale_ratio"],
                      "rows": [[int(f), _r(t[f] - t[ids[0]], 2), _r(100 * x / path), _r(100 * x / scene), _r(g, 2), _r(r, 4), _r(p, 3)] for f, x, g, r, p in zip(ids, d, ang, ratio, walk)]},
            "spans": {"columns": ["keyframes_apart", "rotation_deg", "translation_pct_scene"], "rows": spans(L, B, a.s, scene, step)},
            "split": split(st, {f: batch.glob_c2w[f] for f in ids}, batch.frame_range),
            "scale": {"depth_drift_pct": drift(ratio), "path_drift_pct": drift(walk), "depth_sd_pct": _r(100 * np.nanstd(ratio), 2) if np.isfinite(ratio).any() else None},
            "joins": {"columns": ["window", "newest_frame", "n_shared", "rotation_deg", "centre_pct_scene", "depth_ratio_sd_pct", "baseline_pct_scene"], "n": len(j), "rows": cut}}
