"""Pre-registered hypothesis tests (p0_eval 9.1-9.6): place-level exact sign-flip permutation tests.

Unit of analysis = place (scene x location). Session differences are averaged within place, then a sign-flip test
is run on the place means. Failed runs are imputed (9.5). Holm per family (9.4).
"""
from __future__ import annotations

import itertools
from collections import defaultdict

import numpy as np
from scipy import stats

EXACT_MAX_N = 16
NFLIP = 40000
_SIGNS: dict[int, np.ndarray] = {}


def _signs(n: int) -> tuple[np.ndarray, bool]:
    if n in _SIGNS:
        return _SIGNS[n], n <= EXACT_MAX_N
    if n <= EXACT_MAX_N:
        idx = np.arange(2 ** n, dtype=np.int64)
        s = 1.0 - 2.0 * ((idx[:, None] >> np.arange(n)) & 1).astype(np.float32)
    else:
        s = 1.0 - 2.0 * np.random.default_rng(20261123 + n).integers(0, 2, (NFLIP, n)).astype(np.float32)
    _SIGNS[n] = s
    return s, n <= EXACT_MAX_N


def signflip_p(d, alt: str = "two-sided") -> float:
    """Sign-flip permutation p for H0: place-mean differences are symmetric about 0. Statistic = mean(d)."""
    d = np.asarray(d, float)
    n = len(d)
    if n < 2:
        return float("nan")
    s, exact = _signs(n)
    t = (s @ d.astype(np.float32)) / n
    t0 = float(d.mean())
    eps = 1e-6 * (np.abs(d).max() + 1e-12)
    if alt == "two-sided":
        c = int((np.abs(t) >= abs(t0) - eps).sum())
    elif alt == "greater":
        c = int((t >= t0 - eps).sum())
    else:
        c = int((t <= t0 + eps).sum())
    return c / len(t) if exact else (1 + c) / (1 + len(t))


def hodges_lehmann(d) -> float:
    d = np.asarray(d, float)
    i, j = np.triu_indices(len(d))
    return float(np.median((d[i] + d[j]) / 2.0))


def signflip_ci(d, level=0.95) -> tuple[float, float]:
    """CI by inverting the sign-flip test of mean(d - mu) (bisection on mu)."""
    d = np.asarray(d, float)
    a = 1 - level
    m = float(d.mean())
    span = float(np.abs(d - m).max()) + 1e-9

    def p(mu):
        return signflip_p(d - mu)

    def edge(direction):
        lo, hi = m, m + direction * 3 * span
        if p(hi) > a:
            return hi
        for _ in range(22):
            mid = (lo + hi) / 2
            if p(mid) > a:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    return edge(-1), edge(+1)


def holm(pvals: list[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values (monotone)."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: (pvals[i] != pvals[i], pvals[i]))
    adj = [float("nan")] * m
    run = 0.0
    for r, i in enumerate(order):
        if pvals[i] != pvals[i]:
            continue
        run = max(run, min(1.0, (m - r) * pvals[i]))
        adj[i] = run
    return adj


def bh(pvals: list[float]) -> list[float]:
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    prev = 1.0
    for r in range(m - 1, -1, -1):
        i = order[r]
        prev = min(prev, pvals[i] * m / (r + 1))
        adj[i] = prev
    return adj


# ---------------------------------------------------------------- data access
METRIC_SIGN = {"lpips": +1, "psnr": -1, "ssim": -1, "psnr_cc": -1}  # loss = sign * value (lower loss = better)


IMPUTE_MODES = ("const", "worst_ok", "trunc", "pooled_rank", "drop")


class LossTable:
    """session x method x config x duration -> loss value (lower = better). Missing = absent key.

    A run that is not OK has no output to score; 9.5 (rc5, CR-A10) treats it as the worst outcome without letting one failure dominate:

    * ``trunc`` (rc5 primary candidate): every loss is capped at the ``trunc_quantile`` of the pooled OK losses; a failure takes the cap.
      Stays in LPIPS units, so p, mean and CI describe one statistic, and one failure moves a place mean by at most (cap - typical).
    * ``pooled_rank``: every loss -> its percentile among pooled OK losses (failure = 1.0). Bounded, unit-free.
    * ``const``: rc4 rule, failure = max(1.0, worst OK) (LPIPS) -- one failure outweighs ~6 SD of a normal pair difference.
    * ``worst_ok``: failure = worst observed OK loss.
    * ``drop``: failures are absent (pairs with a failure drop out); conditional on success, reported as sensitivity.
    """

    def __init__(self, runs, metric="lpips", impute=None):
        impute = dict(impute or {"mode": "trunc", "const_value": 1.0, "trunc_quantile": 0.95})
        if not isinstance(impute, dict):
            impute = {"mode": "const", "const_value": float(impute), "trunc_quantile": 0.95}
        mode = impute.get("mode", "trunc")
        assert mode in IMPUTE_MODES, mode
        sg = METRIC_SIGN[metric]
        ok_runs = [r for r in runs if r.get("status") == "OK" and r.get(metric) is not None and r[metric] == r[metric]]
        ok = np.array(sorted(sg * r[metric] for r in ok_runs)) if ok_runs else np.array([])
        worst = float(ok.max()) if len(ok) else float(impute.get("const_value", 1.0))
        cap = float(np.quantile(ok, impute.get("trunc_quantile", 0.95))) if len(ok) else worst

        def tf(x):
            if mode == "trunc":
                return min(x, cap)
            if mode == "pooled_rank":
                lo = np.searchsorted(ok, x, "left")
                hi = np.searchsorted(ok, x, "right")
                return float((lo + hi) / 2.0 / len(ok))
            return x

        if mode == "const":
            fail_val = max(impute.get("const_value", 1.0), worst) if metric == "lpips" else worst
        elif mode == "worst_ok":
            fail_val = worst
        elif mode == "trunc":
            fail_val = cap
        elif mode == "pooled_rank":
            fail_val = 1.0
        else:
            fail_val = None
        self.mode, self.fail_value, self.cap = mode, fail_val, cap
        vals = {}
        for r in runs:
            key = (r["session_id"], r["method"], r["config"], r["duration_s"])
            if r.get("status") != "OK":
                if fail_val is not None:
                    vals[key] = fail_val
            elif r.get(metric) is not None and r[metric] == r[metric]:
                vals[key] = tf(sg * r[metric])
        self.v = vals
        self.sess = {}
        for r in runs:
            self.sess[r["session_id"]] = r


def place_means(table: LossTable, diffs: dict[str, float]) -> tuple[list[str], np.ndarray]:
    by = defaultdict(list)
    for s, d in diffs.items():
        by[table.sess[s]["place_id"]].append(d)
    places = sorted(by)
    return places, np.array([np.mean(by[p]) for p in places])


WITH_CI = [True]


def _result(name, family, places, d, alt="two-sided", note=""):
    """CR-A18: the tested statistic is the mean of place means; the estimate is that mean, the CI inverts the same test.
    The Hodges-Lehmann estimate is reported next to it (``hl``) and never used for a decision."""
    d = np.asarray(d, float)
    if len(d) < 2:
        return {"name": name, "family": family, "n_places": len(d), "est": float("nan"), "hl": float("nan"), "ci": (float("nan"),) * 2,
                "p_raw": float("nan"), "alt": alt, "note": note or "too few places"}
    ci = signflip_ci(d) if (alt == "two-sided" and WITH_CI[0]) else (float("nan"), float("nan"))
    return {"name": name, "family": family, "n_places": len(d), "est": float(d.mean()), "hl": hodges_lehmann(d), "mean": float(d.mean()), "ci": ci,
            "p_raw": signflip_p(d, alt), "alt": alt, "note": note}


def session_diffs(table, sessions, fa, fb):
    """fa, fb: (method, config, duration). Returns {session: loss_a - loss_b} where both exist."""
    out = {}
    for s in sessions:
        a = table.v.get((s, *fa))
        b = table.v.get((s, *fb))
        if a is not None and b is not None:
            out[s] = a - b
    return out


def label_exchange_p(core: np.ndarray, hard: np.ndarray, nmax_exact=300000, seed=1) -> float:
    """H5: one-sided (hard worse). Statistic mean(hard) - mean(core); labels permuted across places."""
    allv = np.concatenate([core, hard])
    n, k = len(allv), len(hard)
    t0 = hard.mean() - core.mean()
    from math import comb
    if comb(n, k) <= nmax_exact:
        idx = np.array(list(itertools.combinations(range(n), k)))
        mask = np.zeros((len(idx), n), bool)
        np.put_along_axis(mask, idx, True, axis=1)
        h = (allv * mask).sum(1) / k
        c = (allv * ~mask).sum(1) / (n - k)
        t = h - c
        return float((t >= t0 - 1e-12).mean())
    rng = np.random.default_rng(seed)
    cnt = 0
    for _ in range(20000):
        perm = rng.permutation(n)
        t = allv[perm[:k]].mean() - allv[perm[k:]].mean()
        cnt += t >= t0 - 1e-12
    return (1 + cnt) / 20001


def run_tests(runs, selected, cfg, metric="lpips", exclude=None, ff_methods=None, b1_method="B1", with_ci=True, impute=None) -> dict:
    """H1-H5, H7 (+ Holm per family) on D1-V confirmatory sessions (block P1/P2/P3). ``exclude(session_run)`` drops sessions."""
    conf = [r for r in runs if r.get("capture_path") == "D1-V" and r.get("block") in ("P1", "P2", "P3")]
    if exclude is not None:
        conf = [r for r in conf if not exclude(r)]
    table = LossTable(conf, metric, impute or cfg["impute"])
    WITH_CI[0] = with_ci
    sessions = sorted({r["session_id"] for r in conf})
    s_mode = {r["session_id"]: r["mode"] for r in conf}
    s_scene = {r["session_id"]: r["scene"] for r in conf}
    ff = ff_methods or sorted({r["method"] for r in conf if r["method"] in cfg["feedforward_methods"]})
    out = []
    # H1: all model pairs, 30 s, C-img
    for a, b in itertools.combinations(ff, 2):
        d = session_diffs(table, sessions, (a, "C-img", 30), (b, "C-img", 30))
        pl, dm = place_means(table, d) if d else ([], np.array([]))
        out.append({**_result(f"H1 {a} - {b}", "F1", pl, dm), "hypothesis": "H1"})
    # H2, H3 (selected model, 30 s): per place M2-M1, M3-M1
    sel30 = (selected, "C-img", 30)
    by_place = defaultdict(dict)
    for s in sessions:
        v = table.v.get((s, *sel30))
        if v is not None:
            by_place[table.sess[s]["place_id"]][s_mode[s]] = v
    for hid, m in (("H2", "M2"), ("H3", "M3")):
        d = np.array([v[m] - v["M1"] for v in by_place.values() if "M1" in v and m in v])
        out.append({**_result(f"{hid} {m} - M1 ({selected})", "F2", [], d), "hypothesis": hid})
    # H4a, H4b, H4c
    s15, s30, s60 = ((selected, "C-img", t) for t in (15, 30, 60))
    d_a = session_diffs(table, sessions, s15, s30)          # L15 - L30 (>0 means 30 s better)
    d_b = session_diffs(table, sessions, s30, s60)          # L30 - L60
    for hid, d in (("H4a", d_a), ("H4b", d_b)):
        pl, dm = place_means(table, d) if d else ([], np.array([]))
        out.append({**_result(f"{hid} ({selected})", "F3", pl, dm), "hypothesis": hid})
    both = {s: d_a[s] - d_b[s] for s in d_a if s in d_b}
    pl, dm = place_means(table, both) if both else ([], np.array([]))
    out.append({**_result(f"H4c ({selected})", "F3", pl, dm, alt="greater"), "hypothesis": "H4c"})
    # H5: hard outdoor vs core outdoor place means (selected model, 30 s, all modes)
    pm = defaultdict(list)
    for s in sessions:
        v = table.v.get((s, *sel30))
        if v is not None:
            pm[(table.sess[s]["place_id"], s_scene[s])].append(v)
    core = np.array([np.mean(v) for (p, sc), v in pm.items() if sc in cfg["core_scenes"]])
    hard = np.array([np.mean(v) for (p, sc), v in pm.items() if sc in cfg["hard_outdoor_scenes"]])
    if len(core) >= 2 and len(hard) >= 1:
        out.append({"name": f"H5 hard outdoor - core ({selected})", "family": "F5", "hypothesis": "H5", "n_places": len(core) + len(hard),
                    "est": float(hard.mean() - core.mean()), "ci": (float("nan"),) * 2, "p_raw": label_exchange_p(core, hard),
                    "alt": "greater", "note": f"{len(core)} core vs {len(hard)} hard places"})
    # H7: B1 vs selected, 30 s
    b1 = (b1_method, "C-img", 30)
    if any(k[1] == b1_method for k in table.v):
        d = session_diffs(table, sessions, b1, sel30)
        pl, dm = place_means(table, d) if d else ([], np.array([]))
        out.append({**_result(f"H7 B1 - {selected}", "F4", pl, dm), "hypothesis": "H7"})
    # Holm within family
    fams = defaultdict(list)
    for i, t in enumerate(out):
        fams[t["family"]].append(i)
    for fam, idx in fams.items():
        adj = holm([out[i]["p_raw"] for i in idx])
        for i, a in zip(idx, adj):
            out[i]["p_holm"] = a
            out[i]["family_size"] = len(idx)
    WITH_CI[0] = True
    return {"tests": out, "metric": metric, "n_sessions": len(sessions), "selected": selected,
            "fail_value": table.fail_value, "impute_mode": table.mode}


def sa13_wilcoxon(runs, selected, cfg, metric="lpips", ff_methods=None) -> list[dict]:
    """SA13: session-level Wilcoxon (rc2 primary) for H1 pairs, H2/H3, H4a/b. Failed runs imputed as worst."""
    conf = [r for r in runs if r.get("capture_path") == "D1-V" and r.get("block") in ("P1", "P2", "P3")]
    table = LossTable(conf, metric, {"mode": "pooled_rank"})   # SA13: a failure takes the worst rank (9.5)
    sessions = sorted({r["session_id"] for r in conf})
    ff = ff_methods or sorted({r["method"] for r in conf if r["method"] in cfg["feedforward_methods"]})
    res = []

    def w(name, d):
        d = np.array(list(d.values()))
        if len(d) < 6 or np.all(d == 0):
            res.append({"name": name, "n": len(d), "p": float("nan")})
        else:
            res.append({"name": name, "n": len(d), "p": float(stats.wilcoxon(d, zero_method="wilcox").pvalue)})

    for a, b in itertools.combinations(ff, 2):
        w(f"H1 {a} - {b}", session_diffs(table, sessions, (a, "C-img", 30), (b, "C-img", 30)))
    w("H4a", session_diffs(table, sessions, (selected, "C-img", 15), (selected, "C-img", 30)))
    w("H4b", session_diffs(table, sessions, (selected, "C-img", 30), (selected, "C-img", 60)))
    return res


def spearman_cluster(x, y, clusters, nboot=2000, seed=0) -> dict:
    """H6: Spearman rho with session-cluster bootstrap CI; one-sided p for rho < 0 = share of bootstrap rho >= 0."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    ok = ~(np.isnan(x) | np.isnan(y))
    x, y, c = x[ok], y[ok], np.asarray(clusters)[ok]
    if len(x) < 5:
        return {"rho": float("nan"), "ci": (float("nan"),) * 2, "p_neg": float("nan"), "n": int(len(x))}
    rho = float(stats.spearmanr(x, y).statistic)
    keys = sorted(set(c))
    idx = {k: np.where(c == k)[0] for k in keys}
    rng = np.random.default_rng(seed)
    bs = []
    for _ in range(nboot):
        pick = rng.integers(0, len(keys), len(keys))
        ii = np.concatenate([idx[keys[j]] for j in pick])
        if np.ptp(x[ii]) == 0 or np.ptp(y[ii]) == 0:
            continue
        bs.append(stats.spearmanr(x[ii], y[ii]).statistic)
    bs = np.array(bs)
    return {"rho": rho, "ci": (float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))), "p_neg": float((bs >= 0).mean()),
            "n": int(len(x)), "n_clusters": len(keys)}
