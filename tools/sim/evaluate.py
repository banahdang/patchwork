"""Turn ``rehearsal.json`` into the funnel, the error-injection verdicts and the stage time table."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import numpy as np

from tools.sim.errors import CATALOG

STAGE_ORDER = ["inbox", "convert", "validate", "leak", "export", "push_guard", "purge_raw", "gt coverage", "sfm", "harness"]
MAC_BLUR_S_PER_FRAME = 3.40


def _dist_m(lat1, lon1, lat2, lon2):
    x = math.radians(lon2 - lon1) * math.cos(math.radians(0.5 * (lat1 + lat2)))
    return 6_371_000 * math.hypot(x, math.radians(lat2 - lat1))


def _gps_offset(sessions: Path, sid: str, region: str, lat: float, lon: float):
    p = sessions / region / sid / "gps.csv"
    if not p.is_file():
        return None
    with open(p) as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return None
    return round(float(np.median([_dist_m(float(r["lat"]), float(r["lon"]), lat, lon) for r in rows])), 1)


def _upside_down(sessions: Path, sid: str, region: str, truth_png: Path):
    """E10 check: is the stored middle frame closer to the truth (upright) frame or to its 180-degree turn?"""
    from PIL import Image

    rgb = sorted((sessions / region / sid / "rgb").iterdir())
    if not rgb or not truth_png.is_file():
        return None
    a = np.asarray(Image.open(rgb[len(rgb) // 2]).convert("L").resize((90, 160)), float)
    t = np.asarray(Image.open(truth_png).convert("L").resize((90, 160)), float)
    d0, d180 = np.abs(a - t).mean(), np.abs(a - t[::-1, ::-1]).mean()
    return {"diff_upright": round(float(d0), 1), "diff_turned_180": round(float(d180), 1), "stored_upside_down": bool(d180 < d0)}


def summarize(out: Path) -> dict:
    out = Path(out)
    R = json.loads((out / "rehearsal.json").read_text(encoding="utf-8"))
    data = out / "PATCHWORK_data"
    sessions = data / "sessions"
    from tools.sim.rehearsal import leak_scan  # re-scan with the current scanner (cheap; keeps old runs comparable)

    R["leaks"] = {k: leak_scan(sessions / k) for k in R["leaks"] if (sessions / k / "rgb").is_dir()}
    shots = R["maps"]["shots"]
    sess_of = R["maps"]["session_of_file"]
    conv = {}
    for r in R["convert"]:
        conv.setdefault(r["line"].split("/", 1)[1], []).append(r)
    inbox_iss = R["inbox_issues"]
    res_rows = R.get("results_rows", [])
    by_sess = {}
    for r in res_rows:
        by_sess.setdefault(r["session_id"], []).append(r)

    def region_of(sid):
        for k in R["validation"]:
            if k.endswith("/" + sid):
                return k.split("/")[0]
        return "se-malmo"

    # ------------------------------------------------------------------ blur misses against the truth (stand-in markers)
    from tools.sim import capture as cap
    from tools.sim import errors as errmod
    from tools.sim import plan as planmod

    P = planmod.places()
    errmod.build(P)
    drawn = covered = 0
    by_scene: dict = {}
    misses = []
    miss_by_sess: dict = {}
    for f, sh in shots.items():
        if sh["kind"] != "video" or f not in sess_of or "E10" in sh["tags"]:
            continue
        sd = sessions / region_of(sess_of[f]) / sess_of[f]
        tj = data / "_truth" / "shots" / sh["day"] / (f + ".json")
        if not (tj.is_file() and (sd / "privacy" / "blur_report.json").is_file() and (sd / "frames.csv").is_file()):
            continue
        tr = json.loads(tj.read_text())
        tv, Tenu = np.asarray(tr["t_video"]), np.asarray(tr["c2w_enu"])
        k = cap.Intr(**tr["intr"])
        rep = {r["frame_id"]: r for r in json.loads((sd / "privacy" / "blur_report.json").read_text())["per_frame"]}
        with open(sd / "frames.csv") as fh:
            for row in csv.DictReader(fh):
                i_ = int(np.argmin(np.abs(tv - float(row["t_device"]))))
                boxes = [b[:4] for b in rep.get(int(row["frame_id"]), {}).get("boxes", [])]
                for kind, x0, y0, x1, y1 in cap.marker_boxes(P[sh["place"]], Tenu[i_], k):
                    area = (x1 - x0) * (y1 - y0)
                    best = max([max(0, min(x1, b[2]) - max(x0, b[0])) * max(0, min(y1, b[3]) - max(y0, b[1])) for b in boxes] or [0])
                    ok = best >= 0.5 * area
                    drawn += 1
                    covered += ok
                    bs = by_scene.setdefault(sh["scene"], [0, 0])
                    bs[0] += 1
                    bs[1] += ok
                    if not ok:
                        miss_by_sess[sess_of[f]] = miss_by_sess.get(sess_of[f], 0) + 1
                    if not ok and len(misses) < 30:
                        misses.append({"session": sess_of[f], "frame": int(row["frame_id"]), "kind": kind, "box": [x0, y0, x1, y1],
                                       "scene": sh["scene"], "method": sh["method"]})
    leak_frames = sum(v.get("frames_with_unblurred_marker", 0) for v in R["leaks"].values())

    # ------------------------------------------------------------------ funnel (plan captures only)
    plan_files = [f for f, s in shots.items() if s["block"] != "err"]
    exported = set()
    for p in (data / "export").glob("*/*/meta.json"):
        exported.add(p.parent.name)
    pushed_ok = R["push"]["clean"]["remote_calls"] > 0
    stages = []

    def count(name, pred):
        n = [f for f in plan_files if pred(f)]
        stages.append({"stage": name, "n": len(n)})
        return n

    count("생성(촬영)", lambda f: True)
    count("inbox 검사 통과", lambda f: not any(i["level"] == "error" for i in inbox_iss.get(f, [])))
    f2 = count("변환·블러 완료", lambda f: any(r["status"] == "converted" for r in conv.get(f, [])))
    count("계약 검증 통과", lambda f: f in sess_of and R["validation"].get(f"{region_of(sess_of[f])}/{sess_of[f]}", {}).get("ok"))
    count("블러 누락 0 (참값 표지 대조)", lambda f: f in sess_of and not miss_by_sess.get(sess_of[f]))
    f5 = count("export", lambda f: f in sess_of and sess_of[f] in exported)
    count("push_guard 통과(깨끗한 export)", lambda f: pushed_ok and f in sess_of and sess_of[f] in exported)
    f7 = count("참조 자세(SfM 성공 또는 기기 자세)", lambda f: f in sess_of and (R["sfm"].get(sess_of[f], {}).get("glomap") or R["sfm"].get(sess_of[f], {}).get("path") == "A"))
    f8 = count("하네스 결과 OK(5종 중 1개 이상)", lambda f: f in sess_of and any(r["status"] == "OK" for r in by_sess.get(sess_of[f], [])))

    def geo_ok(f):
        rows = by_sess.get(sess_of.get(f, ""), [])
        return any(r.get("geo_judgeable") in ("absolute", "relative_only") for r in rows)

    f9 = count("기하 비교 가능(실외, 정답 정렬 성공; 상대 포함)", geo_ok)
    outdoor = [f for f in plan_files if shots[f]["scene"] in {f"S{i}" for i in range(1, 9)}]

    geo_reasons: dict = {}
    for f in outdoor:
        if shots[f]["kind"] != "video" or f not in sess_of:
            continue
        r = next((r for r in by_sess.get(sess_of[f], []) if r["method"] == "SYN-GOOD"), None)
        key = "결과 없음" if r is None else ((r.get("geo_judgeable") or "-") + ("/" + r["geo_reason"] if r.get("geo_reason") else "")
                                                      + ("/" + r["align_reason"] if r.get("align_reason") else ""))
        geo_reasons[key] = geo_reasons.get(key, 0) + 1

    # per-block funnel
    blocks = {}
    for f in plan_files:
        b = shots[f]["block"]
        d = blocks.setdefault(b, {"n": 0, "converted": 0, "exported": 0, "sfm_or_device": 0, "harness_ok": 0, "geo_abs": 0})
        d["n"] += 1
        d["converted"] += f in f2
        d["exported"] += f in f5
        d["sfm_or_device"] += f in f7
        d["harness_ok"] += f in f8
        d["geo_abs"] += f in f9

    # ------------------------------------------------------------------ error verdicts
    tagged = {}
    for f, s in shots.items():
        for t in s["tags"]:
            tagged.setdefault(t, []).append(f)
    obs = {}

    def file_obs(eid, files):
        o = {"inbox": [], "convert": [], "validate": None, "notes": []}
        for f in files:
            o["inbox"] += [f"{i['code']}({i['level'][0]})" for i in inbox_iss.get(f, [])]
            for r in conv.get(f, []):
                o["convert"].append(f"{r['status'].upper()} {' '.join(r['codes'])} {(r.get('error') or '')[:90]}".strip())
            if f in sess_of:
                v = R["validation"].get(f"{region_of(sess_of[f])}/{sess_of[f]}")
                o["validate"] = v
        return o

    for eid, *_ in CATALOG:
        files = tagged.get(eid, [])
        o = file_obs(eid, files)
        if eid == "E04":
            o["inbox"] = [f"{i['code']}({i['level'][0]})" for f in tagged.get("E04", []) for i in inbox_iss.get(f, [])]
        if eid == "E24":
            o = file_obs(eid, ["IMG_9999.MOV"])
        if eid == "E13":
            o = file_obs(eid, ["IMG_0899.MOV"])
            ctrl = tagged.get("CTRL", [None])[0]
            o["notes"].append(f"원본 {ctrl} → {sess_of.get(ctrl)}, 사본 IMG_0899.MOV → {sess_of.get('IMG_0899.MOV')}")
        if eid == "E23":
            o["inbox"] = [f"{i['code']}({i['level'][0]})" for d, lst in R["day_issues"].items() if "iphone13" in d for i in lst]
            o["inbox"] += [f"{i['code']}({i['level'][0]})" for f in files for i in inbox_iss.get(f, [])]
        if eid == "E08":
            files = tagged.get("E08a", []) + tagged.get("E08b", [])
            o = file_obs(eid, files)
            for f in files:
                if f in sess_of:
                    sh = shots[f]
                    from tools.sim.plan import PLACES

                    la, lo = next((x[2], x[3]) for x in PLACES if x[0] == sh["place"])
                    o["notes"].append(f"{f}: 변환됨, gps.csv 중앙 위치가 실제 장소에서 {_gps_offset(sessions, sess_of[f], 'se-malmo', la, lo)} m")
        if eid == "E09":
            for f in files:
                if f in sess_of:
                    o["notes"].append(f"{f}: 변환됨 → {sess_of[f]}")
        if eid == "E10":
            for f in files:
                if f in sess_of:
                    day = shots[f]["day"]
                    u = _upside_down(sessions, sess_of[f], "se-malmo", out / "PATCHWORK_data" / "_truth" / "previews" / day / (f + ".png"))
                    o["notes"].append(f"{f}: 저장된 프레임 {u}")
        if eid == "E12":
            for f in files:
                if f in sess_of:
                    m = json.loads((sessions / "se-malmo" / sess_of[f] / "meta.json").read_text())
                    cap = m["capture"]
                    o["notes"].append(f"target_duration_s={cap.get('target_duration_s')}, 실제 {cap.get('video', {}).get('duration_s')} s, "
                                      f"경고 {[w for w in (m.get('extensions', {}).get('recon_converter', {}).get('findings') or []) if 'SHORT' in str(w)]}")
        if eid == "E15":
            o["notes"].append("; ".join(f"{r['line'].split('/')[-1]} → {r['status']} {r.get('session')}" for r in R["convert"] if r["line"].startswith("20261206_s23")))
        obs[eid] = o

    verdict = {}

    def put(eid, caught_stage, how, evidence):
        exp_stage = next(c[3] for c in CATALOG if c[0] == eid)
        if caught_stage is None:
            v = "안 잡힘"
        elif caught_stage == "ok-expected":
            v = "정상 처리(기대대로)"
        elif caught_stage == "partial":
            v = "부분"
        elif any(s.strip() in caught_stage for s in exp_stage.split("/")) or caught_stage in exp_stage:
            v = "기대 단계에서 잡힘"
        else:
            v = "다른 단계에서 잡힘"
        verdict[eid] = {"verdict": v, "caught_stage": caught_stage, "how": how, "evidence": evidence}

    for eid in ("E01", "E02", "E03", "E04", "E05", "E24"):
        o = obs[eid]
        errs = [x for x in o["inbox"] if x.endswith("(e)")]
        warns = [x for x in o["inbox"] if x.endswith("(w)")]
        # T-014a: a capture file without a memo line is now listed by the converter (status "unreferenced", exit 1, T-014b)
        stops = ("FAILED", "STOPPED", "UNREFERENCED") if eid == "E04" else ("FAILED", "STOPPED")
        stage = "inbox" if errs else ("convert" if any(c.startswith(stops) and not c.startswith("UNREFERENCED_ALLOWED") for c in o["convert"])
                                      else ("partial" if warns else None))
        put(eid, stage, (", ".join(sorted(set(o["inbox"]))) or "-") + (" (경고만, 변환기는 이 파일을 조용히 건너뜀)" if stage == "partial" else ""), o)
    for eid in ("E06", "E07", "E11", "E14", "E25", "E26"):
        o = obs[eid]
        st = [c for c in o["convert"] if c.startswith(("FAILED", "STOPPED"))]
        inb = [x for x in o["inbox"] if x.endswith("(e)")]
        put(eid, "inbox" if inb else ("convert" if st else None), "; ".join(st)[:160] or "변환됨", o)
    o = obs["E08"]
    st = [c for c in o["convert"] if c.startswith(("FAILED", "STOPPED"))]
    conv_ok = [c for c in o["convert"] if c.startswith("CONVERTED")]
    put("E08", "partial" if st and conv_ok else ("convert" if st else None), "; ".join(o["convert"])[:200], o)
    o = obs["E09"]
    st = [c for c in o["convert"] if c.startswith(("FAILED", "STOPPED"))]
    put("E09", "convert" if st else ("validate" if o["validate"] and not o["validate"]["ok"] else None), "; ".join(o["convert"])[:160], o)
    for eid in ("E10", "E12", "E13"):
        o = obs[eid]
        st = [c for c in o["convert"] if c.startswith(("FAILED", "STOPPED", "ALREADY")) or " W_" in c]
        inb = [x for x in o["inbox"] if x.endswith("(e)")]
        put(eid, "inbox" if inb else ("convert" if st else None), "; ".join(o["convert"])[:160], o)
    o = obs["E23"]
    put("E23", "inbox" if any(x.startswith("W_INBOX_DEVICE") or x.startswith("E_") for x in o["inbox"]) else None, ", ".join(sorted(set(o["inbox"]))) or "-", o)
    o = obs["E15"]
    s23 = [r for r in R["convert"] if r["line"].startswith("20261206_s23")]
    ids = {r.get("session") for r in s23 if r["status"] == "converted"}
    put("E15", "ok-expected" if len(ids) == 2 else None, o["notes"][0] if o["notes"] else "-", o)
    # E16
    e16 = R["e16"]
    pj = R["push"]["as_exported"]
    if not R["export"].get("e16_exported"):
        put("E16", "export", "export가 거부", {"export": R["export"]})
    elif pj["blocked"] and any(e16["session"].split("/")[1] in x for x in pj["reasons"]):
        put("E16", "push_guard", "; ".join(pj["reasons"])[:200], {"push": pj})
    else:
        put("E16", None, f"export됨, push {'차단(다른 이유)' if pj['blocked'] else '통과'}; 디스크 재검사 표지 {e16.get('leak')}프레임", {"push": pj, "e16": e16})
    for eid, key in (("E17", "E17"), ("E18", "E18")):
        pr = R["push"][key]
        put(eid, "push_guard" if pr["blocked"] else None, "; ".join(pr["reasons"])[:200], pr)
    pg = R["purge"]
    put("E19", "purge_raw" if pg.get("status_day8_rc") == 3 and pg.get("overdue_lines") else None,
        f"8일째 --strict 종료 {pg.get('status_day8_rc')}, OVERDUE 줄 {pg.get('overdue_lines')} (2일째 종료 {pg.get('status_day2_rc')})", pg)
    e20 = R["e20"]
    b2 = next((v for k, v in e20.get("results", {}).items() if k.startswith("B2")), {})
    sg = next((v for k, v in e20.get("results", {}).items() if k.startswith("SYN-GOOD")), {})
    put("E20", "harness" if b2.get("flags") else None,
        f"B2: {b2.get('status')} {b2.get('flags')}; 같은 SfM을 자세 기준으로 쓴 SYN-GOOD: {sg.get('status')} (경고 없음)", e20)
    s5 = [k for k, v in R["maps"]["plan_sessions"].items() if v["scene"] == "S5"]
    fails = [k for k in s5 if not R["sfm"].get(k, {}).get("glomap") or R["sfm"].get(k, {}).get("registered_pct", 0) < 90]
    put("E21", "sfm" if fails else None, f"S5 {len(s5)}세션 중 SfM 실패·등록<90 % {len(fails)}", {k: R["sfm"].get(k) for k in s5})
    e22 = [sess_of[f] for f in tagged.get("E22", []) if f in sess_of]
    # T-014a: a facade-only cloud now has no ground plane -> ALIGN_FAILED/NO_GROUND_PLANE (scale not judgeable at all);
    # that is the stricter form of "relative_only" and counts as caught
    rel = [k for k in e22 if any(r.get("geo_judgeable") == "relative_only" or r.get("align_reason") == "NO_GROUND_PLANE"
                                 for r in by_sess.get(k, []))]
    reasons = sorted({(r.get("geo_judgeable") or "-") + "/" + (r.get("geo_reason") or "-") + ("/" + r["align_reason"] if r.get("align_reason") else "")
                      for k in e22 for r in by_sess.get(k, [])})
    s3 = [k for k, v in R["maps"]["plan_sessions"].items() if v["scene"] == "S3" and v["kind"] == "video"]
    s3rel = [k for k in s3 if any(r.get("geo_judgeable") == "relative_only" for r in by_sess.get(k, []))]
    put("E22", "harness" if rel else None, f"정면 전용 {len(e22)}세션: relative_only 또는 NO_GROUND_PLANE {len(rel)} (판정/사유 {reasons}); 계획 S3 {len(s3)}세션 중 relative_only {len(s3rel)}",
        {"e22": e22, "relative": rel})
    lund = [k for k, v in R["maps"]["plan_sessions"].items() if "lund" in v["place"] and v["kind"] == "video" and v["scene"] in {f"S{i}" for i in range(1, 9)}]
    cov = R["gt"].get("coverage_before", {})
    chosen = {k: R["harness_sessions"].get(k, {}).get("gt_area") for k in lund}
    good = [k for k, c in chosen.items() if c and "lund" in c]
    put("E27", "gt coverage" if cov.get("rc") == 5 else None,
        f"보강 전 check-coverage 종료 {cov.get('rc')} ({cov.get('counts')}); 하네스가 룬드 영역을 고른 세션 {len(good)}/{len(lund)}", {"chosen": chosen})

    # ------------------------------------------------------------------ timings + extrapolation
    tim = R["timings"]
    n_frames_conv = sum((r.get("frames") or 0) for r in R["convert"] if r["status"] == "converted")
    return {"funnel": stages, "blocks": blocks, "geo_reasons_outdoor_dv": geo_reasons, "outdoor_plan": len(outdoor), "errors": verdict, "observations": obs,
            "timings": tim, "frames_converted": n_frames_conv,
            "blur_markers": {"drawn": drawn, "covered": covered, "missed": drawn - covered, "by_scene": by_scene, "misses": misses, "miss_by_session": miss_by_sess,
                             "leak_frames_on_disk": leak_frames,
                             "note": "표지 대역 기준(참값 투영 상자 vs 블러 보고 상자, 면적 50 % 이상 덮이면 블러됨). 실제 얼굴 검출 재현율이 아님"},
            "verdict_counts": {v: sum(1 for x in verdict.values() if x["verdict"] == v) for v in sorted({x["verdict"] for x in verdict.values()})}}


if __name__ == "__main__":
    import sys

    run = Path(sys.argv[1])
    S = summarize(run)
    (run / "summary.json").write_text(json.dumps(S, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(run / "summary.json", S["verdict_counts"], S["blur_markers"])
