"""Run one synthetic study end to end and the repeated checks (truth recovery, false positives, bad cases)."""
from __future__ import annotations

import time

import numpy as np

from . import config as C
from . import grades as G
from . import pipeline as P
from . import selection as SEL
from . import simulate as S


def run_one(p: S.SimParams, cfg=None, seed=None, fast=True, nboot=600):
    """Generate + analyse one study. The pipeline sees only flattened records and rater rows; truth stays hidden under '_'."""
    cfg = cfg or C.load()
    S.set_tolerance(cfg["early_stop"]["tolerance_s"] if cfg["early_stop"]["tolerance_s"] > 0 else 0.0)
    seed = p.seed if seed is None else seed
    rng = np.random.default_rng(seed)
    world, runs = S.full_dataset(p, rng)
    rater = S.make_rater(runs, p.raters, np.random.default_rng(seed + 1))
    ff = [m for m in cfg["feedforward_methods"] if m in p.models]
    b1_rng = np.random.default_rng(seed + 3)
    out = P.run_study(list(runs), cfg, rater, np.random.default_rng(seed + 2), ff=ff, nboot=nboot, fast=fast,
                      extend=lambda sel: S.add_b1(p, world, b1_rng, runs, sel))
    out["truth"] = {"best_model": max(p.models, key=lambda m: p.model_effect[m]), "model_effect": dict(p.model_effect)}
    out["seed"] = seed
    return out, world
