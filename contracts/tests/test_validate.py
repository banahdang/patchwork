"""Tests for contracts/validate.py (session contract v1.2)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from contracts import conventions
from contracts import validate as v
from contracts.examples import materialize_invalid as mi
from contracts.tests.conftest import EXAMPLES, IPHONE, REPO, S23, VIDEO

CASES = mi.load_cases()
VARIANTS = mi.load_variants()


# ---------------------------------------------------------------- valid examples


def test_iphone_nerfcapture_example_is_valid():
    rep = v.validate_session(IPHONE)
    assert rep.ok, [str(i) for i in rep.errors]
    # NeRFCapture does not write its version -> the only expected warning.
    assert {i.code for i in rep.warnings} == {"W_APP_VERSION"}


def test_s23_webxr_example_is_valid_without_warnings():
    rep = v.validate_session(S23)
    assert rep.ok, [str(i) for i in rep.errors]
    assert rep.warnings == []


def test_d1v_video_example_is_valid_without_warnings():
    rep = v.validate_session(VIDEO)
    assert rep.ok, [str(i) for i in rep.errors]
    assert rep.warnings == []
    assert not (VIDEO / "poses.csv").exists() and (VIDEO / "frames.csv").is_file()


def _downgrade_to_1_0(meta: dict) -> dict:
    """What a 1.0.0 writer (e.g. the T-005 spike built on ADR 0001 v1.0) produces."""
    meta = json.loads(json.dumps(meta))
    meta["schema_version"] = "1.0.0"
    meta["capture"].pop("pose_source", None)
    meta["time"].pop("timezone", None)
    return meta


@pytest.mark.parametrize("src", [IPHONE, S23], ids=["iphone", "s23"])
def test_1_0_sessions_stay_valid_under_1_1(src, tmp_path):
    d = _copy(src, tmp_path)
    meta = _downgrade_to_1_0(json.loads((d / "meta.json").read_text()))
    (d / "meta.json").write_text(json.dumps(meta))
    rep = v.validate_session(d)
    assert rep.ok, [str(i) for i in rep.errors]
    assert v.effective_pose_source(meta) == ("arkit" if src == IPHONE else "arcore")


def test_1_0_session_still_needs_world_frame(tmp_path):
    d = _copy(S23, tmp_path)
    meta = _downgrade_to_1_0(json.loads((d / "meta.json").read_text()))
    del meta["world_frame"]
    (d / "meta.json").write_text(json.dumps(meta))
    assert "E_SCHEMA_REQUIRED" in v.validate_session(d).error_codes


def test_zz_misc_registry_entry():
    z = v.REGIONS["zz-misc"]
    assert z["center"] is None and z["timezone"] is None and z["gt_lidar"] == "none"
    assert {"area_id", "time.timezone", "location"} <= set(z["requires"])
    assert all(r["gt_lidar"] for r in v.REGIONS.values())


# ---------------------------------------------------------------- rejection examples


def test_at_least_five_distinct_rejection_kinds():
    assert len(CASES["cases"]) >= 5
    assert len({c["expect"] for c in CASES["cases"]}) >= 5


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["id"] for c in CASES["cases"]])
def test_invalid_case_is_rejected_with_expected_code(case, tmp_path):
    session = mi.materialize(case, tmp_path, CASES)
    rep = v.validate_session(session)
    assert not rep.ok, f"{case['id']} was accepted"
    assert case["expect"] in rep.error_codes, (case["id"], sorted(rep.error_codes), [str(i) for i in rep.errors])


def _copy(src: Path, tmp_path: Path, region: str | None = None) -> Path:
    dest = tmp_path / "sessions" / (region or src.parent.name) / src.name
    shutil.copytree(src, dest)
    return dest


def test_not_a_directory(tmp_path):
    assert v.validate_session(tmp_path / "nope").error_codes == {"E_NOT_DIR"}


def test_meta_not_json(tmp_path):
    d = _copy(IPHONE, tmp_path)
    (d / "meta.json").write_text("{not json", encoding="utf-8")
    assert v.validate_session(d).error_codes == {"E_JSON"}


def test_newer_minor_version_needs_newer_validator(tmp_path):
    d = _copy(IPHONE, tmp_path)
    meta = json.loads((d / "meta.json").read_text())
    meta["schema_version"] = f"1.{v.SUPPORTED_MINOR + 1}.0"
    (d / "meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).error_codes == {"E_VERSION"}


def test_clock_pairs_in_milliseconds_rejected(tmp_path):
    d = _copy(S23, tmp_path)
    meta = json.loads((d / "meta.json").read_text())
    for p in meta["clock_sync"]["pairs"]:
        p["t_device"] *= 1000
    (d / "meta.json").write_text(json.dumps(meta))
    assert "E_CLOCK_SYNC" in v.validate_session(d).error_codes


def test_inbox_is_not_a_store_location(tmp_path):
    d = _copy(IPHONE, tmp_path, region="_inbox")
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_FOLDER_REGION"}
    assert v.validate_session(d, check_parent=False).ok


def test_find_sessions_skips_inbox(tmp_path):
    _copy(IPHONE, tmp_path)
    _copy(S23, tmp_path)
    _copy(IPHONE, tmp_path, region="_inbox")
    root = tmp_path / "sessions"
    found = v.find_sessions(root)
    assert len(found) == 2 and all("_inbox" not in p.relative_to(root).parts for p in found)


def test_unknown_entry_is_a_warning(tmp_path):
    d = _copy(S23, tmp_path)
    (d / "pose.csv").write_text("typo\n")
    rep = v.validate_session(d)
    assert rep.ok and "W_UNKNOWN_ENTRY" in {i.code for i in rep.warnings}


def test_image_header_parser_reads_png_and_jpeg():
    assert v.image_size(IPHONE / "rgb" / "000000.png")[:3] == (48, 36, "png")
    assert v.image_size(S23 / "rgb" / "000000.jpg")[:3] == (36, 64, "jpg")


# ---------------------------------------------------------------- CLI


def _cli(*args):
    return subprocess.run([sys.executable, str(REPO / "contracts" / "validate.py"), *map(str, args)], capture_output=True, text=True)


def test_cli_exit_codes(tmp_path):
    assert _cli(IPHONE, S23).returncode == 0
    bad = mi.materialize(CASES["cases"][0], tmp_path, CASES)
    assert _cli(bad).returncode == 1
    assert _cli().returncode == 2


def test_cli_recursive_and_json():
    r = _cli("--json", "--recursive", EXAMPLES / "valid" / "sessions")
    assert r.returncode == 0
    out = json.loads(r.stdout)
    assert len(out) == 3 and all(x["ok"] for x in out)


# ---------------------------------------------------------------- contract self-consistency


def test_schemas_are_valid_json_schema():
    Draft202012Validator.check_schema(v.META_SCHEMA)
    Draft202012Validator.check_schema(v.INTRINSICS_SCHEMA)
    Draft202012Validator.check_schema(v.RAW_MANIFEST_SCHEMA)
    Draft202012Validator.check_schema(v.BLUR_REPORT_SCHEMA)


def test_region_enum_matches_registry():
    assert set(v.META_SCHEMA["properties"]["region_id"]["enum"]) == set(v.REGIONS)


def test_pose_convention_consts_match_conventions_module():
    props = v.META_SCHEMA["properties"]["pose_convention"]["properties"]
    assert {k: p["const"] for k, p in props.items()} == conventions.POSE_CONVENTION


def test_versions_agree():
    assert v.FILES_SPEC["version"] == v.CONTRACT_VERSION
    major, minor, _ = map(int, v.CONTRACT_VERSION.split("."))
    assert (major, minor) == (v.SUPPORTED_MAJOR, v.SUPPORTED_MINOR)
    for s in (IPHONE, S23, VIDEO):
        # session format = MAJOR.MINOR of the contract; a PATCH (validator/doc fix) does not change the format
        assert json.loads((s / "meta.json").read_text())["schema_version"].rsplit(".", 1)[0] == v.CONTRACT_VERSION.rsplit(".", 1)[0]


def test_every_error_code_documented_and_used_codes_exist():
    for case in CASES["cases"]:
        assert case["expect"] in v.ERROR_CODES


def _mask_media_hashes(text: str, name: str) -> str:
    """raw_manifest.json records SHA-256/size of the binary stand-ins (ffmpeg/zlib builds differ): compare the rest."""
    if name != "raw_manifest.json":
        return text
    man = json.loads(text)
    for e in man["files"]:
        if e["role"].startswith("capture_"):
            e["sha256"], e["bytes"] = "<media>", -1
    return json.dumps(man, sort_keys=True)


def test_examples_are_reproducible(tmp_path):
    from contracts.examples import build_examples as be

    be.main([str(tmp_path)])
    for sub in ("valid", "inbox"):
        committed_root = EXAMPLES / sub
        for f in committed_root.rglob("*"):
            if f.is_file() and f.suffix in {".json", ".csv", ".gpx", ".txt"}:
                rel = f.relative_to(EXAMPLES)
                regenerated = _mask_media_hashes((tmp_path / rel).read_text(), f.name)
                assert regenerated == _mask_media_hashes(f.read_text(), f.name), f"{rel} differs; rerun build_examples.py"
    for s in v.find_sessions(tmp_path / "valid" / "sessions"):  # regenerated manifests match their own media
        assert v.validate_session(s).ok, s


# ---------------------------------------------------------------- 1.2: raw manifest (CR-1 / HD-12)


@pytest.mark.parametrize("case", VARIANTS["cases"], ids=[c["id"] for c in VARIANTS["cases"]])
def test_valid_variant_passes_with_expected_warnings(case, tmp_path):
    session = mi.materialize(case, tmp_path, VARIANTS)
    rep = v.validate_session(session)
    assert rep.ok, (case["id"], [str(i) for i in rep.errors])
    assert sorted(i.code for i in rep.warnings) == sorted(case["expect_warnings"]), [str(i) for i in rep.warnings]


def test_examples_with_originals_have_complete_manifests():
    for s in (IPHONE, VIDEO):
        man = json.loads((s / "raw" / "raw_manifest.json").read_text())
        on_disk = sorted(p.name for p in (s / "raw").iterdir() if p.name != "raw_manifest.json")
        assert [e["name"] for e in man["files"]] == on_disk and all(e["present"] for e in man["files"])
    assert not (S23 / "raw").exists()  # native spike export: no originals, no manifest needed


def test_purged_video_needs_manifest_entry(tmp_path):
    d = _copy(VIDEO, tmp_path)
    (d / "raw" / "IMG_0412.MOV").unlink()
    assert v.validate_session(d).ok  # manifest lists it -> export/purge state
    man = json.loads((d / "raw" / "raw_manifest.json").read_text())
    man["files"] = [e for e in man["files"] if e["name"] != "IMG_0412.MOV"]
    (d / "raw" / "raw_manifest.json").write_text(json.dumps(man))
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_MISSING_FILE"}
    assert "raw_manifest.json does not list it" in rep.errors[0].message


def test_t002_draft_manifest_is_accepted():
    """The manifest recon (T-002) writes today (manifest_version 0.1.0, ffprobe metadata with nulls) fits the schema."""
    draft = {
        "manifest_version": "0.1.0",
        "session_id": "20261208_iph13mini_001",
        "created_utc": "2026-11-22T10:48:23Z",
        "converter": {"name": "recon.io.ingest", "version": "0.1.0"},
        "files": [
            {"name": "20261208_iph13mini_track.gpx", "role": "gpx_day_track", "bytes": 50110, "sha256": "9d" * 32, "present": True,
             "metadata": {"creator": "Open GPX Tracker", "trkpt": 480, "wpt": 0, "first_utc": 1796734200.0, "last_utc": 1796736595.0}},
            {"name": "A001_C001.mov", "role": "capture_video", "bytes": 34527, "sha256": "eb" * 32, "present": False,
             "purged_utc": "2027-01-30T00:00:00Z", "metadata": {"codec": "h264", "make": None, "rotation_deg": -90}},
        ],
    }
    assert list(Draft202012Validator(v.RAW_MANIFEST_SCHEMA).iter_errors(draft)) == []


def test_raw_hash_can_be_skipped_but_size_is_always_checked(tmp_path):
    sha = mi.materialize(next(c for c in CASES["cases"] if c["id"] == "R38_raw_sha256_mismatch"), tmp_path, CASES)
    assert v.validate_session(sha, check_raw_hash=False).ok
    assert v.validate_session(sha).error_codes == {"E_RAW_HASH"}
    size = mi.materialize(next(c for c in CASES["cases"] if c["id"] == "R39_raw_size_mismatch"), tmp_path, CASES)
    assert v.validate_session(size, check_raw_hash=False).error_codes == {"E_RAW_HASH"}
    assert _cli("--no-raw-hash", sha).returncode == 0 and _cli(sha).returncode == 1


def test_dot_files_in_raw_are_ignored(tmp_path):
    d = _copy(VIDEO, tmp_path)
    (d / "raw" / ".DS_Store").write_bytes(b"finder")
    assert v.validate_session(d).ok


# ---------------------------------------------------------------- 1.2: area slug, sfm counts, blur, tz


@pytest.mark.parametrize(
    "slug, hit",
    [("lund", None), ("se-lund", None), ("misc-lund", None), ("zz-misc", "zz-misc"), ("zz-misc-lund", "zz-misc"),
     ("ES-SAPOBLA-centre", "es-sapobla"), ("kr-seoul-jongno", "kr-seoul"), ("se-malmo", "se-malmo")],
)
def test_region_prefix(slug, hit):
    assert v.region_prefix(slug) == hit


def test_area_slug_error_tells_to_write_the_place_only(tmp_path):
    d = _copy(VIDEO, tmp_path)
    meta = json.loads((d / "meta.json").read_text())
    meta["area_id"] = "zz-misc-es-sapobla-centre"  # any region id, not only the session's own
    (d / "meta.json").write_text(json.dumps(meta))
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_AREA_ID"} and "place name only" in rep.errors[0].message


def test_sfm_count_message_names_both_numbers(tmp_path):
    d = mi.materialize(next(c for c in CASES["cases"] if c["id"] == "R46_sfm_registered_count_mismatch"), tmp_path, CASES)
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_DERIVED_SFM"}
    assert any("frames_registered=12 but poses.csv has 30 rows" in i.message for i in rep.errors)


def test_sfm_partial_registration_is_valid(tmp_path):
    """Unregistered frames are left out of poses.csv; counts then agree with the rows."""
    d = _copy(VIDEO, tmp_path)
    sfm = d / "derived" / "sfm_glomap_0.0.0-example"
    lines = (sfm / "poses.csv").read_text().splitlines()
    (sfm / "poses.csv").write_text("\n".join(lines[:1] + lines[1:13]) + "\n")
    meta = json.loads((sfm / "sfm_meta.json").read_text())
    meta["frames_registered"] = 12
    (sfm / "sfm_meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).ok
    meta["frames_registered"] = True  # bool is not a count
    (sfm / "sfm_meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).error_codes == {"E_DERIVED_SFM"}


def test_blur_rules_only_from_1_2(tmp_path):
    d = _copy(S23, tmp_path)
    meta = json.loads((d / "meta.json").read_text())
    del meta["privacy"]
    shutil.rmtree(d / "privacy")
    (d / "meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).error_codes == {"E_PRIVACY_BLUR"}
    meta["schema_version"] = "1.1.0"
    (d / "meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).ok


# ---------------------------------------------------------------- 1.2.1: blur report content, role, raw/ gone, area message

def _blur_edit(d, fn):
    p = d / "privacy" / "blur_report.json"
    br = json.loads(p.read_text())
    fn(br)
    p.write_text(json.dumps(br))


@pytest.mark.parametrize(
    "edit, needle",
    [
        (lambda b: b["backend"].__setitem__("models", []), "backend/models"),
        (lambda b: b["backend"].pop("models"), "models"),
        (lambda b: b["backend"]["models"][0].__setitem__("sha256", "0" * 64), "all zeros"),
        (lambda b: b["backend"]["models"][0].__setitem__("sha256", "abc"), "sha256"),
        (lambda b: b["backend"]["models"][0].__setitem__("sha256", "G" * 64), "sha256"),
        (lambda b: b["backend"]["models"].append({"name": "x"}), "sha256"),
        (lambda b: b.__setitem__("frames_total", b["frames_total"] + 1), "frames_total"),
        (lambda b: b.__setitem__("frames_total", 0), "frames_total"),
    ],
)
def test_blur_report_content_rules(tmp_path, edit, needle):
    d = _copy(S23, tmp_path)
    assert v.validate_session(d).ok
    _blur_edit(d, edit)
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_PRIVACY_BLUR"}
    assert any(needle in e.message for e in rep.errors)


def test_blur_report_content_rules_only_from_1_2(tmp_path):
    d = _copy(S23, tmp_path)
    _blur_edit(d, lambda b: b["backend"].__setitem__("models", []))
    meta = json.loads((d / "meta.json").read_text())
    meta["schema_version"] = "1.1.0"
    (d / "meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).ok


def test_video_entry_must_have_capture_video_role(tmp_path):
    d = _copy(VIDEO, tmp_path)
    mp = d / "raw" / "raw_manifest.json"
    man = json.loads(mp.read_text())
    entry = next(e for e in man["files"] if "raw/" + e["name"] == json.loads((d / "meta.json").read_text())["capture"]["video"]["file"])
    entry["role"] = "gpx_day_track"
    mp.write_text(json.dumps(man))
    rep = v.validate_session(d)
    assert rep.error_codes == {"E_RAW_MANIFEST"}
    assert any("capture_video" in e.message for e in rep.errors)


def test_zip_session_needs_manifest_even_without_raw_folder(tmp_path):
    d = _copy(IPHONE, tmp_path)
    shutil.rmtree(d / "raw")
    assert v.validate_session(d).error_codes == {"E_RAW_MANIFEST"}
    meta = json.loads((d / "meta.json").read_text())
    meta["schema_version"] = "1.1.0"
    (d / "meta.json").write_text(json.dumps(meta))
    assert v.validate_session(d).ok  # 1.1 sessions have no manifest duty


def test_manifest_name_dot_is_rejected(tmp_path):
    d = _copy(IPHONE, tmp_path)
    mp = d / "raw" / "raw_manifest.json"
    man = json.loads(mp.read_text())
    man["files"][0]["name"] = ".."
    mp.write_text(json.dumps(man))
    assert "E_RAW_MANIFEST" in v.validate_session(d).error_codes


def test_area_id_message_shows_the_value_to_write(tmp_path):
    d = _copy(VIDEO, tmp_path)
    meta = json.loads((d / "meta.json").read_text())
    for bad, fix in [("zz-misc-zz-misc-lund", "zz-misc-lund"), ("zz-misc-se-malmo-hamn", "zz-misc-hamn")]:
        meta["area_id"] = bad
        (d / "meta.json").write_text(json.dumps(meta))
        msgs = [e.message for e in v.validate_session(d).errors if e.code == "E_AREA_ID"]
        assert msgs and repr(fix) in msgs[0]
    assert v.strip_region_prefixes("zz-misc-zz-misc-x") == "x"
    assert v.strip_region_prefixes("zz-misc") == ""
