"""Shared conversion from per-view point maps to a MethodOutput (point -> Gaussian rule, p0_eval 4.4)."""

from __future__ import annotations

import os
from typing import Optional, Sequence

import numpy as np

from contracts import conventions as cv
from recon.eval.gaussians import Gaussians, points_to_gaussians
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


DIAG_OWN_POINTS_MAX = 60000  # own-frame points kept per check frame for the run_all point render (T-016b; npz, never uploaded)
DIAG_PAIRS_MAX = 12


def check_indices(n: int) -> list[int]:
    """Positions of the input-view check frames (same choice as run_all.sanity_and_diagnostics: first, middle, last)."""
    return sorted({0, n // 2, n - 1}) if n else []


def cross_view_consistency(world_pts, c2w_gl, k_model, mask, f: int, max_pairs: int = DIAG_PAIRS_MAX, max_n: int = 20000) -> dict:
    """T-016b: do OTHER frames' points agree with frame f's own depth? Frame g's kept points are projected into f
    (model pixels, f's pose and K) and compared with f's own depth at the pixel they land on.

    rel = (z_g - z_f) / z_f.  A consistent multi-view model has |rel| of a few 0.1 %; points with rel < -5 % sit clearly in
    front of f's surface and occlude it when all frames are splatted together (ghost layers / floaters), which lowers the
    input-view PSNR although every frame is self-consistent (wrapper_reproj_px ~ 0)."""
    from recon.eval.gaussians import world_to_camera_cv

    n = len(world_pts)
    h, w = mask.shape[1:3]
    pf = world_to_camera_cv(c2w_gl[f], world_pts[f].reshape(-1, 3)).reshape(h, w, 3)
    zf = np.where(mask[f] & (pf[..., 2] > 0), pf[..., 2], np.nan)
    others = [g for g in range(n) if g != f]
    if len(others) > max_pairs:
        others = [others[int(round(i))] for i in np.linspace(0, len(others) - 1, max_pairs)]
    k = k_model[f]
    rels, per = [], []
    for g in others:
        vv, uu = np.nonzero(mask[g])
        if not len(vv):
            continue
        step = max(1, len(vv) // max_n)
        pc = world_to_camera_cv(c2w_gl[f], world_pts[g][vv[::step], uu[::step]])
        ok = pc[:, 2] > 1e-9
        pc = pc[ok]
        u = np.floor(k["fx"] * pc[:, 0] / pc[:, 2] + k["cx"]).astype(np.int64)
        v = np.floor(k["fy"] * pc[:, 1] / pc[:, 2] + k["cy"]).astype(np.int64)
        ins = (u >= 0) & (u < w) & (v >= 0) & (v < h)
        if not ins.any():
            continue
        z0 = zf[v[ins], u[ins]]
        good = np.isfinite(z0)
        if not good.any():
            continue
        r = (pc[ins, 2][good] - z0[good]) / z0[good]
        rels.append(r)
        per.append({"g": int(g), "n": int(len(r)), "abs_rel_median": float(np.median(np.abs(r))), "front_5pct": float(np.mean(r < -0.05))})
    if not rels:
        return {"frame_pos": int(f), "n_pairs": 0}
    r = np.concatenate(rels)
    a = np.abs(r)
    return {"frame_pos": int(f), "n_pairs": len(per), "n": int(len(r)), "abs_rel_median": float(np.median(a)),
            "abs_rel_p90": float(np.percentile(a, 90)), "front_2pct": float(np.mean(r < -0.02)), "front_5pct": float(np.mean(r < -0.05)),
            "behind_5pct": float(np.mean(r > 0.05)), "pairs": per}


def _zbuffer(flat: np.ndarray, z: np.ndarray, col: np.ndarray, n_pix: int) -> tuple[np.ndarray, np.ndarray]:
    order = np.lexsort((z, flat))
    flat, col = flat[order], col[order]
    first = np.r_[True, flat[1:] != flat[:-1]] if len(flat) else np.zeros(0, bool)
    img = np.zeros((n_pix, 3), np.float32)
    hit = np.zeros(n_pix, bool)
    img[flat[first]] = col[first]
    hit[flat[first]] = True
    return img, hit


def multiview_point_render(prepped, world_pts, c2w_gl, k_model, mask, f: int) -> dict:
    """T-016b (E): frame f seen through ALL frames' raw points (before the point -> Gaussian merge), plain z-buffer at model
    resolution, compared with the model's own input image of f. Own points alone reproduce the image (identity up to the
    mask); if other frames put points in front of f's surface (multi-view inconsistent depth), the nearest-wins picture
    degrades although every frame is self-consistent. No GT, no gsplat, no voxel merge."""
    from recon.eval.gaussians import world_to_camera_cv
    from recon.eval.metrics import appearance as ap

    h, w = mask.shape[1:3]
    k = k_model[f]
    flats, zs, cols, own_flat = [], [], [], None
    for g in range(len(world_pts)):
        m = mask[g]
        P = world_pts[g][m]
        C = prepped[g].array[m] if prepped[g].array.shape[:2] == m.shape else np.zeros((len(P), 3), np.float32)
        pc = world_to_camera_cv(c2w_gl[f], P)
        ok = pc[:, 2] > 1e-9
        pc, C = pc[ok], C[ok]
        u = np.floor(k["fx"] * pc[:, 0] / pc[:, 2] + k["cx"]).astype(np.int64)
        v = np.floor(k["fy"] * pc[:, 1] / pc[:, 2] + k["cy"]).astype(np.int64)
        ins = (u >= 0) & (u < w) & (v >= 0) & (v < h)
        flats.append(v[ins] * w + u[ins])
        zs.append(pc[ins, 2].astype(np.float32))
        cols.append(np.asarray(C[ins], np.float32))
        if g == f:
            own_flat = (flats[-1], zs[-1], cols[-1])
    ref = np.asarray(prepped[f].array, np.float64)
    img_o, hit_o = _zbuffer(*own_flat, h * w)
    img_a, hit_a = _zbuffer(np.concatenate(flats), np.concatenate(zs), np.concatenate(cols), h * w)
    img_o, hit_o, img_a, hit_a = img_o.reshape(h, w, 3), hit_o.reshape(h, w), img_a.reshape(h, w, 3), hit_a.reshape(h, w)
    both = hit_o & hit_a
    out = {"frame_id": int(prepped[f].frame_id), "model_wh": [int(w), int(h)],
           "own_psnr_db": ap.psnr(img_o, ref, mask=hit_o) if hit_o.any() else None,
           "all_psnr_db": ap.psnr(img_a, ref, mask=both) if both.any() else None,
           "own_hit_pct": float(100 * hit_o.mean()), "all_hit_pct": float(100 * hit_a.mean())}
    return out, (np.clip(img_a, 0, 1) * 255).round().astype(np.uint8)


def image_preview(arr) -> np.ndarray:
    """Any HxWx3 / 3xHxW / 1x3xHxW array (0-1, 0-255 or normalised) -> uint8 HxWx3, per-image min-max stretch.
    Geometry (crop / pad / rotation) is what this is for; colours of a normalised tensor are only approximate."""
    a = np.asarray(to_numpy(arr), np.float64)
    while a.ndim > 3:
        a = a[0]
    if a.ndim == 3 and a.shape[0] in (1, 3) and a.shape[-1] not in (1, 3):
        a = np.transpose(a, (1, 2, 0))
    if a.ndim == 2:
        a = a[..., None]
    if a.shape[-1] == 1:
        a = np.repeat(a, 3, -1)
    lo, hi = np.nanmin(a), np.nanmax(a)
    if 0.0 <= lo and hi <= 1.0 + 1e-6:
        a = a
    elif 0.0 <= lo and hi <= 255.0 + 1e-6 and hi > 1.0:
        a = a / 255.0
    else:
        a = (a - lo) / max(hi - lo, 1e-12)
    return (np.clip(a, 0, 1) * 255).round().astype(np.uint8)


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
    model_input=None,  # T-016b: the tensor/array that actually went into the model for the FIRST frame (preview only)
    conf: Optional[np.ndarray] = None,  # L-003: (N,H,W) model confidence, only stored with the pixel-lattice points
) -> MethodOutput:
    if wrapper_output() == "frame_points":
        # L-002 (live resident worker): per-frame points only, inside the timed postprocess; no point -> Gaussian rule and
        # no diagnostics (both are per-call costs the live map does not use). Default "full" is unchanged.
        fp_max = frame_points_max()
        if fp_max <= 0:
            raise ValueError("PW_WRAPPER_OUTPUT=frame_points needs PW_FRAME_POINTS_MAX > 0")
        z3 = np.zeros((0, 3))
        g = Gaussians(z3, z3.copy(), np.zeros((0, 4)), np.zeros(0), z3.copy())
        ex = dict(extra or {})
        ex["point_to_gaussian"] = {"skipped": "PW_WRAPPER_OUTPUT=frame_points (live)"}
        out = MethodOutput([p.frame_id for p in prepped], c2w_gl, [p.to_full(k) for p, k in zip(prepped, k_model)], g, ex)
        out.frame_points = thinned_frame_points(prepped, world_pts, c2w_gl, k_model, mask, fp_max)
        out.frame_points.update(frame_grid(world_pts, mask, conf, [int(q.frame_id) for q in prepped], frame_grid_max()))
        return out
    pts, cols, depth, focal, dist, fidx = [], [], [], [], [], []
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
        fidx.append(np.full(len(P), i, np.int32))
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
        chk = check_indices(len(prepped))
        diag["cross_view"] = [cross_view_consistency(world_pts, c2w_gl, k_model, mask, f) for f in chk]
        diag["multiview_render"] = []
        for f in chk:
            info, pic = multiview_point_render(prepped, world_pts, c2w_gl, k_model, mask, f)
            diag["multiview_render"].append(info)
            o.diag_images[f"allframes_points_{info['frame_id']:06d}"] = pic
        diag["frames"] = {"gaussians": "method_world", "cameras": "method_world",
                          "note": "wrapper output: Gaussians and input cameras in the same (model) world; run_all renders there, Sim3 only for pose metrics"}
        o.extra.setdefault("frames", diag["frames"])
        fid0 = prepped[0].frame_id
        o.diag_images[f"model_input_{fid0:06d}"] = image_preview(prepped[0].array if model_input is None else model_input)
        diag["model_input"] = {"frame_id": int(fid0), "source": "prepped array" if model_input is None else "model tensor",
                               "shape": list(np.shape(to_numpy(prepped[0].array if model_input is None else model_input)))}
        for f in chk:
            m = mask[f]
            P = world_pts[f][m]
            C = prepped[f].array[m] if prepped[f].array.shape[:2] == m.shape else np.zeros((len(P), 3))
            step = max(1, len(P) // DIAG_OWN_POINTS_MAX)
            o.diag_points[int(prepped[f].frame_id)] = (P[::step].astype(np.float32), (np.clip(C[::step], 0, 1) * 255).round().astype(np.uint8))
        fp_max = frame_points_max()
        if fp_max > 0:
            o.frame_points = frame_points(args, np.concatenate(fidx)[keep], [int(q.frame_id) for q in prepped], fp_max)
            o.frame_points.update(frame_grid(world_pts, mask, conf, [int(q.frame_id) for q in prepped], frame_grid_max()))
            diag["frame_points"] = {"n": int(len(o.frame_points["points"])), "max": fp_max,
                                    "note": "T-017: per-frame points before the voxel merge (X-REF lowop init), not scored"}
        if alt:
            ga, ainfo = points_to_gaussians(*args, rule=alt)
            o.alt_gaussians[alt] = ga
            diag["point_to_gaussian_alt"] = ainfo

    out.deferred.append(later)
    return out


def wrapper_output() -> str:
    """L-002: PW_WRAPPER_OUTPUT = full (default: Gaussians + diagnostics + optional frame points) | frame_points (live)."""
    v = os.environ.get("PW_WRAPPER_OUTPUT", "full").strip() or "full"
    if v not in ("full", "frame_points"):
        raise ValueError(f"PW_WRAPPER_OUTPUT must be full or frame_points, got {v!r}")
    return v


def frame_points_max() -> int:
    """T-017: PW_FRAME_POINTS_MAX (default 0 = off) = most per-frame points kept in frame_points.npz over all frames."""
    v = os.environ.get("PW_FRAME_POINTS_MAX", "0").strip() or "0"
    if not v.isdigit():
        raise ValueError(f"PW_FRAME_POINTS_MAX must be a whole number, got {v!r}")
    return int(v)


def frame_grid_max() -> int:
    """L-003: PW_FRAME_GRID_MAX (default 0 = off) = most pixel-lattice points per frame added to frame_points.npz."""
    v = os.environ.get("PW_FRAME_GRID_MAX", "0").strip() or "0"
    if not v.isdigit():
        raise ValueError(f"PW_FRAME_GRID_MAX must be a whole number, got {v!r}")
    return int(v)


def frame_grid(world_pts: np.ndarray, mask: np.ndarray, conf: Optional[np.ndarray], frame_ids: Sequence[int], max_per_frame: int) -> dict:
    """L-003: the masked points on a FIXED pixel lattice of every frame, with the pixel index. Two calls at the same input
    resolution use the same lattice, so points of a shared frame correspond by (frame, pixel) without any matching
    (``frame_points`` keeps every k-th *valid* point, whose pixels differ from call to call). {} when off."""
    if max_per_frame <= 0:
        return {}
    n, h, w = mask.shape[:3]
    g = max(1, int(np.ceil(np.sqrt(h * w / max_per_frame))))
    vv, uu = [a.reshape(-1) for a in np.meshgrid(np.arange(g // 2, h, g), np.arange(g // 2, w, g), indexing="ij")]
    m = mask[:, vv, uu].astype(bool) & np.isfinite(world_pts[:, vv, uu]).all(-1)
    fi, li = np.nonzero(m)
    c = np.ones(len(fi)) if conf is None else np.asarray(conf)[fi, vv[li], uu[li]]
    return {"grid_points": world_pts[fi, vv[li], uu[li]].astype(np.float32), "grid_frame": np.asarray(frame_ids, np.int64)[fi],
            "grid_pix": (vv[li] * w + uu[li]).astype(np.int64), "grid_conf": c.astype(np.float32), "grid_hw": np.array([h, w])}


def frame_points(args, frame_index: np.ndarray, frame_ids: Sequence[int], max_total: int) -> dict:
    """Per-frame points (confidence-filtered, in front of the camera) with their pixel footprint radius depth/focal,
    no voxel merge. Each frame keeps every k-th point with one k for all frames (deterministic) so the total stays
    <= max_total. ``args`` = (points, colours [0,1], depth, focal, cam_dist) as handed to points_to_gaussians."""
    P, C, D, Fo, _ = args
    n = len(P)
    k = max(1, int(np.ceil(n / max(int(max_total), 1))))
    sel = np.zeros(n, bool)
    for f in np.unique(frame_index):
        idx = np.flatnonzero(frame_index == f)
        sel[idx[::k]] = True
    return {"points": P[sel].astype(np.float32), "colors": (np.clip(C[sel], 0, 1) * 255).round().astype(np.uint8),
            "radius": (D[sel] / Fo[sel]).astype(np.float32), "frame": np.asarray(frame_ids, np.int64)[frame_index[sel]],
            "stride": np.array([k])}


def thinned_frame_points(prepped: Sequence[Prepped], world_pts: np.ndarray, c2w_gl: np.ndarray, k_model: Sequence[dict], mask: np.ndarray, max_total: int) -> dict:
    """L-009: what ``frame_points`` gives for the same frames, without first building colour, focal length and distance of every valid
    pixel (2 million in a window of 10) to keep one in about 18 of them. Same points, colours, frames and stride; ``radius`` within the
    last digit of float32."""
    keep, deps = [], []
    for i in range(len(prepped)):
        a, b, c, d = np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w_gl[i]))[2]
        X = np.asarray(world_pts[i]).reshape(-1, 3)
        z = sum(np.multiply(X[:, j], v, dtype=np.float64) for j, v in enumerate((a, b, c))) + d
        idx = np.flatnonzero(mask[i].reshape(-1) & (z > 0))
        keep.append(idx)
        deps.append(z)
    k = max(1, int(np.ceil(sum(map(len, keep)) / max(int(max_total), 1))))
    pts, cols, rad, fr = [], [], [], []
    for i, p in enumerate(prepped):
        s = keep[i][::k]
        pts.append(np.asarray(world_pts[i]).reshape(-1, 3)[s].astype(np.float32))
        c = p.array.reshape(-1, 3)[s] if p.array.shape[:2] == mask[i].shape else np.zeros((len(s), 3))
        cols.append((np.clip(c, 0, 1) * 255).round().astype(np.uint8))
        rad.append((deps[i][s] / (0.5 * (k_model[i]["fx"] + k_model[i]["fy"]))).astype(np.float32))
        fr.append(np.full(len(s), int(p.frame_id), np.int64))
    return {"points": np.concatenate(pts), "colors": np.concatenate(cols), "radius": np.concatenate(rad), "frame": np.concatenate(fr), "stride": np.array([k])}


def confidence_mask(conf: np.ndarray, percentile: Optional[float] = None, threshold: Optional[float] = None) -> np.ndarray:
    conf = np.asarray(conf, float)
    if threshold is not None:
        return conf >= threshold
    if percentile is not None:
        return conf >= np.percentile(conf, percentile)
    return np.ones(conf.shape, bool)
