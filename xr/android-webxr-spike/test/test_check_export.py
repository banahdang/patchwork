"""T-012 QA round 1 (M1-M6): check_export.py may only say PASS on evidence.

Every broken input QA used (and a few more) is pinned here as a negative test, next to a positive control that proves
the tool CAN say PASS when the evidence is complete. Run:   python3 -m pytest -q test/test_check_export.py
Needs test/out/*_002.zip (written by `node --test test/export.test.mjs`, i.e. `npm run test:export`).

Exit codes under test: 0 = no FAIL, 1 = FAIL, 2 = input error, 3 = tool error.
"""
from __future__ import annotations

import copy
import json
import zipfile
from pathlib import Path

import pytest

import check_export as ce  # test/ is on sys.path (pytest rootdir conftest-less: same folder)

HERE = Path(__file__).resolve().parent
BASE_ZIPS = sorted((HERE / "out").glob("*_s23_002.zip"))
pytestmark = pytest.mark.skipif(not BASE_ZIPS, reason="run `node --test test/export.test.mjs` first (writes test/out/*.zip)")

RID = "11111111-2222-3333-4444-555555555555"
SK = "session-key-1"


# ------------------------------------------------------------------ fixtures
def rewrite_zip(src: Path, dst: Path, meta_fn=None, drop_frames=False, drop_imu=False, drop_gps=False):
    zi = zipfile.ZipFile(src)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for n in zi.namelist():
            if n.endswith("/"):
                continue
            b = zi.read(n)
            if drop_frames and "/rgb/" in n:
                continue
            if drop_imu and n.endswith("imu.csv"):
                continue
            if drop_gps and n.endswith("gps.csv"):
                continue
            if n.endswith("meta.json") and meta_fn:
                m = json.loads(b)
                meta_fn(m)
                b = json.dumps(m).encode()
            if n.endswith("poses.csv") and drop_frames:
                b = (b.decode().splitlines()[0] + "\n").encode()
            zo.writestr(n, b)


def real_meta(m, rid=RID):
    """Make the base look like a real-device export that came out of test mode."""
    t = m["extensions"]["t005"]
    t["simulated"] = False
    m["device"]["model"] = "SM-S911B"
    m["device"]["id"] = "s23"
    m["app"]["mode"] = "immersive-ar"
    m["notes"] = "T-005 S23 WebXR spike export"
    t["test_mode"] = {"active": True, "report_id": rid, "fault_injected": None, "sim": False, "build": "x"}
    cap = t["capture"]
    cap["dropped_at_export"] = {"shutter": 0, "size_change": 0, "non_increasing": 0, "bad_pose": 0, "imu_invalid": 0, "imu_shutter": 0, "gps_shutter": 0}
    t["runtime"] = {"capture_gl": "x", "jpeg_encoder": "x", "gps_status": "off", "context_lost": False}
    t.pop("perf", None)


@pytest.fixture(scope="session")
def base(tmp_path_factory):
    d = tmp_path_factory.mktemp("ce")
    z = d / "base.zip"
    rewrite_zip(BASE_ZIPS[0], z, real_meta)
    info = zipfile.ZipFile(z)
    meta = json.loads(info.read(next(n for n in info.namelist() if n.endswith("meta.json"))))
    return {"dir": d, "zip": z, "meta": meta, "sid": meta["session_id"]}


def chk(cid, value, status="pass", label=None, expect="x"):
    return {"id": cid, "label": label or cid, "value": value, "expect": expect, "status": status, "req": True}


def run_rec(scn, checks, day="2026-12-16", answers=None, measures=None, verdict="PASS", **kw):
    r = {"run_id": f"{scn}-{day}", "scenario": scn, "title": scn, "verdict": verdict, "started_utc": f"{day}T11:00:00.000Z", "ended_utc": f"{day}T11:20:00.000Z",
         "simulated": False, "fault": None, "session_key": None, "run_fps": {"mean_fps": 58.0, "low1_fps": 40.0}, "checks": checks, "measures": measures or {}, "phases": {}, "answers": answers or {}, "events": {"event_log": []}}
    r.update(kw)
    return r


def good_report(base):
    meta = base["meta"]
    ev = {e["type"]: e["utc"] for e in meta["extensions"]["t005"]["shutter_events"]}
    ST06 = [chk(f"walk{k}_{x}", "ok") for k in (1, 3, 10) for x in ("valid", "ratio")] + [chk(f"jump{k}_auto", "0 m") for k in ("13", "310", "101")]
    runs = [
        run_rec("ST-01", [chk("start", 1.4), chk("fps_mean", 58)], answers={"orient": "upright", "jump": "no"}),
        run_rec("ST-04", [chk(f"{t}_{k}", "ok") for t in ("turn_l1", "turn_r1", "turn_l10", "turn_r10") for k in ("turn", "map")] + [chk("yaw_offset", 0.0)]),
        run_rec("ST-05", [chk("rate1", "20/20 = 1"), chk("rate4", "19/20 = 0.95"), chk("stop_lag", 0.7), chk("false_shake", 0), chk("false_twist", 0), chk("direction", 0.95)], calibration={"peakMin": 0.7}),
        *[run_rec("ST-06", ST06, day=d, answers={"comfort1": 4}) for d in ("2026-12-16", "2026-12-17", "2026-12-18")],
        run_rec("ST-07", [chk(c, "ok") for c in ("close_latency", "A_eq_B", "audit", "audit_imu", "restore", "C_gt_B", "rapid_final")] + [chk("audit_gps", "gps 0 / 0", status="info")], session_key=SK,
                measures={"shutter_times": {"last_close_utc": ev.get("close"), "last_open_utc": ev.get("open")}}),
        run_rec("ST-08", [chk("duration", 600), chk("fps_each", "58 / 57 / 58 / 57"), chk("fps_end", 0.98), chk("saved_even", "2 / 2 / 2 / 2"), chk("temp", "1 / 2 / 3 / 3 / 3"), chk("freeze", 0)], session_key=SK),
        run_rec("ST-09", [chk(c, "ok") for c in ("export_ok", "frames", "no_leak", "file_saved")], session_key=SK),
        run_rec("ST-10", [chk(c, "ok") for c in R10] , measures={"denied": {"errName": "NotAllowedError", "errMessage": "Permission denied", "cameraPermission": "denied"}}),
    ]
    return {
        "schema": "patchwork-spike-test-report/1", "report_id": RID, "created_utc": "2026-12-16T10:00:00Z", "build": "b", "tz_offset_min": -60, "simulated": False,
        "persistent_storage": True, "device": {"model": "SM-S911B"}, "page": {"url_search": "?test=1"}, "step_calibration": {"peakMin": 0.7, "lo": 0.4, "hi": 1.0, "actual": 20, "default_count": 12},
        "sessions": [{"session_key": SK, "session_id": base["sid"], "zip_name": "x.zip", "simulated": False, "dropped_at_export": {"shutter": 0, "imu_shutter": 0, "gps_shutter": 0}}],
        "summary": {"acceptance4_runs_on_distinct_days": 3, "st06_days": ["2026-12-16", "2026-12-17", "2026-12-18"], "scenarios": {}},
        "runs": runs, "notes": [],
    }


R10 = ["denied_shown", "text", "frames0"]


def go(tmp_path, zips, rep=None, name="out", extra=()):
    """Run the tool in-process; returns (rc, rows dict id->row, json dict, stderr text)."""
    outj = tmp_path / f"{name}.json"
    args = []
    for z in zips:
        args += ["--zip", str(z)]
    if rep is not None:
        rp = tmp_path / f"{name}_rep.json"
        rp.write_text(rep if isinstance(rep, str) else json.dumps(rep))
        args += ["--report", str(rp)]
    args += ["--json", str(outj), "--out", str(tmp_path / f"{name}.md"), *extra]
    import io
    import contextlib

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = ce.main(args)
    d = json.loads(outj.read_text()) if outj.exists() else None
    rows = {r["id"]: r for r in d["rows"]} if d else {}
    return rc, rows, d, err.getvalue()


def zip_with(base, tmp_path, name, **kw):
    dst = tmp_path / f"{name}.zip"
    meta_fn = kw.pop("meta_fn", None)

    def f(m):
        real_meta(m)
        if meta_fn:
            meta_fn(m)

    rewrite_zip(BASE_ZIPS[0], dst, f, **kw)
    return dst


def not_pass(rows, *ids):
    for i in ids:
        assert rows[i]["verdict"] != ce.PASS, f"{i} must not be PASS: {rows[i]['evidence'][:200]}"


# ------------------------------------------------------------------ positive control: the tool CAN say PASS
def test_positive_control_complete_evidence_gives_pass_and_is_not_marked_sim(base, tmp_path):
    rc, rows, d, err = go(tmp_path, [base["zip"]], good_report(base))
    assert rc == 0, (err, [(k, r["verdict"], r["evidence"][:120]) for k, r in rows.items() if r["verdict"] == ce.FAIL])
    for i in ("F1", "F2", "F4", "F7", "F11", "S1", "R1", "R2", "R3", "R5", "R6", "R7", "R8", "R9", "R10", "R13", "R15", "R16"):
        assert rows[i]["verdict"] == ce.PASS, (i, rows[i]["verdict"], rows[i]["evidence"][:300])
    assert not d["simulated"], d["sim_reasons"]
    assert not d["overall"].startswith("SIM")


# ------------------------------------------------------------------ M1: no vacuous PASS from empty / null evidence
@pytest.mark.parametrize("scn", ["ST-04", "ST-05", "ST-06", "ST-08", "ST-10"])
def test_m1_emptied_checks_and_measures_never_pass(base, tmp_path, scn):
    rep = good_report(base)
    for r in rep["runs"]:
        if r["scenario"] == scn:
            r["checks"], r["measures"] = [], {}
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rc in (0, 1) and "Traceback" not in err
    ids = {"ST-04": "R5", "ST-05": "R6", "ST-06": "R5", "ST-08": "R8", "ST-10": "R10"}[scn]
    not_pass(rows, ids, "S1")


def test_m1_all_values_null_is_not_a_crash_and_not_a_pass(base, tmp_path):
    rep = good_report(base)
    for r in rep["runs"]:
        for c in r["checks"]:
            c["value"] = None
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rc in (0, 1), err
    assert "Traceback" not in err
    not_pass(rows, "R1", "R5", "R6", "R7", "R8", "R10")


def test_m1_values_zeroed_while_status_stays_pass(base, tmp_path):
    rep = good_report(base)
    for r in rep["runs"]:
        if r["scenario"] == "ST-05":
            for c in r["checks"]:
                if c["id"] in ("rate1", "rate4"):
                    c["value"] = "0/0 = -"
                if c["id"] == "stop_lag":
                    c["value"] = 99
        if r["scenario"] == "ST-01":
            r["run_fps"] = {"mean_fps": 0, "low1_fps": 0}
            r["checks"][0]["value"] = 0
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    not_pass(rows, "R1", "R2", "R6")


def test_m1_status_pass_but_value_breaks_the_rule_is_caught(base, tmp_path):
    rep = good_report(base)
    for r in rep["runs"]:
        if r["scenario"] == "ST-05":
            [c for c in r["checks"] if c["id"] == "stop_lag"][0]["value"] = 1.4  # old 1.5 s limit would pass; status says pass
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R6"]["verdict"] == ce.FAIL and "1.4" in rows["R6"]["evidence"]
    assert rc == 1


def test_m1_runtime_key_missing_is_not_zero_context_losses(base, tmp_path):
    z = zip_with(base, tmp_path, "noruntime", meta_fn=lambda m: m["extensions"]["t005"].pop("runtime"))
    rc, rows, d, err = go(tmp_path, [z], good_report(base) | {})
    not_pass(rows, "R15")
    z2 = zip_with(base, tmp_path, "noctx", meta_fn=lambda m: m["extensions"]["t005"]["runtime"].pop("context_lost"))
    rc, rows, d, err = go(tmp_path, [z2], None, "noctx")
    assert rows["R15"]["verdict"] == ce.UNJ


def test_m1_dropped_at_export_missing_is_not_zero_drops(base, tmp_path):
    z = zip_with(base, tmp_path, "nodrop", meta_fn=lambda m: m["extensions"]["t005"]["capture"].pop("dropped_at_export"))
    rc, rows, d, err = go(tmp_path, [z])
    not_pass(rows, "F4", "F7", "F7g")


def test_m1_zero_frame_zip_has_no_vacuous_pass(base, tmp_path):
    def z0(m):
        m["capture"]["rgb"]["count"] = 0
        c = m["extensions"]["t005"]["capture"]
        c["frames_saved_on_device"] = 0
        c["frames_exported"] = 0

    z = zip_with(base, tmp_path, "zero", meta_fn=z0, drop_frames=True)
    rc, rows, d, err = go(tmp_path, [z], good_report(base))
    assert rc == 1
    assert rows["F2"]["verdict"] == ce.FAIL
    not_pass(rows, "F4", "F5", "F6", "R7")
    assert rows["F3"]["verdict"] == ce.FAIL


def test_m1_no_runs_gives_no_s1_pass(base, tmp_path):
    rep = good_report(base)
    rep["runs"] = []
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["S1"]["verdict"] == ce.NOTRUN
    not_pass(rows, "R1", "R5", "R6", "R7", "R8", "R10", "R16")


def test_m1_report_runs_empty_sessions_empty(base, tmp_path):
    rep = good_report(base)
    rep["sessions"] = []
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["F11"]["verdict"] != ce.PASS
    not_pass(rows, "R3", "R9", "R13", "R15")


# ------------------------------------------------------------------ M2: input errors are not FAIL and never a traceback
def test_m2_input_errors_exit_2_without_traceback(base, tmp_path):
    cases = {
        "report not json": ("{not json", [base["zip"]]),
        "report is a list": ("[1,2]", [base["zip"]]),
        "wrong schema": (json.dumps({"schema": "other"}), [base["zip"]]),
        "no report_id": (json.dumps({"schema": "patchwork-spike-test-report/1", "runs": []}), [base["zip"]]),
        "runs not a list": (json.dumps({"schema": "patchwork-spike-test-report/1", "report_id": "r", "runs": {}}), [base["zip"]]),
        "run without scenario": (json.dumps({"schema": "patchwork-spike-test-report/1", "report_id": "r", "runs": [{"verdict": "PASS"}]}), [base["zip"]]),
        "checks not a list": (json.dumps({"schema": "patchwork-spike-test-report/1", "report_id": "r", "runs": [{"scenario": "ST-01", "verdict": "PASS", "checks": 5}]}), [base["zip"]]),
    }
    for name, (rep, zips) in cases.items():
        rc, rows, d, err = go(tmp_path, zips, rep, "bad")
        assert rc == 2, (name, rc, err)
        assert "입력 오류" in err and "Traceback" not in err, (name, err)
    notzip = tmp_path / "x.zip"
    notzip.write_text("hello")
    rc, _, _, err = go(tmp_path, [notzip])
    assert rc == 2 and "입력 오류" in err
    rc, _, _, err = go(tmp_path, [tmp_path / "missing.zip"])
    assert rc == 2 and "입력 오류" in err
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as zo:
        zo.writestr("a.txt", "x")
    rc, _, _, err = go(tmp_path, [empty])
    assert rc == 2 and "meta.json" in err


def test_m2_tool_failure_is_exit_3_not_a_fail(base, tmp_path):
    rc, rows, d, err = go(tmp_path, [base["zip"]], None, "novalidator", extra=["--validator", str(tmp_path / "nope.py")])
    assert rc == 3 and "도구 오류" in err
    broken = tmp_path / "val.py"
    broken.write_text("print('not json')")
    rc, _, _, err = go(tmp_path, [base["zip"]], None, "badvalidator", extra=["--validator", str(broken)])
    assert rc == 3


def test_m2_fail_is_exit_1_and_clean_is_exit_0(base, tmp_path):
    assert go(tmp_path, [base["zip"]], good_report(base))[0] == 0
    rep = good_report(base)
    rep["runs"][2]["checks"][2]["status"] = "fail"
    rep["runs"][2]["verdict"] = "FAIL"
    assert go(tmp_path, [base["zip"]], rep)[0] == 1


# ------------------------------------------------------------------ M3: zip <-> report link, R15, R16
def test_m3_report_id_mismatch_is_fail_and_zip_is_not_used(base, tmp_path):
    rep = good_report(base)
    rep["report_id"] = "00000000-0000-0000-0000-000000000000"
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rc == 1
    assert rows["F11"]["verdict"] == ce.FAIL and "다른 시험" in rows["F11"]["evidence"]
    not_pass(rows, "R3", "R7", "R9", "R13", "R15")


def test_m3_zip_without_report_id_is_not_linked(base, tmp_path):
    z = zip_with(base, tmp_path, "norid", meta_fn=lambda m: m["extensions"]["t005"]["test_mode"].pop("report_id"))
    rc, rows, d, err = go(tmp_path, [z], good_report(base))
    assert rows["F11"]["verdict"] == ce.UNJ
    not_pass(rows, "R7", "R15")


def test_m3_r16_is_recomputed_not_read_from_the_summary(base, tmp_path):
    rep = good_report(base)
    # only two real days, but the summary claims three
    rep["runs"] = [r for r in rep["runs"] if not (r["scenario"] == "ST-06" and r["started_utc"].startswith("2026-12-18"))]
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.FAIL and "다시 센" in rows["R16"]["evidence"]
    # summary honest (2 days): not run yet
    rep["summary"] = {"acceptance4_runs_on_distinct_days": 2, "st06_days": ["2026-12-16", "2026-12-17"]}
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.NOTRUN
    # three runs, all on the same day
    rep = good_report(base)
    for r in rep["runs"]:
        if r["scenario"] == "ST-06":
            r["started_utc"] = "2026-12-16T11:00:00Z"
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.FAIL


def test_m3_r16_forged_summary_with_simulated_runs(base, tmp_path):
    rep = good_report(base)
    for r in rep["runs"]:
        if r["scenario"] == "ST-06":
            r["simulated"] = True
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.FAIL  # summary says 3, runs say 0 real days
    rep["runs"] = [r for r in rep["runs"] if r["scenario"] != "ST-06"] + [dict(copy.deepcopy(r), simulated=False, fault="shutter_save") for r in good_report(base)["runs"] if r["scenario"] == "ST-06"]
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.FAIL  # a fault-injected run is not a real run either


def test_m3_r16_day_boundary_uses_the_local_timezone(base, tmp_path):
    rep = good_report(base)
    for r, d in zip([r for r in rep["runs"] if r["scenario"] == "ST-06"], ("2026-12-16T23:30:00Z", "2026-12-17T00:10:00Z", "2026-12-17T08:00:00Z")):
        r["started_utc"] = d
    rep["tz_offset_min"] = -60  # local = UTC+1: the first two runs fall on the same local day (17th and 17th)
    rep["summary"] = {"acceptance4_runs_on_distinct_days": 1, "st06_days": ["2026-12-17"]}
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert rows["R16"]["verdict"] == ce.NOTRUN, rows["R16"]["evidence"]


# ------------------------------------------------------------------ M4: shutter leaks of IMU / GPS / frames are FAIL
@pytest.mark.parametrize("key,row", [("imu_shutter", "F7"), ("gps_shutter", "F7g"), ("shutter", "F4")])
def test_m4_anything_dropped_at_export_for_the_shutter_is_fail(base, tmp_path, key, row):
    z = zip_with(base, tmp_path, f"leak_{key}", meta_fn=lambda m: m["extensions"]["t005"]["capture"]["dropped_at_export"].__setitem__(key, 7))
    rc, rows, d, err = go(tmp_path, [z], good_report(base))
    assert rc == 1
    assert rows[row]["verdict"] == ce.FAIL
    assert "걸러낸" in rows[row]["evidence"]
    not_pass(rows, "R7")


def test_m4_qa_defect_a_imu_recorded_during_the_closed_shutter(base, tmp_path):
    """The exported file is clean (the export filter removed the rows) but the self-reported count is > 0."""
    z = zip_with(base, tmp_path, "defA", meta_fn=lambda m: m["extensions"]["t005"]["capture"]["dropped_at_export"].__setitem__("imu_shutter", 312))
    rc, rows, d, err = go(tmp_path, [z], good_report(base))
    assert rows["F7"]["verdict"] == ce.FAIL
    assert "파일의 구간 안 0" in rows["F7"]["evidence"] and "312" in rows["F7"]["evidence"]
    assert rc == 1


def test_m4_imu_rows_left_inside_the_interval_in_the_file_are_fail(base, tmp_path):
    # rewrite imu.csv so that one row sits inside the closed interval
    iv = base["meta"]["capture"]["shutter_closed_intervals"][0]
    mid = (iv[0] + iv[1]) / 2
    dst = tmp_path / "imuin.zip"
    zi = zipfile.ZipFile(BASE_ZIPS[0])
    with zipfile.ZipFile(dst, "w") as zo:
        for n in zi.namelist():
            if n.endswith("/"):
                continue
            b = zi.read(n)
            if n.endswith("meta.json"):
                m = json.loads(b)
                real_meta(m)
                b = json.dumps(m).encode()
            if n.endswith("imu.csv"):
                lines = b.decode().splitlines()
                lines.insert(5, f"{mid:.6f},0,9.8,0.8,0,0,0")
                b = ("\n".join(lines) + "\n").encode()
            zo.writestr(n, b)
    rc, rows, d, err = go(tmp_path, [dst])
    assert rows["F7"]["verdict"] == ce.FAIL


def test_m4_no_imu_or_no_interval_is_cannot_judge(base, tmp_path):
    z = zip_with(base, tmp_path, "noimu", drop_imu=True)
    rc, rows, d, err = go(tmp_path, [z])
    assert rows["F7"]["verdict"] == ce.UNJ
    z2 = zip_with(base, tmp_path, "nointerval", meta_fn=lambda m: m["capture"].__setitem__("shutter_closed_intervals", []))
    rc, rows, d, err = go(tmp_path, [z2])
    not_pass(rows, "F4", "F7")


def test_m4_gps_zero_samples_is_cannot_judge(base, tmp_path):
    z = zip_with(base, tmp_path, "nogps", drop_gps=True)
    rc, rows, d, err = go(tmp_path, [z])
    assert "gps.csv" not in " ".join(zipfile.ZipFile(z).namelist())
    assert rows["F7g"]["verdict"] == ce.UNJ


# ------------------------------------------------------------------ M5: simulation is judged on several pieces of evidence
@pytest.mark.parametrize(
    "what,fn",
    [
        ("device.id", lambda m: m["device"].__setitem__("id", "mock")),
        ("device.model", lambda m: m["device"].__setitem__("model", "SIMULATED mock-XR")),
        ("test_mode.sim", lambda m: m["extensions"]["t005"]["test_mode"].__setitem__("sim", True)),
        ("fault_injected", lambda m: m["extensions"]["t005"]["test_mode"].__setitem__("fault_injected", "shutter_save")),
        ("app.mode", lambda m: m["app"].__setitem__("mode", "mock-xr")),
        ("notes", lambda m: m.__setitem__("notes", "SIMULATED mock-XR session")),
    ],
)
def test_m5_zip_with_the_simulated_flag_removed_is_still_sim(base, tmp_path, what, fn):
    z = zip_with(base, tmp_path, "sim_" + what.replace(".", "_"), meta_fn=fn)
    rc, rows, d, err = go(tmp_path, [z])
    assert d["simulated"] and d["overall"].startswith("SIM"), (what, d["overall"])
    assert any(what.split(".")[-1].split("_")[0] in r for r in d["sim_reasons"]) or what == "notes"


def test_m5_report_with_flags_removed_but_page_url_or_session_says_mock(base, tmp_path):
    rep = good_report(base)
    rep["page"]["url_search"] = "?mock=1&sim=1&test=1"
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert d["overall"].startswith("SIM")
    assert rows["R16"]["verdict"] != ce.PASS
    rep = good_report(base)
    rep["sessions"][0]["zip_name"] = "SIMULATED_patchwork_x.zip"
    rc, rows, d, err = go(tmp_path, [base["zip"]], rep)
    assert d["overall"].startswith("SIM")


def test_m5_flags_only_removed_qa_input(base, tmp_path):
    """QA's unsim.zip + rep_flagsonly.json: every flag false, but device.id / model / test_mode.sim / url still say mock."""
    z = zip_with(base, tmp_path, "unsim", meta_fn=lambda m: (m["device"].update({"id": "mock", "model": "SIMULATED mock-xr"}), m["extensions"]["t005"]["test_mode"].update({"sim": True})))
    rep = good_report(base)
    rep["page"]["url_search"] = "?mock=1&sim=1&test=1"
    rc, rows, d, err = go(tmp_path, [z], rep)
    assert d["overall"].startswith("SIM")
    assert len(d["sim_reasons"]) >= 3


# ------------------------------------------------------------------ R12: boundary frame is not a leak
def tracking_zip(base, tmp_path, a_shift):
    import csv as _csv

    zi = zipfile.ZipFile(BASE_ZIPS[0])
    name = next(n for n in zi.namelist() if n.endswith("poses.csv"))
    ts = [float(r["t_device"]) for r in _csv.DictReader(zi.read(name).decode().splitlines())]
    a, b = ts[10] + a_shift, ts[11]  # the recovery event is stamped exactly on a saved frame (QA N1)

    def f(m):
        m["extensions"]["t005"]["tracking"] = {"counts": {"weak": 0, "lost": 1}, "seconds_by_state": {}, "events": [{"type": "tracking", "t": a, "value": "lost"}, {"type": "tracking", "t": b, "value": "normal"}]}

    return zip_with(base, tmp_path, f"trk{a_shift}", meta_fn=f)


def test_r12_frame_exactly_at_recovery_is_not_a_leak_but_a_frame_inside_is(base, tmp_path):
    ok = tracking_zip(base, tmp_path, +1e-3)
    rc, rows, d, err = go(tmp_path, [ok])
    assert rows["R12"]["verdict"] == ce.PASS, rows["R12"]["evidence"]
    bad = tracking_zip(base, tmp_path, -1e-3)
    rc, rows, d, err = go(tmp_path, [bad])
    assert rows["R12"]["verdict"] == ce.FAIL


# ------------------------------------------------------------------ the first QA run: everything together must not crash
def test_qa_inputs_never_traceback(base, tmp_path):
    for name, rep in {"nochecks": {**good_report(base), "runs": [dict(r, checks=[], measures={}) for r in good_report(base)["runs"]]},
                      "noruns": {**good_report(base), "runs": []},
                      "nosess": {**good_report(base), "sessions": []}}.items():
        rc, rows, d, err = go(tmp_path, [base["zip"]], rep, name)
        assert rc in (0, 1) and "Traceback" not in err, (name, err)
