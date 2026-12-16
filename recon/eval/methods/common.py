"""Shared conversion from per-view point maps to a MethodOutput (point -> Gaussian rule, p0_eval 4.4)."""

from __future__ import annotations

import os
from typing import Optional, Sequence

import numpy as np

from contracts import conventions as cv
from recon.eval.gaussians import points_to_gaussians
from recon.eval.methods.base import MethodOutput, Prepped


def to_numpy(x):
    try:
        import torch

        if isinstance(x, torch.Tensor):
            return x.detach().float().cpu().numpy()
    except Exception:
        pass
    return np.asarray(x)


def k_from_matrix(K) -> dict:
    K = np.asarray(K, float)
    return {"fx": float(K[0, 0]), "fy": float(K[1, 1]), "cx": float(K[0, 2]), "cy": float(K[1, 2])}


def opencv_c2w_list_to_gl(c2w_cv: np.ndarray) -> np.ndarray:
    """(N,4,4) OpenCV-camera camera-to-world -> canonical (contracts.conventions)."""
    return np.stack([cv.cv_c2w_to_gl_c2w(np.asarray(T, float)) for T in c2w_cv])


def opencv_w2c_list_to_gl(w2c_cv: np.ndarray) -> np.ndarray:
    """(N,3,4) or (N,4,4) OpenCV world-to-camera -> canonical camera-to-world."""
    out = []
    for E in np.asarray(w2c_cv, float):
        M = np.eye(4)
        M[: E.shape[0], :4] = E[:, :4] if E.shape[0] == 3 else E
        out.append(cv.cv_c2w_to_gl_c2w(np.linalg.inv(M)))
    return np.stack(out)


def p2g_rules() -> tuple[str, Optional[str]]:
    """(scored rule, diagnostic alt rule or None). Env: PW_P2G_RULE (default v1 = frozen), PW_P2G_ALT (default v2, 'none' = off)."""
    from recon.eval.gaussians import P2G_RULES

    rule = os.environ.get("PW_P2G_RULE", "v1").strip() or "v1"
    alt = os.environ.get("PW_P2G_ALT", "v2").strip() or "none"
    if rule not in P2G_RULES or (alt != "none" and alt not in P2G_RULES):
        raise ValueError(f"PW_P2G_RULE={rule!r} / PW_P2G_ALT={alt!r}: use one of {P2G_RULES} (alt may be 'none')")
    return rule, (None if alt in ("none", rule) else alt)


def pointmap_consistency(p: Prepped, world_pts: np.ndarray, c2w_gl: np.ndarray, k_model: dict, mask: np.ndarray,
                         max_n: int = 20000) -> dict:
    """T-016 diagnostic: do the wrapper's points, pose and full-frame intrinsics agree?

    * reprojection: each kept model pixel's 3D point, projected with the pose and ``p.to_full(k_model)``, should land on
      that pixel's centre mapped to full-frame pixels; error in full-frame px.
    * implied focal: least-squares focal of the camera-frame points against the model pixel grid with the reported
      principal point, divided by the reported focal (1.0 = consistent; 1.3-1.6 would render 1.3-1.6x zoomed).
    """
    from recon.eval.gaussians import world_to_camera_cv

    vv, uu = np.nonzero(mask)
    if len(vv) == 0:
        return {"n": 0}
    step = max(1, len(vv) // max_n)
    vv, uu = vv[::step], uu[::step]
    pc = world_to_camera_cv(c2w_gl, world_pts[vv, uu])
    ok = pc[:, 2] > 1e-9
    if not ok.any():
        return {"n": 0, "note": "no point in front of its own camera"}
    pc, vv, uu = pc[ok], vv[ok], uu[ok]
    kf = p.to_full(k_model)
    xu, yv = pc[:, 0] / pc[:, 2], pc[:, 1] / pc[:, 2]
    u_src = (uu + 0.5 + p.crop_x0) / p.sx
    v_src = (vv + 0.5 + p.crop_y0) / p.sy
    err = np.hypot(kf["fx"] * xu + kf["cx"] - u_src, kf["fy"] * yv + kf["cy"] - v_src)
    bu, bv = uu + 0.5 - k_model["cx"], vv + 0.5 - k_model["cy"]
    fx_fit = float((xu * bu).sum() / max((xu * xu).sum(), 1e-12))
    fy_fit = float((yv * bv).sum() / max((yv * yv).sum(), 1e-12))
    return {"n": int(len(err)), "reproj_px_full_median": float(np.median(err)), "reproj_px_full_p90": float(np.percentile(err, 90)),
            "fx_implied_ratio": fx_fit / k_model["fx"], "fy_implied_ratio": fy_fit / k_model["fy"]}


def wrapper_diagnostics(prepped: Sequence[Prepped], world_pts, c2w_gl, k_model, mask) -> dict:
    """Resolutions, intrinsics and point-map consistency (T-016) for status/extra/result JSON."""
    p0 = prepped[0]
    h, w = mask.shape[1:3]
    per = [pointmap_consistency(p, world_pts[i], c2w_gl[i], k_model[i], mask[i]) for i, p in enumerate(prepped)]
    good = [x for x in per if x.get("n")]

    def agg(key, fn):
        v = [x[key] for x in good]
        return float(fn(v)) if v else None

    fw, fh = p0.full_size
    return {
        "input_full_wh": [int(fw), int(fh)],
        "model_wh": [int(w), int(h)],
        "resize_sx_sy": [float(p0.sx), float(p0.sy)],
        "crop_x0_y0": [float(p0.crop_x0), float(p0.crop_y0)],
        "aspect_full": float(fw) / float(fh) if fh else None,
        "aspect_model": float(w) / float(h),
        "k_model_first": {k: float(v) for k, v in k_model[0].items()},
        "k_full_first": p0.to_full(k_model[0]),
        "fx_full_range": [float(min(p.to_full(k)["fx"] for p, k in zip(prepped, k_model))),
                          float(max(p.to_full(k)["fx"] for p, k in zip(prepped, k_model)))],
        "mask_kept_frac": float(np.mean(mask)),
        "reproj_px_full_median": agg("reproj_px_full_median", np.median),
        "reproj_px_full_p90_max": agg("reproj_px_full_p90", np.max),
        "fx_implied_ratio_median": agg("fx_implied_ratio", np.median),
        "fy_implied_ratio_median": agg("fy_implied_ratio", np.median),
        "fx_implied_ratio_range": [agg("fx_implied_ratio", np.min), agg("fx_implied_ratio", np.max)],
    }


def output_from_pointmaps(
    prepped: Sequence[Prepped],
    world_pts: np.ndarray,  # (N,H,W,3) in the model world
    c2w_gl: np.ndarray,  # (N,4,4) canonical
    k_model: Sequence[dict],  # intrinsics at model resolution
    mask: np.ndarray,  # (N,H,W) bool, after the model's default confidence rule
    extra: Optional[dict] = None,
) -> MethodOutput:
    pts, cols, depth, focal, dist = [], [], [], [], []
    for i, p in enumerate(prepped):
        m = mask[i]
        P = world_pts[i][m]
        C = p.array[m] if p.array.shape[:2] == m.shape else np.zeros((len(P), 3))
        T = cv.gl_c2w_to_cv_c2w(c2w_gl[i])
        pc = (np.linalg.inv(T)[:3, :3] @ P.T).T + np.linalg.inv(T)[:3, 3]
        pts.append(P)
        cols.append(C)
        depth.append(pc[:, 2])
        focal.append(np.full(len(P), 0.5 * (k_model[i]["fx"] + k_model[i]["fy"])))
        dist.append(np.linalg.norm(P - c2w_gl[i][:3, 3], axis=1))
    P = np.concatenate(pts)
    keep = np.concatenate(depth) > 0
    args = (P[keep], np.concatenate(cols)[keep], np.concatenate(depth)[keep], np.concatenate(focal)[keep], np.concatenate(dist)[keep])
    rule, alt = p2g_rules()
    g, info = points_to_gaussians(*args, rule=rule)
    ex = dict(extra or {})
    ex["point_to_gaussian"] = info
    out = MethodOutput([p.frame_id for p in prepped], c2w_gl, [p.to_full(k) for p, k in zip(prepped, k_model)], g, ex)

    def later(o: MethodOutput) -> None:  # outside the timed stages (worker: save() after the repeats)
        diag = o.extra.setdefault("diagnostics", {})
        diag["wrapper"] = wrapper_diagnostics(prepped, world_pts, c2w_gl, k_model, mask)
        if alt:
            ga, ainfo = points_to_gaussians(*args, rule=alt)
            o.alt_gaussians[alt] = ga
            diag["point_to_gaussian_alt"] = ainfo

    out.deferred.append(later)
    return out


def confidence_mask(conf: np.ndarray, percentile: Optional[float] = None, threshold: Optional[float] = None) -> np.ndarray:
    conf = np.asarray(conf, float)
    if threshold is not None:
        return conf >= threshold
    if percentile is not None:
        return conf >= np.percentile(conf, percentile)
    return np.ones(conf.shape, bool)
