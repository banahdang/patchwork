"""Method registry. Imports of upstream packages happen only inside ``load()`` / ``run()``."""

from __future__ import annotations

from recon.eval.methods import anysplat, da3, gsplat_train, mapanything, pi3, vggt
from recon.eval.methods.base import MethodSpec
from recon.eval.methods.synthetic import LEVELS, spec_for

SPECS: dict[str, MethodSpec] = {
    mapanything.SPEC.code: mapanything.SPEC,
    da3.SPEC.code: da3.SPEC,
    vggt.SPEC.code: vggt.SPEC,
    pi3.SPEC.code: pi3.SPEC,
    anysplat.SPEC.code: anysplat.SPEC,
    gsplat_train.SPEC_B1.code: gsplat_train.SPEC_B1,
    gsplat_train.SPEC_B2.code: gsplat_train.SPEC_B2,
    gsplat_train.SPEC_XREF.code: gsplat_train.SPEC_XREF,  # T-017 exploratory (FF + short gsplat), not a p0_eval method
}
SYNTHETIC = {code: spec_for(code) for code in LEVELS}

# first wave on the server (phase 1) and the later additions
PHASE1 = ["FF-MA", "FF-DA3", "FF-VG", "FF-PI3"]
PHASE2 = ["FF-AS"]
BASELINES = ["B2", "B1"]
EXPLORE = ["X-REF"]


def all_specs() -> dict[str, MethodSpec]:
    return {**SPECS, **SYNTHETIC}


def make(code: str, **kw):
    """Instantiate a wrapper. kw: weights=..., truth=..., init_dir=..., sfm_dir=..."""
    if code in SYNTHETIC:
        from recon.eval.methods.synthetic import SyntheticMethod

        return SyntheticMethod(code, kw.get("truth"))
    if code == "FF-MA":
        return mapanything.MapAnythingMethod(kw.get("weights"))
    if code == "FF-DA3":
        return da3.DA3Method(kw.get("weights"))
    if code == "FF-VG":
        return vggt.VGGTMethod(kw.get("weights"))
    if code == "FF-PI3":
        return pi3.Pi3Method(kw.get("weights"))
    if code == "FF-AS":
        return anysplat.AnySplatMethod(kw.get("weights"))
    if code in ("B1", "B2", "X-REF"):
        return gsplat_train.GsplatTrainer(code, kw.get("init_dir"), kw.get("sfm_dir"), kw.get("steps"))
    raise KeyError(f"unknown method {code}; known: {sorted(all_specs())}")
