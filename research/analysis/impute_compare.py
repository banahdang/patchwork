"""CR-A10: compare ways of counting a failed run in the place-level tests (p0_eval 9.5, rc5).

Question: which rule keeps the false-positive rate near 5 % when nothing differs, keeps power, and does not let one failure decide a test?
Only run-level tests are needed (no human rating), so every scenario draws full synthetic studies and runs H1 (6 pairs), H2 and H4a.
Synthetic data only. python3 -m research.analysis.impute_compare --reps 300 --out FILE.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import multiprocessing as mp
import time

import numpy as np

from . import config as C
from . import inference as INF
from . import simulate as S

MODES = ("const", "worst_ok", "trunc95", "trunc90", "pooled_rank", "drop")


def _imp(cfg, name):
    if name.startswith("trunc"):
        return {**cfg["impute"], "mode": "trunc", "trunc_quantile": int(name[5:]) / 100.0}
    return {**cfg["impute"], "mode": name}
FF4 = ["FF-MA", "FF-DA3", "FF-VG", "FF-PI3"]


def scenario_params(name: str) -> S.SimParams:
    if name == "null_equal_fail_2pct":
        return S.null_params(equal_fail=True)
    if name == "null_equal_fail_8pct":
        p = S.null_params(equal_fail=True)
        p.fail_prob = {"*": 0.08}
        return p
    if name == "null_quality_hetero_fail":      # same quality when a run succeeds, different failure rates: reliability differs for real
        p = S.null_params(equal_fail=True)
        p.fail_prob = {"FF-MA": 0.01, "FF-DA3": 0.04, "FF-VG": 0.01, "FF-PI3": 0.10, "*": 0.02}
        return p
    if name == "effects_equal_fail":
        p = S.SimParams()
        p.fail_prob = {"*": 0.02}
        return p
    if name == "effects_hetero_fail":
        p = S.SimParams()
        p.fail_prob = {"FF-MA": 0.01, "FF-DA3": 0.04, "FF-VG": 0.01, "FF-PI3": 0.10, "*": 0.02}
        return p
    raise KeyError(name)


def _tests(runs, mode, cfg):
    conf = [r for r in runs if r["capture_path"] == "D1-V" and r["block"] in ("P1", "P2", "P3") and r["method"] in FF4]
    table = INF.LossTable(conf, "lpips", _imp(cfg, mode))
    sess = sorted({r["session_id"] for r in conf})
    out = {}
    for a, b in itertools.combinations(FF4, 2):
        d = INF.session_diffs(table, sess, (a, "C-img", 30), (b, "C-img", 30))
        _, dm = INF.place_means(table, d)
        out[f"{a}-{b}"] = INF.signflip_p(dm)
    return out


def _one(args):
    name, seed, cfg = args
    p = scenario_params(name)
    rng = np.random.default_rng(seed)
    world, runs = S.full_dataset(p, rng, with_g2=False)
    return {m: _tests(runs, m, cfg) for m in MODES}


def run(reps=300, procs=2, seed0=31000, names=None, alpha=0.05):
    cfg = C.load()
    names = names or ["null_equal_fail_2pct", "null_equal_fail_8pct", "null_quality_hetero_fail", "effects_equal_fail", "effects_hetero_fail"]
    res = {}
    for nm in names:
        jobs = [(nm, seed0 + i, cfg) for i in range(reps)]
        with mp.get_context("fork").Pool(procs) as pool:
            out = pool.map(_one, jobs, chunksize=5)
        res[nm] = {}
        for m in MODES:
            pv = np.array([[o[m][k] for k in o[m]] for o in out])        # reps x 6 pairs
            res[nm][m] = {"per_test_reject": float((pv < alpha).mean()), "any_of_6_reject": float((pv < alpha).any(1).mean()),
                          "holm_any": float(np.mean([min(INF.holm(list(r))) < alpha for r in pv])),
                          "per_pair": {k: float((pv[:, i] < alpha).mean()) for i, k in enumerate(next(iter(out))[m] if False else out[0][m])}}
    return res


def leverage(seed=5):
    """One failed run in one place: how large is its effect on a 3-session place mean, in units of the SD of normal place-mean differences?"""
    cfg = C.load()
    p = S.null_params(equal_fail=True)
    rng = np.random.default_rng(seed)
    world, runs = S.full_dataset(p, rng, with_g2=False)
    conf = [r for r in runs if r["capture_path"] == "D1-V" and r["block"] in ("P1", "P2", "P3") and r["method"] in FF4 and r["status"] == "OK" and r["duration_s"] == 30]
    out = {}
    for m in MODES:
        if m == "drop":
            continue
        t = INF.LossTable([r for r in conf], "lpips", _imp(cfg, m))
        sess = sorted({r["session_id"] for r in conf})
        d = INF.session_diffs(t, sess, ("FF-MA", "C-img", 30), ("FF-VG", "C-img", 30))
        _, dm = INF.place_means(t, d)
        sd = float(np.std(dm, ddof=1))
        lo = np.array(sorted(t.v.values()))
        pen = (t.fail_value - float(np.median(lo))) / 3.0       # one failure in a 3-session place mean
        out[m] = {"fail_value": float(t.fail_value), "place_mean_shift_in_sd": float(pen / sd), "sd_place_mean_diff": sd}
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=300)
    ap.add_argument("--out", required=True)
    ap.add_argument("--procs", type=int, default=2)
    a = ap.parse_args()
    t0 = time.time()
    r = {"reps": a.reps, "scenarios": run(a.reps, a.procs), "leverage": leverage(), "seconds": time.time() - t0}
    json.dump(r, open(a.out, "w"), indent=1)
    print("done", time.time() - t0)
