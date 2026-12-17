"""T-018: held-out pose diagnostics - does the held-out appearance score measure quality or camera placement?

The primary score (p0_eval 5.4-1) places the held-out camera at the midpoint of the method's own neighbouring input
poses (k-1, k+1). On a sparse trajectory (DL3DV: 60 of 367 frames, neighbours ~3.3 s apart) the true held-out pose is
not near that midpoint, and the score then measures the placement error. Nothing here changes the primary score:
every value below is a diagnostic column (``appearance.heldout_pose_diag``), enabled with ``--heldout-pose``.

Held-out pose variants (same Gaussians, same intrinsics = mean of the neighbours' as reported by the method):

* ``interp``   - the primary pose (SLERP / linear midpoint of k-1, k+1 in the method's world). Always computed.
* ``ref_sim3`` - the reference pose of frame k (S path: reference SfM, A path: device pose) moved into the method world
                 by the INVERSE of the pose-metric Sim3. That Sim3 is fitted on the input frames only (the same
                 alignment as ATE, p0_eval 5.3), so no held-out information enters the transform; the same rule is
                 used for every method. = p0_eval 5.4-4(c) "SA8". Property: the method's pose error at frame k no
                 longer reaches the appearance score (apart from what the input-frame Sim3 leaves).
* ``ttpo``     - the current TTPO definition (heldout.ttpo, 300 Adam steps, 0.8 L1 + 0.2 (1-SSIM)) started from the
                 interp pose, fitted on the full held-out frame = SA1a, LEAKY (scores pixels it was fitted on).
                 gsplat + CUDA only.

Per held-out frame:

(a) pose difference interp vs ref_sim3 in the method world: rotation (deg), translation in % of the scene size
    (median distance from the interp camera to the Gaussian means, the TTPO rule), and the expected on-screen shift
    (median image displacement of the Gaussian means visible from ref_sim3, at the evaluation resolution).
    Also the reference trajectory's OWN interpolation error (reference pose of k vs the midpoint of the reference
    poses of k-1, k+1): independent of the method, it says how far the midpoint rule is off on this trajectory.
(b) PSNR / SSIM / LPIPS of the same Gaussians rendered from each variant.
(c) 2D registration bound: the render shifted (+-16 px) and scaled (0.96-1.04) to best match the ground truth, scored
    on the central crop (16 px margin). A large gain over the unshifted crop = the image content is right and the
    placement is wrong. Translation parallax cannot be undone by a 2D shift, so this is a partial bound. It looks at the
    ground truth to choose the shift: diagnostic only, never a score.
(d) pictures: ground truth | interp | ref_sim3 | ttpo for 3 held-out frames (diag/heldout_pose_<id>.jpg).
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageDraw
from scipy.spatial.transform import Rotation

from recon.eval import heldout

HELDOUT_POSE_MODES = ("interp", "ref_sim3", "ttpo")
REG2D = {"max_shift_px": 16, "coarse_step_px": 2, "scales": (0.96, 0.98, 1.0, 1.02, 1.04), "margin_px": 16,
         "score": "PSNR on the central crop (margin removed) after the best integer shift and scale about the image centre",
         "note": "chooses the shift with the ground truth: diagnostic upper bound, never a score; parallax is not undone"}
SHIFT_SAMPLE = 20000
FIG_FRAMES = 3
FIG_PANEL_W = 320
HELDOUT_POSE_PARAMS = {
    "modes": HELDOUT_POSE_MODES,
    "primary": "not set here: the scored placement is appearance.heldout_pose_primary (T-019 default ref_sim3); this block "
               "re-renders every variant for comparison and never changes the scored values",
    "ref_sim3": "reference pose of k through the inverse of the pose-metric Sim3 (estimate -> reference, Umeyama on INPUT "
                "camera centres only); intrinsics as interp; = p0_eval 5.4-4(c) SA8",
    "ttpo": "heldout.ttpo from the interp pose on the full frame (SA1a, leaky)", "reg2d": REG2D,
    "scene_size": "median distance from the interp camera to the Gaussian means (TTPO rule)",
}


def parse_modes(s: Optional[str]) -> list[str]:
    """'interp' | 'ref_sim3' | 'ttpo' | comma list | 'all' -> ordered list that always starts with interp."""
    if s is None or not str(s).strip():
        return ["interp"]
    items = [x.strip() for x in str(s).split(",") if x.strip()]
    if items == ["all"]:
        items = list(HELDOUT_POSE_MODES)
    bad = [x for x in items if x not in HELDOUT_POSE_MODES]
    if bad:
        raise ValueError(f"--heldout-pose: unknown {bad} (allowed {HELDOUT_POSE_MODES} or all)")
    return ["interp"] + [m for m in HELDOUT_POSE_MODES[1:] if m in items]


# ------------------------------------------------------------------ poses
def ref_pose_in_model(T_ref: np.ndarray, align: dict) -> np.ndarray:
    """Reference c2w -> method world with the inverse of ref ~ s R est + t (pose_metrics 'alignment')."""
    s, R, t = float(align["scale"]), np.asarray(align["R"], float), np.asarray(align["t"], float)
    T = np.eye(4)
    T[:3, :3] = R.T @ np.asarray(T_ref, float)[:3, :3]
    T[:3, 3] = R.T @ (np.asarray(T_ref, float)[:3, 3] - t) / s
    return T


def rot_deg(Ra: np.ndarray, Rb: np.ndarray) -> float:
    return float(np.degrees(Rotation.from_matrix(np.asarray(Ra)[:3, :3].T @ np.asarray(Rb)[:3, :3]).magnitude()))


def pose_delta(Ta: np.ndarray, Tb: np.ndarray) -> tuple[float, float]:
    """(rotation deg, translation distance) between two c2w."""
    return rot_deg(Ta, Tb), float(np.linalg.norm(np.asarray(Ta)[:3, 3] - np.asarray(Tb)[:3, 3]))


def project(points: np.ndarray, c2w_gl: np.ndarray, k: dict) -> tuple[np.ndarray, np.ndarray]:
    """(uv (n,2), z (n,)) with OpenCV camera axes, like the renderers."""
    from recon.eval.render import viewmat_cv

    V = viewmat_cv(c2w_gl)
    pc = (V[:3, :3] @ np.asarray(points, float).T).T + V[:3, 3]
    z = pc[:, 2]
    zs = np.where(np.abs(z) < 1e-9, 1e-9, z)
    return np.stack([k["fx"] * pc[:, 0] / zs + k["cx"], k["fy"] * pc[:, 1] / zs + k["cy"]], 1), z


def projected_shift_px(points: np.ndarray, T_from: np.ndarray, T_to: np.ndarray, k: dict, w: int, h: int,
                       max_n: int = SHIFT_SAMPLE, seed: int = 0) -> Optional[float]:
    """Median image displacement of the points visible (in front, inside the image) from ``T_to``."""
    P = np.asarray(points, float)
    if len(P) > max_n:
        P = P[np.random.default_rng(seed).choice(len(P), max_n, replace=False)]
    uv_t, z_t = project(P, T_to, k)
    uv_f, z_f = project(P, T_from, k)
    ok = (z_t > 1e-6) & (z_f > 1e-6) & (uv_t[:, 0] >= 0) & (uv_t[:, 0] < w) & (uv_t[:, 1] >= 0) & (uv_t[:, 1] < h)
    if ok.sum() < 10:
        return None
    return float(np.median(np.linalg.norm(uv_t[ok] - uv_f[ok], axis=1)))


def trajectory_interp_error(ref_poses: dict, h: int, fa: int, fb: int) -> Optional[dict]:
    """Reference pose of h vs the midpoint of the reference poses of its neighbours (method-independent)."""
    if not all(f in ref_poses for f in (h, fa, fb)):
        return None
    Tm = heldout.interpolate_pose(ref_poses[fa], ref_poses[fb], 0.5)
    r, d = pose_delta(Tm, ref_poses[h])
    base = float(np.linalg.norm(ref_poses[fb][:3, 3] - ref_poses[fa][:3, 3]))
    return {"rot_deg": r, "trans_rel_baseline": d / base if base > 0 else None,
            "neighbour_rot_deg": rot_deg(ref_poses[fa], ref_poses[fb])}


# ------------------------------------------------------------------ 2D registration bound
def _zoom(img: np.ndarray, s: float) -> np.ndarray:
    if abs(s - 1.0) < 1e-9:
        return img
    from scipy.ndimage import map_coordinates

    H, W = img.shape[:2]
    yy, xx = np.mgrid[0:H, 0:W].astype(float)
    cy, cx = (H - 1) / 2.0, (W - 1) / 2.0
    src = [cy + (yy - cy) / s, cx + (xx - cx) / s]
    return np.stack([map_coordinates(img[..., c], src, order=1, mode="nearest") for c in range(img.shape[2])], -1)


def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    m = float(np.mean((a - b) ** 2))
    return float("inf") if m <= 0 else float(10 * np.log10(1.0 / m))


def register_2d(render: np.ndarray, gt: np.ndarray, max_shift: int = REG2D["max_shift_px"], scales=REG2D["scales"],
                margin: int = REG2D["margin_px"], coarse: int = REG2D["coarse_step_px"]) -> dict:
    """Best integer shift (|dx|,|dy| <= max_shift) and scale of the render against the ground truth, central crop."""
    H, W = gt.shape[:2]
    m = max(margin, max_shift)
    if H <= 2 * m + 8 or W <= 2 * m + 8:
        return {"psnr_crop_db": None, "psnr_best_db": None, "dx": None, "dy": None, "scale": None}
    g = gt[m:H - m, m:W - m]

    def score(img, dx, dy):
        return _psnr(img[m - dy:H - m - dy, m - dx:W - m - dx], g)

    best = (-np.inf, 0, 0, 1.0)
    for s in scales:
        z = _zoom(render, s)
        cand = [(score(z, dx, dy), dx, dy) for dy in range(-max_shift, max_shift + 1, coarse) for dx in range(-max_shift, max_shift + 1, coarse)]
        p, dx0, dy0 = max(cand)
        for dy in range(dy0 - coarse + 1, dy0 + coarse):
            for dx in range(dx0 - coarse + 1, dx0 + coarse):
                if abs(dx) <= max_shift and abs(dy) <= max_shift:
                    q = score(z, dx, dy)
                    if q > p:
                        p, dx0, dy0 = q, dx, dy
        if p > best[0]:
            best = (p, dx0, dy0, float(s))
    return {"psnr_crop_db": score(render, 0, 0), "psnr_best_db": float(best[0]), "dx": int(best[1]), "dy": int(best[2]),
            "scale": best[3]}


# ------------------------------------------------------------------ pictures
def side_by_side(gt: np.ndarray, panels: dict, path: Path, panel_w: int = FIG_PANEL_W) -> Path:
    """ground truth | variant renders (labelled with PSNR) in one JPEG."""
    H, W = gt.shape[:2]
    ph = max(1, int(round(H * panel_w / W)))
    items = [("ground truth", gt, None)] + [(name, img, p) for name, (img, p) in panels.items()]
    canvas = Image.new("RGB", (panel_w * len(items), ph + 18), (255, 255, 255))
    d = ImageDraw.Draw(canvas)
    for i, (name, img, p) in enumerate(items):
        if img is None:
            d.text((i * panel_w + 4, ph // 2), f"{name}: not available", fill=(120, 0, 0))
            continue
        im = Image.fromarray((np.clip(img, 0, 1) * 255).round().astype(np.uint8)).resize((panel_w, ph), Image.BILINEAR)
        canvas.paste(im, (i * panel_w, 18))
        d.text((i * panel_w + 4, 3), name + ("" if p is None else f"  {p:.1f} dB"), fill=(0, 0, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=85)
    return path


def fig_frames(ids: list) -> list:
    """Up to FIG_FRAMES held-out frames spread over the sequence (first, middle, last)."""
    if len(ids) <= FIG_FRAMES:
        return list(ids)
    return [ids[0], ids[len(ids) // 2], ids[-1]]


# ------------------------------------------------------------------ the run
def run(frames: list[dict], render: Callable, gaussians, pose_align: Optional[dict], ref_poses: dict, modes: list[str],
        run_dir: Path, use_lpips: bool = False, lpips_device: str = "cpu", ttpo_fn: Optional[Callable] = None) -> dict:
    """``frames``: one dict per scored held-out frame {"h", "fa", "fb", "T_interp", "k_eval", "gt", "img"} (the primary
    render is reused, not redrawn). Writes heldout_pose_diag.csv and diag/heldout_pose_<id>.jpg; returns the summary."""
    from recon.eval.metrics import appearance as ap

    notes = []
    can_ref = "ref_sim3" in modes and pose_align is not None and not pose_align.get("degenerate", False)
    if "ref_sim3" in modes and pose_align is None:
        notes.append("ref_sim3: no pose reference / Sim3 for this run")
    elif "ref_sim3" in modes and pose_align.get("degenerate"):
        notes.append("ref_sim3: Sim3 degenerate (short baseline), not used")
    can_ttpo = "ttpo" in modes and ttpo_fn is not None
    if "ttpo" in modes and ttpo_fn is None:
        notes.append("ttpo: needs gsplat + CUDA (heldout.ttpo); not run here")
    rows, pairs = [], {m: [] for m in HELDOUT_POSE_MODES}
    pics = set(fig_frames([f["h"] for f in frames]))
    for f in frames:
        h, Th, ke, gt, img = f["h"], f["T_interp"], f["k_eval"], f["gt"], f["img"]
        Hh, Ww = gt.shape[:2]
        scene = float(np.median(np.linalg.norm(np.asarray(gaussians.means) - Th[:3, 3], axis=1))) if len(gaussians.means) else None
        row = {"frame_id": int(h), "scene_size": scene, "interp_psnr_db": ap.psnr(img, gt), "interp_ssim": ap.ssim(img, gt)}
        tr = trajectory_interp_error(ref_poses, h, f["fa"], f["fb"])
        row.update({"ref_traj_rot_deg": tr["rot_deg"] if tr else None, "ref_traj_trans_rel_baseline": tr["trans_rel_baseline"] if tr else None,
                    "ref_traj_neighbour_rot_deg": tr["neighbour_rot_deg"] if tr else None})
        reg = register_2d(img, gt)
        row.update({"interp_crop_psnr_db": reg["psnr_crop_db"], "interp_reg2d_psnr_db": reg["psnr_best_db"],
                    "interp_reg2d_dx": reg["dx"], "interp_reg2d_dy": reg["dy"], "interp_reg2d_scale": reg["scale"]})
        pairs["interp"].append((h, img, gt, None))
        panel = {"interp (primary)": (img, row["interp_psnr_db"])}
        Tr = None
        if can_ref and h in ref_poses:
            Tr = ref_pose_in_model(ref_poses[h], pose_align)
            rd, dd = pose_delta(Th, Tr)
            row.update({"pose_rot_deg": rd, "pose_trans_pct_scene": 100.0 * dd / scene if scene else None,
                        "pose_shift_px": projected_shift_px(gaussians.means, Th, Tr, ke, Ww, Hh)})
            img_r, _ = render(Tr, ke, Ww, Hh)
            row.update({"ref_sim3_psnr_db": ap.psnr(img_r, gt), "ref_sim3_ssim": ap.ssim(img_r, gt)})
            reg_r = register_2d(img_r, gt)
            row.update({"ref_sim3_crop_psnr_db": reg_r["psnr_crop_db"], "ref_sim3_reg2d_psnr_db": reg_r["psnr_best_db"]})
            pairs["ref_sim3"].append((h, img_r, gt, None))
            panel["ref_sim3"] = (img_r, row["ref_sim3_psnr_db"])
        elif can_ref:
            row["ref_sim3_note"] = "no reference pose for this held-out frame"
            panel["ref_sim3"] = (None, None)
        if can_ttpo:
            Tt = ttpo_fn(Th, ke, gt, scene or 1.0)
            img_t, _ = render(Tt, ke, Ww, Hh)
            row.update({"ttpo_psnr_db": ap.psnr(img_t, gt), "ttpo_ssim": ap.ssim(img_t, gt)})
            rt, dt = pose_delta(Th, Tt)
            row.update({"ttpo_moved_rot_deg": rt, "ttpo_moved_trans_pct_scene": 100.0 * dt / scene if scene else None})
            if Tr is not None:
                r2, d2 = pose_delta(Tt, Tr)
                row.update({"ttpo_vs_ref_rot_deg": r2, "ttpo_vs_ref_trans_pct_scene": 100.0 * d2 / scene if scene else None})
            pairs["ttpo"].append((h, img_t, gt, None))
            panel["ttpo (SA1a, leaky)"] = (img_t, row["ttpo_psnr_db"])
        if h in pics:
            side_by_side(gt, panel, Path(run_dir) / "diag" / f"heldout_pose_{int(h):06d}.jpg")
        rows.append(row)
    summary = {"modes": modes, "n_frames": len(rows), "notes": notes, "params": HELDOUT_POSE_PARAMS,
               "primary_unchanged": True, "pictures": [f"diag/heldout_pose_{int(h):06d}.jpg" for h in sorted(pics)]}
    for m in HELDOUT_POSE_MODES:
        if pairs[m]:
            _, s = ap.score_frames(pairs[m], use_lpips=use_lpips, lpips_device=lpips_device)
            summary[m] = {"psnr_db": s.get("psnr_db"), "ssim": s.get("ssim"), "lpips_alex": s.get("lpips_alex"), "n": len(pairs[m])}

    def mean(key):
        v = [r[key] for r in rows if r.get(key) is not None and np.isfinite(r[key])]
        return float(np.mean(v)) if v else None

    def med(key):
        v = [r[key] for r in rows if r.get(key) is not None]
        return float(np.median(v)) if v else None

    for key in ("interp_crop_psnr_db", "interp_reg2d_psnr_db", "ref_sim3_crop_psnr_db", "ref_sim3_reg2d_psnr_db"):
        summary[key] = mean(key)
    for key in ("pose_rot_deg", "pose_trans_pct_scene", "pose_shift_px", "ref_traj_rot_deg", "ref_traj_trans_rel_baseline",
                "ttpo_vs_ref_rot_deg", "ttpo_moved_rot_deg"):
        summary[key + "_median"] = med(key)
    i, r = (summary.get("interp") or {}).get("psnr_db"), (summary.get("ref_sim3") or {}).get("psnr_db")
    summary["ref_sim3_gain_db"] = (r - i) if (i is not None and r is not None) else None
    g2 = summary.get("interp_reg2d_psnr_db"), summary.get("interp_crop_psnr_db")
    summary["reg2d_gain_db"] = (g2[0] - g2[1]) if None not in g2 else None
    summary["verdict"], summary["verdict_note"] = verdict(summary)
    with open(Path(run_dir) / "heldout_pose_diag.csv", "w", newline="") as fh:
        keys = []
        for r_ in rows:
            keys += [k for k in r_ if k not in keys]
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    summary["per_frame"] = rows
    return summary


PLACEMENT_GAIN_DB = 3.0  # ref_sim3 over interp: the score was dominated by placement
SHIFT_PX = 4.0


def verdict(s: dict) -> tuple[str, str]:
    g, px = s.get("ref_sim3_gain_db"), s.get("pose_shift_px_median")
    pxs = "n/a" if px is None else f"{px:.1f}"
    if g is None:
        g2 = s.get("reg2d_gain_db")
        if g2 is not None and g2 >= PLACEMENT_GAIN_DB:
            return "PLACEMENT_LIKELY", f"no reference pose; a 2D shift alone gains {g2:.1f} dB on the held-out frames"
        return "UNDECIDED", "no ref_sim3 value (no reference pose for the held-out frames or no Sim3)"
    if g >= PLACEMENT_GAIN_DB:
        return "PLACEMENT", (f"the reference pose (Sim3 from input frames) scores {g:.1f} dB higher than the interpolated pose; "
                             f"median expected shift {pxs} px: the primary held-out score measures camera placement")
    if px is not None and px >= SHIFT_PX:
        return "PLACEMENT_MINOR", f"interp is {px:.1f} px off but the reference pose gains only {g:.1f} dB: quality limits too"
    return "QUALITY", f"reference pose gains {g:.1f} dB only: the held-out score reflects render quality"
