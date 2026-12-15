"""Grades A-D (p0_eval 7.1-7.3). Order A > B > C > D; ``None`` = not available (dropped from min)."""
from __future__ import annotations

from typing import Iterable

RANK = {"A": 4, "B": 3, "C": 2, "D": 1}
LETTER = {v: k for k, v in RANK.items()}
CRITICAL = ("d_holes", "d_ground_missing", "d_floaters")


def gmin(*grades):
    """Lowest available grade; None when nothing is available."""
    g = [x for x in grades if x is not None]
    return min(g, key=RANK.__getitem__) if g else None


def at_least(g, floor="B") -> bool:
    return g is not None and RANK[g] >= RANK[floor]


def _by_threshold(v: float, th: dict) -> str:
    # A <= th[A]; B <= th[B]; C <= th[C]; else D (lower is better)
    for g in "ABC":
        if v <= th[g]:
            return g
    return "D"


def g_appearance(run: dict, cfg: dict):
    """G_a from LPIPS (7.1). Failed run -> D. OK run without LPIPS -> None (see CR on missing LPIPS)."""
    if run.get("status") != "OK":
        return "D"
    v = run.get("lpips")
    if v is None or v != v:
        return None
    return _by_threshold(v, cfg["lpips"])


def geometry_status(run: dict, cfg: dict):
    """G_g and the reason it is missing (p0_eval 5.5-5, 7.1, rc5 A08/A09).

    Returns (grade, reason). Two kinds of "not judgeable" are kept apart:
    * scene-caused (the session cannot give a trustworthy geometry reference, the same for every method):
      ``indoor``, ``zz-misc``, ``align_failed`` (session alignment / reference SfM failed), ``relative_only`` (scale not observable,
      the 1.45 m prior fixes it). Grade None, the session stays in every denominator, its other sub-grades decide.
    * model-caused (the method gave too few ground points after a successful session alignment, or the run failed): grade D.
    """
    if run.get("scene") in cfg["indoor_scenes"]:
        return None, "indoor"
    if run.get("region") == "zz-misc":
        return None, "zz-misc"
    if run.get("status") != "OK":
        return "D", "run_failed"
    if run.get("aligned") is False or run.get("aligned") is None:
        return None, "align_failed"
    if run.get("judgeable") == "relative_only" and not cfg["geometry_policy"]["relative_only_graded"]:
        return None, "relative_only"
    gp = run.get("ground_med")
    if gp is None:
        if run.get("geo_reason") == "points" and cfg["geometry_policy"]["method_specific_missing_is_d"]:
            return "D", "points"
        return None, "no_value"
    g_ground = _by_threshold(gp, cfg["ground_med_m"])
    g_face = None
    fm = run.get("facade_med")
    if run.get("horizontal_observable") is not False:
        if fm is not None:
            g_face = _by_threshold(fm, cfg["facade_med_m"])
        elif run.get("facade_expected") and run.get("facade_reason") == "points" and cfg["geometry_policy"]["method_specific_missing_is_d"]:
            g_face = "D"   # facade is there (reference cloud) but this method produced no wall points: model-caused
    return gmin(g_ground, g_face), "ok"


def g_geometry(run: dict, cfg: dict):
    return geometry_status(run, cfg)[0]


def g_human(run: dict, item: dict | None):
    """G_h (7.1). ``item`` = aggregated human score (6.6) or None (not rated / undetermined).
    A failed run has no video to show, so it is not rated and is graded D by rule (CR-A14)."""
    if run.get("status") != "OK":
        return "D"
    if item is None or item.get("undetermined"):
        return None
    q1, q2 = item["q1"], item["q2"]
    d = item["defects"]
    if q1 <= 2:
        return "D"
    # rc5 (CR-A03): A also requires "no majority shape distortion", so A is a subset of B and the grade is monotone in Q2.
    if q1 >= 4 and q2 >= 4 and not any(d.get(k) for k in CRITICAL) and not d.get("d_shape_distortion"):
        return "A"
    if q1 >= 4 and not d.get("d_shape_distortion"):
        return "B"
    return "C"


def final_grade(g_h, g_a, g_g, use_a: bool = True, use_g: bool = True):
    """GRD-1 = min(G_h, G_a, G_g) with missing parts dropped (7.2).

    Returns (grade, kind). kind = 'human' if G_h is present, 'auto' otherwise (G_auto = min(G_a, G_g)).
    use_a / use_g: the H6 rule (7.2) may remove G_a or G_g from the grade.
    """
    ga = g_a if use_a else None
    gg = g_g if use_g else None
    if g_h is not None:
        return gmin(g_h, ga, gg), "human"
    return gmin(ga, gg), "auto"


def grade_variants(run, item, cfg, use_a=True, use_g=True) -> dict:
    """All grade variants for one run: final, SA4 (no G_g), SA11 (alias of SA4), SA16 (no G_h), parts."""
    gh, ga, gg = g_human(run, item), g_appearance(run, cfg), g_geometry(run, cfg)
    fin, kind = final_grade(gh, ga, gg, use_a, use_g)
    return {
        "g_h": gh, "g_a": ga, "g_g": gg, "g_g_reason": geometry_status(run, cfg)[1], "final": fin, "kind": kind,
        "sa4": gmin(gh, ga if use_a else None), "sa16": gmin(ga if use_a else None, gg if use_g else None),
        "auto": gmin(ga if use_a else None, gg if use_g else None),
        "limiter": limiter(gh, ga, gg, fin),
    }


def limiter(gh, ga, gg, fin):
    """Which sub-grade pulled the grade down (7.3 cell annotation)."""
    if fin is None:
        return None
    return "/".join(n for n, g in (("G_h", gh), ("G_a", ga), ("G_g", gg)) if g == fin)


def cell_grade(grades: Iterable[str]):
    """7.3: median of numeric grades; an even count takes the lower middle value."""
    v = sorted(RANK[g] for g in grades if g is not None)
    if not v:
        return None
    return LETTER[v[(len(v) - 1) // 2]]
