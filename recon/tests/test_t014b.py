"""T-014b: silent first-day errors stopped by the converter and the send gates (QA 1st round: E04, E08, E10, D2/D15).

Each test fails on the code of commit 1bda97c (old behaviour: converted without a word / exported without a record)."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from recon.io import areas, blur_confirm, export as exp, ingest, purge_raw, video_loader as vl
from recon.privacy.backends import ColorMarkerBackend
from recon.tests import synth
from recon.tests.conftest import confirm_blur, make_day, needs_ffmpeg

REPO = Path(__file__).resolve().parents[2]
MEMO = "file={f} scene=S1 method=M1 len=15 env=outdoor region=se-malmo area={a} stab=off who=p-a1b2c3d4 note=t014b\n"
# the synthetic walk (synth.make_gpx) is at about 55.6115, 13.0112 fifteen minutes after its start
TESTPLATS = {"areas": [{"region": "se-malmo", "area": "testplats", "lat": 55.6115, "lon": 13.0112, "radius_m": 400}]}


def _day(tmp_path, gpx_start=(12, 50), minutes=150, area_rows=TESTPLATS):
    root = tmp_path / "PATCHWORK_data"
    day = make_day(root)
    synth.make_video(day / "IMG_0001.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5, 0), duration=6, rotation=-90)
    synth.make_gpx(day / "track.gpx", synth.utc(2026, 12, 8, *gpx_start), minutes=minutes)
    (root / "admin").mkdir(exist_ok=True)
    if area_rows:  # "the user adds a line": PATCHWORK_data/admin/areas.json
        (root / "admin" / "areas.json").write_text(json.dumps(area_rows))
    return root, day


def _run(root, *extra):
    return ingest.main(["--inbox", str(root / "sessions" / "_inbox"), "--out", str(root / "sessions"), "--no-preview", "--json", *extra], backend=ColorMarkerBackend())


def _res(capsys):
    return json.loads(capsys.readouterr().out)


def _codes(r):
    return {f["code"] for f in r["findings"]}


# ----------------------------------------------------------------------------------- E08: GPX clock / area


@needs_ffmpeg
def test_e08_honest_gpx_inside_area_converts_and_records_the_check(tmp_path, capsys):
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root) == 0
    r = _res(capsys)[0]
    assert r["status"] == "converted" and not (_codes(r) & {"R_AREA_FAR", "R_GPX_CLOCK_SUSPECT", "W_AREA_UNKNOWN"})
    meta = json.loads(next((root / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    ev = meta["extensions"]["recon_converter"]["evidence"]
    assert ev["area_check"]["far"] is False and ev["area_check"]["distance_m"] < 400
    assert ev["gpx_clock_check"]["overlap"] == 1.0


@needs_ffmpeg
def test_e08_gpx_clock_behind_one_hour_stops_with_area_far_and_clock_suspect(tmp_path, capsys):
    """GPX clock 1 h behind: the track says it is 75 min into the walk (3.6 km away) while the video was 15 min in. Old code: converted, rc 0, no warning."""
    root, day = _day(tmp_path, gpx_start=(11, 50))
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root) == 1
    r = _res(capsys)[0]
    assert r["status"] == "stopped" and {"R_AREA_FAR", "R_GPX_CLOCK_SUSPECT"} <= _codes(r)
    msg = " ".join(f["message"] for f in r["findings"])
    assert "m from area=testplats" in msg and "1 h behind" in msg
    assert not (root / "sessions" / "se-malmo").exists() or not list((root / "sessions" / "se-malmo").iterdir())


@needs_ffmpeg
def test_e08_accept_warnings_does_not_release_the_hard_risks(tmp_path, capsys):
    root, day = _day(tmp_path, gpx_start=(11, 50))
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root, "--accept-warnings") == 1
    assert _res(capsys)[0]["status"] == "stopped"
    assert _run(root, "--accept-warnings", "--allow-area-far") == 1  # the clock risk still needs its own option
    r = _res(capsys)[0]
    assert r["status"] == "stopped" and "--allow-gpx-clock-suspect" in r["error"] and "R_AREA_FAR" not in r["error"].split("risk warnings")[1].split(";")[0]
    assert _run(root, "--allow-area-far", "--allow-gpx-clock-suspect") == 0  # (R_GPS_NO_FIX etc. are not among the risks here)
    r = _res(capsys)[0]
    assert r["status"] == "converted"
    meta = json.loads(next((root / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    assert set(meta["extensions"]["recon_converter"]["accepted_risks"]) == {"R_AREA_FAR", "R_GPX_CLOCK_SUSPECT"}  # released risks stay on the record


@needs_ffmpeg
def test_e08_gpx_clock_ahead_one_hour_no_overlap_is_clock_suspect(tmp_path, capsys):
    """GPX starts 1 h too late: nothing covers the video. The message names the whole-hour shift."""
    root, day = _day(tmp_path, gpx_start=(13, 50))
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root) == 1
    r = _res(capsys)[0]
    assert r["status"] == "stopped" and "R_GPX_CLOCK_SUSPECT" in _codes(r)
    assert "1 h ahead" in " ".join(f["message"] for f in r["findings"])


@needs_ffmpeg
def test_e08_wrong_area_name_is_area_far_only(tmp_path, capsys):
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="gamla-staden"))  # shipped row, ~1 km away from the synthetic walk
    assert _run(root) == 1
    r = _res(capsys)[0]
    assert r["status"] == "stopped" and _codes(r) & {"R_AREA_FAR"} and "R_GPX_CLOCK_SUSPECT" not in _codes(r)
    assert _run(root, "--allow-area-far") == 0


@needs_ffmpeg
def test_e08_unknown_area_only_warns(tmp_path, capsys):
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="nowhere"))
    assert _run(root) == 0
    r = _res(capsys)[0]
    assert r["status"] == "converted" and "W_AREA_UNKNOWN" in _codes(r) and "R_AREA_FAR" not in _codes(r)


def test_area_registry_rows_and_user_overlay(tmp_path):
    reg = areas.load_registry()
    for key in (("se-malmo", "lund"), ("se-malmo", "gamla-staden"), ("es-sapobla", "sapobla"), ("kr-seoul", "seoul")):
        assert key in reg
    user = tmp_path / "areas.json"
    user.write_text(json.dumps({"areas": [{"region": "se-malmo", "area": "lund", "lat": 55.0, "lon": 13.0, "radius_m": 99}, {"region": "kr-seoul", "area": "mapo", "lat": 37.55, "lon": 126.91, "radius_m": 900}]}))
    reg2 = areas.load_registry(user)
    assert reg2[("se-malmo", "lund")].radius_m == 99 and ("kr-seoul", "mapo") in reg2 and ("se-malmo", "gamla-staden") in reg2
    user.write_text("{not json")
    with pytest.raises(Exception, match="E_AREAS"):
        areas.load_registry(user)


def test_clock_check_whole_hour_shift_detection():
    from recon.io import gpx as gpxmod

    t0 = synth.utc(2026, 12, 8, 12, 50).timestamp()
    g = gpxmod.GpxData(Path("x.gpx"), "t", [gpxmod.GpxPoint(t0 + s, 55.6 + s * 1e-6, 13.0) for s in range(0, 3600, 5)])
    ok = areas.clock_check([g], t0 + 600, t0 + 700, None, False)
    assert ok["suspect"] is False and ok["overlap"] == 1.0
    late = areas.clock_check([g], t0 + 3600 + 600, t0 + 3600 + 700, None, False)  # 1 h after the track ended: the track is 1 h behind
    assert late["suspect"] and late["shift_h"] == -1.0
    off = areas.clock_check([g], t0 + 20000, t0 + 20100, None, False)  # far outside, no whole-hour fit
    assert off["suspect"] and off["shift_h"] is None and off["overlap"] == 0.0


# ----------------------------------------------------------------------------------- E04: capture file without a memo line


@needs_ffmpeg
def test_e04_capture_file_without_memo_line_is_listed_and_fails_the_run(tmp_path, capsys):
    root, day = _day(tmp_path)
    shutil.copy2(day / "IMG_0001.MOV", day / "IMG_0002.MOV")
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root) == 1  # old code: rc 0 and not a word about IMG_0002.MOV
    res = _res(capsys)
    st = {r["line"].split("/")[-1]: r for r in res}
    assert st["IMG_0001.MOV"]["status"] == "converted"  # the other captures are still converted
    assert st["IMG_0002.MOV"]["status"] == "unreferenced" and "no memo line" in st["IMG_0002.MOV"]["error"]
    (day / "ingest_report.json").unlink()
    assert _run(root, "--allow-unreferenced") == 0
    assert {r["status"] for r in _res(capsys)} <= {"already", "unreferenced_allowed"}


@needs_ffmpeg
def test_e04_text_summary_lists_the_files(tmp_path, capsys):
    root, day = _day(tmp_path)
    shutil.copy2(day / "IMG_0001.MOV", day / "IMG_0002.mov")
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    rc = ingest.main(["--inbox", str(root / "sessions" / "_inbox"), "--out", str(root / "sessions"), "--no-preview", "--dry-run"], backend=ColorMarkerBackend())
    out = capsys.readouterr().out
    assert rc == 1 and "capture files WITHOUT a memo line (1)" in out and "IMG_0002.mov" in out


# ----------------------------------------------------------------------------------- E10: upside-down content


def _sky_video(path, flipped, monkeypatch):
    orig = synth.upright_frame

    def frame(w, h, i, n, markers=True):
        img = orig(w, h, i, n, markers).copy()
        img[: int(h * 0.5)] = (110, 150, 215)  # smooth clear sky in the top half of the UPRIGHT picture
        return np.ascontiguousarray(img[::-1, ::-1]) if flipped else img  # flipped: pixels contradict the rotation metadata

    monkeypatch.setattr(synth, "upright_frame", frame)
    synth.make_video(path, creation_utc=synth.utc(2026, 12, 8, 13, 5, 0), duration=6, rotation=-90)
    monkeypatch.setattr(synth, "upright_frame", orig)


@needs_ffmpeg
def test_e10_upside_down_content_stops_and_needs_its_own_option(tmp_path, capsys, monkeypatch):
    """Pixels stored turned by 180 deg against the metadata: ffmpeg and our rotation agree (that check passes), the picture is upside down. Old code: converted."""
    root, day = _day(tmp_path)
    _sky_video(day / "IMG_0001.MOV", True, monkeypatch)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root, "--accept-warnings") == 1
    r = _res(capsys)[0]
    assert r["status"] == "stopped" and "R_ROTATION_CONTENT" in _codes(r) and "--allow-upside-down" in r["error"]
    assert _run(root, "--allow-upside-down") == 0
    assert _res(capsys)[0]["status"] == "converted"


@needs_ffmpeg
def test_e10_upright_sky_video_passes_and_records_the_vote(tmp_path, capsys, monkeypatch):
    root, day = _day(tmp_path)
    _sky_video(day / "IMG_0001.MOV", False, monkeypatch)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", a="testplats"))
    assert _run(root) == 0
    assert _res(capsys)[0]["status"] == "converted"
    meta = json.loads(next((root / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    rc = meta["extensions"]["recon_converter"]["rotation_check"]
    assert rc["stored_upside_down"] is False and rc["content"]["votes_upright"] >= 3


def test_content_orientation_unknown_without_clear_sky():
    grey = np.full((240, 135, 3), 128, np.uint8)
    assert vl.content_orientation([grey] * 5)["stored_upside_down"] is None
    sky = grey.copy()
    sky[:100] = (110, 150, 215)
    assert vl.content_orientation([sky] * 5)["stored_upside_down"] is False
    assert vl.content_orientation([sky[::-1]] * 5)["stored_upside_down"] is True
    assert vl.content_orientation([sky[::-1]])["stored_upside_down"] is None  # one frame is not enough to stop a line


# ----------------------------------------------------------------------------------- D2 / D15: human blur confirmation


@pytest.fixture
def two(converted, tmp_path):
    root = tmp_path / "PATCHWORK_data"
    shutil.copytree(converted["root"], root)
    return root, root / "sessions"


V1 = "se-malmo/20261208_iph13mini_001"


def test_export_refuses_without_confirmation_record(two, capsys):
    root, sess = two
    assert not (root / "admin" / "blur_confirmations.json").exists()
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export"), "--all"]) == 1  # old code: exported
    assert "no human blur confirmation record" in capsys.readouterr().out
    assert not list((root / "export").glob("*/*/meta.json"))


def test_confirm_needs_sheet_and_both_statements(two, capsys):
    root, sess = two
    flags = ["--sample-viewed", "--preview-upright"]
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all"]) == 1  # no statements
    assert "--sample-viewed" in capsys.readouterr().out
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all", "--sample-viewed"]) == 1  # only one statement
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", V1, *flags]) == 1  # statements but nobody made the sample sheet
    assert "no sample sheet for this blur report" in capsys.readouterr().out
    assert not (root / "admin" / "blur_confirmations.json").exists() or V1 not in json.loads((root / "admin" / "blur_confirmations.json").read_text())


def test_confirmation_unlocks_export_and_binds_to_the_blur_report(two, capsys):
    root, sess = two
    assert confirm_blur(sess, ["all"], "2027-01-10T09:00:00Z") == 0
    rec = json.loads((root / "admin" / "blur_confirmations.json").read_text())[V1]
    assert rec["record_version"] == 2 and rec["checks"] == {"sample_viewed": True, "preview_upright": True}
    assert rec["blur_report_sha256"] == blur_confirm.report_sha256(sess / V1)
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export"), "--all"]) == 0
    # the blur report changes later (re-converted / edited): the old confirmation no longer counts
    rp = sess / V1 / "privacy" / "blur_report.json"
    rep = json.loads(rp.read_text())
    rep["note"] = "edited"
    rp.write_text(json.dumps(rep))
    capsys.readouterr()
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export2"), V1]) == 1
    assert "differs from the one that was confirmed" in capsys.readouterr().out


def test_legacy_confirmation_record_is_not_enough(two, capsys):
    """A record written before this rule ({confirmed_utc} only): export refuses, originals are not deleted."""
    root, sess = two
    (root / "admin").mkdir(exist_ok=True)
    (root / "admin" / "blur_confirmations.json").write_text(json.dumps({V1: {"confirmed_utc": "2027-01-10T09:00:00Z"}}))
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export"), V1]) == 1
    assert "from before the sample/upright rule" in capsys.readouterr().out
    assert purge_raw.main(["--sessions", str(sess), "--now", "2027-01-10T10:00:00Z", "--yes"]) == 0
    assert (sess / V1 / "raw" / "IMG_0518.MOV").exists() and "originals not deleted" in capsys.readouterr().out
    assert confirm_blur(sess, [V1], "2027-01-11T09:00:00Z") == 0  # re-confirming upgrades it and keeps the first date (HD-12 clock)
    assert json.loads((root / "admin" / "blur_confirmations.json").read_text())[V1]["confirmed_utc"] == "2027-01-10T09:00:00Z"


def test_push_guard_blocks_without_matching_confirmation(two, tmp_path):
    from recon.eval.server import push_guard

    root, sess = two
    assert confirm_blur(sess, ["all"], "2027-01-10T09:00:00Z") == 0
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export"), "--all"]) == 0
    assert push_guard.check_push(root / "export") == []
    conf = root / "admin" / "blur_confirmations.json"
    saved = conf.read_text()
    conf.unlink()
    errs = push_guard.check_push(root / "export")
    assert errs and all("no human blur confirmation record" in e for e in errs)
    d = json.loads(saved)
    d[V1]["blur_report_sha256"] = "0" * 64
    conf.write_text(json.dumps(d))
    errs = push_guard.check_push(root / "export")
    assert any(V1 in e and "differs from the one that was confirmed" in e for e in errs)
    conf.write_text(saved)
    assert push_guard.check_push(root / "export") == []
    other = tmp_path / "elsewhere.json"  # --confirmations FILE
    assert push_guard.check_push(root / "export", None, other)
    assert push_guard.main([str(root / "export"), "--confirmations", str(conf)]) == 0


def _report(n, scores):
    per = []
    for i in range(n):
        s = scores.get(i)
        per.append({"frame_id": i, "k": 0, "face": 1 if s is not None else 0, "license_plate": 0, "boxes": [] if s is None else [[1, 1, 5, 5, "face", s]]})
    return {"per_frame": per}


def test_sample_is_20_random_plus_5_lowest_confidence_and_fixed_by_session_id():
    scores = {i: 0.5 + i * 0.001 for i in range(0, 80, 2)}  # frames 0,2,4,.. have boxes; 0 is the weakest
    rep = _report(120, scores)
    s = blur_confirm.pick_sample(rep, "20261208_iph13mini_001")
    assert s["low_conf"] == [0, 2, 4, 6, 8] and len(s["random"]) == 20 and len(s["frames"]) == 25
    assert not set(s["low_conf"]) & set(s["random"])
    assert s == blur_confirm.pick_sample(rep, "20261208_iph13mini_001")  # the same every time: no re-rolling
    assert s["random"] != blur_confirm.pick_sample(rep, "20261208_iph13mini_002")["random"]
    assert blur_confirm.pick_sample(_report(18, {}), "x")["frames"] == list(range(18))  # short session: all frames
    few = blur_confirm.pick_sample(_report(120, {3: 0.9}), "x")  # fewer than 5 frames with boxes: the rest of the low slots are random frames
    assert 3 in few["low_conf"] and len(few["low_conf"]) == 5 and len(few["frames"]) == 25


def test_sheet_is_made_from_the_blurred_frames(two):
    root, sess = two
    info = blur_confirm.prepare(sess / V1, root / "admin", V1)
    from PIL import Image

    assert Path(info["sheet"]).is_file() and Image.open(info["sheet"]).size[0] == 4 * 480
    assert info["sample"]["frames"] and info["blur_report_sha256"] == blur_confirm.report_sha256(sess / V1)


def test_mac_scripts_use_the_sample_and_the_guard_record():
    mc = (REPO / "recon/eval/server/mac/mac_convert.sh").read_text()
    assert "recon.io.blur_confirm" in mc and "--sheet all" in mc and "--sample-viewed --preview-upright" in mc and "PIPESTATUS" in mc
    ps = (REPO / "recon/eval/server/mac/push_sessions.sh").read_text()
    assert "--confirmations" in ps and "blur_confirmations.json" in ps
    for f in ("mac_convert.sh", "push_sessions.sh"):
        assert subprocess.run(["bash", "-n", str(REPO / "recon/eval/server/mac" / f)]).returncode == 0


# ----------------------------------------------------------------------------------- T-015: "not blurred" sessions are refused


@pytest.mark.parametrize("edit,msg", [
    (lambda r, m: r.update(status="not_required: public dataset"), "status is 'not_required"),
    (lambda r, m: r["per_frame"][0].update(blurred=False), "blurred:false"),
    (lambda r, m: m["privacy"].update(method="NOT BLURRED: public dataset"), "NOT BLURRED"),
])
def test_not_blurred_session_refused_by_export_and_push_guard(two, edit, msg, capsys):
    """QA T-013 d: a session marked 'no blur' (open-data markers) never passes check_blurred, so export, push_guard and purge refuse it
    even with a valid human confirmation record. There is no option to override."""
    from recon.eval.server import push_guard

    root, sess = two
    assert confirm_blur(sess, ["all"], "2027-01-10T09:00:00Z") == 0
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export"), "--all"]) == 0  # normal sessions pass
    d = sess / V1
    rp, mp = d / "privacy" / "blur_report.json", d / "meta.json"
    rep, meta = json.loads(rp.read_text()), json.loads(mp.read_text())
    edit(rep, meta)
    rp.write_text(json.dumps(rep)); mp.write_text(json.dumps(meta))
    with pytest.raises(exp.ExportError, match="NOT blurred") as e:
        exp.check_blurred(d)
    assert msg in str(e.value)
    assert exp.main(["--sessions", str(sess), "--out", str(root / "export2"), V1]) == 1
    # the same markers in an already exported copy: push_guard
    ex = root / "export" / V1
    rp2, mp2 = ex / "privacy" / "blur_report.json", ex / "meta.json"
    r2, m2 = json.loads(rp2.read_text()), json.loads(mp2.read_text())
    edit(r2, m2)
    rp2.write_text(json.dumps(r2)); mp2.write_text(json.dumps(m2))
    errs = push_guard.check_session(root / "export", V1, push_guard._listed(json.loads((root / "export" / "export_manifest.json").read_text())))
    assert any("NOT blurred" in x or "differs from the export manifest" in x for x in errs)
    assert purge_raw.main(["--sessions", str(sess), "--now", "2027-01-10T10:00:00Z", "--yes"]) == 0
    assert (sess / V1 / "raw" / "IMG_0518.MOV").exists()


def test_mac_convert_asks_per_session_and_per_stopped_line():
    """T-015 (QA T-014b c): --allow-* / --accept-warnings are not passed to every line, Q1/Q2 are asked per session. Not executed (needs a Mac):
    static checks of the script, plus the helper that lists the stopped lines is run on a plan JSON."""
    import re
    import shutil as sh
    import sys

    path = REPO / "recon/eval/server/mac/mac_convert.sh"
    mc = path.read_text()
    # user-given blanket options are split off and never reach the ingest calls that convert all lines
    assert re.search(r'--allow-\*\|--accept-warnings\) BLANKET\+=', mc)
    calls = [l for l in mc.splitlines() if "-m recon.io.ingest" in l]
    assert len(calls) == 4  # plan, plan json, first conversion, one line
    assert not [l for l in calls if "$flags" in l and "--only" not in l]  # per-line options only together with --only FILE
    assert sum("$flags" in l for l in calls) == 1 and "BLANKET" not in "".join(calls)
    # Q1 and Q2 sit inside a loop over the sessions and the confirmation names that one session
    loop = mc[mc.index("while IFS=$'\\t' read -r -u 3 label f"):]
    assert loop.index("Q1") < loop.index("Q2") < loop.index('--confirm-blur "$label"') < loop.index("done 3< ")
    assert "--confirm-blur all" not in mc
    assert subprocess.run(["bash", "-n", str(path)]).returncode == 0
    if sh.which("shellcheck"):
        assert subprocess.run(["shellcheck", "-S", "warning", str(path)], capture_output=True, text=True).returncode == 0
    helper = mc.split("<<'PYEOF'\n")[1].split("\nPYEOF")[0]
    plan = [
        {"line": "20261208_iph13mini/IMG_1.MOV", "status": "stopped", "findings": [{"level": "risk", "code": "R_AREA_FAR", "message": "far"}]},
        {"line": "20261208_iph13mini/IMG_2.MOV", "status": "stopped", "findings": [{"level": "risk", "code": "R_ROTATION_CONTENT", "message": "up"}, {"level": "risk", "code": "R_OTHER", "message": "x"}]},
        {"line": "20261208_iph13mini/IMG_3.MOV", "status": "planned", "findings": []},
    ]
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as t:
        json.dump(plan, t)
    out = subprocess.run([sys.executable, "-I", "-", t.name], input=helper, capture_output=True, text=True, check=True).stdout.splitlines()
    rows = [l.split("\t") for l in out]
    assert [r[0] for r in rows] == ["20261208_iph13mini/IMG_1.MOV", "20261208_iph13mini/IMG_2.MOV"]  # the planned line is not listed
    assert rows[0][1] == "--allow-area-far"  # only its own option
    assert rows[1][1] == "--allow-upside-down --accept-warnings"
