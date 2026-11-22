"""Tests for contracts/inbox.py (_inbox day folders and memo lines, HD-07)."""

import shutil

import pytest

from contracts import inbox as ib
from contracts.tests.conftest import INBOX

GOOD = "file=IMG_0412.MOV scene=S1 method=M3 len=15 env=outdoor region=zz-misc area=Lund tz=Europe/Stockholm stab=unknown who=p-3k9x2m7q start=14:03 note=D1-V 골목 시험, a=b"


@pytest.mark.parametrize("day", ["20261205_iph13mini", "20261207_iph13mini"])
def test_example_day_folders_are_valid(day):
    rep = ib.validate_inbox_day(INBOX / day)
    assert rep.ok and rep.warnings == [], [str(i) for i in rep.issues]


def test_parse_good_line_and_note_keeps_rest_of_line():
    fields, issues = ib.parse_memo_line(GOOD)
    assert issues == []
    assert fields["note"] == "D1-V 골목 시험, a=b"
    hints = ib.memo_to_meta_hints(fields, "iph13mini")
    assert hints["area_id"] == "zz-misc-lund"
    assert hints["time"]["timezone"] == "Europe/Stockholm"
    assert hints["capture"] == {"target_duration_s": 15, "stabilization": "unknown"}


@pytest.mark.parametrize(
    "line, fragment",
    [
        (GOOD.replace("scene=S1", "scene=S13"), "scene=S13"),
        (GOOD.replace("who=p-3k9x2m7q", "who=alice"), "who="),
        (GOOD.replace(" tz=Europe/Stockholm", ""), "needs tz="),
        (GOOD.replace(" area=Lund", ""), "needs area="),
        (GOOD.replace("tz=Europe/Stockholm", "tz=Europe/Lund"), "IANA"),
        (GOOD.replace("file=IMG_0412.MOV ", ""), "file= is required"),
        (GOOD + " foo=1", None),  # after note= -> part of the note, fine
        (GOOD.replace("len=15", "len=15 foo=1"), "unknown key"),
        (GOOD.replace("len=15", "len=15 len=30"), "twice"),
    ],
)
def test_bad_lines(line, fragment):
    _, issues = ib.parse_memo_line(line)
    errors = [m for c, m in issues if c.startswith("E_")]
    if fragment is None:
        assert errors == []
    else:
        assert any(fragment in m for m in errors), errors


@pytest.mark.parametrize(
    "line",
    [
        GOOD.replace("area=Lund", "area=zz-misc-lund"),
        GOOD.replace("area=Lund", "area=ZZ-MISC-Lund"),
        GOOD.replace("area=Lund", "area=zz-misc"),
        GOOD.replace("region=zz-misc area=Lund", "region=es-sapobla area=es-sapobla-centre"),
        GOOD.replace("region=zz-misc area=Lund", "region=kr-seoul area=kr-seoul-jongno"),
        GOOD.replace("area=Lund", "area=se-malmo-hamn"),  # another region's id is wrong too
    ],
)
def test_area_with_region_prefix_is_an_error_in_every_region(line):
    """T-007 CR-T007-8: area= takes the place name only; error (not warning), all regions."""
    fields, issues = ib.parse_memo_line(line)
    errors = [m for c, m in issues if c == "E_INBOX_MEMO"]
    assert len(errors) == 1 and "장소 이름만 쓰세요" in errors[0], issues


@pytest.mark.parametrize("area", ["lund", "old-town", "se-lund", "misc-lund", "Jongno"])
def test_area_place_names_are_fine(area):
    _, issues = ib.parse_memo_line(GOOD.replace("area=Lund", f"area={area}"))
    assert issues == []


def test_area_prefix_fails_the_day_folder(tmp_path):
    d = _copy_day(tmp_path)
    memo = d / "memo.txt"
    memo.write_text(memo.read_text(encoding="utf-8").replace("area=lund", "area=zz-misc-lund"), encoding="utf-8")
    rep = ib.validate_inbox_day(d)
    assert rep.error_codes == {"E_INBOX_MEMO"} and "area=lund" in rep.errors[0].message


def test_seq_is_ignored_with_warning():
    _, issues = ib.parse_memo_line(GOOD.replace("len=15", "seq=004 len=15"))
    assert ("W_INBOX_IGNORED_KEY", "seq=004 ignored: the converter assigns it") in issues
    assert not [c for c, _ in issues if c.startswith("E_")]


def _copy_day(tmp_path, name="20261207_iph13mini", new_name=None):
    dest = tmp_path / (new_name or name)
    shutil.copytree(INBOX / name, dest)
    return dest


def test_day_folder_name_rules(tmp_path):
    assert "E_INBOX_DIR" in ib.validate_inbox_day(_copy_day(tmp_path, new_name="2026-12-07_iph13mini")).error_codes
    assert "E_INBOX_DIR" in ib.validate_inbox_day(_copy_day(tmp_path, new_name="20261307_iph13mini")).error_codes
    rep = ib.validate_inbox_day(_copy_day(tmp_path, new_name="20261207_ip13mini"))
    assert rep.ok and "W_INBOX_DEVICE" in {i.code for i in rep.warnings}


def test_missing_and_unreferenced_files(tmp_path):
    d = _copy_day(tmp_path)
    (d / "IMG_0413.MOV").write_bytes(b"x")
    (d / "IMG_0412.MOV").unlink()
    rep = ib.validate_inbox_day(d)
    assert "E_INBOX_FILE" in rep.error_codes
    assert "W_INBOX_UNREFERENCED" in {i.code for i in rep.warnings}


def test_missing_memo(tmp_path):
    d = _copy_day(tmp_path)
    (d / "memo.txt").unlink()
    assert ib.validate_inbox_day(d).error_codes == {"E_INBOX_MEMO"}


def test_guide_v1_memo_line_needs_file_key():
    """T-007 v1 example line (seq=, no file=) must be updated to the HD-07 format."""
    line = "seq=004 scene=S3 method=M1 len=30 env=outdoor region=se-malmo start=14:05 who=p-000001 note=역광, 사람 적음"
    _, issues = ib.parse_memo_line(line)
    assert [m for c, m in issues if c.startswith("E_")] == ["file= is required"]
