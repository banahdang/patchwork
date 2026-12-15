import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from .. import agreement as AG
from .. import config as C
from .. import grades as G
from .. import human as H
from .. import inference as INF
from .. import items as IT
from .. import pipeline as P
from .. import selection as SEL

CFG = C.load()
PROTO = Path(__file__).resolve().parents[2] / "protocols"


# ---------------------------------------------------------------- agreement
def test_alpha_matches_reference_package():
    k = pytest.importorskip("krippendorff")
    rng = np.random.default_rng(3)
    t = rng.integers(1, 6, 50)
    data = np.array([np.clip(t + rng.integers(-1, 2, 50), 1, 5) for _ in range(3)], float)
    data[0, 2] = np.nan
    data[1, 9] = np.nan
    units = [list(data[:, j]) for j in range(50)]
    for lvl in ("ordinal", "nominal"):
        ref = k.alpha(reliability_data=data, level_of_measurement=lvl, value_domain=[1, 2, 3, 4, 5])
        assert AG.alpha(units, lvl) == pytest.approx(ref, abs=1e-9)


def test_alpha_of_random_labels_is_near_zero():
    rng = np.random.default_rng(0)
    units = [list(rng.integers(1, 6, 3)) for _ in range(3000)]
    assert abs(AG.alpha(units, "ordinal")) < 0.05 and abs(AG.alpha(units, "nominal")) < 0.05


def test_alpha_perfect_and_judge():
    assert AG.alpha([[1, 1, 1], [3, 3, 3], [5, 5, 5]], "ordinal") == pytest.approx(1.0)
    assert AG.judge(0.85, 0.70, CFG) == "reliable"
    assert AG.judge(0.85, 0.60, CFG) == "tentative"
    assert AG.judge(0.70, 0.50, CFG) == "tentative"
    assert AG.judge(0.60, 0.50, CFG) == "insufficient"


def test_flag_agreement_rare_flags_use_raw_agreement():
    r = AG.flag_agreement([[0, 0, 0]] * 19 + [[1, 0, 0]])
    assert r["prevalence"] == pytest.approx(0.05) and not r["use_alpha"]


# ---------------------------------------------------------------- grades
def test_appearance_thresholds_inclusive():
    r = lambda v, st="OK": {"status": st, "lpips": v}
    assert G.g_appearance(r(0.30), CFG) == "A" and G.g_appearance(r(0.3001), CFG) == "B"
    assert G.g_appearance(r(0.40), CFG) == "B" and G.g_appearance(r(0.55), CFG) == "C" and G.g_appearance(r(0.56), CFG) == "D"
    assert G.g_appearance(r(0.1, "OOM"), CFG) == "D" and G.g_appearance(r(None), CFG) is None


def test_geometry_rules():
    base = {"scene": "S1", "region": "se-malmo", "status": "OK", "aligned": True, "ground_med": 0.15, "facade_med": 0.5, "horizontal_observable": True}
    assert G.g_geometry(base, CFG) == "B"                                       # min(A ground, B facade)
    assert G.g_geometry({**base, "horizontal_observable": False}, CFG) == "A"   # ground only
    assert G.g_geometry({**base, "scene": "S9"}, CFG) is None                   # indoor
    assert G.g_geometry({**base, "region": "zz-misc"}, CFG) is None
    assert G.g_geometry({**base, "aligned": False}, CFG) is None                # alignment failure: not D
    # rc5 (CR-A08/A09): scene-caused "not judgeable" drops out of the min, model-caused "not judgeable" is D
    assert G.g_geometry({**base, "ground_med": None, "geo_reason": "points"}, CFG) == "D"          # method gave too few ground points
    assert G.g_geometry({**base, "status": "OOM"}, CFG) == "D"
    assert G.geometry_status({**base, "aligned": False}, CFG) == (None, "align_failed")
    assert G.geometry_status({**base, "judgeable": "relative_only"}, CFG) == (None, "relative_only")  # scale only assumed: no absolute grade
    cfg2 = C.load(**{"geometry_policy.relative_only_graded": True})
    assert G.g_geometry({**base, "judgeable": "relative_only"}, cfg2) == "B"
    cfg3 = C.load(**{"geometry_policy.method_specific_missing_is_d": False})
    assert G.g_geometry({**base, "ground_med": None, "geo_reason": "points"}, cfg3) is None
    assert G.g_geometry({**base, "facade_med": None, "facade_expected": True, "facade_reason": "points"}, CFG) == "D"   # facade there, no wall points


def test_human_grade_table():
    run = {"status": "OK"}
    d0 = {k: 0 for k in H.DEFECTS}
    it = lambda q1, q2, **d: {"undetermined": False, "q1": q1, "q2": q2, "defects": {**d0, **d}}
    assert G.g_human(run, it(4, 4)) == "A"
    assert G.g_human(run, it(4, 4, d_holes=1)) == "B"
    assert G.g_human(run, it(5, 3)) == "B"
    assert G.g_human(run, it(4, 5, d_shape_distortion=1)) == "C"    # rc5 (CR-A03): A also needs "no shape distortion", so A is a subset of B
    assert G.g_human(run, it(4, 3, d_shape_distortion=1)) == "C"
    assert G.g_human(run, it(3, 5)) == "C" and G.g_human(run, it(2, 5)) == "D"
    assert G.g_human({"status": "CRASH"}, it(5, 5)) == "D"
    assert G.g_human(run, {"undetermined": True}) is None


def test_final_min_and_cell_median_lower_middle():
    assert G.final_grade("A", "B", None) == ("B", "human")
    assert G.final_grade(None, "A", "C") == ("C", "auto")
    assert G.final_grade("A", "D", "A", use_a=False) == ("A", "human")   # H6 rule removes G_a
    assert G.cell_grade(["A", "C"]) == "C" and G.cell_grade(["A", "B", "D"]) == "B" and G.cell_grade([]) is None


# ---------------------------------------------------------------- human forms
def test_read_example_form_ignores_example_rows():
    assert H.read_forms(PROTO / "p0_rater_form.csv") == []


def test_aggregate_rules():
    d = lambda **k: {**{x: 0 for x in H.DEFECTS}, **k}
    mk = lambda q1, q2, ok=1, **k: {"render_ok": ok, "q1": q1, "q2": q2, **d(**k)}
    a = H.aggregate_item([mk(4, 3), mk(5, 5), mk(2, 4)])
    assert (a["q1"], a["q2"]) == (4, 4)
    a = H.aggregate_item([mk(4, 3), mk(2, 5), mk(None, None, ok=0)])
    assert (a["q1"], a["q2"], a["n_valid"]) == (2, 3, 2)               # two valid -> lower value
    assert H.aggregate_item([mk(4, 3, d_holes=1), mk(5, 5, d_holes=1), mk(3, 3)])["defects"]["d_holes"] == 1
    assert H.aggregate_item([mk(4, 3, d_holes=1), mk(5, 5), mk(3, 3, ok=0)])["defects"]["d_holes"] == 0   # both must check with two raters
    assert H.aggregate_item([mk(4, 3), mk(None, None, ok=0), mk(None, None, ok=0)])["undetermined"]


def test_form_roundtrip(tmp_path):
    rows = [{"rater_id": "R1", "item_id": "000001", "block_id": "B1", "item_order": 1, "render_ok": 1, "q1": 4, "q2": 3, **{d: 0 for d in H.DEFECTS}}]
    H.write_forms(tmp_path / "f.csv", rows)
    back = H.read_forms(tmp_path / "f.csv")
    assert back[0]["q1"] == 4 and back[0]["d_holes"] == 0 and back[0]["item_id"] == "000001"


def test_rater_order_gap_and_determinism():
    sess = {f"i{k}": f"s{k // 4}" for k in range(40)}
    o1 = H.order_for_rater(list(sess), sess, "R1")
    assert o1 == H.order_for_rater(list(sess), sess, "R1") and o1 != H.order_for_rater(list(sess), sess, "R2")
    for i, it in enumerate(o1):
        assert all(sess[x] != sess[it] for x in o1[max(0, i - 4):i])


# ---------------------------------------------------------------- inference
def test_signflip_small_exact():
    assert INF.signflip_p([1, 1, 1]) == pytest.approx(2 / 8)
    assert INF.signflip_p([1, 1, 1], "greater") == pytest.approx(1 / 8)
    assert INF.signflip_p([0.0, 0.0]) == pytest.approx(1.0)


def test_signflip_null_rate_near_alpha():
    rng = np.random.default_rng(5)
    p = np.array([INF.signflip_p(rng.standard_t(3, 15)) for _ in range(1500)])
    assert 0.02 < (p < 0.05).mean() < 0.065        # exact test is conservative (discrete), not anti-conservative


def test_holm_and_bh():
    assert INF.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert INF.bh([0.01, 0.04, 0.03])[0] == pytest.approx(0.03)


def test_label_exchange_exact():
    # 3 hard places all worse than 8 core places -> p = 1 / C(11,3)
    assert INF.label_exchange_p(np.zeros(8), np.ones(3)) == pytest.approx(1 / 165)


def test_signflip_ci_contains_hl():
    d = np.random.default_rng(1).normal(0.5, 1, 15)
    lo, hi = INF.signflip_ci(d)
    assert lo < INF.hodges_lehmann(d) < hi


# ---------------------------------------------------------------- selection / gate
def _load_gate_sim():
    spec = importlib.util.spec_from_file_location("p0_gate_sim", PROTO / "p0_gate_sim.py")
    mod = importlib.util.module_from_spec(spec)
    old = sys.argv
    sys.argv = ["p0_gate_sim.py", "10"]
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.argv = old
    return mod


def test_gate_formula_matches_protocol_table_and_gate_sim():
    expected = {0.5: 0.06, 0.6: 0.20, 0.7: 0.48, 0.8: 0.81, 0.9: 0.98}
    for p, v in expected.items():
        assert SEL.binom_gate_pass(p) == pytest.approx(v, abs=0.006)
    gs = _load_gate_sim()
    ps = np.array([0.55, 0.7, 0.85])
    assert np.allclose(gs.binom_pass(ps), [SEL.binom_gate_pass(x) for x in ps])
    assert SEL.gate_pass_poisson_binomial([0.7] * 8, [0.7] * 8) == pytest.approx(SEL.binom_gate_pass(0.7))


def test_gate_decision_rules():
    g = lambda nb, **k: SEL.gate_decision(nb, 8, True, CFG, **k)
    assert g(7)["result"] == "pass" and g(8)["result"] == "pass" and g(4)["result"] == "fail" and g(0)["result"] == "fail"
    assert g(5)["result"] == "hold" and g(6)["needs_g2"]
    assert g(5, n_b_g2=7, n_g2=8)["result"] == "pass" and g(5, n_b_g2=6, n_g2=8)["result"] == "fail"
    assert SEL.gate_decision(8, 8, False, CFG)["result"] == "fail_speed"
    assert SEL.clopper_pearson(7, 8)[0] == pytest.approx(0.47, abs=0.005) and SEL.clopper_pearson(12, 16)[1] == pytest.approx(0.93, abs=0.005)


def _graded(counts, n=24):
    gr = {}
    for m, k in counts.items():
        for s in range(n):
            gr[(f"s{s}", m)] = "B" if s < k else "D"
    return gr


def test_selection_clear_winner_and_tie_threshold():
    runs = []
    s = SEL.select_model(_graded({"a": 15, "b": 11, "c": 5}), runs, CFG, ["a", "b", "c"])
    assert s["selected"] == "a" and s["by"] == "P_B" and s["tied"] == ["a"]
    s = SEL.select_model(_graded({"a": 15, "b": 13}), [], CFG, ["a", "b"])   # difference 2 < 3 -> tie
    assert len(s["tied"]) == 2


def test_selection_threshold_scales_for_n16():
    s = SEL.select_model(_graded({"a": 10, "b": 8}, n=16), [], CFG, ["a", "b"], scope="m1m2")      # gap 2 >= 2 for n = 16 (3.6)
    assert s["tie_threshold"] == 2 and s["tied"] == ["a"] and s["n_sessions"] == 16


def test_tiebreak_order_uses_mean_grade_then_lpips():
    mk = lambda m, g, lp, t: {"method": m, "capture_path": "D1-V", "block": "P1", "duration_s": 30, "config": "C-img", "grade_any": g, "lpips": lp, "status": "OK", "time_s": t}
    runs = [mk("a", "B", 0.3, 10), mk("a", "B", 0.3, 10), mk("b", "A", 0.35, 12), mk("b", "B", 0.35, 12)]
    s = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    assert s["selected"] == "b" and s["by"] == "a_mean_grade"
    runs = [mk("a", "B", 0.30, 10), mk("b", "B", 0.35, 12)]
    s = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    assert s["selected"] == "a" and s["by"] == "b_lpips_median"


# ---------------------------------------------------------------- workload (HD-14)
def test_rater_budget_four_models_matches_protocol_236_min():
    assert IT.minutes(24 + 96 + 8 + 16, CFG) == pytest.approx(236.0)


def test_five_models_do_not_fit_full_confirmatory_a():
    runs = [{"block": "P1", "method": f"FF-{m}", "duration_s": 30, "config": "C-img", "scene": "S1", "status": "OK", "mode": mo, "session_id": f"{mo}{k}"}
            for m in "ABCDE" for mo in ("M1", "M2", "M3") for k in range(8)]
    plan = IT.plan_confirm_a(runs, [f"FF-{m}" for m in "ABCDE"], CFG, np.random.default_rng(0), set(), n_pilot_indep=30)
    assert plan["scope"] == "m1m2" and plan["worst_case_min_full"] > 240 >= plan["worst_case_min"]
    plan4 = IT.plan_confirm_a(runs, [f"FF-{m}" for m in "ABCD"], CFG, np.random.default_rng(0), set(), n_pilot_indep=24)
    assert plan4["scope"] == "full" and plan4["worst_case_min"] == pytest.approx(236.0)


# ---------------------------------------------------------------- early stop / calibration
def test_early_stop_literal_rule_flags_every_full_clip():
    runs = [{"session_id": "s", "block": "P1", "duration_s": d, "actual_duration_s": 59.75} for d in (15, 30, 60)]
    kept, rep = P.apply_availability(runs, C.load(**{"early_stop.tolerance_s": 0.0}))
    assert [r["duration_s"] for r in kept] == [15, 30]            # CR: literal '< 60' drops the 60 s condition of a full 59.75 s clip
    kept, rep = P.apply_availability(runs, CFG)
    assert [r["duration_s"] for r in kept] == [15, 30, 60]
    short = [{"session_id": "s", "block": "P1", "duration_s": d, "actual_duration_s": 41.0} for d in (15, 30, 60)]
    assert [r["duration_s"] for r in P.apply_availability(short, CFG)[0]] == [15, 30]


def test_calibration_needs_eight_items_and_is_monotone():
    items = [{"g_h": "A", "lpips": 0.2 + 0.01 * k} for k in range(10)] + [{"g_h": "B", "lpips": 0.3 + 0.01 * k} for k in range(10)]
    new = P.calibrate_thresholds(items, CFG)["lpips"]
    assert new["A"] <= new["B"] <= new["C"] and new["A"] == pytest.approx(0.29, abs=0.01)      # 90th percentile of the 10 A items
    few = P.calibrate_thresholds(items[:5], CFG)
    assert few["lpips"] == CFG["lpips"] and not few["changed"]


def test_analysis_modules_do_not_read_hidden_truth():
    here = Path(__file__).resolve().parents[1]
    for f in here.glob("*.py"):
        if f.name in ("simulate.py", "rehearsal.py", "recovery.py", "__main__.py", "report_html.py"):
            continue
        assert "_truth" not in f.read_text(encoding="utf-8").replace("_truth\": r.get(\"_truth\")", ""), f.name


# ---------------------------------------------------------------- rc5: new rules
def test_human_grade_is_monotone_in_q2_and_defects():
    """CR-A03: lowering Q2, or adding a defect, never raises the grade."""
    import itertools
    run = {"status": "OK"}
    d0 = {k: 0 for k in H.DEFECTS}
    rank = G.RANK
    for q1, shape, crit in itertools.product(range(1, 6), (0, 1), (0, 1)):
        seq = []
        for q2 in range(5, 0, -1):
            d = {**d0, "d_shape_distortion": shape, "d_holes": crit}
            seq.append(rank[G.g_human(run, {"undetermined": False, "q1": q1, "q2": q2, "defects": d})])
        assert seq == sorted(seq, reverse=True)
    for q1, q2 in itertools.product(range(1, 6), range(1, 6)):
        base = rank[G.g_human(run, {"undetermined": False, "q1": q1, "q2": q2, "defects": d0})]
        for k in ("d_shape_distortion", "d_holes", "d_floaters", "d_ground_missing"):
            assert rank[G.g_human(run, {"undetermined": False, "q1": q1, "q2": q2, "defects": {**d0, k: 1}})] <= base


def test_p_b_denominator_is_planned_sessions_and_missing_is_not_b():
    """CR-A02: a model with failed / unmeasured sessions is not helped by a smaller denominator."""
    graded = {}
    for s in range(24):
        graded[(f"s{s}", "a")] = "B" if s < 14 else "D"
    for s in range(20):                      # model b: only 20 sessions have a grade entry at all (4 failed or unmeasured)
        graded[(f"s{s}", "b")] = "B" if s < 14 else "D"
    out = SEL.select_model(graded, [], CFG, ["a", "b"])
    assert out["n_sessions"] == 24 and out["p_b"] == {"a": 14, "b": 14}
    graded_b2 = {**graded, **{(f"s{s}", "b"): None for s in range(20, 24)}}
    assert SEL.select_model(graded_b2, [], CFG, ["a", "b"])["p_b"]["b"] == 14


def test_tie_group_is_anchored_at_the_top_and_lottery_is_seeded():
    s = SEL.select_model(_graded({"a": 15, "b": 13, "c": 12}), [], CFG, ["a", "b", "c"])
    assert s["tied"] == ["a", "b"]           # c is 3 below the top: out, even though only 1 below b
    mk = lambda m: {"method": m, "capture_path": "D1-V", "block": "P1", "duration_s": 30, "config": "C-img", "grade_any": "B", "lpips": 0.3, "status": "OK", "time_s": 10}
    runs = [mk("a"), mk("b")]
    s1 = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    s2 = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    assert s1["by"] == "lottery" and s1["selected"] == s2["selected"] and s1["tiebreak_trace"][-1]["seed"] == CFG["selection"]["lottery_seed"]


def test_tiebreak_a_has_a_tolerance():
    mk = lambda m, g, lp: {"method": m, "capture_path": "D1-V", "block": "P1", "duration_s": 30, "config": "C-img", "grade_any": g, "lpips": lp, "status": "OK", "time_s": 10}
    runs = [mk("a", "B", 0.30)] * 10 + [mk("b", "B", 0.35)] * 9 + [mk("b", "A", 0.35)]       # mean 3.0 vs 3.1: inside 0.10 -> (b) decides
    s = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    assert s["selected"] == "a" and s["by"] == "b_lpips_median"
    runs = [mk("a", "B", 0.30)] * 10 + [mk("b", "B", 0.35)] * 5 + [mk("b", "A", 0.35)] * 5   # mean 3.0 vs 3.5 -> (a) decides
    s = SEL.select_model(_graded({"a": 12, "b": 12}), runs, CFG, ["a", "b"])
    assert s["selected"] == "b" and s["by"] == "a_mean_grade"


def test_failed_runs_do_not_make_a_model_faster():
    runs = [{"method": "m", "duration_s": 30, "capture_path": "D1-V", "block": "P1", "config": "C-img", "scene": "S1", "status": st, "time_s": t}
            for st, t in [("OK", 20.0)] * 4 + [("OOM", 1.0)] * 5]
    e = SEL.eligibility(runs, "m", CFG)
    assert e["e1_median_s"] == float("inf") and not e["e1"] and not e["e2"]


def test_condition_measured_does_not_depend_on_extraction_interval():
    """CR-A01: a full clip is measured for every condition whether the container says 59.75 s, 60.0 s or 60.2 s; a 41 s clip keeps 15/30."""
    for a in (59.75, 60.0, 60.2, 59.2):
        assert all(P.condition_measured(a, T, CFG["early_stop"]["tolerance_s"]) for T in (15, 30, 60))
    assert not P.condition_measured(58.0, 60, 1.0) and P.condition_measured(58.0, 30, 1.0)
    assert [T for T in (15, 30, 60) if P.condition_measured(41.0, T, 1.0)] == [15, 30]
    assert [T for T in (15, 30, 60) if P.condition_measured(13.0, T, 1.0)] == []


def test_h6_rule_drops_a_metric_that_is_not_negative_enough():
    items = {f"i{k}": {"group": "confirm_A", "session_id": f"s{k}"} for k in range(40)}
    rng = np.random.default_rng(0)
    q1 = rng.integers(1, 6, 40)
    agg = {f"i{k}": {"undetermined": False, "q1": int(q1[k]), "q2": 3} for k in range(40)}
    good = {f"i{k}": {"session_id": f"s{k}", "lpips": 0.6 - 0.08 * q1[k] + 0.01 * rng.normal(), "ground_med": 1.0 - 0.15 * q1[k] + 0.01 * rng.normal()} for k in range(40)}
    use_a, use_g, h6 = P.h6_rule(items, agg, good, CFG, 50)
    assert use_a and use_g and h6["lpips"]["rho"] < -0.8
    wrong = {k: {"session_id": k, "lpips": 0.2 + 0.08 * q1[int(k[1:])], "ground_med": rng.random()} for k in items}      # LPIPS gets WORSE with Q1: wrong sign
    use_a, use_g, h6 = P.h6_rule(items, agg, wrong, CFG, 50)
    assert not use_a and not use_g


def test_impute_modes_bound_the_leverage_of_one_failure():
    from .. import inference as I
    rng = np.random.default_rng(1)
    runs = [{"session_id": f"s{i}", "place_id": f"p{i}", "method": "m", "config": "C-img", "duration_s": 30, "status": "OK", "lpips": float(0.36 + 0.03 * rng.normal())} for i in range(60)]
    runs.append({**runs[0], "session_id": "sf", "status": "OOM", "lpips": None})
    const = I.LossTable(runs, "lpips", {"mode": "const", "const_value": 1.0})
    trunc = I.LossTable(runs, "lpips", {"mode": "trunc", "trunc_quantile": 0.9})
    rank = I.LossTable(runs, "lpips", {"mode": "pooled_rank"})
    drop = I.LossTable(runs, "lpips", {"mode": "drop"})
    assert const.v[("sf", "m", "C-img", 30)] == 1.0
    assert trunc.v[("sf", "m", "C-img", 30)] < 0.45 and max(trunc.v.values()) == trunc.cap
    assert rank.v[("sf", "m", "C-img", 30)] == 1.0 and 0 < min(rank.v.values()) and max(v for k, v in rank.v.items() if k[0] != "sf") < 1.0
    assert ("sf", "m", "C-img", 30) not in drop.v


def test_gate_speed_counts_missing_and_failed_as_slow():
    g1 = [{"status": "OK", "time_s": 30.0}] * 4 + [{"status": "CRASH", "time_s": None}]
    sp = P.gate_speed(g1, 8, CFG)
    assert not sp["ok"] and sp["median_s"] == float("inf")      # 4 of 8 planned sessions are fast, the other 4 count as slow -> median inf
    assert P.gate_speed([{"status": "OK", "time_s": 30.0}] * 8, 8, CFG)["ok"]


def test_calibration_monotone_with_mixed_v0_and_calibrated_values():
    items = [{"g_h": "A", "lpips": 0.45 + 0.001 * k} for k in range(10)] + [{"g_h": "B", "lpips": 0.2 + 0.001 * k} for k in range(10)]
    new = P.calibrate_thresholds(items, CFG)["lpips"]       # A would calibrate above B and above v0 B: B and C are raised to keep A <= B <= C
    assert new["A"] <= new["B"] <= new["C"] and new["A"] > CFG["lpips"]["A"]


def test_rc5_configuration_invariants():
    assert CFG["feedforward_methods"] == ["FF-MA", "FF-DA3", "FF-VG", "FF-PI3"] and CFG["exploratory_methods"] == ["FF-AS"]
    assert IT.minutes(24 + 4 * 24 + 8 + 16, CFG) <= 240
    assert CFG["early_stop"]["tolerance_s"] >= 0.5 and CFG["geometry_policy"]["relative_only_graded"] is False
    assert CFG["impute"]["mode"] in ("trunc", "pooled_rank")


# ---------------------------------------------------------------- rc5: staged analysis with forms, C2C calibration
def test_file_rater_runs_the_study_stage_by_stage(tmp_path):
    from .. import rehearsal as R
    from .. import simulate as S
    from .. import staged as ST
    p = S.SimParams()
    rng = np.random.default_rng(11)
    world, runs = S.full_dataset(p, rng)
    oracle = S.make_rater(runs, p.raters, np.random.default_rng(12))       # stands in for the three people filling forms
    fr = ST.FileRater(tmp_path, [s.rater_id for s in p.raters])
    ff = [m for m in CFG["feedforward_methods"] if m in p.models]
    stages = []
    for _ in range(12):
        try:
            rep = P.run_study(list(runs), CFG, fr, np.random.default_rng(13), ff=ff, nboot=100, fast=True,
                              extend=lambda sel: S.add_b1(p, world, np.random.default_rng(14), runs, sel))
            break
        except ST.NeedRatings as e:
            stages.append(e.stage)
            key = IT.read_key(tmp_path / "key.csv")
            ids = [r["item_id"] for r in csv_rows(e.path)]
            its = [{"item_id": i, **{k: key[i][k] for k in ("session_id", "method", "config", "duration_s")}} for i in ids]
            rows = oracle(its, e.stage)
            specs = p.raters
            sess = {i["item_id"]: i["session_id"] for i in its}
            S.write_rater_csvs(rows, IT.rater_orders(its, sess, [s.rater_id for s in specs]), specs, tmp_path / f"_forms_{e.stage}", np.random.default_rng(15))
            for f in (tmp_path / f"_forms_{e.stage}").glob("rater_*.csv"):
                f.rename(tmp_path / f"rater_{f.stem.split('_')[1]}_{e.stage}.csv")
    else:
        raise AssertionError("never finished")
    assert stages[:2] == ["anchor", "pilot"] and "confirm_A" in stages and "gate" in stages and rep["selected"] in ff and rep["gate"]["result"]
    assert (tmp_path / "stage_confirm_A_order.csv").exists()


def csv_rows(path):
    import csv
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_c2c_calibration_and_rounding():
    items = [{"g_h": "B", "lpips": 0.3, "ground_med": 0.10 + 0.04 * k, "facade_med": None} for k in range(10)]
    out = P.calibrate_thresholds(items, CFG)
    assert out["ground_med_m"]["B"] == pytest.approx(0.40, abs=1e-9) and out["ground_med_m"]["C"] >= out["ground_med_m"]["B"] >= out["ground_med_m"]["A"]
    assert out["facade_med_m"] == CFG["facade_med_m"] and out["n_items"]["ground_med_m"]["B"] == 10
