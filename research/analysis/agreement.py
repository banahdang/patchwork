"""Krippendorff alpha (ordinal / nominal) with session-cluster bootstrap (p0_eval 6.5).

Own implementation via the coincidence matrix; cross-checked against the ``krippendorff`` package in tests.
"""
from __future__ import annotations

import numpy as np


def _delta2(n_c: np.ndarray, level: str) -> np.ndarray:
    k = len(n_c)
    if level == "nominal":
        return 1.0 - np.eye(k)
    if level == "ordinal":
        cs = np.cumsum(n_c)
        d = np.zeros((k, k))
        for c in range(k):
            for e in range(c + 1, k):
                s = cs[e] - (cs[c - 1] if c > 0 else 0.0) - (n_c[c] + n_c[e]) / 2.0
                d[c, e] = d[e, c] = s * s
        return d
    raise ValueError(level)


def unit_coincidence(values, ncat: int, offset: int = 1) -> np.ndarray:
    """Coincidence contribution of one unit (iterable of rater values, NaN/None = missing)."""
    v = [int(x) - offset for x in values if x is not None and x == x]
    m = len(v)
    o = np.zeros((ncat, ncat))
    if m < 2:
        return o
    cnt = np.bincount(v, minlength=ncat).astype(float)
    o = (np.outer(cnt, cnt) - np.diag(cnt)) / (m - 1)
    return o


def alpha_from_coincidence(o: np.ndarray, level: str):
    n_c = o.sum(1)
    n = n_c.sum()
    if n <= 1:
        return float("nan")
    d = _delta2(n_c, level)
    de = (np.outer(n_c, n_c) * d).sum()
    if de == 0:
        return float("nan")
    return float(1.0 - (n - 1) * (o * d).sum() / de)


def alpha(units, level="ordinal", ncat=5, offset=1):
    """units: list of per-unit rater-value lists."""
    o = sum((unit_coincidence(u, ncat, offset) for u in units), np.zeros((ncat, ncat)))
    return alpha_from_coincidence(o, level)


def alpha_ci(units, clusters, level="ordinal", ncat=5, offset=1, nboot=2000, seed=0):
    """Point alpha + percentile 95% CI from a bootstrap that resamples clusters (sessions) with all their units."""
    cl = {}
    for u, c in zip(units, clusters):
        cl.setdefault(c, []).append(u)
    keys = list(cl)
    tens = np.stack([sum((unit_coincidence(u, ncat, offset) for u in cl[k]), np.zeros((ncat, ncat))) for k in keys])
    point = alpha_from_coincidence(tens.sum(0), level)
    rng = np.random.default_rng(seed)
    cnt = rng.multinomial(len(keys), np.full(len(keys), 1.0 / len(keys)), size=nboot)
    boots = np.array([alpha_from_coincidence(np.tensordot(c, tens, axes=1), level) for c in cnt])
    boots = boots[~np.isnan(boots)]
    lo, hi = (np.percentile(boots, [2.5, 97.5]) if len(boots) > 10 else (float("nan"),) * 2)
    return {"alpha": point, "ci_low": float(lo), "ci_high": float(hi), "n_units": len(units), "n_clusters": len(keys)}


def judge(point: float, ci_low: float, cfg: dict) -> str:
    """6.5 decision table -> 'reliable' | 'tentative' | 'insufficient'."""
    a = cfg["alpha"]
    if point != point:
        return "insufficient"
    if point >= a["reliable_point"] and ci_low >= a["reliable_ci_low"]:
        return "reliable"
    if point >= a["tentative_point"]:
        return "tentative"
    return "insufficient"


def flag_agreement(units, prevalence_min=0.10):
    """Defect flags (6.5): prevalence = share of units where >=1 rater checked. Below 10% report raw agreement."""
    valid = [[x for x in u if x is not None and x == x] for u in units]
    valid = [u for u in valid if len(u) >= 2]
    if not valid:
        return {"prevalence": float("nan"), "use_alpha": False, "raw_agreement": float("nan"), "all_checked": 0}
    prev = float(np.mean([any(x == 1 for x in u) for u in valid]))
    raw = float(np.mean([len(set(u)) == 1 for u in valid]))
    allc = int(sum(all(x == 1 for x in u) for u in valid))
    return {"prevalence": prev, "use_alpha": prev >= prevalence_min, "raw_agreement": raw, "all_checked": allc}
