"""Synthetic P0 results with known truth (T-011b). NOT real data.

Result records follow the harness JSON (``p0-eval-result/1.0-draft``) plus the appendix-A fields the harness does not emit yet
(``place_id``, ``gate_block``, ``block``, ``dt_m1_min``, ``dlum``). Hidden truth lives under keys starting with ``_`` and is never read by the analysis.

Latent quality q (SD units) = base + model + scene + mode + duration + place + session + model x place + model x session (+ noise).
Observables (LPIPS, PSNR, C2C, human scores) are monotone functions of q plus independent noise, so grades combined by min() show the
min-rule asymmetry described in p0_eval 7.2.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import human as H

MODELS = ["FF-MA", "FF-DA3", "FF-VG", "FF-PI3", "FF-AS"]
SCENES = [f"S{i}" for i in range(1, 12)]
FACADE_SCENES = {"S1", "S3", "S4", "S8"}


@dataclass
class RaterSpec:
    rater_id: str
    bias: float = 0.0       # strictness (negative = strict), in Q1 score units
    noise: float = 0.6      # per-rating noise SD, score units
    random: bool = False    # answers uniformly at random (bad case)
    render_fail: float = 0.015
    minutes_per_item: float = 1.3


@dataclass
class SimParams:
    seed: int = 20261215
    models: list = field(default_factory=lambda: list(MODELS))
    model_effect: dict = field(default_factory=lambda: {"FF-MA": 0.0, "FF-DA3": -0.45, "FF-VG": 0.40, "FF-PI3": 0.15, "FF-AS": -0.25})
    base: float = 0.55
    scene_diff: dict = field(default_factory=lambda: {"S1": 0.0, "S2": 0.1, "S3": 0.0, "S4": -0.1, "S5": -0.8, "S6": -0.2, "S7": -1.0,
                                                    "S8": -0.7, "S9": -0.2, "S10": -0.1, "S11": 0.1, "S12": -0.8})
    mode_delta: dict = field(default_factory=lambda: {"M1": 0.0, "M2": -0.30, "M3": -0.15})
    dur_delta: dict = field(default_factory=lambda: {15: -0.35, 30: 0.0, 60: 0.20})
    b1_gain: float = 0.45
    pose_gain: float = 0.30   # C-pose minus C-img (H8 truth), D1-N only
    sd_place: float = 0.50
    sd_session: float = 0.39
    sd_model_place: float = 0.30
    sd_model_session: float = 0.65
    sd_dur: float = 0.18
    fail_prob: dict = field(default_factory=lambda: {"FF-AS": 0.06, "*": 0.015})
    early_stop_prob: float = 0.05
    early_stop_m3_extra: float = 0.05
    sfm_fail_prob: dict = field(default_factory=lambda: {"S5": 0.30, "S9": 0.15, "*": 0.04})
    align_fail_prob: float = 0.04
    scale_unobs_prob: dict = field(default_factory=lambda: {"S2": 0.5, "S5": 0.6, "*": 0.1})
    horiz_unobs_prob: float = 0.15
    points_missing_prob: float = 0.02
    all_sfm_fail_scene: str | None = None   # bad case: every session of this scene fails SfM
    full_duration_s: float = 60.0            # container duration of a clip that was not stopped early (rc4 sim used 59.75 = 4 fps PTS of the last frame)
    zz_misc_scenes: tuple = ()               # rc5: single region (HD-30); the rc4 rehearsal put S8 and S10 into zz-misc
    raters: list = field(default_factory=lambda: [RaterSpec("R1", -0.30, 0.40), RaterSpec("R2", 0.0, 0.45), RaterSpec("R3", 0.25, 0.60)])
    human_item_sd: float = 0.35
    time_base_s: dict = field(default_factory=lambda: {"FF-MA": 14.0, "FF-DA3": 7.0, "FF-VG": 5.0, "FF-PI3": 9.0, "FF-AS": 22.0})
    null: bool = False

    def copy(self, **kw):
        c = copy.deepcopy(self)
        for k, v in kw.items():
            setattr(c, k, v)
        return c


def null_params(equal_fail: bool = True, **kw) -> SimParams:
    """No model, mode, duration, scene or B1 effects: every H1-H5/H7 null is true.
    ``equal_fail``: every model fails at the same rate (otherwise "effect 0" is not true, a more failure-prone model is worse, 9.5)."""
    p = SimParams(**kw)
    if equal_fail:
        p.fail_prob = {"*": 0.02}
    p.model_effect = {m: 0.0 for m in p.models}
    p.mode_delta = {k: 0.0 for k in p.mode_delta}
    p.dur_delta = {k: 0.0 for k in p.dur_delta}
    p.scene_diff = {k: 0.0 for k in p.scene_diff}
    p.b1_gain = 0.0
    p.null = True
    return p


# ------------------------------------------------------------------ plan
def build_plan(p: SimParams, rng, n_g2: int = 0) -> list[dict]:
    """57 sessions of the single-region plan (HD-30) + 6 pilot sessions. D1-V unless noted."""
    S = []
    seq = [0]

    def add(scene, mode, place, block, region="se-malmo", path="D1-V", day="20261205"):
        seq[0] += 1
        S.append({"session_id": f"{day}_iph13mini_{seq[0]:03d}", "place_id": place, "region": region, "scene": scene, "mode": mode,
                  "capture_path": path, "block": block, "pose_source": "sfm" if path == "D1-V" else "arkit"})

    for sc in ("S1", "S3", "S9"):
        for mo in ("M1", "M2"):
            add(sc, mo, f"pilot:{sc}", "pilot", day="20261201")
    for sc in ("S1", "S2", "S3", "S4"):
        for pl in (1, 2):
            for mo in ("M1", "M2", "M3"):
                add(sc, mo, f"se-malmo:{sc}:P{pl}", "P1", day="20261206")
    for sc in ("S1", "S2", "S3", "S4"):
        for pl in (1, 2):
            add(sc, "M1", f"se-malmo:{sc}:G{pl}", "1G", day="20261208")
    for sc in ("S1", "S3", "S9", "S11"):
        add(sc, "M1", f"se-malmo:{sc}:P1" if sc in ("S1", "S3") else f"se-malmo:{sc}:P1", "1N", path="D1-N", day="20261207")
    for sc in ("S5", "S7", "S9", "S11"):
        for mo in ("M1", "M2", "M3"):
            add(sc, mo, f"se-malmo:{sc}:P1", "P2", day="20261209")
    for sc in ("S6", "S8", "S10"):
        for mo in ("M1", "M2", "M3"):
            far = sc in p.zz_misc_scenes   # HD-30/31: everything is se-malmo (Lund = area lund); zz-misc only beyond 30 km
            add(sc, mo, f"{'zz-misc' if far else 'se-malmo'}:{sc}:P1", "P3", region="zz-misc" if far else "se-malmo", day="20261210")
    for i in range(n_g2):
        sc = ("S1", "S2", "S3", "S4")[i % 4]
        add(sc, "M1", f"se-malmo:{sc}:H{i // 4 + 1}", "G2", day="20261211")
    return S


def _pick(d, k, default=None):
    return d.get(k, d.get("*", default))


def _decorate_session(s, p, rng):
    # capture-level fields
    early = rng.random() < p.early_stop_prob + (p.early_stop_m3_extra if s["mode"] == "M3" else 0.0)
    s["actual_duration_s"] = float(rng.uniform(12, 58)) if early else float(rng.normal(p.full_duration_s, 0.05)) if p.full_duration_s >= 60 else float(p.full_duration_s)   # container duration (3.4)
    s["_early"] = bool(early)
    s["stabilization"] = "off"
    s["dt_m1_min"] = {"M1": 0.0, "M2": float(rng.uniform(3, 7)), "M3": float(rng.uniform(6, 10))}[s["mode"]]
    s["dlum"] = float(abs(rng.normal(0, 0.12)))
    sf = _pick(p.sfm_fail_prob, s["scene"], 0.04)
    if p.all_sfm_fail_scene == s["scene"]:
        sf = 1.0
    s["_sfm_fail"] = bool(rng.random() < sf)
    s["_align_fail"] = bool(rng.random() < p.align_fail_prob)
    s["_scale_unobs"] = bool(rng.random() < _pick(p.scale_unobs_prob, s["scene"], 0.1))
    s["_horiz_unobs"] = bool(rng.random() < p.horiz_unobs_prob)
    s["registered_pct"] = float(rng.uniform(40, 85)) if s["_sfm_fail"] else float(rng.uniform(93, 100))
    s["reproj_px"] = float(rng.uniform(1.6, 2.5)) if s["_sfm_fail"] else float(rng.uniform(0.5, 1.2))


def make_world(p: SimParams, rng, n_g2: int = 0):
    """Sessions + hidden place effects."""
    plan = build_plan(p, rng, n_g2)
    place_u = {}
    for s in plan:
        _decorate_session(s, p, rng)
        if s["place_id"] not in place_u:
            place_u[s["place_id"]] = float(rng.normal(0, p.sd_place))
    return {"sessions": plan, "place_u": place_u}


# ------------------------------------------------------------------ runs
def gen_runs(p: SimParams, world, rng, methods=None, durations=(15, 30, 60), blocks=None, config="C-img") -> list[dict]:
    methods = methods or p.models
    out = []
    for s in world["sessions"]:
        if blocks is not None and s["block"] not in blocks:
            continue
        if s["capture_path"] != "D1-V" and blocks is None:
            continue
        v = float(rng.normal(0, p.sd_session))
        w = rng.normal(0, p.sd_model_place, len(methods))
        e = rng.normal(0, p.sd_model_session, len(methods))
        e2 = rng.normal(0, p.sd_dur, (len(methods), len(durations)))
        s.setdefault("_v", v)
        for mi, m in enumerate(methods):
            for di, d in enumerate(durations):
                if s["actual_duration_s"] < d - p_tol():
                    continue
                q = (p.pose_gain if config == "C-pose" else 0.0) + (p.base + p.model_effect.get(m, 0.0) + p.scene_diff.get(s["scene"], 0.0) + p.mode_delta[s["mode"]] + p.dur_delta.get(d, 0.0)
                     + world["place_u"][s["place_id"]] + v + w[mi] + e[mi] + e2[mi, di])
                out.append(observe(p, s, m, config, d, q, rng))
    return out


_TOL = [0.5]


def p_tol():
    return _TOL[0]


def set_tolerance(x: float):
    _TOL[0] = x


def observe(p: SimParams, s: dict, method: str, config: str, d: int, q: float, rng) -> dict:
    fail = rng.random() < _pick(p.fail_prob, method, 0.015)
    status = "OK" if not fail else str(rng.choice(["OOM", "CRASH", "EMPTY", "TIMEOUT"], p=[0.5, 0.2, 0.2, 0.1]))
    base_t = p.time_base_s.get(method, 12.0)
    t = float(base_t * (d / 30.0) ** 0.6 * np.exp(rng.normal(0, 0.25))) if method != "B1" else float(150 * (d / 30) ** 0.7 * np.exp(rng.normal(0, 0.2)))
    scene = s["scene"]
    outdoor = scene in {f"S{i}" for i in range(1, 9)}
    sess_ok = (not s["_sfm_fail"]) and (not s["_align_fail"]) and s["region"] != "zz-misc"
    ground = facade = None
    reason = None
    if status == "OK" and outdoor and s["region"] != "zz-misc":
        if not sess_ok:
            reason = "alignment_failed"
        elif rng.random() < p.points_missing_prob:
            reason = "points"
        else:
            qg = q + rng.normal(0, 0.15)
            ground = float(0.28 * np.exp(-0.30 * qg + 0.30 * rng.normal()))
            if scene in FACADE_SCENES and not s["_horiz_unobs"]:
                facade = float(0.45 * np.exp(-0.30 * (q + rng.normal(0, 0.15)) + 0.30 * rng.normal()))
    lp = float(np.clip(0.36 - 0.07 * q + 0.015 * rng.normal(), 0.08, 0.90))
    psnr = float(20 + 2.5 * q + 0.8 * rng.normal())
    return {
        "schema": "p0-eval-result/1.0-draft", "session_id": s["session_id"], "region": s["region"], "scene": scene, "mode": s["mode"],
        "device_id": "iphone13mini" if False else "iph13mini", "capture_path": s["capture_path"], "pose_source": s["pose_source"],
        "stabilization": s["stabilization"], "actual_duration_s": s["actual_duration_s"], "early_stop": s["actual_duration_s"] < 60 - p_tol(),
        "place_id": s["place_id"], "gate_block": s["block"] if s["block"] in ("1G", "G2") else None, "block": s["block"],
        "dt_m1_min": s["dt_m1_min"], "dlum": s["dlum"],
        "method": method, "config": config, "pose_given_as_input": config == "C-pose", "duration_s": d, "status": status, "flags": [],
        "timing_s": {"total_warm": t}, "sfm_ref": {"registered_pct": s["registered_pct"], "reproj_px": s["reproj_px"]},
        "appearance": {"lpips_alex": lp if status == "OK" else None, "psnr_db": psnr if status == "OK" else None,
                       "ssim": float(np.clip(0.62 + 0.06 * q + 0.02 * rng.normal(), 0.1, 0.99)) if status == "OK" else None,
                       "psnr_cc_db": psnr + 0.6 + 0.3 * rng.normal() if status == "OK" else None},
        "geometry": {"aligned": bool(sess_ok) if outdoor else None, "ground_med_m": ground, "facade_med_m": facade, "reason": reason,
                     "judgeable": ("relative_only" if s["_scale_unobs"] else "absolute") if ground is not None else None,
                     "scale_observable": not s["_scale_unobs"], "horizontal_observable": not s["_horiz_unobs"]},
        "_truth": {"q": float(q), "h": float(q + rng.normal(0, p.human_item_sd))},
    }


def make_b1(p, world, rng, runs, selected, durations=(30, 60)):
    """B1 runs for the confirmatory sessions, derived from the selected model's latent quality (H7 truth = +b1_gain)."""
    base = {(r["session_id"], r["duration_s"]): r for r in runs if r["method"] == selected and r["config"] == "C-img"}
    sess = {s["session_id"]: s for s in world["sessions"]}
    out = []
    for (sid, d), r in base.items():
        if d not in durations or sess[sid]["block"] not in ("P1", "P2", "P3", "1G"):
            continue
        q = r["_truth"]["q"] + p.b1_gain + rng.normal(0, 0.3)
        out.append(observe(p, sess[sid], "B1", "C-img", d, q, rng))
    return out


from .loader import flatten  # noqa: E402,F401  (re-export)


# ------------------------------------------------------------------ raters
def sig(x):
    return 1 / (1 + np.exp(-x))


def rate_item(run: dict, spec: RaterSpec, rng, latent_defects: dict) -> dict:
    row = {"rater_id": spec.rater_id, "render_ok": 1}
    if rng.random() < spec.render_fail:
        row.update({"render_ok": 0, "q1": None, "q2": None, **{d: None for d in H.DEFECTS}})
        return row
    if spec.random:
        row.update({"q1": int(rng.integers(1, 6)), "q2": int(rng.integers(1, 6)), **{d: int(rng.integers(0, 2)) for d in H.DEFECTS}})
        return row
    h = run["_truth"]["h"]
    x1 = 3.6 + 0.95 * h + spec.bias + spec.noise * rng.normal()
    x2 = 2.9 + 0.90 * h + spec.bias + 0.5 * spec.noise * rng.normal() + 0.4 * rng.normal()
    row["q1"] = int(np.clip(round(x1), 1, 5))
    row["q2"] = int(np.clip(round(x2), 1, 5))
    for d in H.DEFECTS:
        lat = latent_defects[d]
        row[d] = int(rng.random() < (0.9 if lat else 0.04))
    return row


def latent_defects_for(run: dict, rng) -> dict:
    h = run["_truth"]["h"]
    off = {"d_floaters": -1.8, "d_holes": -2.0, "d_ground_missing": -2.6, "d_blur": -1.2, "d_ghosting": -2.4, "d_needles": -2.2,
           "d_shape_distortion": -1.4, "d_color_inconsistency": -1.8, "d_background_noise": -1.0, "d_other": -3.2}
    return {d: bool(rng.random() < sig(off[d] - 1.1 * h)) for d in H.DEFECTS}


def simulate_ratings(items: list[dict], run_by_item: dict, specs: list[RaterSpec], rng, order_by_rater: dict | None = None) -> list[dict]:
    """items: [{item_id, ...}] ; returns rater-form rows (as read_forms gives) for every rater x item."""
    rows = []
    for it in items:
        run = run_by_item[it["item_id"]]
        lat = latent_defects_for(run, rng)
        for sp in specs:
            r = rate_item(run, sp, rng, lat)
            r["item_id"] = it["item_id"]
            r["block_id"] = it.get("block_id")
            rows.append(r)
    return rows


def write_rater_csvs(rows, items_order: dict, specs, outdir: Path, rng):
    """Write one p0_rater_form-style CSV per rater (item order = the rater's own random order, times from minutes_per_item)."""
    from datetime import datetime, timedelta, timezone
    outdir.mkdir(parents=True, exist_ok=True)
    paths = []
    for sp in specs:
        mine = {r["item_id"]: r for r in rows if r["rater_id"] == sp.rater_id}
        t = datetime(2026, 12, 14, 8, 0, 0, tzinfo=timezone.utc)
        out = []
        for k, iid in enumerate(items_order[sp.rater_id], 1):
            r = dict(mine[iid])
            dur = float(sp.minutes_per_item * np.exp(rng.normal(0, 0.3))) * 60
            r.update({"item_order": k, "start_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "end_utc": (t + timedelta(seconds=dur)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "privacy_flag": 0, "rater_confidence": 2})
            t += timedelta(seconds=dur + 8)
            out.append(r)
        pth = outdir / f"rater_{sp.rater_id}.csv"
        H.write_forms(pth, out)
        paths.append(pth)
    return paths


def write_result_jsons(runs: list[dict], root: Path):
    """Write harness-style eval_reports/<region>/<session>/<method>_<config>_<dur>s.json (hidden truth removed)."""
    for r in runs:
        r = {k: v for k, v in r.items() if not k.startswith("_")}
        d = root / r["region"] / r["session_id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{r['method']}_{r['config']}_{r['duration_s']}s.json").write_text(json.dumps(r, ensure_ascii=False))


def make_rater(runs_all: list[dict], specs: list[RaterSpec], rng):
    """Virtual rating panel: ``rate(items, stage)`` -> rows. Looks the hidden truth up from the run behind each item."""
    idx = {(r["session_id"], r["method"], r["config"], r["duration_s"]): r for r in runs_all}

    def rate(items, stage):
        run_by_item = {i["item_id"]: idx[(i["session_id"], i["method"], i["config"], i["duration_s"])] for i in items}
        return simulate_ratings(items, run_by_item, specs, rng)

    return rate


def full_dataset(p: SimParams, rng, with_b1=True, with_g2=True):
    """World + every run the study could ask for. B1 and G2 depend on the selected model, so they are produced for all candidates lazily
    in the pipeline driver (``extend_for_selected``); here the base set (no B1) and G2 sessions for all models are drawn."""
    world = make_world(p, rng, n_g2=8 if with_g2 else 0)
    runs = [flatten(r) for r in gen_runs(p, world, rng, methods=p.models, durations=(15, 30, 60), blocks=["pilot", "P1", "1G", "P2", "P3", "G2"])]
    # G2 only needs 30 s; keep as drawn (15/60 s of G2 are never read)
    return world, runs


def add_b1(p, world, rng, runs, selected):
    sess = {s["session_id"]: s for s in world["sessions"]}
    raw = []
    for r in runs:
        if r["method"] == selected and r["config"] == "C-img" and r["_truth"] is not None:
            raw.append(r)
    out = []
    for r in raw:
        if r["duration_s"] in (30, 60) and r["block"] in ("P1", "P2", "P3", "1G"):
            q = r["_truth"]["q"] + p.b1_gain + rng.normal(0, 0.3)
            out.append(flatten(observe(p, sess[r["session_id"]], "B1", "C-img", r["duration_s"], q, rng)))
    return out
