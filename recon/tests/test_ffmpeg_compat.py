"""ffmpeg/ffprobe >= 4.4 compatibility (no ffmpeg needed): version parsing, branch choice, ffprobe JSON of 4.4 and newer parse identically."""
import json
from pathlib import Path

import pytest

from recon.io import common, video_loader as vl

FIX = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("text,expected", [
    ("ffmpeg version 4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021 the FFmpeg developers", (4, 4)),
    ("ffprobe version 4.4.2-0ubuntu0.22.04.1 Copyright", (4, 4)),
    ("ffmpeg version 6.1.1-3ubuntu5 Copyright", (6, 1)),
    ("ffmpeg version 7.0.2 Copyright", (7, 0)),
    ("ffmpeg version n5.1.4 Copyright", (5, 1)),
    ("ffmpeg version N-113000-gdeadbeef Copyright", None),
    ("ffmpeg version git-2024-05-01-abc Copyright", None),
    ("", None),
])
def test_parse_ffmpeg_version(text, expected):
    assert common.parse_ffmpeg_version(text) == expected


@pytest.mark.parametrize("ver,opt", [((4, 4), "-vsync"), ((5, 0), "-vsync"), ((5, 1), "-fps_mode"), ((6, 1), "-fps_mode"), (None, "-fps_mode")])
def test_passthrough_option_follows_version(monkeypatch, ver, opt):
    monkeypatch.setattr(common, "ffmpeg_version", lambda name="ffmpeg": ver)
    assert vl._passthrough_opt("ffmpeg") == opt


def test_too_old_ffmpeg_is_refused(monkeypatch):
    monkeypatch.setattr(common, "ffmpeg_version", lambda name="ffmpeg": (4, 3))
    with pytest.raises(common.ConversionError, match="older than the supported minimum 4.4"):
        common.check_ffmpeg_supported("ffmpeg")
    monkeypatch.setattr(common, "ffmpeg_version", lambda name="ffmpeg": (4, 4))
    common.check_ffmpeg_supported("ffmpeg")


def _probe(monkeypatch, name):
    raw = (FIX / name).read_bytes()
    monkeypatch.setattr(vl, "require_tool", lambda n: n)
    monkeypatch.setattr(vl, "check_ffmpeg_supported", lambda n="ffmpeg": None)
    monkeypatch.setattr(vl, "run", lambda cmd, timeout=120.0: type("CP", (), {"returncode": 0, "stdout": raw, "stderr": b""})())
    return vl.probe_video(Path("x.MOV"))


@pytest.mark.parametrize("rot", [0, 90, -90, 180, -180, -270, 270])
def test_ffprobe_44_and_new_format_give_the_same_probe(monkeypatch, rot):
    old = _probe(monkeypatch, f"ffprobe_4.4_rot{rot}.json")
    new = _probe(monkeypatch, f"ffprobe_6.1_rot{rot}.json")
    assert old.rotation_deg == new.rotation_deg == rot
    assert old.summary() == new.summary()


@pytest.mark.parametrize("name", ["ffprobe_4.4_tagonly_rot-90.json", "ffprobe_4.4_textonly_rot-90.json", "ffprobe_4.4_rot-90.json", "ffprobe_6.1_rot-90.json"])
def test_every_rotation_source_means_the_same_clockwise_quarter_turn(monkeypatch, name):
    p = _probe(monkeypatch, name)
    assert p.rotation_deg == -90 and p.expected_k == 3 and p.upright_size == (90, 160)  # -90 = shown turned 90 deg clockwise


def test_rotate_tag_is_clockwise_and_matrix_is_counter_clockwise():
    assert vl.parse_rotation({"tags": {"rotate": "90"}}) == -90
    assert vl.parse_rotation({"tags": {"rotate": "270"}}) == -270
    assert vl.parse_rotation({"side_data_list": [{"rotation": -90.0}], "tags": {"rotate": "90"}}) == -90
    assert vl.parse_rotation({}) == 0
