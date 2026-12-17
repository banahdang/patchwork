"""Result JSON (one file per session x method x config x duration) and the flat CSV.

Field names follow p0_eval rc3 appendix A ("p0-eval-result/1.0", CR-4 draft) with these
T-003 additions, all recorded so the rc4 decision can be applied without re-running:
``appearance.ttpo`` = "off" | "full" | "split" (default "off", HD-23), ``appearance.heldout_leak``,
``appearance.renderer``, ``sanity.input_view_psnr_db``, ``size.spz_writer``, ``params``.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from recon.eval import HARNESS_VERSION, RESULT_SCHEMA, RESULT_SCHEMAS_READ

CSV_COLUMNS = [
    ("session_id", "session_id"), ("region", "region"), ("scene", "scene"), ("mode", "mode"), ("capture_path", "capture_path"),
    ("method", "method"), ("config", "config"), ("pose_given_as_input", "pose_given_as_input"), ("duration_s", "duration_s"), ("status", "status"),
    ("n_input", "n_input"), ("n_heldout", "n_heldout"),
    ("time_total_warm_s", "timing_s.total_warm"), ("time_infer_s", "timing_s.infer"), ("time_load_cold_s", "timing_s.load_cold"),
    ("gpu_mem_nvml_gib", "gpu_mem_peak_gib.nvml"), ("gpu_mem_torch_gib", "gpu_mem_peak_gib.torch"),
    ("n_gaussians", "size.n_gaussians"), ("ply_mib", "size.ply_mib"), ("spz_mib", "size.spz_mib"),
    ("ate_pct", "pose.ate_pct"), ("ate_sim3", "pose.ate_sim3"), ("are_deg", "pose.are_deg"),
    ("rpe1s_trans_pct", "pose.rpe_1s.trans_pct"), ("rpe1s_rot_deg", "pose.rpe_1s.rot_rmse_deg"),
    ("rpe1f_rot_deg", "pose.rpe_1f.rot_rmse_deg"), ("pose_degenerate", "pose.degenerate"), ("pose_reference", "pose.reference"),
    ("psnr_db", "appearance.psnr_db"), ("ssim", "appearance.ssim"), ("lpips_alex", "appearance.lpips_alex"),
    ("hole_pct", "appearance.hole_pct"), ("psnr_cc_db", "appearance.psnr_cc_db"),
    # T-019 (schema 1.1): the values above use appearance.heldout_pose_primary (default ref_sim3); interp_* = neighbour midpoint
    ("heldout_pose_primary", "appearance.heldout_pose_primary"), ("heldout_pose_status", "appearance.heldout_pose_status"),
    ("interp_psnr_db", "appearance.interp_psnr_db"), ("interp_ssim", "appearance.interp_ssim"),
    ("interp_lpips_alex", "appearance.interp_lpips_alex"), ("interp_hole_pct", "appearance.interp_hole_pct"),
    ("interp_psnr_cc_db", "appearance.interp_psnr_cc_db"), ("ref_sim3_status", "appearance.ref_sim3_status"),
    ("heldout_ref_source", "appearance.heldout_ref_source"), ("ttpo", "appearance.ttpo"),
    ("renderer", "appearance.renderer"),
    ("geo_aligned", "geometry.aligned"), ("ground_med_m", "geometry.ground_med_m"), ("facade_med_m", "geometry.facade_med_m"),
    ("c2c_p2plane_med_m", "geometry.c2c_all.point_to_plane.median_m"), ("acc025_pct", "geometry.acc025_pct"),
    ("completeness_pct", "geometry.completeness_pct"), ("scale_observable", "geometry.scale_observable"), ("geo_judgeable", "geometry.judgeable"), ("geo_reason", "geometry.reason"),
    ("align_status", "geometry.align_status"), ("align_reason", "geometry.align_reason"),
    ("horizontal_observable", "geometry.horizontal_observable"),
    ("input_view_psnr_db", "sanity.input_view_psnr_db"),
    # T-016 diagnostics
    ("input_view_psnr_covered_db", "sanity.input_view_psnr_covered_db"), ("input_view_hole_pct", "sanity.input_view_hole_pct"),
    ("input_view_psnr_alt_v2_db", "sanity.input_view_psnr_alt_v2_db"),
    ("p2g_voxel", "diagnostics.point_to_gaussian.voxel"), ("p2g_median_cam_dist", "diagnostics.point_to_gaussian.median_cam_dist"),
    ("p2g_inflation_p50", "diagnostics.point_to_gaussian.footprint_inflation.p50"),
    ("wrapper_model_wh", "diagnostics.wrapper.model_wh"), ("wrapper_reproj_px", "diagnostics.wrapper.reproj_px_full_median"),
    ("wrapper_fx_ratio", "diagnostics.wrapper.fx_implied_ratio_median"), ("wrapper_fy_ratio", "diagnostics.wrapper.fy_implied_ratio_median"),
    # T-016b: gsplat-free point projections, multi-view consistency, predicted vs reference K, verdict
    ("iv_cpu_points_all_db", "sanity.cpu_points_all_psnr_covered_db"), ("iv_cpu_points_own_db", "sanity.cpu_points_own_psnr_covered_db"),
    ("iv_gsplat_covered_db", "sanity.input_view_psnr_covered_db"), ("xview_front_5pct", "sanity.cross_view_front_5pct"),
    ("xview_abs_rel_med", "sanity.cross_view_abs_rel_median"), ("k_ref_fx_ratio", "sanity.k_ref_fx_ratio"),
    ("k_ref_fy_ratio", "sanity.k_ref_fy_ratio"), ("iv_scale_half_db", "sanity.psnr_scale_half_covered_db"),
    ("mv_raw_all_db", "sanity.multiview_all_psnr_db"), ("mv_raw_own_db", "sanity.multiview_own_psnr_db"), ("gauss_own_nn_rel", "sanity.gauss_own_nn_rel"),
    ("iv_cpu_splat_db", "sanity.cpu_splat_covered_db"), ("render_vs_cpu_db", "sanity.render_vs_cpu_splat_db"), ("diag_verdict", "sanity.diag_verdict"),
    # T-017: X-REF exploratory sweep (FF + short gsplat); empty for every other method
    ("refine_from", "refine.from"), ("refine_steps", "refine.steps"), ("refine_init", "refine.init"),
    ("refine_loop_s", "refine.loop_s"), ("refine_ms_per_step", "refine.ms_per_step"),
    ("refine_n_gaussians_init", "refine.n_gaussians_init"), ("refine_pose_rot_rms_deg", "refine.pose_delta_rot_rms_deg"),
    ("refine_pose_trans_rms_rel", "refine.pose_delta_trans_rms_rel"), ("refine_exploratory", "refine.exploratory"),
    # T-018: held-out pose diagnostics (--heldout-pose); empty unless enabled. The scored psnr_db above stays the interp pose
    ("hp_interp_psnr_db", "appearance.heldout_pose_diag.interp.psnr_db"),
    ("hp_ref_sim3_psnr_db", "appearance.heldout_pose_diag.ref_sim3.psnr_db"), ("hp_ref_sim3_ssim", "appearance.heldout_pose_diag.ref_sim3.ssim"),
    ("hp_ref_sim3_lpips", "appearance.heldout_pose_diag.ref_sim3.lpips_alex"),
    ("hp_ttpo_psnr_db", "appearance.heldout_pose_diag.ttpo.psnr_db"), ("hp_ttpo_lpips", "appearance.heldout_pose_diag.ttpo.lpips_alex"),
    ("hp_reg2d_interp_db", "appearance.heldout_pose_diag.interp_reg2d_psnr_db"), ("hp_crop_interp_db", "appearance.heldout_pose_diag.interp_crop_psnr_db"),
    ("hp_pose_rot_deg_med", "appearance.heldout_pose_diag.pose_rot_deg_median"),
    ("hp_pose_trans_pct_med", "appearance.heldout_pose_diag.pose_trans_pct_scene_median"),
    ("hp_pose_shift_px_med", "appearance.heldout_pose_diag.pose_shift_px_median"),
    ("hp_ref_traj_rot_deg_med", "appearance.heldout_pose_diag.ref_traj_rot_deg_median"),
    ("hp_verdict", "appearance.heldout_pose_diag.verdict"),
    ("flags", "flags"),
]


def get(d: dict, dotted: str) -> Any:
    cur: Any = d
    for k in dotted.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def new_result(info: dict, method: str, config: str, duration_s: int) -> dict:
    return {
        "schema": RESULT_SCHEMA,
        "harness_version": HARNESS_VERSION,
        **info,
        "method": method,
        "config": config,
        "pose_given_as_input": config == "C-pose",  # P-07 (5): pose metrics of such a run are not comparable
        "duration_s": duration_s,
        "status": None,
        "flags": [],
    }


def result_name(r: dict) -> str:
    return f"{r['method']}_{r['config']}_{r['duration_s']}s.json"


def write_result(out_dir: Path, r: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / result_name(r)
    p.write_text(json.dumps(r, indent=1, ensure_ascii=False, default=_default), encoding="utf-8")
    return p


def _default(o):
    try:
        import numpy as np

        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except Exception:
        pass
    if isinstance(o, Path):
        return str(o)
    return str(o)


LEGACY_PRIMARY_NOTE = "schema 1.0-draft: primary held-out appearance was the interp placement (p0_eval 5.4-1); no ref_sim3 value"


def upgrade_view(r: dict) -> dict:
    """T-019: read a result of any accepted schema with the 1.1 appearance keys. A 1.0-draft result scored the held-out
    frames with the interp placement: its values are copied to interp_* and it is marked heldout_pose_primary = interp
    (the primary values stay what they were). Works in memory; files are never rewritten."""
    a = r.get("appearance")
    if not isinstance(a, dict) or "heldout_pose_primary" in a:
        return r
    a = dict(a)
    a["heldout_pose_primary"] = "interp"
    a["heldout_pose_status"] = "OK" if a.get("psnr_db") is not None else None
    a["ref_sim3_status"] = "NOT_COMPUTED_LEGACY"
    a["legacy_schema"] = r.get("schema")
    a["legacy_note"] = LEGACY_PRIMARY_NOTE
    for k in ("psnr_db", "ssim", "lpips_alex", "hole_pct", "psnr_cc_db"):
        a.setdefault("interp_" + k, a.get(k))
    r = dict(r)
    r["appearance"] = a
    return r


def collect(results_root: Path) -> list[dict]:
    rows = []
    for p in sorted(Path(results_root).glob("*/*/*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if d.get("schema") in RESULT_SCHEMAS_READ:
            d = upgrade_view(d)
            d["_path"] = str(p.relative_to(results_root))
            rows.append(d)
    return rows


def write_csv(results_root: Path, out_csv: Path | None = None) -> Path:
    rows = collect(results_root)
    out_csv = out_csv or Path(results_root) / "results.csv"
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([c for c, _ in CSV_COLUMNS] + ["json"])
        for r in rows:
            vals = []
            for _, key in CSV_COLUMNS:
                v = get(r, key)
                if isinstance(v, list):
                    v = " | ".join(map(str, v))
                elif isinstance(v, float):
                    v = f"{v:.6g}"
                vals.append("" if v is None else v)
            w.writerow(vals + [r["_path"]])
    return out_csv
