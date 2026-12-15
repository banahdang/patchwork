"""Load harness result JSON (``<root>/<region>/<session>/<method>_<config>_<dur>s.json``) into flat run dicts."""
from __future__ import annotations

import json
from pathlib import Path


def flatten(r: dict) -> dict:
    """Result JSON -> flat run dict used by the analysis (same keys for harness JSON and simulated JSON)."""
    g = r.get("geometry") or {}
    a = r.get("appearance") or {}
    sfm = r.get("sfm_ref") or {}
    return {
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
