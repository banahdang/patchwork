"""Unit tests: GPX, NeRFCapture loader (HD-13), orientation, blur, backends (fail-closed)."""

import io
import json
import math
import zipfile

import numpy as np
import pytest

from contracts import conventions as cv
from recon.io import gpx as gpxmod
from recon.io import nerfcapture_loader as ncl
from recon.io.common import ConversionError
from recon.privacy import backends as bk
from recon.privacy.blur import BlurUnavailable, Detection, FrameBlurrer, orientation_from_c2w, rotate_boxes, scaled_box
from recon.tests import synth
from recon.tests.conftest import BLUR_ASSETS, BLUR_MODELS


# ---------------------------------------------------------------- GPX


def test_gpx_parses_offsets_waypoints_and_windows(tmp_path):
    p = tmp_path / "t.gpx"
    p.write_text(
        '<?xml version="1.0"?><gpx version="1.0" creator="X" xmlns="http://www.topografix.com/GPX/1/0">'
        '<wpt lat="55.6" lon="13.0"><time>2026-12-08T14:04:00+01:00</time><name>pin</name></wpt>'
        '<trk><trkseg>'
        '<trkpt lat="55.6" lon="13.0"><ele>10.5</ele><time>2026-12-08T13:00:00Z</time><speed>1.2</speed><course>370</course></trkpt>'
        '<trkpt lat="55.6001" lon="13.0"><time>2026-12-08T13:04:59.500Z</time></trkpt>'
        '<trkpt lat="55.6002" lon="13.0"><time>2026-12-08T14:20:00+01:00</time></trkpt>'
        "</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    g = gpxmod.read_gpx(p)
    assert g.waypoints[0].t_utc == synth.utc(2026, 12, 8, 13, 4).timestamp()
    assert g.track[1].t_utc == synth.utc(2026, 12, 8, 13, 4, 59).timestamp() + 0.5
    assert g.track[2].t_utc == synth.utc(2026, 12, 8, 13, 20).timestamp()
    assert g.track[0].course == 10.0
    s = synth.utc(2026, 12, 8, 13, 9, 59).timestamp()  # fix at 13:04:59.5 is 4 min 59.5 s before: kept
    pts = gpxmod.window_points([g], s, s + 60)
    assert gpxmod.window_points([g], s + 1, s + 60) == []  # 5 min 0.5 s before: dropped
    assert [round(x.t_utc) for x in pts] == [round(g.track[1].t_utc)]  # +/- 5 min only, no interpolation
    text = gpxmod.gps_csv_text(pts).splitlines()
    assert text[0] == "t_utc,lat,lon,alt,h_acc,v_acc,speed,heading" and text[1].startswith("1796735099.500,") and text[1].count(",") == 7
    assert gpxmod.pin_before([g], synth.utc(2026, 12, 8, 13, 5).timestamp()).name == "pin"


def test_gpx_rejects_entities(tmp_path):
    p = tmp_path / "bad.gpx"
    p.write_text('<?xml version="1.0"?><!DOCTYPE gpx [<!ENTITY a "aaaa">]><gpx>&a;</gpx>', encoding="utf-8")
    with pytest.raises(ConversionError, match="E_GPX"):
        gpxmod.read_gpx(p)


# ---------------------------------------------------------------- NeRFCapture


def test_nerfcapture_orders_by_file_number_and_converts_with_contract_conventions(tmp_path):
    gt = synth.make_nerfcapture_zip(tmp_path / "a.zip", start_utc=synth.utc(2026, 12, 8, 13, 15, 10), n=10, w=64, h=48)
    assert gt["manifest_order"] != sorted(gt["manifest_order"])  # the input really is shuffled
    ds = ncl.load_nerfcapture_zip(tmp_path / "a.zip", "Europe/Stockholm")
    assert [f.frame_id for f in ds.frames] == list(range(10))  # HD-13
    assert ds.shuffled and ds.orphan_images == ["261208140912/images/10.png"]
    from scipy.spatial.transform import Rotation  # independent quaternion check (QA T-001 F-1: scipy in requirements)

    for f, m in zip(ds.frames, gt["c2w"]):
        pos, q = cv.matrix_to_pose(f.c2w)
        assert np.allclose(pos, m[:3, 3], atol=1e-8)
        qs = Rotation.from_matrix(m[:3, :3]).as_quat()  # scipy: x, y, z, w
        assert min(np.abs(q - qs).max(), np.abs(q + qs).max()) < 1e-7
    clk = ncl.fit_clock(ds)
    assert abs(clk["start_u"] - synth.utc(2026, 12, 8, 13, 15, 10).timestamp()) < 1.0  # file_mtime, 2 s DOS grid


def test_nerfcapture_rejects_timestamp_order_conflict(tmp_path):
    synth.make_nerfcapture_zip(tmp_path / "a.zip", start_utc=synth.utc(2026, 12, 8, 13, 0), n=8, w=32, h=24, orphan=False)
    zin = zipfile.ZipFile(tmp_path / "a.zip")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for zi in zin.infolist():
            data = zin.read(zi)
            if zi.filename.endswith("transforms.json"):
                man = json.loads(data)
                fr = {f["file_path"]: f for f in man["frames"]}
                fr["images/2"]["timestamp"], fr["images/3"]["timestamp"] = fr["images/3"]["timestamp"], fr["images/2"]["timestamp"]
                data = json.dumps(man).encode()
            z.writestr(zi, data)
    (tmp_path / "b.zip").write_bytes(out.getvalue())
    with pytest.raises(ConversionError, match="E_NC_ORDER"):
        ncl.load_nerfcapture_zip(tmp_path / "b.zip", "Europe/Stockholm")


# ---------------------------------------------------------------- orientation and blur


def test_orientation_from_pose():
    port = synth.nerfcapture_poses(5, portrait=True)
    land = synth.nerfcapture_poses(5, portrait=False)
    assert {orientation_from_c2w(m) for m in port} == {3}  # world up at the image's left edge -> turn clockwise
    assert {orientation_from_c2w(m) for m in land} == {0}
    flip = land[0].copy()
    flip[:3, :2] *= -1  # rotate 180 deg about the optical axis
    assert orientation_from_c2w(flip) == 2
    down = synth.look_c2w(np.zeros(3), [0, -1, 0], [0, 0, -1])
    assert orientation_from_c2w(down) is None


@pytest.mark.parametrize("k", [0, 1, 2, 3])
def test_rotate_boxes_matches_np_rot90(k):
    img = np.zeros((30, 50), np.uint8)
    img[5:9, 10:20] = 1
    r = np.rot90(img, k)
    (x1, y1, x2, y2), = rotate_boxes([(10, 5, 20, 9)], k, 50, 30)
    ys, xs = np.nonzero(r)
    assert (x1, y1, x2, y2) == (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    back, = rotate_boxes([(x1, y1, x2, y2)], -k, r.shape[1], r.shape[0])
    assert back == (10, 5, 20, 9)


def test_blur_runs_on_upright_view_and_destroys_only_the_box():
    up = synth.upright_frame(90, 160, 0, 1)
    stored = np.ascontiguousarray(np.rot90(up, -3))  # sensor orientation: what NeRFCapture stores
    be = bk.ColorMarkerBackend()
    assert not [d for d in be.detect(stored) if d.kind == "face"]  # sideways face is not found ...
    fb = FrameBlurrer(be)
    out, changed = fb.process(stored, 7, 3)  # ... the blurrer turns it upright first
    assert changed and out.shape == stored.shape
    rec = fb.records[0]
    face = [b for b in rec.boxes if b[4] == "face"][0]
    x1, y1, x2, y2 = scaled_box(face[:4], 1.2, stored.shape[1], stored.shape[0])
    region = out[y1:y2, x1:x2]
    assert (region.max(axis=2) < 40).sum() == 0  # dark 'eyes' gone
    mask = np.ones(stored.shape[:2], bool)
    for b in rec.boxes:
        a = scaled_box(b[:4], 1.2, stored.shape[1], stored.shape[0])
        mask[a[1]:a[3], a[0]:a[2]] = False
    assert np.array_equal(out[mask], stored[mask])  # everything else untouched
    rep = fb.report(1)
    assert rep["frames_processed"] == 1 and rep["detections"]["face"] == 1


def test_egoblur_fails_closed(tmp_path):
    with pytest.raises(BlurUnavailable, match="refusing to convert without blur"):
        bk.make_backend("egoblur", tmp_path)  # no weights
    (tmp_path / "ego_blur_face_gen2.jit").write_bytes(b"x")
    (tmp_path / "ego_blur_lp_gen2.jit").write_bytes(b"x")
    try:
        import torch  # noqa: F401
    except ImportError:
        with pytest.raises(BlurUnavailable, match="PyTorch"):
            bk.make_backend("egoblur", tmp_path)
    else:
        with pytest.raises(BlurUnavailable):  # garbage weights must not load
            bk.make_backend("egoblur", tmp_path)
    assert bk.find_egoblur_models(tmp_path, 2)[0].name == "ego_blur_face_gen2.jit"


def test_opencv_fallback_fails_closed(tmp_path):
    with pytest.raises(BlurUnavailable):
        bk.make_backend("opencv", tmp_path)


@pytest.mark.skipif(not ((BLUR_MODELS / bk.YUNET_FILE).is_file() and (BLUR_ASSETS / "faces.png").is_file()), reason="fallback models / EgoBlur demo images not available")
def test_opencv_fallback_on_egoblur_demo_images():
    from PIL import Image

    be = bk.make_backend("opencv", BLUR_MODELS)
    faces = be.detect(np.asarray(Image.open(BLUR_ASSETS / "faces.png").convert("RGB")))
    plates = be.detect(np.asarray(Image.open(BLUR_ASSETS / "plates.png").convert("RGB")))
    assert sum(d.kind == "face" for d in faces) >= 2
    assert sum(d.kind == "license_plate" for d in plates) >= 1
    # a big close-up face (> 300 px) is still found thanks to the scale pyramid
    person = np.asarray(Image.open(BLUR_ASSETS / "person.jpg").convert("RGB"))
    big = [d for d in be.detect(person) if d.kind == "face"]
    assert big and (big[0].box[2] - big[0].box[0]) > 200


def test_projection_convention_p01():
    """QA P-01 (2): OpenCV camera point (0.1, -0.2, 2.0) -> pixel (345, 190) with fx=fy=500, cx=320, cy=240."""
    uv = cv.project_points_canonical(np.eye(4), 500, 500, 320, 240, [(0.1, 0.2, -2.0)])  # same point in GL/ARKit camera axes
    assert np.allclose(uv, [[345, 190]], atol=1e-9)


# ---------------------------------------------------------------- video rotation (QA T-001 F-4)

from recon.tests.conftest import needs_ffmpeg  # noqa: E402


@needs_ffmpeg
@pytest.mark.parametrize("rotation,suffix", [(0, ".mp4"), (90, ".MOV"), (-90, ".MOV"), (180, ".mov")])
def test_video_frames_upright_for_every_rotation(tmp_path, rotation, suffix):
    from recon.io import video_loader as vl

    p = synth.make_video(tmp_path / f"v{suffix}", creation_utc=synth.utc(2026, 12, 8, 13, 0), duration=2, rotation=rotation, apple_offset_h=None)
    probe = vl.probe_video(p)
    assert probe.rotation_deg in ({180, -180} if abs(rotation) == 180 else {rotation})
    assert probe.container == ("mp4" if suffix == ".mp4" else "mov")
    assert vl.check_rotation(probe)["status"] == "ok"
    frames = list(vl.iter_frames(p, 2.0))
    assert len(frames) == 4 and [round(t, 3) for _, t, _ in frames] == [0.0, 0.5, 1.0, 1.5]
    up = frames[0][2]
    assert (up.shape[1], up.shape[0]) == probe.upright_size
    assert up[5:12, 6:18].mean() > 200  # white block stays top-left: not rotated the wrong way, not mirrored


@needs_ffmpeg
def test_rotation_sign_reversal_is_detected(tmp_path):
    from recon.io import video_loader as vl

    p = synth.make_video(tmp_path / "v.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 0), duration=1, rotation=-90, apple_offset_h=None)
    probe = vl.probe_video(p)
    probe.rotation_deg = 90  # as if the side-data sign had been read the wrong way round
    with pytest.raises(ConversionError, match="rotation sign check failed"):
        vl.check_rotation(probe)


@needs_ffmpeg
def test_frame_times_are_real_pts_for_vfr_video_with_late_start(tmp_path):
    """QA T-002 F-7: first frame at 0.4 s, a 0.8 s hole in the recording -> t_device must follow the container pts, not i/fps."""
    import subprocess

    from recon.io import video_loader as vl

    src = synth.make_video(tmp_path / "src.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 0), duration=3, rotation=0, apple_offset_h=None)
    out = tmp_path / "vfr.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf", "select='not(between(t,1.0,1.8))',setpts=PTS+0.4/TB",
                    vl._passthrough_opt("ffmpeg"), "passthrough", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
    ts = [t for _, t, _ in vl.iter_frames(out, 2.0)]
    assert len(ts) >= 4 and 0.38 <= ts[0] <= 0.45  # starts where the container starts, not at 0
    assert all(b - a >= 0.499 for a, b in zip(ts, ts[1:]))
    assert not any(1.45 < t < 2.2 for t in ts)  # the hole is a hole (an i/fps grid would put frames there)
    assert max(b - a for a, b in zip(ts, ts[1:])) > 0.75  # ...and the jump over it is visible
    assert vl.frame_times(out, 2.0) == ts


@needs_ffmpeg
def test_ambiguous_rotation_check_becomes_a_warning_finding(pw, monkeypatch):
    """QA T-002 F-6: an inconclusive rotation check still converts, but leaves a visible warning in meta (and the ingest output)."""
    import json

    from recon.io import ingest
    from recon.io import video_loader as vl
    from recon.privacy.backends import ColorMarkerBackend

    day = pw / "sessions" / "_inbox" / "20261208_iph13mini"
    synth.make_video(day / "IMG_0518.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5, 0), duration=6, rotation=-90)
    synth.make_gpx(day / "20261208_iph13mini_track.gpx", synth.utc(2026, 12, 8, 12, 50), waypoints=[(synth.utc(2026, 12, 8, 13, 4, 0), "S3")])
    (day / "memo.txt").write_text("file=IMG_0518.MOV scene=S3 method=M1 len=60 env=outdoor region=se-malmo stab=on app=camera who=p-a1b2c3d4 start=14:05\n", encoding="utf-8")
    real = vl.check_rotation
    monkeypatch.setattr(vl, "check_rotation", lambda probe: real(probe) | {"status": "ambiguous"})
    assert ingest.main(["--inbox", str(pw / "sessions" / "_inbox"), "--out", str(pw / "sessions")], backend=ColorMarkerBackend()) == 0
    meta = json.loads(next((pw / "sessions" / "se-malmo").glob("*/meta.json")).read_text())
    fin = meta["extensions"]["recon_converter"]["findings"]
    assert any(f["code"] == "I_ROTATION_AMBIGUOUS" and f["message"].startswith("WARNING") for f in fin)
    assert meta["extensions"]["recon_converter"]["rotation_check"]["status"] == "ambiguous"
