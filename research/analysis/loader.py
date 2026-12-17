"""Load harness result JSON (``<root>/<region>/<session>/<method>_<config>_<dur>s.json``) into flat run dicts.

T-019 (result schema p0-eval-result/1.1-draft): the primary held-out appearance values (``lpips``, ``psnr``, ``ssim``,
``psnr_cc``) come from the placement named in ``heldout_pose_primary`` (harness default ``ref_sim3``); the neighbour-
midpoint values are read into ``*_interp``. A result written before 1.1 (no ``appearance.heldout_pose_primary``) was
scored with the interp placement: it is read with ``heldout_pose_primary = "interp"``, ``heldout_pose_legacy = True`` and
its values copied to ``*_interp``. Do not pool runs whose primaries differ (``primary_mix``)."""
from __future__ import annotations

import json
from pathlib import Path


APPEARANCE_FIELDS = (("lpips", "lpips_alex"), ("psnr", "psnr_db"), ("ssim", "ssim"), ("psnr_cc", "psnr_cc_db"))


def heldout_view(a: dict) -> dict:
    """Primary placement, status and the interp values of one appearance block (legacy = interp primary)."""
    legacy = "heldout_pose_primary" not in a
    out = {"heldout_pose_primary": "interp" if legacy else a.get("heldout_pose_primary"),
           "heldout_pose_status": ("OK" if a.get("psnr_db") is not None else None) if legacy else a.get("heldout_pose_status"),
           "heldout_pose_legacy": legacy}
    for key, src in APPEARANCE_FIELDS:
        out[key + "_interp"] = a.get(src) if legacy else a.get("interp_" + src)
    return out


def primary_mix(runs: list[dict]) -> dict:
    """{primary placement: number of runs}; more than one key = the runs were scored differently (do not pool)."""
    out: dict = {}
    for r in runs:
        k = r.get("heldout_pose_primary") or "unknown"
        out[k] = out.get(k, 0) + 1
    return out


def flatten(r: dict) -> dict:
    """Result JSON -> flat run dict used by the analysis (same keys for harness JSON and simulated JSON)."""
    g = r.get("geometry") or {}
    a = r.get("appearance") or {}
    sfm = r.get("sfm_ref") or {}
    return {
        **heldout_view(a), "schema": r.get("schema"),
        "session_id": r["session_id"], "place_id": r.get("place_id"), "region": r.get("region"), "scene": r.get("scene"), "mode": r.get("mode"),
        "capture_path": r.get("capture_path"), "block": r.get("block") or r.get("gate_block") or "P?", "gate_block": r.get("gate_block"),
        "method": r["method"], "config": r["config"], "duration_s": r["duration_s"], "status": r.get("status"),
        "actual_duration_s": r.get("actual_duration_s"), "stabilization": r.get("stabilization"), "dt_m1_min": r.get("dt_m1_min"), "dlum": r.get("dlum"),
        "lpips": a.get("lpips_alex"), "psnr": a.get("psnr_db"), "ssim": a.get("ssim"), "psnr_cc": a.get("psnr_cc_db"),
        "time_s": (r.get("timing_s") or {}).get("total_warm"),
        "aligned": g.get("aligned"), "judgeable": g.get("judgeable"), "ground_med": g.get("ground_med_m"), "facade_med": g.get("facade_med_m"),
        "geo_reason": g.get("reason"), "horizontal_observable": g.get("horizontal_observable"), "scale_observable": g.get("scale_observable"),
        "sfm_registered_pct": sfm.get("registered_pct"), "sfm_reproj_px": sfm.get("reproj_px"), "_truth": r.get("_truth"),
    }


def load_results(root) -> list[dict]:
    """Read every result JSON under ``root`` (schema prefix ``p0-eval-result/``). Skips unreadable files."""
    runs = []
    for p in sorted(Path(root).glob("*/*/*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if str(d.get("schema", "")).startswith("p0-eval-result/") and "method" in d:
            runs.append(flatten(d))
    return runs
