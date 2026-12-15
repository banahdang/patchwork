"""Regression tests for the integration defects found by the T-011 rehearsal (converter / blur / export side)."""

import json
import shutil

import numpy as np
from PIL import Image

from recon.io import export as exp
from recon.io import ingest
from recon.privacy.backends import ColorMarkerBackend
from recon.tests import synth
from recon.tests.conftest import make_day, needs_ffmpeg

pytestmark = needs_ffmpeg
MEMO = "file={f} scene=S1 method={m} len={l} env=outdoor region=se-malmo stab=off who=p-a1b2c3d4 note=t011\n"


def _day(tmp_path, duration=6, length=15):
    root = tmp_path / "PATCHWORK_data"
    day = make_day(root)
    synth.make_video(day / "IMG_0001.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5, 0), duration=duration, rotation=-90)
    synth.make_gpx(day / "track.gpx", synth.utc(2026, 12, 8, 12, 50))
    return root, day


def _run(root, *extra):
    return ingest.main(["--inbox", str(root / "sessions" / "_inbox"), "--out", str(root / "sessions"), "--no-preview", "--json", *extra],
                       backend=ColorMarkerBackend())


def test_duplicate_source_in_one_run(tmp_path, capsys):
    """D1 / E13: the same recording under a second name must not become a second session."""
    root, day = _day(tmp_path)
    shutil.copy2(day / "IMG_0001.MOV", day / "IMG_0002.MOV")
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", m="M1", l=15) + MEMO.format(f="IMG_0002.MOV", m="M3", l=15))
    rc = _run(root)
    res = json.loads(capsys.readouterr().out)
    st = {r["line"].split("/")[-1]: r for r in res}
    assert st["IMG_0001.MOV"]["status"] == "converted"
    assert st["IMG_0002.MOV"]["status"] == "failed" and "E_DUPLICATE_SOURCE" in st["IMG_0002.MOV"]["error"]
    assert rc == 1
    assert len(list((root / "sessions" / "se-malmo").iterdir())) == 1


def test_short_capture_warns(tmp_path, capsys):
    """D6 / E12: len=60 with a 6 s clip converts (not a stop) but says so and records it."""
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", m="M1", l=60))
    assert _run(root) == 0
    res = json.loads(capsys.readouterr().out)
    assert res[0]["status"] == "converted"
    assert "W_SHORT_CAPTURE" in {f["code"] for f in res[0]["findings"]}
    meta = json.loads(next((root / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    assert "W_SHORT_CAPTURE" in {f["code"] for f in meta["extensions"]["recon_converter"]["findings"]}


def test_frames_replaced_after_blur_refused(tmp_path, capsys):
    """D2 / E16: frames swapped after the blur (or a hand-made session copy) are refused by export, blur confirmation and push_guard."""
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", m="M1", l=15))
    assert _run(root) == 0
    capsys.readouterr()
    sess = next((root / "sessions" / "se-malmo").iterdir())
    rep = json.loads((sess / "privacy" / "blur_report.json").read_text())
    assert all(len(r.get("sha256", "")) == 64 for r in rep["per_frame"])
    exp.check_blurred(sess)  # untouched session passes
    f = sorted((sess / "rgb").iterdir())[0]
    img = np.asarray(Image.open(f).convert("RGB")).copy()
    synth.put_face(img, 10, 20)  # an unblurred face is back on disk
    Image.fromarray(img).save(f, quality=95)
    try:
        exp.check_blurred(sess)
        raise AssertionError("replaced frame accepted")
    except exp.ExportError as e:
        assert "not the bytes the converter wrote" in str(e)
    assert exp.main(["--sessions", str(root / "sessions"), "--out", str(root / "export"), "--all"]) != 0
    from recon.io import purge_raw

    purge_raw.main(["--sessions", str(root / "sessions"), "--confirm-blur", "all"])
    conf = root / "admin" / "blur_confirmations.json"
    assert not conf.is_file() or sess.name not in conf.read_text()


def test_report_without_hashes_is_unverifiable(tmp_path):
    """A blur report made before T-011 (no per-frame sha256) cannot vouch for the frames: refused, not trusted."""
    root, day = _day(tmp_path)
    (day / "memo.txt").write_text(MEMO.format(f="IMG_0001.MOV", m="M1", l=15))
    assert _run(root) == 0
    sess = next((root / "sessions" / "se-malmo").iterdir())
    p = sess / "privacy" / "blur_report.json"
    rep = json.loads(p.read_text())
    for r in rep["per_frame"]:
        r.pop("sha256")
    p.write_text(json.dumps(rep))
    assert len(exp.frames_not_from_blur(sess, rep)) == len(rep["per_frame"])
