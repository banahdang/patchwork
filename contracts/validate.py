#!/usr/bin/env python3
"""Validator for PATCHWORK session folders (session contract v1).

A session folder is ``sessions/{region_id}/{YYYYMMDD}_{device_id}_{seq}/``
(see docs/adr/0001-session-format.md). This validator checks:

* meta.json against session.schema.json (JSON Schema 2020-12),
* intrinsics.json against intrinsics.schema.json,
* CSV files against the exact headers in session.files.json,
* cross-field rules a schema cannot express: folder name vs meta, scene code
  vs indoor/outdoor, consent and privacy scope, pose_source consistency
  (device poses vs pose-less video sessions), pose quaternions, clock mapping
  of every frame into the session's UTC window, image size vs intrinsics,
  video rotation of extracted frames, GPS distance from the region,
  optional depth/IMU consistency, derived/sfm_* layout,
* raw/raw_manifest.json (HD-12): originals that left raw/ (export copy,
  purge within 7 days after the blur check) are covered by the manifest; files still in raw/ must
  match its size and SHA-256,
* version-dependent rules: 1.0.x sessions stay valid; 1.1 requirements
  (capture.pose_source, time.timezone for file_mtime) apply from 1.1; 1.2
  requirements (raw manifest, blur report, area slug without a region prefix)
  apply from 1.2.

Usage::

    python contracts/validate.py SESSION_DIR [SESSION_DIR ...]
    python contracts/validate.py --recursive SESSIONS_ROOT
    python contracts/validate.py --json SESSION_DIR
    python contracts/validate.py --no-raw-hash --recursive SESSIONS_ROOT   # size only, skip SHA-256

Exit status: 0 = every session valid (warnings allowed), 1 = at least one
error, 2 = usage error.

Library use::

    from contracts.validate import validate_session
    report = validate_session(path)
    report.ok, report.errors, report.warnings

Error codes are stable identifiers (E_*, W_*) listed in ERROR_CODES; tests and
other sessions may rely on them.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import struct
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator

CONTRACT_DIR = Path(__file__).resolve().parent

#: Contract version implemented by this validator.
CONTRACT_VERSION = "1.2.1"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 2


def _load_json(name: str) -> Any:
    with open(CONTRACT_DIR / name, encoding="utf-8") as f:
        return json.load(f)


META_SCHEMA = _load_json("session.schema.json")
INTRINSICS_SCHEMA = _load_json("intrinsics.schema.json")
RAW_MANIFEST_SCHEMA = _load_json("raw_manifest.schema.json")
BLUR_REPORT_SCHEMA = _load_json("blur_report.schema.json")
FILES_SPEC = _load_json("session.files.json")
REGIONS = {r["id"]: r for r in _load_json("regions.json")["regions"]}

_META_VALIDATOR = Draft202012Validator(META_SCHEMA)
_INTR_VALIDATOR = Draft202012Validator(INTRINSICS_SCHEMA)
_RAW_VALIDATOR = Draft202012Validator(RAW_MANIFEST_SCHEMA)
_BLUR_VALIDATOR = Draft202012Validator(BLUR_REPORT_SCHEMA)

POSES_HEADER = FILES_SPEC["entries"]["poses.csv"]["header"]
GPS_HEADER = FILES_SPEC["entries"]["gps.csv"]["header"]
GPS_NULLABLE = set(FILES_SPEC["entries"]["gps.csv"]["nullable"])
IMU_HEADER = FILES_SPEC["entries"]["imu.csv"]["header"]
FRAMES_HEADER = FILES_SPEC["entries"]["frames.csv"]["header"]
SFM_DIR_RE = re.compile(FILES_SPEC["derived_sfm"]["dir_pattern"])
INTR_FRAMES_HEADER = FILES_SPEC["entries"]["intrinsics_frames.csv"]["header"]
KNOWN_ENTRIES = set(FILES_SPEC["entries"].keys())
RAW_MANIFEST_NAME = FILES_SPEC["entries"]["raw/"]["manifest"]["file"]
BLUR_REPORT_PATH = "privacy/" + FILES_SPEC["entries"]["privacy/"]["blur_report"]["file"]
V1_2 = (1, 2, 0)

OUTDOOR_SCENES = {f"S{i}" for i in range(1, 9)}
INDOOR_SCENES = {f"S{i}" for i in range(9, 13)}
GPS_CSV_SOURCES = {"gpx_logger", "browser_geolocation", "device_native"}
DEVICE_POSE_SOURCES = {"arkit", "arcore"}
POSELESS_SOURCES = {"sfm", "none"}
ISO_BMFF_BOXES = {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}

SESSION_DIR_RE = re.compile(r"^(?P<date>[0-9]{8})_(?P<device>[a-z0-9][a-z0-9-]{1,23})_(?P<seq>[0-9]{3})$")
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")

QUAT_NORM_TOL = 1e-3
POSE_EXTENT_WARN_M = 1_000.0
POSE_EXTENT_ERROR_M = 20_000.0
MAX_SESSION_S = 4 * 3600
CLOCK_RANGE_MIN_TOL_S = 2.0
CLOCK_SCALE_TOL = 1e-3
PRINCIPAL_POINT_BAND = (0.3, 0.7)

ERROR_CODES = {
    # structure
    "E_NOT_DIR": "session path is not a directory",
    "E_MISSING_FILE": "required file or directory is missing",
    "E_JSON": "file is not valid JSON",
    "E_VERSION": "schema_version not supported by this validator",
    # meta.json schema
    "E_SCHEMA_REQUIRED": "required field missing",
    "E_SCHEMA_ADDITIONAL": "unknown field (typo?) - put experiments under 'extensions'",
    "E_SCHEMA_ENUM": "value not in the allowed set",
    "E_SCHEMA_FORMAT": "value has the wrong format (pattern / timestamp)",
    "E_SCHEMA_TYPE": "value has the wrong type or range",
    "E_POSE_CONVENTION": "declared pose convention differs from contract v1",
    # cross-field
    "E_FOLDER_NAME": "folder name does not match session_id / start date / device id",
    "E_FOLDER_REGION": "parent folder is not the session's region_id",
    "E_AREA_ID": "area_id does not belong to region_id, or (1.2) its slug repeats a region id",
    "E_TIME_ORDER": "end_utc is not after start_utc",
    "E_ENV_SCENE": "environment (indoor/outdoor) contradicts scene_code",
    "E_CONSENT": "consent status does not allow storing this session",
    "E_PRIVACY_SCOPE": "home-zone session marked for public release",
    "E_WORLD_FRAME": "world_frame / device clock / platform combination is inconsistent",
    "E_POSE_SOURCE": "capture.pose_source contradicts the files or the device/clock/world frame",
    "E_CLOCK_SYNC": "clock_sync pairs are inconsistent",
    "E_CLOCK_RANGE": "frame times mapped to UTC fall outside the session window",
    # poses / frames
    "E_POSE_HEADER": "poses.csv header differs from the contract (column order / quaternion order)",
    "E_POSE_VALUE": "poses.csv has a non-numeric or non-finite value",
    "E_POSE_EMPTY": "poses.csv has no frames",
    "E_POSE_FRAME_ID": "frame_id not a strictly increasing non-negative integer",
    "E_POSE_TIME": "t_device not strictly increasing",
    "E_POSE_UNIT": "positions far too large for metres (mm or cm written?)",
    "E_QUAT_NORM": "quaternion is not unit length",
    "E_FRAME_COUNT": "meta.capture.rgb.count differs from number of frames",
    "E_SHUTTER": "frame captured while the privacy shutter was closed",
    "E_IMAGE_FORMAT": "image file unreadable or wrong format",
    "E_FRAMES": "frames.csv missing or malformed, or frame times outside the video",
    "E_VIDEO": "capture.video file missing, not MP4/QuickTime, or frames not upright",
    "E_DERIVED_SFM": "derived/sfm_* folder does not follow the SfM output rule (layout, sfm_meta.json, frame counts)",
    # raw originals and privacy (HD-12, contract 1.2)
    "E_RAW_MANIFEST": "raw/raw_manifest.json missing (1.2), malformed, or inconsistent with raw/",
    "E_RAW_HASH": "a file in raw/ differs from its raw_manifest.json entry (size or SHA-256)",
    "E_PRIVACY_BLUR": "(1.2) meta.privacy does not say faces and plates are blurred, or privacy/blur_report.json is missing, lists no (or a zero-hash) blur model, or does not cover every frame",
    # intrinsics
    "E_INTRINSICS_SCHEMA": "intrinsics.json does not match its schema",
    "E_INTRINSICS_IMAGE": "image size differs from intrinsics width/height",
    "E_INTRINSICS_PRINCIPAL": "principal point far from image centre (rotated intrinsics?)",
    "E_INTRINSICS_SOURCE": "intrinsics disagree with the recorded WebXR projection matrix",
    "E_INTRINSICS_FRAMES": "intrinsics_frames.csv missing or malformed",
    # optional modalities
    "E_DEPTH": "depth declared but missing or malformed",
    "E_IMU": "imu.csv missing or malformed",
    "E_GPS_MISSING": "gps.csv required by gps.source but missing",
    "E_GPS_HEADER": "gps.csv header differs from the contract",
    "E_GPS_VALUE": "gps.csv value missing, non-numeric or out of range",
    "E_GPS_REGION": "GPS position impossibly far from the region (swapped lat/lon or sign?)",
    # _inbox (contracts/inbox.py)
    "E_INBOX_DIR": "_inbox day folder name is not {YYYYMMDD}_{device}",
    "E_INBOX_MEMO": "memo.txt missing or a memo line is malformed",
    "E_INBOX_FILE": "memo line refers to a missing file, or a file is referenced twice",
    # warnings
    "W_INBOX_DEVICE": "device token not in the known list (iph13mini, s23)",
    "W_INBOX_UNREFERENCED": "capture file in the day folder has no memo line",
    "W_INBOX_NO_GPX": "no GPX track in the day folder",
    "W_INBOX_IGNORED_KEY": "memo key ignored (the converter assigns it)",
    "W_APP_VERSION": "app version not recorded",
    "W_LONG_SESSION": "session longer than expected",
    "W_CLOCK_SINGLE_PAIR": "long session synchronised with a single clock pair (drift not observable)",
    "W_CLOCK_PAIR_OUTSIDE": "a clock pair lies far outside the session window",
    "W_POSE_EXTENT": "trajectory extent is unusually large",
    "W_INTRINSICS_ASPECT": "fx/fy far from 1",
    "W_ORPHAN_FILE": "file not referenced by poses.csv",
    "W_UNKNOWN_ENTRY": "unknown file or directory in the session folder",
    "W_UNDECLARED_MODALITY": "depth/imu/gps data present but not declared in meta.json",
    "W_GPS_REGION": "GPS position outside the region's usual capture radius",
    "W_GPS_TIME": "no GPS fix within the session window",
    "W_TZ_REGION": "time.timezone has a different UTC offset than the pilot region's time zone",
    "W_PRIVACY_DEFAULT": "home scene (S9) marked public; default is private",
    "W_IMU_TIME": "imu.csv timestamps outside the frame time range",
}


# --------------------------------------------------------------------------
# Report types
# --------------------------------------------------------------------------


@dataclass
class Issue:
    level: str  # "error" | "warning"
    code: str
    message: str
    file: str = ""

    def __str__(self) -> str:
        where = f" {self.file}:" if self.file else ""
        return f"[{self.code}]{where} {self.message}"


@dataclass
class Report:
    path: str
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def error_codes(self) -> set[str]:
        return {i.code for i in self.errors}

    def error(self, code: str, message: str, file: str = "") -> None:
        assert code in ERROR_CODES, code
        self.issues.append(Issue("error", code, message, file))

    def warn(self, code: str, message: str, file: str = "") -> None:
        assert code in ERROR_CODES, code
        self.issues.append(Issue("warning", code, message, file))

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "ok": self.ok,
            "contract_version": CONTRACT_VERSION,
            "issues": [asdict(i) for i in self.issues],
        }


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def parse_utc(value: str) -> datetime:
    """Parse an RFC 3339 UTC timestamp ending in 'Z'. Raises ValueError."""
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"not a UTC 'Z' timestamp: {value!r}")
    dt = datetime.fromisoformat(value[:-1] + "+00:00")
    return dt.astimezone(timezone.utc)


def _epoch(dt: datetime) -> float:
    return dt.timestamp()


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


def image_size(path: Path) -> tuple[int, int, str, int | None]:
    """Return (width, height, format, png_bit_depth) by reading the file header only."""
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
            return w, h, "png", head[24]
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            while True:
                b = f.read(1)
                while b and b != b"\xff":
                    b = f.read(1)
                while b == b"\xff":
                    b = f.read(1)
                if not b:
                    break
                marker = b[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue
                seglen_raw = f.read(2)
                if len(seglen_raw) < 2:
                    break
                seglen = struct.unpack(">H", seglen_raw)[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    data = f.read(5)
                    h, w = struct.unpack(">HH", data[1:5])
                    return w, h, "jpg", None
                f.seek(seglen - 2, 1)
    raise ValueError("not a PNG or baseline/progressive JPEG file")


def read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, newline="", encoding="utf-8-sig") as f:  # tolerate a UTF-8 BOM from JS/Excel exports
        rows = list(csv.reader(f))
    if not rows:
        return [], []
    header = [h.strip() for h in rows[0]]
    body = [r for r in rows[1:] if any(c.strip() for c in r)]
    return header, body


def _to_float(s: str) -> float:
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite")
    return v


class ClockMap:
    """Maps t_device (s) to UTC epoch seconds from clock_sync pairs."""

    def __init__(self, pairs: list[tuple[float, float]]):
        if len(pairs) == 1:
            self.scale = 1.0
            self.offset = pairs[0][1] - pairs[0][0]
        else:
            n = len(pairs)
            mt = sum(p[0] for p in pairs) / n
            mu = sum(p[1] for p in pairs) / n
            var = sum((p[0] - mt) ** 2 for p in pairs)
            if var == 0:
                raise ValueError("all clock pairs have the same t_device")
            cov = sum((p[0] - mt) * (p[1] - mu) for p in pairs)
            self.scale = cov / var
            self.offset = mu - self.scale * mt

    def __call__(self, t_device: float) -> float:
        return self.offset + self.scale * t_device


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


def _schema_code(err) -> str:
    path = [str(p) for p in err.absolute_path]
    if "pose_convention" in path or (err.validator == "required" and "pose_convention" in path):
        return "E_POSE_CONVENTION"
    if err.validator == "required":
        return "E_SCHEMA_REQUIRED"
    if err.validator == "additionalProperties":
        return "E_SCHEMA_ADDITIONAL"
    if err.validator in ("enum", "const"):
        return "E_SCHEMA_ENUM"
    if err.validator in ("pattern", "format"):
        return "E_SCHEMA_FORMAT"
    return "E_SCHEMA_TYPE"


def _check_meta_schema(meta: dict, rep: Report) -> bool:
    ok = True
    for err in sorted(_META_VALIDATOR.iter_errors(meta), key=lambda e: list(map(str, e.absolute_path))):
        loc = "/".join(str(p) for p in err.absolute_path) or "(root)"
        rep.error(_schema_code(err), f"{loc}: {err.message}", "meta.json")
        ok = False
    return ok


def _version(meta: dict) -> tuple[int, int, int] | None:
    sv = meta.get("schema_version")
    if isinstance(sv, str) and SEMVER_RE.match(sv):
        return tuple(int(x) for x in sv.split("."))  # type: ignore[return-value]
    return None


def effective_pose_source(meta: dict) -> str | None:
    """capture.pose_source, or (1.0.x sessions only) inferred from world_frame."""
    cap = meta.get("capture") if isinstance(meta.get("capture"), dict) else {}
    ps = cap.get("pose_source")
    if ps is not None:
        return ps
    v = _version(meta)
    if v is not None and v[:2] == (1, 0):
        wf = (meta.get("world_frame") or {}).get("type", "")
        return "arkit" if wf == "arkit_gravity" else "arcore" if wf.startswith("webxr_") else None
    return None


def _check_version(meta: dict, rep: Report) -> bool:
    sv = meta.get("schema_version")
    if not isinstance(sv, str) or not SEMVER_RE.match(sv):
        return True  # schema check will report it
    major, minor, _ = (int(x) for x in sv.split("."))
    if major != SUPPORTED_MAJOR:
        rep.error(
            "E_VERSION",
            f"schema_version {sv}: this validator implements major {SUPPORTED_MAJOR}; "
            f"use the matching validator or a migration (contracts/migrations/)",
            "meta.json",
        )
        return False
    if minor > SUPPORTED_MINOR:
        rep.error(
            "E_VERSION",
            f"schema_version {sv} is newer than this validator ({CONTRACT_VERSION}); update contracts/",
            "meta.json",
        )
        return False
    return True


def _check_version_rules(meta: dict, rep: Report) -> bool:
    """Requirements that only apply from a given minor version (keeps 1.0.x sessions valid)."""
    v = _version(meta) or (1, 0, 0)
    ok = True
    if v[:2] == (1, 0):
        for k in ("world_frame", "pose_convention"):
            if k not in meta:
                rep.error("E_SCHEMA_REQUIRED", f"(root): '{k}' is a required property in schema 1.0.x", "meta.json")
                ok = False
    if v >= (1, 1, 0):
        if "pose_source" not in meta["capture"]:
            rep.error("E_SCHEMA_REQUIRED", "capture: 'pose_source' is required from schema 1.1 (arkit | arcore | sfm | none)", "meta.json")
            ok = False
        if meta["clock_sync"]["method"] == "file_mtime" and "timezone" not in meta["time"]:
            rep.error("E_SCHEMA_REQUIRED", "time: 'timezone' is required when clock_sync.method is file_mtime (zip times are local)", "meta.json")
            ok = False
    tz = meta["time"].get("timezone")
    if tz is not None and not _tz_known(tz):
        rep.error("E_SCHEMA_FORMAT", f"time/timezone: unknown IANA time zone {tz!r}", "meta.json")
        ok = False
    return ok


def _tz_known(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    except ImportError:  # pragma: no cover
        return True
    try:
        ZoneInfo("UTC")
    except ZoneInfoNotFoundError:  # no tz database on this machine: cannot check
        return True
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def _check_times(meta: dict, rep: Report) -> tuple[float, float] | None:
    try:
        start = parse_utc(meta["time"]["start_utc"])
        end = parse_utc(meta["time"]["end_utc"])
    except (KeyError, TypeError, ValueError) as exc:
        rep.error("E_SCHEMA_FORMAT", f"time: invalid UTC timestamp ({exc})", "meta.json")
        return None
    if end <= start:
        rep.error("E_TIME_ORDER", f"end_utc {meta['time']['end_utc']} <= start_utc {meta['time']['start_utc']}", "meta.json")
        return None
    dur = (end - start).total_seconds()
    if dur > MAX_SESSION_S:
        rep.warn("W_LONG_SESSION", f"session lasts {dur / 3600:.1f} h", "meta.json")
    try:
        parse_utc(meta["consent"]["recorded_utc"])
    except (KeyError, TypeError, ValueError) as exc:
        rep.error("E_SCHEMA_FORMAT", f"consent/recorded_utc: {exc}", "meta.json")
    return _epoch(start), _epoch(end)


def _check_layout(session_dir: Path, meta: dict, rep: Report, check_parent: bool) -> None:
    name = session_dir.name
    sid = meta["session_id"]
    m = SESSION_DIR_RE.match(name)
    if not m:
        rep.error("E_FOLDER_NAME", f"folder name {name!r} is not {{YYYYMMDD}}_{{device}}_{{seq}}")
        return
    if name != sid:
        rep.error("E_FOLDER_NAME", f"folder name {name!r} != meta.session_id {sid!r}")
    try:
        start_date = parse_utc(meta["time"]["start_utc"]).strftime("%Y%m%d")
        if m.group("date") != start_date:
            rep.error("E_FOLDER_NAME", f"folder date {m.group('date')} != UTC date of start_utc ({start_date})")
    except ValueError:
        pass
    if m.group("device") != meta["device"]["id"]:
        rep.error("E_FOLDER_NAME", f"folder device token {m.group('device')!r} != meta.device.id {meta['device']['id']!r}")
    if check_parent:
        parent = session_dir.parent.name
        if parent != meta["region_id"]:
            rep.error(
                "E_FOLDER_REGION",
                f"parent folder {parent!r} != region_id {meta['region_id']!r} "
                f"(layout sessions/{{region_id}}/{{session_id}}/; _inbox is not a store location)",
            )
    area = meta.get("area_id")
    if area is not None and (not area.startswith(meta["region_id"] + "-") or len(area) <= len(meta["region_id"]) + 1):
        rep.error("E_AREA_ID", f"area_id {area!r} must start with {meta['region_id'] + '-'!r}", "meta.json")
    elif area is not None and (_version(meta) or (1, 0, 0)) >= V1_2:
        slug = area[len(meta["region_id"]) + 1 :]
        hit = region_prefix(slug)
        if hit:
            place = strip_region_prefixes(slug)
            fix = f"change area_id to {meta['region_id'] + '-' + place!r}" if place else f"write a place name, e.g. {meta['region_id']}-lund"
            rep.error(
                "E_AREA_ID",
                f"area_id {area!r}: the slug {slug!r} repeats the region id {hit!r}; "
                f"the converter adds the region, write the place name only: {fix}",
                "meta.json",
            )


def region_prefix(slug: str) -> str | None:
    """The region id that a free area slug wrongly starts with (memo area=zz-misc-lund), else None."""
    low = slug.lower()
    return next((r for r in sorted(REGIONS, key=len, reverse=True) if low == r or low.startswith(r + "-")), None)


def _check_semantics(meta: dict, rep: Report) -> None:
    scene, env = meta["scene_code"], meta["environment"]
    if scene in OUTDOOR_SCENES and env != "outdoor":
        rep.error("E_ENV_SCENE", f"scene {scene} is an outdoor scene (S1-S8) but environment={env!r}", "meta.json")
    if scene in INDOOR_SCENES and env != "indoor":
        rep.error("E_ENV_SCENE", f"scene {scene} is an indoor scene (S9-S12) but environment={env!r}", "meta.json")

    consent = meta["consent"]
    if consent["status"] != "granted":
        hint = "withdrawn data must be deleted" if consent["status"] == "withdrawn" else "keep it in _inbox until consent is granted"
        rep.error("E_CONSENT", f"consent.status={consent['status']!r}: {hint}", "meta.json")
    if consent.get("home_zone") and consent["public_release"]:
        rep.error("E_PRIVACY_SCOPE", "home_zone=true sessions are never public (06 doc 5.3)", "meta.json")
    if scene == "S9" and consent["public_release"]:
        rep.warn("W_PRIVACY_DEFAULT", "S9 (home room) is private by default; confirm public_release", "meta.json")

    if meta["app"]["version"].strip().lower() == "unrecorded":
        rep.warn("W_APP_VERSION", f"app {meta['app']['name']!r} version unrecorded; note it from the store page", "meta.json")

    clock = meta["clock_sync"]["device_clock"]
    platform = meta["device"]["platform"]
    wf = (meta.get("world_frame") or {}).get("type")
    if wf == "arkit_gravity" and (clock != "arkit_frame_timestamp" or platform != "ios"):
        rep.error("E_WORLD_FRAME", f"world_frame arkit_gravity requires device_clock arkit_frame_timestamp on ios (got {clock}, {platform})", "meta.json")
    if wf and wf.startswith("webxr_") and clock != "webxr_performance_now":
        rep.error("E_WORLD_FRAME", f"world_frame {wf} requires device_clock webxr_performance_now (got {clock})", "meta.json")

    ps = effective_pose_source(meta)
    has_video = "video" in meta["capture"]
    if ps == "arkit" and (platform != "ios" or clock != "arkit_frame_timestamp" or wf != "arkit_gravity"):
        rep.error("E_POSE_SOURCE", f"pose_source arkit needs ios + arkit_frame_timestamp + arkit_gravity (got {platform}, {clock}, {wf})", "meta.json")
    if ps == "arcore" and (platform != "android" or clock != "webxr_performance_now" or not (wf or "").startswith("webxr_")):
        rep.error("E_POSE_SOURCE", f"pose_source arcore (WebXR) needs android + webxr_performance_now + webxr_* world frame (got {platform}, {clock}, {wf})", "meta.json")
    if ps in POSELESS_SOURCES:
        extra = [k for k in ("world_frame", "pose_convention") if k in meta]
        if extra:
            rep.error("E_POSE_SOURCE", f"pose_source {ps}: {', '.join(extra)} describe device poses that this session does not have", "meta.json")
        if not has_video or clock != "video_pts":
            rep.error("E_POSE_SOURCE", f"pose_source {ps}: v1 pose-less sessions are video sessions (capture.video + device_clock video_pts)", "meta.json")
    if clock == "video_pts" and not has_video:
        rep.error("E_CLOCK_SYNC", "device_clock video_pts requires capture.video", "meta.json")
    if has_video and ps in DEVICE_POSE_SOURCES:
        rep.error("E_POSE_SOURCE", f"pose_source {ps} with capture.video: device-pose sessions index frames by poses.csv, not by a video", "meta.json")
    region = REGIONS.get(meta["region_id"], {})
    if region.get("timezone") is None and "timezone" not in meta["time"]:
        rep.error("E_SCHEMA_REQUIRED", f"time: 'timezone' is required for region {meta['region_id']}", "meta.json")
    tz, rtz = meta["time"].get("timezone"), region.get("timezone")
    if tz and rtz and tz != rtz:
        offs = _utc_offsets(meta["time"]["start_utc"], tz, rtz)
        if offs and offs[0] != offs[1]:
            rep.warn(
                "W_TZ_REGION",
                f"time.timezone {tz} (UTC{offs[0]}) differs from {meta['region_id']}'s {rtz} (UTC{offs[1]}) at start_utc; "
                f"local zip/container times would be shifted (wrong tz= in the memo?)",
                "meta.json",
            )


def _utc_offsets(start_utc: str, *zones: str) -> list[str] | None:
    """UTC offsets ('+01:00') of the zones at start_utc, or None if they cannot be computed here."""
    try:
        from zoneinfo import ZoneInfo

        at = parse_utc(start_utc)
        out = []
        for z in zones:
            off = at.astimezone(ZoneInfo(z)).utcoffset()
            mins = int(off.total_seconds() // 60)
            out.append(f"{'+' if mins >= 0 else '-'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}")
        return out
    except Exception:  # no tz database, unknown zone (reported elsewhere), bad timestamp
        return None


def _check_clock(meta: dict, window: tuple[float, float] | None, rep: Report) -> ClockMap | None:
    cs = meta["clock_sync"]
    pairs: list[tuple[float, float]] = []
    for i, p in enumerate(cs["pairs"]):
        try:
            pairs.append((float(p["t_device"]), _epoch(parse_utc(p["utc"]))))
        except ValueError as exc:
            rep.error("E_SCHEMA_FORMAT", f"clock_sync/pairs/{i}/utc: {exc}", "meta.json")
            return None
    try:
        cmap = ClockMap(pairs)
    except ValueError as exc:
        rep.error("E_CLOCK_SYNC", str(exc), "meta.json")
        return None
    if abs(cmap.scale - 1.0) > CLOCK_SCALE_TOL:
        rep.error(
            "E_CLOCK_SYNC",
            f"clock pairs imply {cmap.scale:.6f} UTC seconds per device second (expected ~1; t_device must be seconds, not ms)",
            "meta.json",
        )
        return None
    if window:
        start, end = window
        for t, u in pairs:
            if u < start - 3600 or u > end + 3600:
                rep.warn("W_CLOCK_PAIR_OUTSIDE", f"clock pair at t_device={t} is >1 h outside the session window", "meta.json")
        if len(pairs) == 1 and end - start > 600:
            rep.warn("W_CLOCK_SINGLE_PAIR", "session > 10 min with one clock pair; record a pair at start and end", "meta.json")
    return cmap


def _check_intrinsics(session_dir: Path, rep: Report, required: bool = True) -> dict | None:
    p = session_dir / "intrinsics.json"
    if not p.is_file():
        if required:
            rep.error("E_MISSING_FILE", "intrinsics.json is required for device-pose sessions", "intrinsics.json")
        return None
    try:
        intr = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        rep.error("E_JSON", str(exc), "intrinsics.json")
        return None
    errs = list(_INTR_VALIDATOR.iter_errors(intr))
    for err in errs:
        loc = "/".join(str(x) for x in err.absolute_path) or "(root)"
        rep.error("E_INTRINSICS_SCHEMA", f"{loc}: {err.message}", "intrinsics.json")
    if errs:
        return None
    w, h = intr["width"], intr["height"]
    lo, hi = PRINCIPAL_POINT_BAND
    if not (lo * w <= intr["cx"] <= hi * w and lo * h <= intr["cy"] <= hi * h):
        rep.error(
            "E_INTRINSICS_PRINCIPAL",
            f"principal point ({intr['cx']}, {intr['cy']}) is not near the centre of {w}x{h}; "
            f"intrinsics probably refer to a rotated image",
            "intrinsics.json",
        )
    ratio = intr["fx"] / intr["fy"]
    if not 0.9 <= ratio <= 1.1:
        rep.warn("W_INTRINSICS_ASPECT", f"fx/fy = {ratio:.3f}", "intrinsics.json")
    src = intr["source"]
    if src["type"] == "webxr_projection_matrix":
        from_p = _webxr_intrinsics(src["projection_matrix"], w, h)
        if from_p is None:
            rep.error("E_INTRINSICS_SOURCE", "projection_matrix is not a perspective matrix (p[11] must be -1)", "intrinsics.json")
        else:
            for k, v in from_p.items():
                if not math.isclose(v, intr[k], rel_tol=1e-3, abs_tol=1e-3):
                    rep.error(
                        "E_INTRINSICS_SOURCE",
                        f"{k}={intr[k]} but projection_matrix gives {v:.4f} (column-major? image rows top-down?)",
                        "intrinsics.json",
                    )
    return intr


def _webxr_intrinsics(p: list[float], w: int, h: int) -> dict | None:
    # Same formula as conventions.webxr_projection_to_intrinsics (kept here so
    # the validator needs no numpy).
    if abs(p[11] + 1.0) > 1e-6 or abs(p[15]) > 1e-6:
        return None
    return {"fx": p[0] * w / 2, "fy": p[5] * h / 2, "cx": (1 - p[8]) * w / 2, "cy": (1 + p[9]) * h / 2}


def _check_poses(session_dir: Path, meta: dict | None, rep: Report, csv_path: Path | None = None) -> list[tuple[int, float]]:
    p = csv_path or session_dir / "poses.csv"
    label = str(p.relative_to(session_dir)) if csv_path else "poses.csv"
    if not p.is_file():
        rep.error("E_MISSING_FILE", f"{label} is required", label)
        return []
    header, rows = read_csv(p)
    if header != POSES_HEADER:
        hint = ""
        if set(header) == set(POSES_HEADER):
            hint = " (same columns, different order: quaternion must be qx,qy,qz,qw - scalar last)"
        rep.error("E_POSE_HEADER", f"header {','.join(header)!r} != {','.join(POSES_HEADER)!r}{hint}", label)
        return []
    if not rows:
        rep.error("E_POSE_EMPTY", "no frames", label)
        return []
    frames: list[tuple[int, float]] = []
    prev_id, prev_t = -1, -math.inf
    max_abs = 0.0
    bad_norm = []
    for ln, row in enumerate(rows, start=2):
        if len(row) != len(POSES_HEADER):
            rep.error("E_POSE_VALUE", f"line {ln}: {len(row)} columns, expected {len(POSES_HEADER)}", label)
            return []
        try:
            fid_s = row[0].strip()
            if not re.fullmatch(r"[0-9]+", fid_s):
                raise ValueError(f"frame_id {fid_s!r}")
            fid = int(fid_s)
            t, tx, ty, tz, qx, qy, qz, qw = (_to_float(c) for c in row[1:])
        except ValueError as exc:
            rep.error("E_POSE_VALUE", f"line {ln}: {exc}", label)
            return []
        if fid <= prev_id:
            rep.error("E_POSE_FRAME_ID", f"line {ln}: frame_id {fid} after {prev_id}", label)
            return []
        if t <= prev_t:
            rep.error("E_POSE_TIME", f"line {ln}: t_device {t} not after {prev_t}", label)
            return []
        n = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
        if abs(n - 1.0) > QUAT_NORM_TOL:
            bad_norm.append((ln, n))
        max_abs = max(max_abs, abs(tx), abs(ty), abs(tz))
        frames.append((fid, t))
        prev_id, prev_t = fid, t
    if bad_norm:
        ln, n = bad_norm[0]
        rep.error("E_QUAT_NORM", f"{len(bad_norm)} quaternion(s) not unit length, first at line {ln} (|q|={n:.6f})", label)
    if max_abs > POSE_EXTENT_ERROR_M:
        rep.error("E_POSE_UNIT", f"|position| up to {max_abs:.0f}; positions must be metres", label)
    elif max_abs > POSE_EXTENT_WARN_M:
        rep.warn("W_POSE_EXTENT", f"|position| up to {max_abs:.0f} m", label)
    return frames


def _check_frames_csv(session_dir: Path, rep: Report) -> list[tuple[int, float]]:
    p = session_dir / "frames.csv"
    if not p.is_file():
        rep.error("E_FRAMES", "frames.csv is required for pose-less sessions (pose_source sfm/none)", "frames.csv")
        return []
    header, rows = read_csv(p)
    if header != FRAMES_HEADER:
        rep.error("E_FRAMES", f"header {','.join(header)!r} != {','.join(FRAMES_HEADER)!r}", "frames.csv")
        return []
    if not rows:
        rep.error("E_FRAMES", "no frames", "frames.csv")
        return []
    frames, prev_id, prev_t = [], -1, -math.inf
    for ln, row in enumerate(rows, start=2):
        try:
            if len(row) != 2 or not re.fullmatch(r"[0-9]+", row[0].strip()):
                raise ValueError(f"bad row {row!r}")
            fid, t = int(row[0]), _to_float(row[1])
        except ValueError as exc:
            rep.error("E_FRAMES", f"line {ln}: {exc}", "frames.csv")
            return []
        if fid <= prev_id or t <= prev_t or t < 0:
            rep.error("E_FRAMES", f"line {ln}: frame_id and t_device must be strictly increasing, t_device >= 0", "frames.csv")
            return []
        frames.append((fid, t))
        prev_id, prev_t = fid, t
    return frames


def _check_video(session_dir: Path, meta: dict, frames, window, cmap, rep: Report, manifest: dict[str, dict] | None = None) -> None:
    v = meta["capture"].get("video")
    if v is None:
        return
    f = session_dir / v["file"]
    vname = v["file"].split("/", 1)[1] if v["file"].startswith("raw/") else None
    if manifest is not None and vname in manifest and manifest[vname]["role"] != "capture_video":
        rep.error(
            "E_RAW_MANIFEST",
            f"{RAW_MANIFEST_NAME} entry {vname!r} is capture.video.file but has role {manifest[vname]['role']!r}; it must be 'capture_video'",
            f"raw/{RAW_MANIFEST_NAME}",
        )
    if not f.is_file():
        name = vname
        if manifest is None or name not in manifest:
            rep.error(
                "E_MISSING_FILE",
                f"capture.video.file {v['file']} is missing and raw/{RAW_MANIFEST_NAME} does not list it "
                f"(keep the original in raw/ until purge; after export/purge the manifest must record it, HD-12)",
                v["file"],
            )
        # else: exported copy or purged on the Mac - the manifest keeps size, SHA-256 and metadata (contract 1.2, CR-1)
    else:
        with open(f, "rb") as fh:
            head = fh.read(12)
        if len(head) < 8 or head[4:8] not in ISO_BMFF_BOXES:
            rep.error("E_VIDEO", f"{v['file']} is not an MP4/QuickTime file", v["file"])
    dur = float(v["duration_s"])
    late = [fid for fid, t in frames if t > dur + 0.5]
    if late:
        rep.error("E_FRAMES", f"{len(late)} frame(s) after the end of the video ({dur} s), e.g. frame {late[0]}", "frames.csv")
    if window and cmap:
        start, end = window
        tol = max(CLOCK_RANGE_MIN_TOL_S, 3 * float(meta["clock_sync"]["uncertainty_s"]))
        u0, u1 = cmap(0.0), cmap(dur)
        if not (start - tol <= u0 <= end + tol and start - tol <= u1 <= end + tol):
            rep.error(
                "E_CLOCK_RANGE",
                f"video [0, {dur}] s maps to {_iso(u0)} .. {_iso(u1)}, outside [start_utc, end_utc] +/- {tol:.1f} s "
                f"(container time read in the wrong time zone?)",
                "meta.json",
            )


def _iso(u: float) -> str:
    return datetime.fromtimestamp(u, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _display_aspect(v: dict) -> tuple[float, float]:
    w, h = v["width"], v["height"]
    stored = w / h
    upright = h / w if abs(v["rotation_deg"]) in (90, 270) else stored
    return upright, stored


def _check_frames_vs_meta(frames, meta, window, cmap, rep: Report, index_file: str = "poses.csv") -> None:
    count = meta["capture"]["rgb"]["count"]
    if count != len(frames):
        rep.error("E_FRAME_COUNT", f"meta.capture.rgb.count={count} but poses.csv has {len(frames)} frames", "meta.json")
    for a, b in meta["capture"].get("shutter_closed_intervals", []):
        if b <= a:
            rep.error("E_SHUTTER", f"shutter interval [{a}, {b}] has end <= start", "meta.json")
            continue
        inside = [fid for fid, t in frames if a <= t <= b]
        if inside:
            rep.error("E_SHUTTER", f"{len(inside)} frame(s) inside shutter-closed interval [{a}, {b}], e.g. frame {inside[0]}", index_file)
    if window and cmap:
        start, end = window
        tol = max(CLOCK_RANGE_MIN_TOL_S, 3 * float(meta["clock_sync"]["uncertainty_s"]))
        outside = [(fid, cmap(t)) for fid, t in frames if not (start - tol <= cmap(t) <= end + tol)]
        if outside:
            fid, u = outside[0]
            utc = datetime.fromtimestamp(u, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            rep.error(
                "E_CLOCK_RANGE",
                f"{len(outside)}/{len(frames)} frame(s) map outside [start_utc, end_utc] +/- {tol:.1f} s; "
                f"frame {fid} -> {utc}. Check t_device unit (s), clock pairs and start/end.",
                index_file,
            )


def _check_images(session_dir: Path, frames, meta, intr, rep: Report) -> None:
    rgb = session_dir / "rgb"
    if not rgb.is_dir():
        rep.error("E_MISSING_FILE", "rgb/ directory is required", "rgb/")
        return
    ext = meta["capture"]["rgb"]["format"] if meta else None
    expected = set()
    sizes_reported = 0
    for fid, _ in frames:
        candidates = [rgb / f"{fid:06d}.{ext}"] if ext else [rgb / f"{fid:06d}.png", rgb / f"{fid:06d}.jpg"]
        found = next((c for c in candidates if c.is_file()), None)
        if found is None:
            rep.error("E_MISSING_FILE", f"image for frame {fid} missing ({candidates[0].name})", "rgb/")
            continue
        expected.add(found.name)
        try:
            w, h, fmt, _ = image_size(found)
        except (ValueError, OSError, struct.error) as exc:
            rep.error("E_IMAGE_FORMAT", f"{found.name}: {exc}", "rgb/")
            continue
        if ext and fmt != ext:
            rep.error("E_IMAGE_FORMAT", f"{found.name}: content is {fmt}, meta says {ext}", "rgb/")
        video = (meta or {}).get("capture", {}).get("video")
        if video and sizes_reported < 3:
            upright, stored = _display_aspect(video)
            if abs(w / h - upright) > 0.02 * upright:
                sizes_reported += 1
                hint = " (frames not rotated: apply the container rotation when extracting)" if abs(w / h - stored) <= 0.02 * stored else ""
                rep.error("E_VIDEO", f"{found.name} is {w}x{h}; upright video aspect is {upright:.3f}{hint}", "rgb/")
        if intr and (w, h) != (intr["width"], intr["height"]) and sizes_reported < 3:
            sizes_reported += 1
            rot = (h, w) == (intr["width"], intr["height"])
            rep.error(
                "E_INTRINSICS_IMAGE",
                f"{found.name} is {w}x{h} but intrinsics say {intr['width']}x{intr['height']}"
                + (" (rotated 90 deg: rotate intrinsics AND pose together, or keep the sensor orientation)" if rot else ""),
                "rgb/",
            )
    for f in sorted(rgb.iterdir()):
        if f.name not in expected and not f.name.startswith("."):
            rep.warn("W_ORPHAN_FILE", f"{f.name} not referenced by poses.csv", "rgb/")


def _check_intrinsics_frames(session_dir: Path, intr: dict | None, frames, rep: Report) -> None:
    p = session_dir / "intrinsics_frames.csv"
    if not intr or not intr.get("varies_per_frame"):
        return
    if not p.is_file():
        rep.error("E_INTRINSICS_FRAMES", "varies_per_frame=true requires intrinsics_frames.csv", "intrinsics_frames.csv")
        return
    header, rows = read_csv(p)
    if header != INTR_FRAMES_HEADER:
        rep.error("E_INTRINSICS_FRAMES", f"header {','.join(header)!r} != {','.join(INTR_FRAMES_HEADER)!r}", "intrinsics_frames.csv")
        return
    ids = {fid for fid, _ in frames}
    for ln, row in enumerate(rows, start=2):
        try:
            fid = int(row[0])
            vals = [_to_float(c) for c in row[1:5]]
        except (ValueError, IndexError) as exc:
            rep.error("E_INTRINSICS_FRAMES", f"line {ln}: {exc}", "intrinsics_frames.csv")
            return
        if fid not in ids:
            rep.error("E_INTRINSICS_FRAMES", f"line {ln}: frame_id {fid} not in poses.csv", "intrinsics_frames.csv")
            return
        if min(vals) <= 0:
            rep.error("E_INTRINSICS_FRAMES", f"line {ln}: non-positive value", "intrinsics_frames.csv")
            return


def _check_depth(session_dir: Path, meta: dict, frames, rep: Report) -> None:
    cap = meta["capture"]
    ddir = session_dir / "depth"
    present = ddir.is_dir() and any(ddir.iterdir())
    if not cap.get("has_depth"):
        if present:
            rep.warn("W_UNDECLARED_MODALITY", "depth/ present but capture.has_depth is not true", "depth/")
        return
    if not present:
        rep.error("E_DEPTH", "capture.has_depth=true but depth/ is missing or empty", "depth/")
        return
    ids = {fid for fid, _ in frames}
    dw, dh = cap["depth"]["width"], cap["depth"]["height"]
    for f in sorted(ddir.iterdir()):
        m = re.fullmatch(r"([0-9]{6})\.png", f.name)
        if not m or int(m.group(1)) not in ids:
            rep.error("E_DEPTH", f"{f.name}: not {{frame_id:06d}}.png of a frame in poses.csv", "depth/")
            return
        try:
            w, h, fmt, bits = image_size(f)
        except (ValueError, OSError, struct.error) as exc:
            rep.error("E_DEPTH", f"{f.name}: {exc}", "depth/")
            return
        if fmt != "png" or bits != 16 or (w, h) != (dw, dh):
            rep.error("E_DEPTH", f"{f.name}: expected 16-bit PNG {dw}x{dh}, got {fmt} {bits}-bit {w}x{h}", "depth/")
            return


def _check_imu(session_dir: Path, meta: dict, frames, rep: Report) -> None:
    p = session_dir / "imu.csv"
    if not meta["capture"].get("has_imu"):
        if p.exists():
            rep.warn("W_UNDECLARED_MODALITY", "imu.csv present but capture.has_imu is not true", "imu.csv")
        return
    if not p.is_file():
        rep.error("E_IMU", "capture.has_imu=true but imu.csv is missing", "imu.csv")
        return
    header, rows = read_csv(p)
    if header != IMU_HEADER:
        rep.error("E_IMU", f"header {','.join(header)!r} != {','.join(IMU_HEADER)!r}", "imu.csv")
        return
    if not rows:
        rep.error("E_IMU", "no samples", "imu.csv")
        return
    prev = -math.inf
    ts = []
    for ln, row in enumerate(rows, start=2):
        try:
            vals = [_to_float(c) for c in row]
        except ValueError as exc:
            rep.error("E_IMU", f"line {ln}: {exc}", "imu.csv")
            return
        if len(vals) != len(IMU_HEADER) or vals[0] < prev:
            rep.error("E_IMU", f"line {ln}: wrong column count or decreasing t_device", "imu.csv")
            return
        prev = vals[0]
        ts.append(vals[0])
    if frames and (ts[-1] < frames[0][1] - 60 or ts[0] > frames[-1][1] + 60):
        rep.warn("W_IMU_TIME", "imu.csv does not overlap the frame time range (different clock?)", "imu.csv")


def _check_gps(session_dir: Path, meta: dict, window, rep: Report) -> None:
    gps = meta.get("gps") or {"source": "none"}
    src = gps["source"]
    p = session_dir / "gps.csv"
    region = REGIONS.get(meta["region_id"])

    if region is not None and "location" in region.get("requires", []) and src not in GPS_CSV_SOURCES | {"manual_start_point"}:
        rep.error("E_GPS_MISSING", f"region {meta['region_id']} has no fixed place: gps.csv or gps.start_point is required", "meta.json")

    def check_position(lat: float, lon: float, where: str) -> bool:
        if region is None or region.get("center") is None:
            return True
        d = haversine_km(lat, lon, region["center"]["lat"], region["center"]["lon"])
        if d > region["error_km"]:
            rep.error(
                "E_GPS_REGION",
                f"{where}: ({lat}, {lon}) is {d:.0f} km from {region['id']} (limit {region['error_km']} km); "
                f"lat/lon swapped or wrong sign?",
                "gps.csv" if where.startswith("line") else "meta.json",
            )
            return False
        if d > region["radius_km"]:
            rep.warn("W_GPS_REGION", f"{where}: {d:.0f} km from {region['id']} centre", "gps.csv")
        return True

    if src == "manual_start_point":
        sp = gps["start_point"]
        check_position(sp["lat"], sp["lon"], "gps.start_point")
    if src not in GPS_CSV_SOURCES:
        if p.exists():
            rep.warn("W_UNDECLARED_MODALITY", f"gps.csv present but gps.source={src!r}", "gps.csv")
        return
    if not p.is_file():
        rep.error("E_GPS_MISSING", f"gps.source={src!r} requires gps.csv", "gps.csv")
        return
    header, rows = read_csv(p)
    if header != GPS_HEADER:
        rep.error("E_GPS_HEADER", f"header {','.join(header)!r} != {','.join(GPS_HEADER)!r}", "gps.csv")
        return
    if not rows:
        rep.error("E_GPS_VALUE", "no fixes", "gps.csv")
        return
    times = []
    for ln, row in enumerate(rows, start=2):
        if len(row) != len(GPS_HEADER):
            rep.error("E_GPS_VALUE", f"line {ln}: {len(row)} columns", "gps.csv")
            return
        vals = {}
        for col, cell in zip(GPS_HEADER, row):
            cell = cell.strip()
            if cell == "":
                if col not in GPS_NULLABLE:
                    rep.error("E_GPS_VALUE", f"line {ln}: {col} is empty", "gps.csv")
                    return
                continue
            try:
                vals[col] = _to_float(cell)
            except ValueError:
                rep.error("E_GPS_VALUE", f"line {ln}: {col}={cell!r} is not a number", "gps.csv")
                return
        if not (-90 <= vals["lat"] <= 90 and -180 <= vals["lon"] <= 180):
            rep.error("E_GPS_VALUE", f"line {ln}: lat/lon out of range", "gps.csv")
            return
        if vals["t_utc"] < 1e9:
            rep.error("E_GPS_VALUE", f"line {ln}: t_utc {vals['t_utc']} is not Unix epoch seconds", "gps.csv")
            return
        if not check_position(vals["lat"], vals["lon"], f"line {ln}"):
            return
        times.append(vals["t_utc"])
    if window:
        start, end = window
        if not any(start - 300 <= t <= end + 300 for t in times):
            rep.warn("W_GPS_TIME", "no GPS fix within 5 min of the session window", "gps.csv")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def strip_region_prefixes(slug: str) -> str:
    """Remove every leading region id from a free area slug (zz-misc-se-malmo-hamn -> hamn); '' if nothing is left."""
    while (hit := region_prefix(slug)) is not None:
        slug = slug[len(hit) + 1 :]
    return slug


def _check_raw(session_dir: Path, meta: dict, rep: Report, check_hash: bool = True) -> dict[str, dict] | None:
    """raw/ against raw/raw_manifest.json (HD-12). Returns {name: entry} of a schema-valid manifest, else None.

    Originals may be absent (export copy, or purged on the Mac); originals still in raw/ must be listed,
    not marked purged, and match the recorded size and SHA-256.
    """
    raw = session_dir / "raw"
    label = f"raw/{RAW_MANIFEST_NAME}"
    mp = raw / RAW_MANIFEST_NAME
    on_disk = (
        sorted(p for p in raw.iterdir() if p.is_file() and p.name != RAW_MANIFEST_NAME and not p.name.startswith("."))
        if raw.is_dir()
        else []
    )
    if not mp.is_file():
        if (_version(meta) or (1, 0, 0)) >= V1_2 and (
            raw.is_dir() or "video" in meta["capture"] or meta["capture"].get("pose_source") == "arkit"
        ):
            rep.error(
                "E_RAW_MANIFEST",
                f"{label} is required from schema 1.2 (also when raw/ is missing: NeRFCapture zip sessions always keep their originals) "
                f"(name, role, bytes, sha256, present, metadata; HD-12)",
                label,
            )
        return None
    try:
        man = json.loads(mp.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        rep.error("E_RAW_MANIFEST", f"not valid JSON ({exc})", label)
        return None
    errs = sorted(_RAW_VALIDATOR.iter_errors(man), key=lambda e: list(map(str, e.absolute_path)))
    for err in errs:
        loc = "/".join(str(x) for x in err.absolute_path) or "(root)"
        rep.error("E_RAW_MANIFEST", f"{loc}: {err.message}", label)
    if errs:
        return None
    if man["session_id"] != meta["session_id"]:
        rep.error("E_RAW_MANIFEST", f"session_id {man['session_id']!r} != meta.session_id {meta['session_id']!r}", label)
    entries: dict[str, dict] = {}
    for e in man["files"]:
        if e["name"] in entries:
            rep.error("E_RAW_MANIFEST", f"{e['name']} is listed twice", label)
        entries[e["name"]] = e
    for p in on_disk:
        e = entries.get(p.name)
        where = f"raw/{p.name}"
        if e is None:
            rep.error("E_RAW_MANIFEST", f"{where} is in raw/ but not in {RAW_MANIFEST_NAME} (it could leave without a record)", label)
            continue
        if not e["present"]:
            rep.error("E_RAW_MANIFEST", f"{where} is marked purged ({e.get('purged_utc')}) but is still in raw/", label)
        size = p.stat().st_size
        if size != e["bytes"]:
            rep.error("E_RAW_HASH", f"{where} has {size} bytes, manifest says {e['bytes']}", where)
        elif check_hash and _sha256(p) != e["sha256"]:
            rep.error("E_RAW_HASH", f"{where} SHA-256 differs from the manifest (file replaced or corrupted?)", where)
    return entries


def _check_privacy(session_dir: Path, meta: dict, frames, rep: Report) -> None:
    """From 1.2: frames are blurred before they are written (HD-12, T-002 CR-3) and the blur is recorded."""
    if (_version(meta) or (1, 0, 0)) < V1_2:
        return
    pv = meta.get("privacy") or {}
    if pv.get("faces_blurred") is not True or pv.get("plates_blurred") is not True:
        rep.error(
            "E_PRIVACY_BLUR",
            "from schema 1.2 meta.privacy.faces_blurred and plates_blurred must be true (blur before writing, HD-12)",
            "meta.json",
        )
    p = session_dir / BLUR_REPORT_PATH
    if not p.is_file():
        rep.error("E_PRIVACY_BLUR", f"{BLUR_REPORT_PATH} is required from schema 1.2", BLUR_REPORT_PATH)
        return
    try:
        br = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        rep.error("E_PRIVACY_BLUR", f"not valid JSON ({exc})", BLUR_REPORT_PATH)
        return
    errs = list(_BLUR_VALIDATOR.iter_errors(br))
    for err in errs:
        loc = "/".join(str(x) for x in err.absolute_path) or "(root)"
        rep.error("E_PRIVACY_BLUR", f"{loc}: {err.message}", BLUR_REPORT_PATH)
    if errs:
        return
    n = meta["capture"]["rgb"]["count"]
    for i, mdl in enumerate(br["backend"]["models"]):
        if set(mdl["sha256"]) == {"0"}:
            rep.error("E_PRIVACY_BLUR", f"backend.models/{i} ({(mdl.get('file') or mdl.get('name') or mdl.get('kind'))!r}): sha256 is all zeros (placeholder, not a real file hash)", BLUR_REPORT_PATH)
    actual = len(frames)
    if br["frames_total"] != actual:
        rep.error("E_PRIVACY_BLUR", f"frames_total={br['frames_total']} but the session has {actual} frames (capture.rgb.count={n})", BLUR_REPORT_PATH)
    if br["frames_processed"] != n:
        rep.error("E_PRIVACY_BLUR", f"frames_processed={br['frames_processed']} but capture.rgb.count={n}", BLUR_REPORT_PATH)
    covered = {r["frame_id"] for r in br["per_frame"]}
    missing = [fid for fid, _ in frames if fid not in covered]
    if missing:
        rep.error("E_PRIVACY_BLUR", f"{len(missing)} frame(s) not in per_frame, e.g. frame {missing[0]}", BLUR_REPORT_PATH)


def _check_derived_sfm(session_dir: Path, frame_ids: set[int], rep: Report) -> None:
    droot = session_dir / "derived"
    if not droot.is_dir():
        return
    for d in sorted(droot.iterdir()):
        if not (d.is_dir() and d.name.startswith("sfm_")):
            continue
        label = f"derived/{d.name}"
        if not SFM_DIR_RE.match(d.name):
            rep.error("E_DERIVED_SFM", f"{label}: name must be sfm_{{tool}}_{{tool_version}}", label)
            continue
        mp = d / "sfm_meta.json"

        def count(v) -> bool:
            return isinstance(v, int) and not isinstance(v, bool) and v >= 0

        try:
            sm = json.loads(mp.read_text(encoding="utf-8"))
            wf = sm["world_frame"]
            ok = (
                isinstance(sm["tool"], str)
                and isinstance(sm["tool_version"], str)
                and isinstance(wf["gravity_aligned"], bool)
                and wf["scale"] in ("metric", "arbitrary")
                and count(sm["frames_input"])
                and count(sm["frames_registered"])
            )
            parse_utc(sm["created_utc"])
        except (OSError, ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            rep.error(
                "E_DERIVED_SFM",
                f"{label}/sfm_meta.json missing or lacks tool, tool_version, created_utc, "
                f"frames_input, frames_registered (integers >= 0), world_frame{{gravity_aligned, scale}}",
                label,
            )
        sub = Report(rep.path)
        frames = _check_poses(session_dir, None, sub, csv_path=d / "poses.csv")
        for i in sub.errors:
            rep.error("E_DERIVED_SFM", f"{i.message} [{i.code}]", i.file)
        unknown = [fid for fid, _ in frames if fid not in frame_ids]
        if unknown:
            rep.error("E_DERIVED_SFM", f"{label}/poses.csv: frame_id {unknown[0]} is not a frame of this session", label)
        if ok:  # QA T-001 F-2: counts must agree with the files
            n_in, n_reg = sm["frames_input"], sm["frames_registered"]
            if frames and not sub.errors and n_reg != len(frames):
                rep.error("E_DERIVED_SFM", f"{label}/sfm_meta.json: frames_registered={n_reg} but poses.csv has {len(frames)} rows", label)
            if n_reg > n_in:
                rep.error("E_DERIVED_SFM", f"{label}/sfm_meta.json: frames_registered={n_reg} > frames_input={n_in}", label)
            if frame_ids and n_in > len(frame_ids):
                rep.error("E_DERIVED_SFM", f"{label}/sfm_meta.json: frames_input={n_in} > {len(frame_ids)} frames in this session", label)


def _check_unknown_entries(session_dir: Path, rep: Report) -> None:
    for e in sorted(session_dir.iterdir()):
        key = e.name + ("/" if e.is_dir() else "")
        if key not in KNOWN_ENTRIES and not e.name.startswith("."):
            rep.warn("W_UNKNOWN_ENTRY", f"{key} is not part of the session layout", key)


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------


def validate_session(session_dir: str | Path, *, check_parent: bool = True, check_raw_hash: bool = True) -> Report:
    """Validate one session folder. ``check_parent`` enforces sessions/{region_id}/.

    ``check_raw_hash=False`` compares only the size of originals still in raw/ with raw_manifest.json
    (SHA-256 of a long video takes seconds; use it for quick sweeps of the whole store).
    """
    session_dir = Path(session_dir)
    rep = Report(str(session_dir))
    if not session_dir.is_dir():
        rep.error("E_NOT_DIR", f"{session_dir} is not a directory")
        return rep

    meta_path = session_dir / "meta.json"
    if not meta_path.is_file():
        rep.error("E_MISSING_FILE", "meta.json is required", "meta.json")
        return rep
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        rep.error("E_JSON", str(exc), "meta.json")
        return rep
    if not isinstance(meta, dict):
        rep.error("E_SCHEMA_TYPE", "meta.json must be a JSON object", "meta.json")
        return rep
    if not _check_version(meta, rep):
        return rep

    meta_ok = _check_meta_schema(meta, rep) and _check_version_rules(meta, rep)
    window = cmap = None
    if meta_ok:
        window = _check_times(meta, rep)
        _check_layout(session_dir, meta, rep, check_parent)
        _check_semantics(meta, rep)
        cmap = _check_clock(meta, window, rep)

    ps = effective_pose_source(meta) if meta_ok else None
    device_poses = ps in DEVICE_POSE_SOURCES or (ps is None and (session_dir / "poses.csv").exists())
    intr = _check_intrinsics(session_dir, rep, required=device_poses)
    if device_poses:
        frames = _check_poses(session_dir, meta if meta_ok else None, rep)
        if (session_dir / "frames.csv").exists():
            rep.error("E_POSE_SOURCE", "frames.csv is only for pose-less sessions; poses.csv is the frame index", "frames.csv")
    else:
        if (session_dir / "poses.csv").exists():
            rep.error("E_POSE_SOURCE", f"pose_source {ps}: no root poses.csv allowed (SfM poses go to derived/sfm_{{tool}}_{{version}}/)", "poses.csv")
        frames = _check_frames_csv(session_dir, rep)
    if frames:
        _check_images(session_dir, frames, meta if meta_ok else None, intr, rep)
        _check_intrinsics_frames(session_dir, intr, frames, rep)
        if meta_ok:
            _check_frames_vs_meta(frames, meta, window, cmap, rep, "poses.csv" if device_poses else "frames.csv")
    if meta_ok:
        manifest = _check_raw(session_dir, meta, rep, check_hash=check_raw_hash)
        _check_video(session_dir, meta, frames, window, cmap, rep, manifest)
        _check_privacy(session_dir, meta, frames, rep)
        _check_depth(session_dir, meta, frames, rep)
        _check_imu(session_dir, meta, frames, rep)
        _check_gps(session_dir, meta, window, rep)
    _check_derived_sfm(session_dir, {fid for fid, _ in frames}, rep)
    _check_unknown_entries(session_dir, rep)
    return rep


def find_sessions(root: str | Path) -> list[Path]:
    """All session folders (containing meta.json) under a sessions/ root, skipping _inbox."""
    root = Path(root)
    out = []
    for meta in sorted(root.rglob("meta.json")):
        d = meta.parent
        if "_inbox" in d.relative_to(root).parts or "derived" in d.relative_to(root).parts or "raw" in d.relative_to(root).parts:
            continue
        out.append(d)
    return out


def _print_report(rep: Report, quiet: bool) -> None:
    status = "OK  " if rep.ok else "FAIL"
    print(f"{status} {rep.path}  ({len(rep.errors)} error(s), {len(rep.warnings)} warning(s))")
    for i in rep.errors:
        print(f"  error   {i}")
    if not quiet:
        for i in rep.warnings:
            print(f"  warning {i}")


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=f"Validate PATCHWORK session folders (contract {CONTRACT_VERSION}).")
    ap.add_argument("paths", nargs="*", help="session folder(s)")
    ap.add_argument("--recursive", metavar="ROOT", help="validate every session under ROOT (e.g. PATCHWORK_data/sessions)")
    ap.add_argument("--json", action="store_true", help="print a JSON report")
    ap.add_argument("--no-parent-check", action="store_true", help="do not require the parent folder to be the region id")
    ap.add_argument("--quiet", action="store_true", help="hide warnings")
    ap.add_argument("--no-raw-hash", action="store_true", help="check only the size of originals in raw/ against raw_manifest.json, not SHA-256")
    ap.add_argument("--list-codes", action="store_true", help="print error/warning codes and exit")
    args = ap.parse_args(list(argv) if argv is not None else None)

    if args.list_codes:
        for k, v in ERROR_CODES.items():
            print(f"{k:24s} {v}")
        return 0
    targets = [Path(p) for p in args.paths]
    if args.recursive:
        targets += find_sessions(args.recursive)
    if not targets:
        ap.print_usage(sys.stderr)
        print("error: give at least one session folder or --recursive ROOT", file=sys.stderr)
        return 2

    reports = [validate_session(t, check_parent=not args.no_parent_check, check_raw_hash=not args.no_raw_hash) for t in targets]
    if args.json:
        print(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False))
    else:
        for r in reports:
            _print_report(r, args.quiet)
        n_bad = sum(not r.ok for r in reports)
        print(f"\n{len(reports) - n_bad}/{len(reports)} session(s) valid")
    return 0 if all(r.ok for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
