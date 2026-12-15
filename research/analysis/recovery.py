"""Truth-recovery checks over many synthetic studies (T-011b): model selection, gate, false positives, bad cases."""
from __future__ import annotations

import multiprocessing as mp
from collections import Counter

import numpy as np

from . import config as C
from . import grades as G
from . import human as H
from . import rehearsal as R
from . import selection as SEL
from . import simulate as S

# ----------------------------------------------------------------- true probabilities from a large fresh sample
_P_CACHE = {}


def true_b_probs(p: S.SimParams, cfg, n_per=1500, seed=777, use_a=True, use_g=True):
    """P(final grade >= B, human kind) for every (model, scene S1-S4, mode) using fresh places, the same observation process,
    the same virtual panel and the same grading code. Early stops and failures included (a missing 30 s run counts as not-B).
    Returns {(model, scene, mode): prob}."""
    key = (id(p), n_per, seed)
    rng = np.random.default_rng(seed)
    out = {}
    q = p.copy(early_stop_prob=p.early_stop_prob, sfm_fail_prob=dict(p.sfm_fail_prob))
    sessions, place_u = [], {}
    k = 0
    for sc in ("S1", "S2", "S3", "S4"):
        for mo in ("M1", "M2", "M3"):
            for i in range(n_per):
                k += 1
                s = {"session_id": f"T{k:06d}", "place_id": f"T{k}", "region": "se-malmo", "scene": sc, "mode": mo, "capture_path": "D1-V",
                     "block": "P1", "pose_source": "sfm"}
                S._decorate_session(s, q, rng)
                sessions.append(s)
                place_u[s["place_id"]] = float(rng.normal(0, q.sd_place))
    world = {"sessions": sessions, "place_u": place_u}
    raw = S.gen_runs(q, world, rng, methods=q.models, durations=(30,), blocks=["P1"])
    runs = [S.flatten(r) for r in raw]
    # rate every OK run with the virtual panel
    items = [{"item_id": f"{i:08d}", "session_id": r["session_id"], "method": r["method"], "config": r["config"], "duration_s": r["duration_s"]}
             for i, r in enumerate(runs) if r["status"] == "OK"]
    idx = {(r["session_id"], r["method"], r["config"], r["duration_s"]): r for r in runs}
    rbi = {i["item_id"]: idx[(i["session_id"], i["method"], i["config"], i["duration_s"])] for i in items}
    rows = S.simulate_ratings(items, rbi, q.raters, rng)
    agg = H.aggregate(rows)
    cnt, tot = Counter(), Counter()
    for i in items:
        r = rbi[i["item_id"]]
        g = G.grade_variants(r, agg.get(i["item_id"]), cfg, use_a, use_g)
        cnt[(r["method"], r["scene"], r["mode"])] += int(G.at_least(g["final"], "B") and g["kind"] == "human")
    for sc in ("S1", "S2", "S3", "S4"):
        for mo in ("M1", "M2", "M3"):
            for m in q.models:
                out[(m, sc, mo)] = cnt[(m, sc, mo)] / n_per
    return out


def true_pb_expected(probs, models, scenes=("S1", "S2", "S3", "S4"), modes=("M1", "M2", "M3"), places=2):
    return {m: sum(probs[(m, s, mo)] * places for s in scenes for mo in modes) for m in models}


# ----------------------------------------------------------------- one replicate (worker)
def _rep(args):
    p, cfg, seed = args
    try:
        out, _ = R.run_one(p, cfg, seed=seed, fast=True, nboot=150)
    except Exception as e:  # keep the loop alive; the error is counted
        return {"error": repr(e), "seed": seed}
    t = out["tests"]["tests"] if out.get("tests") else []
    return {"seed": seed, "selected": out.get("selected"), "tied": out["selection"]["tied"] if out.get("selection") else None,
            "by": out["selection"]["by"] if out.get("selection") else None,
            "pb": out["selection"]["p_b"] if out.get("selection") else None, "n_sel": out["selection"]["n_sessions"] if out.get("selection") else None,
            "gate": out.get("gate", {}).get("result"), "gate_stage": out.get("gate", {}).get("stage"), "n_b_1g": out.get("gate", {}).get("n_b_1g"),
            "scope": out.get("confirm_a_scope", {}).get("scope"), "minutes": out.get("workload", {}).get("minutes_at_1.5"),
            "tests": [(x["name"], x["hypothesis"], x["family"], x["p_raw"], x.get("p_holm")) for x in t],
            "alpha_q1": out["pilot_alpha"].get("Q1", {}).get("alpha") if out.get("pilot_alpha") else None,
            "alpha_q1_j": out["pilot_alpha"].get("Q1", {}).get("judgement") if out.get("pilot_alpha") else None,
            "recal": out.get("recalibrated"), "use_a": out.get("use_g_a"), "use_g": out.get("use_g_g"),
            "early_share": out["early_stop"]["early_share"], "elig": [e["eligible"] for e in out.get("eligibility", [])]}


def replicate(p: S.SimParams, cfg, n: int, seed0=1000, procs=2):
    jobs = [(p, cfg, seed0 + i) for i in range(n)]
    if procs > 1:
        with mp.get_context("fork").Pool(procs) as pool:
            res = pool.map(_rep, jobs, chunksize=4)
    else:
        res = [_rep(j) for j in jobs]
    return res


# ----------------------------------------------------------------- summaries
def summarize_selection(res, p: S.SimParams, probs=None, models=None):
    ok = [r for r in res if "error" not in r and r["selected"]]
    best = max(p.models, key=lambda m: p.model_effect[m])
    top = sorted(p.models, key=lambda m: -p.model_effect[m])
    n = len(ok)
    c = Counter(r["selected"] for r in ok)
    tied_top2 = {m for m in p.models if abs(p.model_effect[m] - p.model_effect[best]) < 1e-9}
    return {"n": n, "errors": len(res) - len(ok), "best": best, "p_best": c[best] / n if n else float("nan"), "p_top_tie_group": sum(c[m] for m in tied_top2) / n if n else float("nan"),
            "counts": dict(c), "by": dict(Counter(r["by"] for r in ok)), "mean_n_sessions": float(np.mean([r["n_sel"] for r in ok])) if ok else float("nan"),
            "p_tie": float(np.mean([len(r["tied"]) > 1 for r in ok])) if ok else float("nan"), "scope": dict(Counter(r["scope"] for r in ok))}


def summarize_gate(res, probs, p: S.SimParams):
    """Empirical gate pass rate vs the analytic pass probability implied by the true per-scene B-rate of the selected model."""
    ok = [r for r in res if "error" not in r and r["selected"]]
    emp = np.array([r["gate"] == "pass" for r in ok], float)
    ana, nominal = [], []
    for r in ok:
        ps = [probs[(r["selected"], sc, "M1")] for sc in ("S1", "S2", "S3", "S4") for _ in range(2)]
        ana.append(SEL.gate_pass_poisson_binomial(ps, ps))
        nominal.append(SEL.binom_gate_pass(float(np.mean(ps))))
    n = len(ok)
    return {"n": n, "empirical_pass": float(emp.mean()), "empirical_se": float(emp.std(ddof=1) / np.sqrt(n)), "analytic_poisson_binomial": float(np.mean(ana)),
            "analytic_binomial_p0_gate_sim": float(np.mean(nominal)), "mean_true_p_sel": float(np.mean([np.mean([probs[(r["selected"], sc, "M1")] for sc in ("S1", "S2", "S3", "S4")]) for r in ok])),
            "hold_rate": float(np.mean([r["gate_stage"] == 2 for r in ok])), "results": dict(Counter(r["gate"] for r in ok))}


def summarize_false_positive(res, alpha=0.05):
    ok = [r for r in res if "error" not in r and r["selected"]]
    names = sorted({t[0].split(" (")[0] if t[1] in ("H4a", "H4b", "H4c", "H2", "H3", "H5", "H7") else t[0] for r in ok for t in r["tests"]})
    per = {}
    fam = {}
    for r in ok:
        fams = {}
        for name, hyp, f, praw, ph in r["tests"]:
            key = name.split(" (")[0]
            per.setdefault(key, []).append(praw < alpha if praw == praw else False)
            if ph == ph:
                fams.setdefault(f, []).append(ph < alpha)
        for f, v in fams.items():
            fam.setdefault(f, []).append(any(v))
    n = len(ok)
    return {"n": n, "per_test_rate": {k: float(np.mean(v)) for k, v in per.items()}, "per_test_mean": float(np.mean([np.mean(v) for v in per.values()])),
            "family_fwer": {f: float(np.mean(v)) for f, v in fam.items()}}
