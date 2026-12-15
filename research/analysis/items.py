"""Rater item lists under the HD-14 limit (<= 240 min per rater, p0_eval 3.6) and the 6.2 randomisation."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

from . import human as H


def minutes(n_items: int, cfg: dict, calibration=True) -> float:
    t = cfg["time"]
    return n_items * t["minutes_per_item"] + (t["calibration_min"] if calibration else 0.0)


def _rid(rng, used):
    while True:
        x = f"{int(rng.integers(0, 10**6)):06d}"
        if x not in used:
            used.add(x)
            return x


def _items(runs, group, rng, used, block=None):
    return [{"item_id": _rid(rng, used), "group": group, "session_id": r["session_id"], "method": r["method"], "config": r["config"],
             "duration_s": r["duration_s"], "block_id": block or group} for r in runs]


def plan_pilot(runs, ff, rng, used) -> dict:
    """6.4: 8 anchor items (15/60 s, spread over the LPIPS range), all 30 s items independent, the rest = recalibration reserve."""
    pil = [r for r in runs if r["block"] == "pilot" and r["method"] in ff and r["config"] == "C-img" and r["status"] == "OK"]
    other = sorted([r for r in pil if r["duration_s"] != 30], key=lambda r: (r["lpips"] if r["lpips"] is not None else 9.0, r["session_id"], r["method"]))
    idx = np.unique(np.round(np.linspace(0, len(other) - 1, 8)).astype(int)) if other else []
    anchors = [other[i] for i in idx]
    rest = [r for r in other if r not in anchors]
    indep = [r for r in pil if r["duration_s"] == 30]
    return {"anchor": _items(anchors, "anchor", rng, used), "pilot_indep": _items(indep, "pilot_indep", rng, used),
            "recal_reserve": _items(rest, "recal_reserve", rng, used)}


def plan_confirm_a(runs, ff, cfg, rng, used, n_pilot_indep: int, gate_items=8, reserve_items=16) -> dict:
    """Confirmatory A = S1-S4 confirmatory sessions x FF models x 30 s. Full (all modes) if the worst-case time fits; else M1 and M2 only (3.6 rule)."""
    pool = [r for r in runs if r["block"] == "P1" and r["method"] in ff and r["duration_s"] == 30 and r["config"] == "C-img"
            and r["scene"] in cfg["core_scenes"] and r["status"] == "OK"]
    full = pool
    reduced = [r for r in pool if r["mode"] in ("M1", "M2")]
    # worst case = every 'scheduled' item exists (failed runs do not need rating): use scheduled counts so the plan is stable
    sched_full = 24 * len(ff)
    sched_red = 16 * len(ff)
    budget = cfg["time"]["budget_min"]
    t_full = minutes(n_pilot_indep + sched_full + gate_items + reserve_items, cfg)
    t_red = minutes(n_pilot_indep + sched_red + gate_items + reserve_items, cfg)
    if t_full <= budget:
        scope, chosen, t = "full", full, t_full
    elif t_red <= budget:
        scope, chosen, t = "m1m2", reduced, t_red
    else:
        scope, chosen, t = "over_budget", reduced, t_red
    return {"items": _items(chosen, "confirm_A", rng, used), "scope": scope, "worst_case_min_full": t_full, "worst_case_min_m1m2": t_red,
            "worst_case_min": t, "n_scheduled": sched_full if scope == "full" else sched_red}


def plan_gate(runs, selected, rng, used, block="1G") -> list[dict]:
    g = [r for r in runs if r["block"] == block and r["method"] == selected and r["duration_s"] == 30 and r["config"] == "C-img" and r["status"] == "OK"]
    return _items(g, f"gate_{block}", rng, used)


def plan_map(runs, selected, rng, used, capacity: int) -> list[dict]:
    """Confirmatory B (reserve order 4): selected model x S5-S11 x 30 s, M1 (7) first, then M2 (7), up to ``capacity``."""
    out = []
    for mode in ("M1", "M2"):
        pool = sorted([r for r in runs if r["block"] in ("P2", "P3") and r["method"] == selected and r["duration_s"] == 30 and r["config"] == "C-img"
                       and r["mode"] == mode and r["status"] == "OK"], key=lambda r: r["scene"])
        out += pool
    return _items(out[:max(0, capacity)], "map", rng, used)


def plan_b1_gate(runs, rng, used) -> list[dict]:
    g = [r for r in runs if r["block"] == "1G" and r["method"] == "B1" and r["duration_s"] == 30 and r["status"] == "OK"]
    return _items(g, "gate_b1", rng, used)


def rater_orders(items, session_of, rater_ids):
    return {rid: H.order_for_rater([i["item_id"] for i in items], session_of, rid) for rid in rater_ids}


def write_key(path, items):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["item_id", "group", "session_id", "method", "config", "duration_s", "block_id"])
        w.writeheader()
        for i in items:
            w.writerow({k: i[k] for k in w.fieldnames})


def read_key(path) -> dict[str, dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return {r["item_id"]: {**r, "duration_s": int(r["duration_s"])} for r in csv.DictReader(f)}
