"""Rater forms (p0_rater_form.csv), aggregation (6.6) and rater workload planning (HD-14, 3.6)."""
from __future__ import annotations

import csv
import hashlib
from collections import defaultdict
from pathlib import Path

import numpy as np

DEFECTS = ["d_floaters", "d_holes", "d_ground_missing", "d_blur", "d_ghosting", "d_needles",
           "d_shape_distortion", "d_color_inconsistency", "d_background_noise", "d_other"]
FORM_COLUMNS = ["form_version", "rater_id", "item_id", "block_id", "item_order", "start_utc", "end_utc", "render_ok",
                "q1_recognizable", "q2_walkable", *DEFECTS, "d_other_text", "privacy_flag", "privacy_note",
                "rater_confidence", "comment"]


def _i(x):
    x = (x or "").strip()
    return int(float(x)) if x != "" else None


def read_forms(paths) -> list[dict]:
    """Read one or more rater CSV files. EXAMPLE* raters are ignored (6.3). Returns normalised rows."""
    rows = []
    for p in ([paths] if isinstance(paths, (str, Path)) else paths):
        with open(p, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get("rater_id") or "").startswith("EXAMPLE"):
                    continue
                ok = _i(r.get("render_ok"))
                row = {"rater_id": r["rater_id"], "item_id": r["item_id"], "render_ok": ok,
                       "q1": _i(r.get("q1_recognizable")), "q2": _i(r.get("q2_walkable")),
                       "privacy_flag": _i(r.get("privacy_flag")) or 0,
                       "start_utc": r.get("start_utc"), "end_utc": r.get("end_utc"), "block_id": r.get("block_id")}
                for d in DEFECTS:
                    row[d] = _i(r.get(d))
                rows.append(row)
    return rows


def write_forms(path, rows: list[dict]):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FORM_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            out = {"form_version": "p0-rater-v1", **r}
            out["q1_recognizable"] = "" if r.get("q1") is None else r["q1"]
            out["q2_walkable"] = "" if r.get("q2") is None else r["q2"]
            for d in DEFECTS:
                out[d] = "" if r.get(d) is None else r[d]
            w.writerow(out)


def valid_ratings(rows_for_item: list[dict]) -> list[dict]:
    return [r for r in rows_for_item if r.get("render_ok") == 1 and r.get("q1") is not None and r.get("q2") is not None]


def aggregate_item(rows_for_item: list[dict]) -> dict:
    """6.6: median of 3 (integer); 2 valid -> lower value; defects majority (both when 2). <=1 valid -> undetermined."""
    v = valid_ratings(rows_for_item)
    n = len(v)
    if n <= 1:
        return {"undetermined": True, "n_valid": n}
    def pick(key):
        xs = sorted(r[key] for r in v)
        return xs[0] if n == 2 else int(np.median(xs))
    defects = {}
    for d in DEFECTS:
        xs = [r[d] for r in v if r.get(d) is not None]
        if len(xs) >= 3:
            defects[d] = int(sum(xs) >= 2)
        elif len(xs) == 2:
            defects[d] = int(sum(xs) == 2)
        else:
            defects[d] = 0
    return {"undetermined": False, "n_valid": n, "q1": pick("q1"), "q2": pick("q2"), "defects": defects}


def aggregate(rows: list[dict]) -> dict[str, dict]:
    by = defaultdict(list)
    for r in rows:
        by[r["item_id"]].append(r)
    return {k: aggregate_item(v) for k, v in by.items()}


def agreement_units(rows: list[dict], key: str, item_ids=None):
    """Per-item lists of rater values for Krippendorff alpha. Returns (units, item_ids)."""
    by = defaultdict(list)
    for r in rows:
        if item_ids is not None and r["item_id"] not in item_ids:
            continue
        if r.get("render_ok") == 1:
            by[r["item_id"]].append(r.get(key))
    ids = sorted(by)
    return [by[i] for i in ids], ids


def rater_seed(rater_id: str) -> int:
    return int(hashlib.sha256(rater_id.encode()).hexdigest()[:8], 16)


def order_for_rater(item_ids: list[str], sessions: dict[str, str], rater_id: str, min_gap: int = 5) -> list[str]:
    """6.2: rater-specific random order (seed = hash of rater id). Items of one session are kept >= min_gap apart when possible:
    among the admissible items the one whose session has the most items left goes first (random tie-break)."""
    rng = np.random.default_rng(rater_seed(rater_id))
    pool = list(item_ids)
    rng.shuffle(pool)
    left: dict[str, int] = {}
    for it in pool:
        left[sessions[it]] = left.get(sessions[it], 0) + 1
    out: list[str] = []
    while pool:
        recent = {sessions[x] for x in out[-(min_gap - 1):]}
        ok = [(left[sessions[it]], -i, it) for i, it in enumerate(pool) if sessions[it] not in recent]
        if ok:
            it = max(ok)[2]
        else:  # the gap cannot be kept any more (tail of the list)
            it = pool[0]
        pool.remove(it)
        left[sessions[it]] -= 1
        out.append(it)
    return out
