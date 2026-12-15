"""CLI.  python3 -m research.analysis rehearsal --out DIR [--reps N]   (see --help)

rehearsal : one synthetic study end to end + files (result JSONs, rater CSVs, key, item list) + file-mode replay check
recovery  : repeated studies (truth recovery, gate vs p0_gate_sim, false positives, bad cases) -> recovery.json
report    : build the HTML page from the two JSON files
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from . import config as C
from . import human as H
from . import items as IT
from . import loader
from . import pipeline as P
from . import recovery as RC
from . import rehearsal as R
from . import simulate as S


def _jsonable(o):
    if isinstance(o, dict):
        return {(k if isinstance(k, str) else "|".join(map(str, k)) if isinstance(k, tuple) else str(k)): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(x) for x in o]
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, float) and o != o:
        return None
    return o


def file_replay(out: Path, cfg, p: S.SimParams, rep: dict, seed: int):
    """Write the study to files, read them back (harness JSON + rater CSV + key) and re-run the analysis from the files only."""
    root = out / "eval_reports"
    # runs in rep["runs"] are flat; rebuild raw-like JSON from flat to prove the loader path
    for r in rep["runs"]:
        d = root / r["region"] / r["session_id"]
        d.mkdir(parents=True, exist_ok=True)
        raw = {"schema": "p0-eval-result/1.0-draft", "session_id": r["session_id"], "region": r["region"], "scene": r["scene"], "mode": r["mode"],
               "capture_path": r["capture_path"], "stabilization": r["stabilization"], "actual_duration_s": r["actual_duration_s"], "place_id": r["place_id"],
               "gate_block": r["gate_block"], "block": r["block"], "dt_m1_min": r["dt_m1_min"], "dlum": r["dlum"], "method": r["method"], "config": r["config"],
               "duration_s": r["duration_s"], "status": r["status"], "timing_s": {"total_warm": r["time_s"]},
               "sfm_ref": {"registered_pct": r["sfm_registered_pct"], "reproj_px": r["sfm_reproj_px"]},
               "appearance": {"lpips_alex": r["lpips"], "psnr_db": r["psnr"], "ssim": r["ssim"], "psnr_cc_db": r["psnr_cc"]},
               "geometry": {"aligned": r["aligned"], "ground_med_m": r["ground_med"], "facade_med_m": r["facade_med"], "reason": r["geo_reason"],
                            "judgeable": r["judgeable"], "scale_observable": r["scale_observable"], "horizontal_observable": r["horizontal_observable"]}}
        (d / f"{r['method']}_{r['config']}_{r['duration_s']}s.json").write_text(json.dumps(raw, ensure_ascii=False))
    items = list(rep["items"].values())
    IT.write_key(out / "rating_key.csv", items)
    sess = {i["item_id"]: i["session_id"] for i in items}
    specs = p.raters
    orders = IT.rater_orders(items, sess, [s.rater_id for s in specs])
    rng = np.random.default_rng(seed + 9)
    paths = S.write_rater_csvs(rep["rows"], orders, specs, out / "rater_forms", rng)
    # item list shown to raters (no method/session information: blind, 6.2)
    with open(out / "rating_items_for_raters.csv", "w", newline="", encoding="utf-8") as f:
        f.write("rater_id,item_order,item_id,block_id\n")
        for rid, order in orders.items():
            for k, iid in enumerate(order, 1):
                f.write(f"{rid},{k},{iid},{items_by(items, iid)['block_id']}\n")
    # ---- replay from files
    runs = loader.load_results(root)
    key = IT.read_key(out / "rating_key.csv")
    rows = H.read_forms(paths)
    by_run = {}
    for r in rows:
        k = key[r["item_id"]]
        by_run.setdefault((k["session_id"], k["method"], k["config"], k["duration_s"]), []).append(r)

    def rate(items_, stage):
        out_rows = []
        for it in items_:
            for r in by_run.get((it["session_id"], it["method"], it["config"], it["duration_s"]), []):
                out_rows.append({**r, "item_id": it["item_id"]})
        return out_rows

    rep2 = P.run_study(runs, cfg, rate, np.random.default_rng(seed + 2), ff=[m for m in cfg["feedforward_methods"] if m in p.models], nboot=300, fast=True)
    return {"selected": rep2["selected"], "gate": rep2["gate"]["result"], "n_runs": len(runs), "n_rows": len(rows),
            "same_selection": rep2["selected"] == rep["selected"], "same_gate": rep2["gate"]["result"] == rep["gate"]["result"],
            "p_b_equal": rep2["selection"]["p_b"] == rep["selection"]["p_b"]}


def items_by(items, iid):
    for i in items:
        if i["item_id"] == iid:
            return i


def cmd_analyze(a):
    """Real study: harness result JSONs + rater forms, one stage per call (staged.FileRater)."""
    from . import staged as ST
    cfg = C.load(a.config) if a.config else C.load()
    runs = loader.load_results(a.results)
    fr = ST.FileRater(a.workdir, a.raters.split(","))
    try:
        rep = P.run_study(runs, cfg, fr, np.random.default_rng(cfg["selection"]["lottery_seed"]), nboot=1000)
    except ST.NeedRatings as e:
        print(f"NEED RATINGS - stage {e.stage}: {e.n_missing} items. Give raters {e.path} and the matching stage_*_order.csv, then run again.")
        return 2
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {k: v for k, v in rep.items() if k not in ("runs", "rows", "items")}
    (out / "analysis_result.json").write_text(json.dumps(_jsonable(summary), ensure_ascii=False, indent=1))
    print("analysis complete; selected", rep["selected"], "gate", rep["gate"]["result"] if rep.get("gate") else None)
    return 0


def cmd_rehearsal(a):
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cfg = C.load()
    p = S.SimParams()
    t0 = time.time()
    rep, world = R.run_one(p, cfg, fast=False, nboot=1000)
    replay = file_replay(out / "synthetic_files", cfg, p, rep, p.seed)
    summary = {k: v for k, v in rep.items() if k not in ("runs", "rows", "items")}
    summary["replay_from_files"] = replay
    summary["runs_by_model_block"] = {}
    for r in rep["runs"]:
        summary["runs_by_model_block"].setdefault(r["method"], 0)
        summary["runs_by_model_block"][r["method"]] += 1
    # per-model P_B / mean LPIPS / SPD for the table
    summary["model_table"] = model_table(rep["runs"], cfg)
    summary["seconds"] = time.time() - t0
    summary["synthetic_notice"] = "SYNTHETIC DATA (T-011b rehearsal). Not real P0 results."
    (out / "analysis_rehearsal.json").write_text(json.dumps(_jsonable(summary), ensure_ascii=False, indent=1))
    print("rehearsal done", summary["selected"], summary["gate"]["result"], replay)


def model_table(runs, cfg):
    out = {}
    ms = sorted({r["method"] for r in runs if r["method"] in cfg["feedforward_methods"]})
    for m in ms:
        rs = [r for r in runs if r["method"] == m and r["block"] in ("P1", "P2", "P3") and r["duration_s"] == 30 and r["capture_path"] == "D1-V"]
        lp = [r["lpips"] for r in rs if r["status"] == "OK" and r["lpips"] is not None]
        tm = [r["time_s"] for r in rs if r["time_s"] is not None]
        out[m] = {"n": len(rs), "fail": float(np.mean([r["status"] != "OK" for r in rs])) if rs else None, "lpips_med": float(np.median(lp)) if lp else None,
                  "lpips_iqr": [float(np.percentile(lp, 25)), float(np.percentile(lp, 75))] if lp else None, "spd_med": float(np.median(tm)) if tm else None}
    return out


def cmd_recovery(a):
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cfg = C.load()
    res = {"notice": "SYNTHETIC DATA (T-011b rehearsal)", "n_main": a.reps}
    t0 = time.time()
    p = S.SimParams()
    probs = RC.true_b_probs(p, cfg, n_per=a.truth_n)
    res["true_pb_expected"] = RC.true_pb_expected(probs, p.models)
    res["true_m1_b_rate"] = {m: float(np.mean([probs[(m, s, "M1")] for s in ("S1", "S2", "S3", "S4")])) for m in p.models}
    r = RC.replicate(p, cfg, a.reps, seed0=1000, procs=a.procs)
    res["main"] = {"selection": RC.summarize_selection(r, p), "gate": RC.summarize_gate(r, probs, p), "tests": power_rates(r), "minutes": float(np.mean([x["minutes"] for x in r if "minutes" in x and x["minutes"]]))}
    print("main", time.time() - t0, flush=True)
    # tie: the two best models equal
    pt = p.copy()
    pt.model_effect = {**p.model_effect, "FF-PI3": p.model_effect["FF-VG"]}
    rt = RC.replicate(pt, cfg, a.reps // 2, seed0=5000, procs=a.procs)
    res["tie"] = {"selection": RC.summarize_selection(rt, pt), "tie_models": ["FF-VG", "FF-PI3"]}
    print("tie", time.time() - t0, flush=True)
    # null: no effects anywhere
    pn = S.null_params()
    rn = RC.replicate(pn, cfg, a.reps, seed0=9000, procs=a.procs)
    res["null"] = {"fp": RC.summarize_false_positive(rn), "selection": RC.summarize_selection(rn, pn)}
    print("null", time.time() - t0, flush=True)
    # null, but the models differ in how often they fail (quality of a successful run is identical): reliability really differs (9.5)
    ph = S.null_params(equal_fail=True)
    ph.fail_prob = {"FF-MA": 0.01, "FF-DA3": 0.04, "FF-VG": 0.01, "FF-PI3": 0.10, "*": 0.02}
    rh = RC.replicate(ph, cfg, a.reps // 2, seed0=11000, procs=a.procs)
    res["null_hetero_fail"] = {"fp": RC.summarize_false_positive(rh), "selection": RC.summarize_selection(rh, ph)}
    print("null_hetero_fail", time.time() - t0, flush=True)
    # bad cases
    nb = max(30, a.reps // 6)
    bad = {}
    pr = p.copy()
    pr.raters = [p.raters[0], p.raters[1], S.RaterSpec("R3", 0.0, 0.6, random=True)]
    probs_r = RC.true_b_probs(pr, cfg, n_per=a.truth_n // 2)
    rr = RC.replicate(pr, cfg, nb, seed0=13000, procs=a.procs)
    bad["random_rater"] = {"selection": RC.summarize_selection(rr, pr), "gate": RC.summarize_gate(rr, probs_r, pr), "alpha_q1_judgement": count([x["alpha_q1_j"] for x in rr if "error" not in x]),
                           "recalibrated_rate": float(np.mean([bool(x["recal"]) for x in rr if "error" not in x])), "use_a_rate": float(np.mean([bool(x["use_a"]) for x in rr if "error" not in x])),
                           "use_g_rate": float(np.mean([bool(x["use_g"]) for x in rr if "error" not in x]))}
    ps = p.copy(all_sfm_fail_scene="S3")
    rs = RC.replicate(ps, cfg, nb, seed0=17000, procs=a.procs)
    cfg_d = C.load(**{"geometry_policy.method_specific_missing_is_d": True})
    bad["scene_all_sfm_fail"] = {"selection": RC.summarize_selection(rs, ps), "gate": RC.summarize_gate(rs, RC.true_b_probs(ps, cfg, n_per=a.truth_n // 2), ps), "scene": "S3"}
    pe = p.copy(early_stop_prob=0.35, early_stop_m3_extra=0.15)
    re_ = RC.replicate(pe, cfg, nb, seed0=21000, procs=a.procs)
    bad["many_early_stops"] = {"selection": RC.summarize_selection(re_, pe), "early_share": float(np.mean([x["early_share"] for x in re_ if "error" not in x])),
                               "gate": RC.summarize_gate(re_, RC.true_b_probs(pe, cfg, n_per=a.truth_n // 2), pe)}
    cfg0 = C.load(**{"early_stop.tolerance_s": 0.0})
    r0 = RC.replicate(p.copy(full_duration_s=59.75), cfg0, 12, seed0=25000, procs=1)    # the rc4 situation: 59.75 s last-PTS with the literal rule
    bad["literal_early_stop_rule"] = {"n": len(r0), "early_share": float(np.mean([x["early_share"] for x in r0 if "error" not in x])), "errors": sum("error" in x for x in r0),
                                      "selected_best": float(np.mean([x.get("selected") == "FF-VG" for x in r0 if "error" not in x]))}
    res["bad"] = bad
    res["seconds"] = time.time() - t0
    (out / "recovery.json").write_text(json.dumps(_jsonable(res), ensure_ascii=False, indent=1))
    print("recovery done", res["seconds"])


def count(xs):
    from collections import Counter
    return dict(Counter(xs))


def power_rates(res):
    ok = [r for r in res if "error" not in r and r["selected"]]
    per = {}
    for r in ok:
        for name, hyp, fam, praw, ph in r["tests"]:
            key = name.split(" (")[0]
            per.setdefault(key, []).append(ph < 0.05 if ph == ph else False)
    return {k: float(np.mean(v)) for k, v in per.items()}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="research.analysis")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("rehearsal")
    a1.add_argument("--out", required=True)
    a2 = sub.add_parser("recovery")
    a2.add_argument("--out", required=True)
    a2.add_argument("--reps", type=int, default=400)
    a2.add_argument("--truth-n", type=int, default=1500)
    a2.add_argument("--procs", type=int, default=2)
    a4 = sub.add_parser("analyze")
    a4.add_argument("--results", required=True)
    a4.add_argument("--workdir", required=True)
    a4.add_argument("--raters", required=True, help="comma separated rater ids, e.g. R1,R2,R3")
    a4.add_argument("--out", required=True)
    a4.add_argument("--config")
    a3 = sub.add_parser("report")
    a3.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "analyze":
        return cmd_analyze(a)
    if a.cmd == "rehearsal":
        cmd_rehearsal(a)
    elif a.cmd == "recovery":
        cmd_recovery(a)
    else:
        from . import report_html
        report_html.build(Path(a.out))


if __name__ == "__main__":
    sys.exit(main() or 0)
