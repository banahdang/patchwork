"""End-to-end analysis: pilot -> calibration -> confirmatory A -> H6 rule -> grades -> model selection -> gate -> tests -> map.

``rate`` is any callable ``rate(items, stage) -> list of rater-form rows`` (virtual raters here; reading the real CSV forms in production).
"""
from __future__ import annotations

import numpy as np

from . import agreement as AG
from . import grades as G
from . import human as H
from . import inference as INF
from . import items as IT
from . import selection as SEL

MAP_SCENES = [f"S{i}" for i in range(1, 12)]


def _key(r):
    return (r["session_id"], r["method"], r["config"], r["duration_s"])


def condition_measured(actual_duration_s, target_s: float, tol_s: float) -> bool:
    """3.4 (rc5, CR-A01): condition T is measured iff the container duration is at least T - tol.

    Independent of the extraction interval (2 fps -> frames every 0.5 s; the old 4 fps rule compared 59.75 s with 60 s and flagged every
    full clip). ``actual_duration_s`` is the container duration (video) or time.end_utc - time.start_utc, never the PTS of the last
    extracted frame. Unknown length -> measured (the harness must write it; see harness_fields_request.md)."""
    return actual_duration_s is None or actual_duration_s >= target_s - tol_s - 1e-9


def apply_availability(runs, cfg):
    """3.4 early-stop rule on the 15/30/60 s conditions. Returns runs that exist as measured conditions and a report.

    Sessions shorter than the shortest condition minus the tolerance have no measured condition at all.
    ``W_SHORT_CAPTURE`` sessions (CR-T011-4) need no special case: they keep the conditions that fit (a 41 s clip keeps 15 s and 30 s).
    """
    tol = cfg["early_stop"]["tolerance_s"]
    keep, dropped = [], 0
    sess = {}
    for r in runs:
        a = r.get("actual_duration_s")
        sess[r["session_id"]] = a
        if not condition_measured(a, r["duration_s"], tol):
            dropped += 1
            continue
        keep.append(r)
    longest = max(cfg["early_stop"]["durations_s"])
    early = sorted(s for s, a in sess.items() if a is not None and not condition_measured(a, longest, tol))
    conf = {r["session_id"]: r for r in runs if r["block"] in ("P1", "P2", "P3")}
    return keep, {"n_early_stop_sessions": len([s for s in early if s in conf]), "n_confirm_sessions": len(conf),
                  "early_share": len([s for s in early if s in conf]) / max(1, len(conf)), "dropped_runs": dropped}


def sfm_valid(r):
    return (r.get("sfm_registered_pct") is None or r["sfm_registered_pct"] >= 90) and (r.get("sfm_reproj_px") is None or r["sfm_reproj_px"] <= 1.5)


def alpha_report(rows, items_by_id, ids, cfg, nboot=1000, seed=0):
    out = {}
    for key, name in (("q1", "Q1"), ("q2", "Q2")):
        units, iids = H.agreement_units([r for r in rows if r["item_id"] in ids], key)
        cl = [items_by_id[i]["session_id"] for i in iids]
        res = AG.alpha_ci(units, cl, "ordinal", 5, 1, nboot, seed)
        res["judgement"] = AG.judge(res["alpha"], res["ci_low"], cfg)
        out[name] = res
    flags = {}
    for d in H.DEFECTS:
        units, iids = H.agreement_units([r for r in rows if r["item_id"] in ids], d)
        flags[d] = AG.flag_agreement(units)
        if flags[d]["use_alpha"] and len(units) > 5:
            flags[d]["alpha"] = AG.alpha(units, "nominal", 2, 0)
    out["flags"] = flags
    order = {"insufficient": 0, "tentative": 1, "reliable": 2}
    out["overall"] = min((out["Q1"]["judgement"], out["Q2"]["judgement"]), key=lambda j: order.get(j, -1))   # CR-A13: the lower of Q1 and Q2
    return out


def _p90(vals):
    return float(np.percentile(vals, 90))   # numpy default (linear interpolation), 7.4-2


def calibrate_thresholds(pilot_items: list[dict], cfg: dict) -> dict:
    """7.4: new thresholds = 90th percentile of the metric over pilot items with G_h >= X (>= 8 items per grade, else keep v0).

    pilot_items: [{g_h, lpips, ground_med, facade_med}]. LPIPS rounded to 0.01, C2C (ground, facade) to 0.05 m.
    Monotone A <= B <= C: after mixing v0 and calibrated values a violation is repaired by raising the lower grade's threshold to the
    upper grade's value (CR-A20).
    """
    out, used = {}, {}
    for key, field, rnd in (("lpips", "lpips", 0.01), ("ground_med_m", "ground_med", 0.05), ("facade_med_m", "facade_med", 0.05)):
        new = dict(cfg[key])
        for X in "ABC":
            sel = [i[field] for i in pilot_items if i.get("g_h") is not None and G.RANK[i["g_h"]] >= G.RANK[X] and i.get(field) is not None and i[field] == i[field]]
            if len(sel) >= 8:
                new[X] = _p90(sel)
                used.setdefault(key, {})[X] = len(sel)
        for a, b in (("A", "B"), ("B", "C")):
            new[b] = max(new[b], new[a])
        new = {k: round(round(v / rnd) * rnd, 2) for k, v in new.items()}
        for a, b in (("A", "B"), ("B", "C")):   # rounding must not break the order
            new[b] = max(new[b], new[a])
        out[key] = new
    return {**out, "n_items": used, "changed": any(out[k] != cfg[k] for k in out)}


def run_study(runs, cfg, rate, rng, ff=None, licence_commercial=None, takes_pose=None, nboot=1000, fast=False, verbose=False, extend=None) -> dict:
    """Full analysis on flattened runs. ``rate(items, stage)`` returns rater-form rows."""
    ff = ff or [m for m in cfg["feedforward_methods"] if any(r["method"] == m for r in runs)]
    rep = {"ff_methods": ff, "exploratory_methods": [m for m in cfg["exploratory_methods"] if any(r["method"] == m for r in runs)], "notes": []}
    runs, rep["early_stop"] = apply_availability(runs, cfg)
    by_key = {_key(r): r for r in runs}
    used: set = set()
    rows_all, items_all = [], {}

    def do_rating(items, stage):
        for i in items:
            items_all[i["item_id"]] = i
        rows = rate(items, stage)
        rows_all.extend(rows)
        return rows

    # ---- pilot + calibration
    pil = IT.plan_pilot(runs, ff, rng, used)
    do_rating(pil["anchor"], "anchor")
    pilot_rows = do_rating(pil["pilot_indep"], "pilot")
    ids = {i["item_id"] for i in pil["pilot_indep"]}
    rep["pilot_alpha"] = alpha_report(pilot_rows, items_all, ids, cfg, nboot if not fast else 200) if ids else {}
    recal = False
    a_pil = rep["pilot_alpha"]
    reserve_left = 16
    if a_pil and any(a_pil[q]["alpha"] < cfg["alpha"]["tentative_point"] for q in ("Q1", "Q2") if a_pil[q]["alpha"] == a_pil[q]["alpha"]):
        k = min(8, len(pil["recal_reserve"]))
        pick = [pil["recal_reserve"][i] for i in rng.permutation(len(pil["recal_reserve"]))[:k]]
        r2 = do_rating(pick, "recal")
        ids2 = ids | {i["item_id"] for i in pick}
        rep["recal_alpha"] = alpha_report(rows_all, items_all, ids2, cfg, nboot if not fast else 200)
        recal, reserve_left = True, reserve_left - k
    rep["recalibrated"] = recal
    # ---- confirmatory A
    plan_a = IT.plan_confirm_a(runs, ff, cfg, rng, used, n_pilot_indep=len(pil["pilot_indep"]))
    rep["confirm_a_scope"] = {k: v for k, v in plan_a.items() if k != "items"}
    do_rating(plan_a["items"], "confirm_A")
    # ---- aggregation + H6 rule before selection
    agg = H.aggregate(rows_all)
    item_run = {iid: by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])] for iid, i in items_all.items()}
    hum = {}  # run key -> aggregated
    for iid, i in items_all.items():
        hum[_key(item_run[iid])] = agg.get(iid)
    use_a, use_g, h6 = h6_rule(items_all, agg, item_run, cfg, nboot if not fast else 300)
    rep["h6"] = h6
    rep["use_g_a"], rep["use_g_g"] = use_a, use_g
    # ---- grades
    def grade_runs():
        for r in runs:
            r["grades"] = G.grade_variants(r, hum.get(_key(r)), cfg, use_a, use_g)
            r["grade_any"] = r["grades"]["final"]
    grade_runs()
    # ---- exploratory models (A04): descriptive only, never a selection candidate, never in H1 / F1
    rep["exploratory"] = {}
    for m in rep["exploratory_methods"]:
        rs = [r for r in runs if r["method"] == m and r["block"] in ("P1", "P2", "P3") and r["duration_s"] == 30 and r["config"] == "C-img" and r["capture_path"] == "D1-V"]
        s14m = [r for r in rs if r["scene"] in cfg["core_scenes"]]
        lp = [r["lpips"] for r in rs if r["status"] == "OK" and r["lpips"] is not None]
        tm = [r["time_s"] if r["status"] == "OK" else float("inf") for r in s14m]
        rep["exploratory"][m] = {"n_30s": len(rs), "fail_rate": float(np.mean([r["status"] != "OK" for r in rs])) if rs else None,
                                 "lpips_median": float(np.median(lp)) if lp else None, "spd1_median_s14": float(np.median(tm)) if tm else None,
                                 "p_b_auto_of_24": sum(G.at_least(r["grades"]["auto"], "B") for r in s14m), "note": "automatic grade min(G_a, G_g); exploratory, not rated by humans"}
    # ---- model selection
    elig = [SEL.eligibility(runs, m, cfg) for m in ff]
    rep["eligibility"] = elig
    cand = [e["method"] for e in elig if e["eligible"]]
    rep["selected"] = None
    if not cand:
        rep["notes"].append("no eligible model (E1/E2)")
        return rep
    s14 = [r for r in runs if r["block"] == "P1" and r["duration_s"] == 30 and r["config"] == "C-img" and r["scene"] in cfg["core_scenes"]]
    scope_modes = {"M1", "M2", "M3"} if plan_a["scope"] == "full" else {"M1", "M2"}
    graded = {}
    for r in s14:
        if r["method"] in cand and r["mode"] in scope_modes:
            g = r["grades"]
            graded[(r["session_id"], r["method"])] = g["final"] if g["kind"] == "human" else (None if r["status"] == "OK" else "D")
    sel = SEL.select_model(graded, runs, cfg, cand, licence_commercial, takes_pose, scope=plan_a["scope"])
    sel["scope"] = plan_a["scope"]
    rep["selection"] = sel
    selected = sel["selected"]
    rep["selected"] = selected
    if extend is not None:  # B1 runs (and anything else that exists only after selection, 4.1) are produced now
        extra = extend(selected)
        runs = runs + extra
        for r in extra:
            by_key[_key(r)] = r
    # ---- gate
    gate_items = IT.plan_gate(runs, selected, rng, used, "1G")
    do_rating(gate_items, "gate")
    agg = H.aggregate(rows_all)
    for iid, i in items_all.items():
        hum[_key(item_run.get(iid) or by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])])] = agg.get(iid)
        item_run[iid] = by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])]
    grade_runs()
    g1 = [r for r in runs if r["block"] == "1G" and r["method"] == selected and r["duration_s"] == 30]
    sched = cfg["gate"]["planned_g1"]  # planned G1 sessions; missing / failed / undetermined count as not-B (missing_policy)
    nb = sum(G.at_least(r["grades"]["final"], "B") if r["grades"]["kind"] == "human" else False for r in g1)
    speed_g1 = gate_speed(g1, sched, cfg)
    speed_ok = [e for e in elig if e["method"] == selected][0]["e1"] and speed_g1["ok"]   # GS = E1 (24 selection sessions) and the 1G median
    gate = SEL.gate_decision(nb, sched, speed_ok, cfg)
    gate["gs"] = {"e1": [e for e in elig if e["method"] == selected][0]["e1"], **speed_g1}
    gate["n_measured_1g"] = len(g1)
    gate["grades_1g"] = [r["grades"]["final"] for r in g1]
    gate["g_g_missing_1g"] = {k: sum(r["grades"]["g_g_reason"] == k for r in g1) for k in ("align_failed", "relative_only", "points", "run_failed", "ok")}
    if gate.get("needs_g2") and reserve_left >= 8:
        g2 = [r for r in runs if r["block"] == "G2" and r["method"] == selected and r["duration_s"] == 30]
        items_g2 = IT.plan_gate(runs, selected, rng, used, "G2")
        do_rating(items_g2, "g2")
        agg = H.aggregate(rows_all)
        for i in items_g2:
            hum[_key(by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])])] = agg.get(i["item_id"])
            item_run[i["item_id"]] = by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])]
        grade_runs()
        nb2 = sum(G.at_least(r["grades"]["final"], "B") if r["grades"]["kind"] == "human" else False for r in g2)
        gate = SEL.gate_decision(nb, sched, speed_ok, cfg, nb2, cfg["gate"]["planned_g2"])
        gate["gs"] = {"e1": [e for e in elig if e["method"] == selected][0]["e1"], **speed_g1}
        gate["n_measured_1g"] = len(g1)
        gate["n_measured_g2"] = len(g2)
        gate["g_g_missing_1g"] = {k: sum(r["grades"]["g_g_reason"] == k for r in g1) for k in ("align_failed", "relative_only", "points", "run_failed", "ok")}
        reserve_left -= 8
    elif gate.get("needs_g2"):
        gate["result"] = "hold_no_budget"
    rep["gate"] = gate
    # ---- map items (reserve order 4) and final grading
    map_items = IT.plan_map(runs, selected, rng, used, capacity=min(14, reserve_left))
    do_rating(map_items, "map")
    agg = H.aggregate(rows_all)
    for iid, i in items_all.items():
        item_run[iid] = by_key[(i["session_id"], i["method"], i["config"], i["duration_s"])]
        hum[_key(item_run[iid])] = agg.get(iid)
    grade_runs()
    rep["reserve_left"] = reserve_left - len(map_items)
    # workload per rater (all items are rated by all raters)
    # the 8 anchor items are inside the 20 min calibration block (3.6), so they are not counted twice (rc4 code counted them: +12 min)
    n_items = len([i for i in items_all.values() if i["group"] != "anchor"])
    rep["workload"] = {"n_items": n_items, "minutes_at_1.5": IT.minutes(n_items, cfg), "limit": cfg["time"]["budget_min"]}
    # ---- agreement on all rated items
    conf_ids = {i for i, it in items_all.items() if it["group"] in ("confirm_A", "gate_1G", "gate_G2", "map")}
    rep["alpha_confirm"] = alpha_report(rows_all, items_all, conf_ids, cfg, nboot if not fast else 200)
    # ---- tests
    rep["tests"] = INF.run_tests(runs, selected, cfg, ff_methods=ff)
    if not fast:
        rep["sensitivity"] = sensitivity(runs, selected, cfg, ff)
        rep["map"] = build_map(runs, selected, cfg)
        rep["map_sa11"] = build_map(runs, selected, cfg, variant="sa4")
        rep["h8"] = None
    rep["runs"] = runs
    rep["rows"] = rows_all
    rep["items"] = items_all
    return rep


def gate_speed(g1_runs, planned: int, cfg: dict) -> dict:
    """GS on the independent G1 sessions: median SPD-1 over the planned sessions, a missing or failed run counting as infinitely slow."""
    t = [r["time_s"] if (r["status"] == "OK" and r.get("time_s") is not None) else float("inf") for r in g1_runs]
    t += [float("inf")] * max(0, planned - len(t))
    med = float(np.median(t))
    return {"median_s": med, "ok": bool(med <= cfg["gate"]["speed_limit_s"]), "n": planned}


def h6_rule(items_all, agg, item_run, cfg, nboot):
    """7.2: |rho| < 0.2 between Q1 and LPIPS (resp. C2C) -> drop G_a (resp. G_g). Uses pilot + confirmatory A items (available before selection)."""
    xs, lp, g, cl = [], [], [], []
    for iid, it in items_all.items():
        if it["group"] not in ("pilot_indep", "confirm_A", "recal"):
            continue
        a = agg.get(iid)
        r = item_run[iid]
        if a is None or a.get("undetermined"):
            continue
        xs.append(a[cfg["h6"]["which"]])
        lp.append(r["lpips"] if r["lpips"] is not None else np.nan)
        g.append(r["ground_med"] if r["ground_med"] is not None else np.nan)
        cl.append(r["session_id"])
    out = {"n": len(xs)}
    h_l = INF.spearman_cluster(xs, lp, cl, nboot)
    h_g = INF.spearman_cluster(xs, g, cl, nboot)
    out["lpips"], out["c2c"] = h_l, h_g
    # CR-A05/A19: point estimate of the Spearman rho(Q1, metric) on pilot + confirmatory A items only (decided before selection, then frozen).
    # LPIPS and C2C are lower = better, so a healthy metric has rho <= -0.2 or lower; rho > -0.2 (including a wrong sign) drops it from the grade.
    thr = cfg["h6"]["drop_if_rho_above"]
    use_a = not (h_l["rho"] == h_l["rho"] and h_l["rho"] > thr)
    use_g = not (h_g["rho"] == h_g["rho"] and h_g["rho"] > thr)
    return use_a, use_g, out


def sensitivity(runs, selected, cfg, ff) -> dict:
    """Computable sensitivity analyses: SA2 (PSNR, SSIM), SA3 (colour-corrected PSNR), SA4/SA11 (no G_g), SA5, SA9, SA13, SA15-b, SA16."""
    out = {}
    for sa, metric in (("SA2_psnr", "psnr"), ("SA2_ssim", "ssim"), ("SA3_psnr_cc", "psnr_cc")):
        out[sa] = INF.run_tests(runs, selected, cfg, metric=metric, ff_methods=ff)
    out["SA9_stabilization_on_excluded"] = INF.run_tests(runs, selected, cfg, exclude=lambda r: r.get("stabilization") not in (None, "off"), ff_methods=ff)
    out["SA15b_dlum_excluded"] = INF.run_tests(runs, selected, cfg, ff_methods=ff,
                                              exclude=lambda r: (r.get("dlum") or 0) > 0.3)
    for mode in ("const", "worst_ok", "pooled_rank", "drop"):   # 9.5 sensitivity: other ways to count a failed run (CR-A10)
        if mode != cfg["impute"]["mode"]:
            out[f"SA_impute_{mode}"] = INF.run_tests(runs, selected, cfg, ff_methods=ff, impute={**cfg["impute"], "mode": mode})
    out["SA13_wilcoxon"] = INF.sa13_wilcoxon(runs, selected, cfg, ff_methods=ff)
    # SA4 / SA16 grade distributions for the selected model, 30 s, S1-S4 (+ P_B)
    s14 = [r for r in runs if r["block"] == "P1" and r["duration_s"] == 30 and r["config"] == "C-img" and r["scene"] in cfg["core_scenes"]]
    for name in ("final", "sa4", "sa16"):
        pb = {}
        for m in ff:
            gs = [r["grades"][name] for r in s14 if r["method"] == m and r["grades"]["kind"] == "human"]
            pb[m] = sum(G.at_least(g, "B") for g in gs)
        out[f"P_B_{name}"] = pb
    return out


def build_map(runs, selected, cfg, variant="final", duration=30):
    """7.5 main map: selected model x D1-V x 30 s, scene x mode, median grade with n, distribution and limiter."""
    cells = {}
    for sc in MAP_SCENES:
        for mo in ("M1", "M2", "M3"):
            rs = [r for r in runs if r["method"] == selected and r["block"] in ("P1", "P2", "P3") and r["duration_s"] == duration and r["config"] == "C-img"
                  and r["scene"] == sc and r["mode"] == mo]
            if not rs:
                cells[(sc, mo)] = {"grade": None, "n": 0}
                continue
            gr = [r["grades"][variant] for r in rs]
            kinds = {r["grades"]["kind"] for r in rs}
            dist = {g: gr.count(g) for g in "ABCD" if gr.count(g)}
            lim = [r["grades"]["limiter"] for r in rs if r["grades"][variant] == G.cell_grade(gr)]
            cells[(sc, mo)] = {"grade": G.cell_grade(gr), "n": len(rs), "dist": dist, "kind": "human" if kinds == {"human"} else ("auto" if kinds == {"auto"} else "mixed"),
                               "limiter": lim[0] if lim else None, "provisional": len(rs) == 1}
    return cells
