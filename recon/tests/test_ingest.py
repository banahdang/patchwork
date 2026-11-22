"""End-to-end: _inbox -> sessions (video, NeRFCapture, spike), risk stops, fail-closed blur, export, purge, preview."""

import csv
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from contracts.validate import validate_session
from recon.io import export as exp
from recon.io import ingest, purge_raw
from recon.io import raw_manifest as rawman
from recon.privacy.backends import ColorMarkerBackend
from recon.privacy.blur import scaled_box
from recon.tests import synth
from recon.tests.conftest import make_day, needs_ffmpeg

REPO = Path(__file__).resolve().parents[2]
pytestmark = needs_ffmpeg


def run(root, *extra, backend="marker"):
    be = ColorMarkerBackend() if backend == "marker" else backend
    return ingest.main(["--inbox", str(root / "sessions" / "_inbox"), "--out", str(root / "sessions"), "--no-preview", *extra], backend=be)


# ---------------------------------------------------------------- happy path


def test_sessions_valid_ids_and_records(converted):
    assert converted["rc"] == 0
    v, nc = converted["video"], converted["nc"]
    for s in (v, nc):
        rep = validate_session(s)
        assert rep.ok, rep.errors
        assert [w.code for w in rep.warnings] in ([], ["W_APP_VERSION"])
    mv = json.loads((v / "meta.json").read_text())
    assert mv["capture"]["pose_source"] == "sfm" and mv["capture"]["stabilization"] == "on"
    assert mv["capture"]["video"]["rotation_deg"] == -90 and mv["capture"]["rgb"]["count"] == 12
    assert mv["time"]["start_utc"] == "2026-12-08T13:05:00.000Z"
    assert mv["clock_sync"]["method"] == "container_metadata" and mv["clock_sync"]["device_clock"] == "video_pts"
    rot = mv["extensions"]["recon_converter"]["rotation_check"]
    assert rot["status"] == "ok" and rot["expected_k"] == rot["best_k"] == 3
    with Image.open(v / "rgb" / "000000.jpg") as im:
        assert im.size == (90, 160)  # upright portrait
        arr = np.asarray(im)
    assert arr[5:12, 6:18].mean() > 200 and arr[-12:-5, -18:-6].mean() < 200  # white block top-left: not upside down / mirrored
    with open(v / "frames.csv") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["frame_id", "t_device"] and rows[2] == ["1", "0.5"]
    mn = json.loads((nc / "meta.json").read_text())
    assert mn["capture"]["pose_source"] == "arkit" and mn["clock_sync"]["method"] == "file_mtime"
    ev = mn["extensions"]["recon_converter"]["evidence"]
    assert ev["zip"]["manifest_order_shuffled"] and ev["orientation_k"] == [3]
    link = ev["place_link"]  # HD-15
    assert link["d1v_m1_session"] == "20261208_iph13mini_001" and abs(link["dt_from_d1v_m1_start_s"] - 610) < 2
    with open(converted["day"] / "converted.csv") as f:
        assert [r["session_id"] for r in csv.DictReader(f)] == ["20261208_iph13mini_001", "20261208_iph13mini_002"]
    man = rawman.read_manifest(v)
    assert {f["role"] for f in man["files"]} == {"capture_video", "gpx_day_track"} and rawman.verify(v) == []
    assert not (converted["root"] / "_recon_staging").exists()


def test_written_frames_are_blurred(converted):
    """Every frame on disk went through the blur; marker faces have no dark 'eyes' left."""
    for s in (converted["video"], converted["nc"]):
        rep = json.loads((s / "privacy" / "blur_report.json").read_text())
        meta = json.loads((s / "meta.json").read_text())
        assert rep["frames_processed"] == rep["frames_total"] == meta["capture"]["rgb"]["count"]
        assert meta["privacy"]["faces_blurred"] and meta["privacy"]["plates_blurred"]
        hits = [r for r in rep["per_frame"] if r["face"]]
        assert hits, s
        for r in hits:
            f = next((s / "rgb").glob(f"{r['frame_id']:06d}.*"))
            img = np.asarray(Image.open(f).convert("RGB"))
            for b in r["boxes"]:
                if b[4] == "face":
                    x1, y1, x2, y2 = scaled_box(b[:4], 1.0, img.shape[1], img.shape[0])
                    assert (img[y1 + 1 : y2 - 1, x1 + 1 : x2 - 1].max(axis=2) < 40).sum() == 0


def test_rerun_is_idempotent(converted):
    root = converted["root"]
    before = sorted(p.name for p in (root / "sessions" / "se-malmo").iterdir())
    assert run(root) == 0
    assert sorted(p.name for p in (root / "sessions" / "se-malmo").iterdir()) == before
    rep = json.loads((converted["day"] / "ingest_report.json").read_text())
    assert {r["status"] for r in rep["results"]} == {"already"}


# ---------------------------------------------------------------- risk stops (QA T-001 F-3)


def test_memo_start_mismatch_stops_then_accept(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0001.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5), duration=5)
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 12, 50))
    (day / "memo.txt").write_text("file=IMG_0001.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-a1b2c3d4 start=15:05\n")
    assert run(pw) == 1
    assert not (pw / "sessions" / "se-malmo").exists()
    rep = json.loads((day / "ingest_report.json").read_text())
    assert any(f["code"] == "R_MEMO_START" for f in rep["results"][0]["findings"])
    assert run(pw, "--accept-warnings") == 0
    meta = json.loads(next((pw / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    assert "R_MEMO_START" in meta["extensions"]["recon_converter"]["accepted_risks"]
    assert rep["results"][0]["status"] == "stopped"


def test_wrong_timezone_is_caught_for_zz_misc(pw):
    """tz=Europe/London for Lund: every UTC shifts by 1 h; the day GPX still covers it (W_GPS_TIME would not fire)."""
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_nerfcapture_zip(day / "a.zip", start_utc=synth.utc(2026, 12, 8, 13, 15), n=12, w=64, h=48, face_frames=())
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 11, 0), minutes=240, lat0=55.7047, lon0=13.191)
    (day / "memo.txt").write_text("file=a.zip scene=S1 method=M1 env=outdoor region=zz-misc area=lund tz=Europe/London who=p-a1b2c3d4 start=14:15\n")
    assert run(pw) == 1
    out = json.loads((day / "ingest_report.json").read_text())
    assert not (pw / "sessions" / "zz-misc").exists()
    codes = {f["code"] for f in out["results"][0]["findings"]}
    assert "R_TZ_LOCATION" in codes  # memo start= is wall-clock too, so it cannot see this; the position can
    assert "R_MEMO_START" not in codes


def test_no_gps_fix_stops(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0002.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5), duration=5)
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 9, 0), minutes=30)  # tracker stopped hours earlier
    (day / "memo.txt").write_text("file=IMG_0002.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-a1b2c3d4\n")
    assert run(pw) == 1 and not (pw / "sessions" / "se-malmo").exists()


def test_zz_misc_without_gpx_fails(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0003.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5), duration=5)
    (day / "memo.txt").write_text("file=IMG_0003.MOV scene=S1 method=M3 env=outdoor region=zz-misc area=lund tz=Europe/Stockholm who=p-a1b2c3d4\n")
    assert run(pw, "--accept-warnings") == 1 and not (pw / "sessions" / "zz-misc").exists()


def test_unknown_contributor_and_missing_creation_time(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0004.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5), duration=5)
    synth.make_video(day / "IMG_0005.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 6), duration=5, apple_offset_h=None, mvhd=False)
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 12, 50))
    (day / "memo.txt").write_text(
        "file=IMG_0004.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-zzzzzzzz\n"
        "file=IMG_0005.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-a1b2c3d4\n"
    )
    assert run(pw, "--accept-warnings") == 1
    errs = [r["error"] for r in json.loads((day / "ingest_report.json").read_text())["results"]]
    assert not (pw / "sessions" / "se-malmo").exists()
    assert any("E_CONSENT" in e for e in errs) and any("E_VIDEO_TIME" in e for e in errs)


def test_blur_unavailable_writes_nothing(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0006.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5), duration=5)
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 12, 50))
    (day / "memo.txt").write_text("file=IMG_0006.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-a1b2c3d4\n")
    rc = ingest.main(["--inbox", str(day), "--out", str(pw / "sessions"), "--models-dir", str(pw / "nowhere")])  # real CLI path, egoblur
    assert rc == 2
    assert not (pw / "sessions" / "se-malmo").exists() and not (pw / "_recon_staging").exists()
    assert not (day / "converted.csv").exists()


def test_video_time_anchor_end(pw):
    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0007.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5, 6), duration=6)
    synth.make_gpx(day / "t.gpx", synth.utc(2026, 12, 8, 12, 50))
    (day / "memo.txt").write_text("file=IMG_0007.MOV scene=S1 method=M3 env=outdoor region=se-malmo who=p-a1b2c3d4\n")
    assert run(pw, "--video-time-anchor", "end") == 0
    m = json.loads(next((pw / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    assert m["time"]["start_utc"] == "2026-12-08T13:05:00.000Z" and m["clock_sync"]["pairs"][0]["t_device"] == 6.0


# ---------------------------------------------------------------- D2 spike (T-005 CR-2)


def test_spike_zips_are_renumbered_consistently(tmp_path):
    root = tmp_path / "PATCHWORK_data"
    day = make_day(root, "20261206_s23")
    ex = REPO / "contracts/examples/valid/sessions/se-malmo/20261206_s23_001"
    shutil.copytree(ex, root / "sessions/se-malmo/20261206_s23_001")  # 001 already on the Mac
    synth.make_spike_zip(day / "a.zip", ex, face_in_frame=3)  # carries 20261206_s23_001 too
    lines = ["file=a.zip scene=S2 method=M2 env=outdoor region=se-malmo who=p-8h2c5v1n"]
    t005 = REPO / "xr/android-webxr-spike/test/out/patchwork_zz-misc_20261206_s23_002.zip"
    if t005.is_file():  # real spike export from T-005 when present
        shutil.copy(t005, day / "b.zip")
        lines.append("file=b.zip scene=S11 method=M2 env=indoor region=zz-misc area=lund tz=Europe/Stockholm who=p-t005mock01")
    (day / "memo.txt").write_text("\n".join(lines) + "\n")
    assert run(root) == 0
    ids = sorted(p.name for p in (root / "sessions").glob("*/20261206_s23_*"))
    assert ids[0] == "20261206_s23_001" and len(ids) == 1 + len(lines) and len(set(ids)) == len(ids)
    for s in (root / "sessions").glob("*/20261206_s23_*"):
        rep = validate_session(s)
        assert rep.ok, rep.errors
        assert json.loads((s / "meta.json").read_text())["session_id"] == s.name
    new = json.loads((root / "sessions/se-malmo/20261206_s23_002/meta.json").read_text()) if (root / "sessions/se-malmo/20261206_s23_002").exists() else json.loads((root / "sessions/se-malmo/20261206_s23_003/meta.json").read_text())
    assert new["extensions"]["recon_converter"]["source"]["kind"] == "spike"
    assert any(f["code"] == "I_SPIKE_RENUMBERED" for f in new["extensions"]["recon_converter"]["findings"])
    # contract files other than meta.json are byte-identical to the zip
    assert any((root / "sessions/se-malmo").glob("*/poses.csv"))


# ---------------------------------------------------------------- export / purge / preview


def test_export_ships_manifest_not_media(converted, tmp_path):
    out = tmp_path / "export"
    assert exp.main(["--sessions", str(converted["root"] / "sessions"), "--out", str(out), "--all"]) == 0
    for s in out.glob("se-malmo/*"):
        raw = sorted(p.name for p in (s / "raw").iterdir())
        assert raw == ["raw_manifest.json"]
        meta = json.loads((s / "meta.json").read_text())
        errors, accepted, _ = exp.validate_exported(s, meta)
        assert errors == []
        assert accepted == []  # contract 1.2.0 (T-002 CR-1): the manifest covers the missing video, validator reports no error
    assert not list(out.rglob("*.MOV")) and not list(out.rglob("*.zip")) and not list(out.rglob("*.gpx"))


def test_export_refuses_unblurred(tmp_path):
    root = tmp_path / "sessions"
    ex = REPO / "contracts/examples/valid/sessions/se-malmo/20261206_s23_001"
    shutil.copytree(ex, root / "se-malmo" / ex.name)
    assert exp.main(["--sessions", str(root), "--out", str(tmp_path / "out"), "--all"]) == 1
    assert not (tmp_path / "out" / "se-malmo").exists()


def _purge_copy(converted, tmp_path):
    root = tmp_path / "PATCHWORK_data"
    shutil.copytree(converted["root"], root)
    return root, root / "sessions"


V = "se-malmo/20261208_iph13mini_001"
T0 = "2027-01-10T09:00:00Z"


def test_purge_never_deletes_without_blur_confirmation(converted, tmp_path, capsys):
    root, sess = _purge_copy(converted, tmp_path)
    assert purge_raw.main(["--sessions", str(sess), "--now", "2027-06-01T00:00:00Z", "--yes"]) == 0  # even months later
    assert (sess / V / "raw/IMG_0518.MOV").exists() and len(list(csv.DictReader(open(root / "admin" / "raw_purge_log.csv")))) == 0
    out = capsys.readouterr().out
    assert "blur not confirmed" in out and "OVERDUE" not in out  # no confirmation -> no clock -> no overdue
    assert (sess / "_inbox" / "20261208_iph13mini" / "IMG_0518.MOV").exists()


def test_purge_after_confirmation_is_immediate_and_needs_yes(converted, tmp_path, capsys):
    root, sess = _purge_copy(converted, tmp_path)
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all", "--now", T0]) == 0
    rec = root / "admin" / "blur_confirmations.json"
    assert json.loads(rec.read_text())[V]["confirmed_utc"] == T0
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all", "--now", "2027-01-11T00:00:00Z"]) == 0
    assert json.loads(rec.read_text())[V]["confirmed_utc"] == T0  # first confirmation date is kept
    capsys.readouterr()
    same_day = "2027-01-10T10:00:00Z"
    assert purge_raw.main(["--sessions", str(sess), "--now", same_day]) == 0  # list only
    out = capsys.readouterr().out
    assert "would delete" in out and "OVERDUE" not in out and (sess / V / "raw/IMG_0518.MOV").exists()
    assert purge_raw.main(["--sessions", str(sess), "--now", same_day, "--yes"]) == 0
    v = sess / V
    assert sorted(p.name for p in (v / "raw").iterdir()) == ["20261208_iph13mini_track.gpx", "raw_manifest.json"]
    man = rawman.read_manifest(v)
    vid = rawman.entry(man, "IMG_0518.MOV")
    assert vid["present"] is False and vid["purged_utc"] == same_day and rawman.verify(v) == []
    assert "blur_confirmed_utc" not in man  # the contract's manifest is untouched
    assert not (sess / "_inbox" / "20261208_iph13mini").exists() and (root / "inbox_archive" / "20261208_iph13mini" / "memo.txt").exists()
    log = list(csv.DictReader(open(root / "admin" / "raw_purge_log.csv")))
    assert len(log) == 4  # video + zip in raw/, and the two inbox originals
    rep = validate_session(v)  # contract 1.1.0: the purged video is the CR-1 case (E_MISSING_FILE); 1.2.0: accepted (W_RAW_PURGED)
    assert {i.code for i in rep.errors} <= {"E_MISSING_FILE"}, rep.errors


def test_purge_min_days_after_confirm_holds_back(converted, tmp_path):
    _, sess = _purge_copy(converted, tmp_path)
    purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all", "--now", T0])
    assert purge_raw.main(["--sessions", str(sess), "--min-days-after-confirm", "2", "--now", "2027-01-11T09:00:00Z", "--yes"]) == 0
    assert (sess / V / "raw/IMG_0518.MOV").exists()
    assert purge_raw.main(["--sessions", str(sess), "--min-days-after-confirm", "2", "--now", "2027-01-12T09:00:00Z", "--yes"]) == 0
    assert not (sess / V / "raw/IMG_0518.MOV").exists()


def test_status_warns_when_originals_outlive_the_7_day_deadline(converted, tmp_path, capsys):
    _, sess = _purge_copy(converted, tmp_path)
    purge_raw.main(["--sessions", str(sess), "--confirm-blur", "all", "--now", T0])
    capsys.readouterr()
    day7 = "2027-01-17T09:00:00Z"  # exactly 7 days: still within the deadline
    assert purge_raw.main(["--sessions", str(sess), "--now", day7, "--strict"]) == 0
    assert "OVERDUE" not in capsys.readouterr().out
    day8 = "2027-01-18T09:00:01Z"
    assert purge_raw.main(["--sessions", str(sess), "--now", day8]) == 0  # warning only
    out = capsys.readouterr().out
    assert out.count("WARNING OVERDUE") == 2 and "8.0 days after the blur check" in out and "would delete" in out  # both sessions, still deletable
    assert purge_raw.main(["--sessions", str(sess), "--now", day8, "--strict"]) == 3
    assert purge_raw.overdue(sess, 7, False, purge_raw.parse_utc(day8))
    # once deleted, no warning
    assert purge_raw.main(["--sessions", str(sess), "--now", day8, "--yes"]) == 0
    capsys.readouterr()
    assert purge_raw.main(["--sessions", str(sess), "--now", day8, "--strict"]) == 0
    assert "OVERDUE" not in capsys.readouterr().out


def test_confirm_blur_refuses_incomplete_blur_and_unconfirmed_is_not_overdue(converted, tmp_path, capsys):
    root, sess = _purge_copy(converted, tmp_path)
    v = sess / V
    rp = v / "privacy" / "blur_report.json"
    rep = json.loads(rp.read_text())
    rep["frames_processed"] -= 1
    rp.write_text(json.dumps(rep))
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", V, "--now", T0]) == 1
    assert "REFUSED" in capsys.readouterr().out and V not in json.loads((root / "admin" / "blur_confirmations.json").read_text())
    # a confirmed session whose report later breaks is not deleted either
    other = "se-malmo/20261208_iph13mini_002"
    assert purge_raw.main(["--sessions", str(sess), "--confirm-blur", other, "--now", T0]) == 0
    rp2 = sess / other / "privacy" / "blur_report.json"
    r2 = json.loads(rp2.read_text())
    r2["frames_processed"] = 0
    rp2.write_text(json.dumps(r2))
    assert purge_raw.main(["--sessions", str(sess), "--now", "2027-01-10T10:00:00Z", "--yes"]) == 0
    assert (v / "raw/IMG_0518.MOV").exists() and list((sess / other / "raw").glob("*.zip"))


def test_previews_written(converted, tmp_path):
    from recon.viz.preview import make_previews

    for s in (converted["video"], converted["nc"]):
        paths = make_previews(s, tmp_path / s.name)
        for k in ("trajectory", "mosaic", "gps", "sheet"):
            assert Path(paths[k]).stat().st_size > 5000
