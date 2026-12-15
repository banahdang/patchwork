"""Model eligibility, selection (8.1-8.2), and gate (8.3)."""
from __future__ import annotations

import numpy as np
from scipy import stats

from .grades import RANK, at_least


def clopper_pearson(k: int, n: int, level=0.95) -> tuple[float, float]:
    a = 1 - level
    lo = 0.0 if k == 0 else float(stats.beta.ppf(a / 2, k, n - k + 1))
    hi = 1.0 if k == n else float(stats.beta.ppf(1 - a / 2, k + 1, n - k))
    return lo, hi


def eligibility(runs, method, cfg, licence_ok=True, output_ok=True, scenes=None) -> dict:
    """8.1 E1-E4 on S1-S4 x 30 s x D1-V x all modes (E1) and all 30 s confirmatory runs (E2).

    rc5 (A08 principle): a run that is not OK counts as slower than the limit in the E1 median (it cannot make a model look faster).
    """
    core = [r for r in runs if r["method"] == method and r["duration_s"] == 30 and r["capture_path"] == "D1-V"
            and r.get("block") in ("P1", "P2", "P3") and r["config"] == "C-img"]
    s14 = [r for r in core if r["scene"] in cfg["core_scenes"]]
    times = [r["time_s"] if (r["status"] == "OK" and r.get("time_s") is not None) else float("inf") for r in s14]
    med = float(np.median(times)) if times else float("nan")
    fail = float(np.mean([r["status"] != "OK" for r in core])) if core else float("nan")
    e1 = med <= cfg["gate"]["speed_limit_s"]
    e2 = fail <= 0.10
    return {"method": method, "e1_median_s": med, "e1": bool(e1), "e2_fail_rate": fail, "e2": bool(e2), "e3": licence_ok, "e4": output_ok,
            "eligible": bool(e1 and e2 and licence_ok and output_ok), "n_s14_30s": len(s14), "n_30s": len(core)}


def select_model(graded, runs, cfg, eligible: list[str], licence_commercial=None, takes_pose=None, h8_gain=None, scope="full") -> dict:
    """8.2 (rc5). ``graded``: {(session_id, method): final grade or None} for the S1-S4 30 s confirmatory sessions.

    * Denominator = the PLANNED session count (24, or 16 when confirmatory A is reduced to M1/M2), not the sessions that happen to exist.
      A failed run, an undetermined item, an unmeasured 30 s condition and a session never captured all count as "not B" (CR-A02).
    * Tie set = every model whose P_B is below the top by fewer than ``tie_sessions`` (3 for n = 24, 2 for n = 16; CR-A06).
    * Tie-break (a) mean 11-scene grade within ``tiebreak_tol_mean_grade`` -> (b) LPIPS median -> (c) SPD-1 median -> (d) licence ->
      (e) pose input; still tied -> seeded draw (fixed ``lottery_seed``, recorded; CR-A07).
    """
    sc = cfg["selection"]
    n = sc["planned_sessions_full"] if scope == "full" else sc["planned_sessions_m1m2"]
    thr = sc["tie_sessions_full"] if scope == "full" else sc["tie_sessions_m1m2"]
    pb = {m: sum(1 for (s, mm), g in graded.items() if mm == m and at_least(g, "B")) for m in eligible}
    top = max(pb.values()) if pb else 0
    ranked = sorted(eligible, key=lambda m: (-pb[m], m))
    tied = [m for m in ranked if top - pb[m] < thr]
    info = {"p_b": pb, "n_sessions": n, "n_graded_cells": {m: sum(1 for (s, mm), g in graded.items() if mm == m and g is not None) for m in eligible},
            "tie_threshold": thr, "tied": tied, "tiebreak_trace": []}
    if len(tied) == 1:
        info["selected"], info["by"] = tied[0], "P_B"
    else:
        sel, by = _tiebreak(tied, runs, cfg, licence_commercial or {}, takes_pose or {}, h8_gain, info)
        info["selected"], info["by"] = sel, by
    k = pb[info["selected"]]
    info["selected_ci"] = clopper_pearson(k, n)
    return info


def _med(vals):
    vals = [v for v in vals if v is not None and v == v]
    return float(np.median(vals)) if vals else float("nan")


def _tiebreak(tied, runs, cfg, lic, pose, h8_gain, info):
    conf = [r for r in runs if r["capture_path"] == "D1-V" and r.get("block") in ("P1", "P2", "P3") and r["duration_s"] == 30 and r["config"] == "C-img"]
    tol = cfg["selection"]["tiebreak_tol_mean_grade"]

    def mean_grade(m):
        """(a) mean over the model's measured 30 s confirmatory D1-V sessions (all 11 scenes): S1-S4 final (human) grade, other scenes
        automatic grade, a failed run = D (stored on the run as ``grade_any``). Higher is better."""
        g = [RANK[r["grade_any"]] if r.get("grade_any") else (RANK["D"] if r["status"] != "OK" else None) for r in conf if r["method"] == m]
        g = [x for x in g if x is not None]
        return float(np.mean(g)) if g else float("nan")

    crit = {
        "a_mean_grade": lambda m: -mean_grade(m),
        "b_lpips_median": lambda m: _med([r.get("lpips") if r["status"] == "OK" else float("inf") for r in conf if r["method"] == m]),
        "c_spd1_median": lambda m: _med([r.get("time_s") if r["status"] == "OK" else float("inf") for r in conf if r["method"] == m]),
        "d_licence": lambda m: 0.0 if lic.get(m, False) else 1.0,
        "e_pose_input": lambda m: 0.0 if pose.get(m, False) else 1.0,
    }
    order = ["a_mean_grade", "b_lpips_median", "c_spd1_median", "d_licence", "e_pose_input"]
    if h8_gain is not None and h8_gain >= cfg["selection"]["h8_lpips_gain_to_move"]:
        order = ["a_mean_grade", "e_pose_input", "b_lpips_median", "c_spd1_median", "d_licence"]
    cands = list(tied)
    for c in order:
        vals = {m: (lambda v: float("inf") if v != v else v)(crit[c](m)) for m in cands}
        best = min(vals.values())
        t = tol if c == "a_mean_grade" else 0.0
        keep = [m for m in cands if vals[m] <= best + t + 1e-12] if best != float("inf") else list(cands)
        info["tiebreak_trace"].append({"criterion": c, "values": vals, "kept": keep})
        cands = keep
        if len(cands) == 1:
            return cands[0], c
    rng = np.random.default_rng(cfg["selection"]["lottery_seed"])
    pick = sorted(cands)[int(rng.integers(0, len(cands)))]
    info["tiebreak_trace"].append({"criterion": "lottery", "kept": [pick], "pool": sorted(cands), "seed": cfg["selection"]["lottery_seed"]})
    return pick, "lottery"


def gate_decision(n_b_g1: int, n_g1: int, speed_ok: bool, cfg: dict, n_b_g2: int | None = None, n_g2: int | None = None) -> dict:
    """8.3 two-stage rule (rc5 names: GS speed, G1 first stage = the 1G block, G2 second stage).

    ``n_g1`` is the PLANNED number of G1 sessions (8). Missing, failed, unmeasured and undetermined sessions are counted as not B (CR-A02/A12).
    """
    g = cfg["gate"]
    out = {"n_b_1g": n_b_g1, "n_1g": n_g1, "ci_1g": clopper_pearson(n_b_g1, n_g1), "speed_ok": speed_ok, "stage": 1}
    if n_b_g1 >= g["pass_g1"]:
        res = "pass"
    elif n_b_g1 <= g["fail_g1"]:
        res = "fail"
    else:
        res = "hold"
        if n_b_g2 is not None:
            out["stage"] = 2
            tot, nn = n_b_g1 + n_b_g2, n_g1 + (n_g2 or g["planned_g2"])
            out.update({"n_b_total": tot, "n_total": nn, "ci_total": clopper_pearson(tot, nn)})
            res = "pass" if tot >= g["pass_g2_total"] else "fail"
        else:
            out["needs_g2"] = True
    out["result_sessions"] = res
    out["result"] = res if (res != "pass" or speed_ok) else "fail_speed"
    return out


def binom_gate_pass(p: float) -> float:
    """Two-stage pass probability under independent Bernoulli(p) sessions (same as p0_gate_sim.binom_pass)."""
    px = stats.binom.pmf(np.arange(9), 8, p)
    p7 = stats.binom.sf(6, 8, p)
    return float(p7 + sum(px[x] * stats.binom.sf(12 - x - 1, 8, p) for x in (5, 6)))


def poisson_binomial_pmf(ps) -> np.ndarray:
    pmf = np.array([1.0])
    for p in ps:
        pmf = np.convolve(pmf, [1 - p, p])
    return pmf


def gate_pass_poisson_binomial(ps_stage1, ps_g2) -> float:
    """Exact two-stage pass probability when sessions have different success probabilities (scene mix)."""
    f1, f2 = poisson_binomial_pmf(ps_stage1), poisson_binomial_pmf(ps_g2)
    p = f1[7:].sum()
    for x in (5, 6):
        p += f1[x] * f2[max(0, 12 - x):].sum()
    return float(p)
