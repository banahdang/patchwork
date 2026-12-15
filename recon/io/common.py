"""Shared helpers for the inbox converter (T-002).

Nothing here knows about a particular capture app. Contract code is imported
from ``contracts/`` (never re-implemented): pose conventions, validator,
regions, memo parser.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:  # `python -m recon...` from the repo root already has it
    sys.path.insert(0, str(REPO))

from contracts import conventions as cv  # noqa: E402  (single source of pose conventions)
from contracts import inbox as cinbox  # noqa: E402
from contracts.validate import (  # noqa: E402
    CONTRACT_VERSION,
    REGIONS,
    Report,
    parse_utc,
    validate_session,
)

from recon import __version__  # noqa: E402

CONVERTER_NAME = "recon.io.ingest"
CONVERTER_VERSION = __version__
SCHEMA_VERSION = "1.2.0"  # contract version written by this converter
GPS_MARGIN_S = 300.0  # ADR 0001 3.6: gps.csv keeps fixes within session +/- 5 min

__all__ = [
    "cv",
    "cinbox",
    "CONTRACT_VERSION",
    "REGIONS",
    "Report",
    "parse_utc",
    "validate_session",
    "CONVERTER_NAME",
    "CONVERTER_VERSION",
    "SCHEMA_VERSION",
]


# --------------------------------------------------------------------------
# Findings: errors stop a memo line; risks stop it unless --accept-warnings
# --------------------------------------------------------------------------

#: Converter-level risk codes (stop by default, --accept-warnings to proceed).
RISK_CODES = {
    "R_MEMO_START": "memo start=HH:MM differs from the computed local start time (wrong time zone or wrong file?)",
    "R_INBOX_DATE": "local date of the session differs from the _inbox folder date",
    "R_TZ_REGION": "memo tz= differs from the time zone of the pilot region in contracts/regions.json",
    "R_TZ_OFFSET": "UTC offset written by the phone differs from the session time zone at that instant",
    "R_VIDEO_TIME_DISAGREE": "the two video creation times (QuickTime mvhd, Apple creationdate) disagree by > 2 s",
    "R_GPS_NO_FIX": "no GPX fix within 5 min of the session window (time zone / clock error, or tracker off)",
    "R_NO_GPX": "no GPX day track in the _inbox folder; the session has no positions",
    "R_CLOCK_FIT": "zip entry times fit the ARKit clock poorly (rms > 1.5 s): archive re-zipped or clock jump?",
    "R_FRAMES_FEW": "very few frames (< 10)",
    "R_DROPPED_FRAMES": "frames in the manifest without an image were dropped",
    "R_VALIDATOR_WARNING": "contracts/validate.py produced a warning",
    "R_DEVICE_MISMATCH": "the video's device model differs from the _inbox device token",
    "R_TZ_LOCATION": "the session time zone has a different UTC offset than the nearest tz-database zone to the GPS position",
    "R_AREA_FAR": "the median GPX position is farther from the memo area= (recon/io/areas.json) than its radius: GPX clock shifted, wrong area= or wrong day GPX",
    "R_GPX_CLOCK_SUSPECT": "the GPX track does not cover the video (or looks shifted by whole hours): positions of this session would be wrong",
    "R_ROTATION_CONTENT": "the picture content looks upside down although the rotation metadata checks out: frames would be stored upside down",
}

#: Risks that --accept-warnings does NOT release: each needs its own option (a silent wrong position / upside-down frames
#: cannot be fixed afterwards and corrupt place keys, ground-truth selection and the evaluation).
HARD_RISKS = {
    "R_AREA_FAR": "--allow-area-far",
    "R_GPX_CLOCK_SUSPECT": "--allow-gpx-clock-suspect",
    "R_ROTATION_CONTENT": "--allow-upside-down",
}


def risk_released(code: str, accept_warnings: bool, allow: frozenset | set = frozenset()) -> bool:
    """True when a risk finding does not stop the memo line: hard risks only with their own option, the others with --accept-warnings."""
    if code in HARD_RISKS:
        return code in allow
    return bool(accept_warnings)

#: Validator warnings that are not risky (all others are treated as risks).
BENIGN_VALIDATOR_WARNINGS = {"W_APP_VERSION"}


@dataclass
class Finding:
    level: str  # "error" | "risk" | "info"
    code: str
    message: str

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


@dataclass
class Findings:
    items: list[Finding] = field(default_factory=list)

    def error(self, code: str, message: str) -> None:
        self.items.append(Finding("error", code, message))

    def risk(self, code: str, message: str) -> None:
        assert code in RISK_CODES, code
        self.items.append(Finding("risk", code, message))

    def info(self, code: str, message: str) -> None:
        self.items.append(Finding("info", code, message))

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.items if f.level == "error"]

    @property
    def risks(self) -> list[Finding]:
        return [f for f in self.items if f.level == "risk"]

    def to_list(self) -> list[dict]:
        return [{"level": f.level, "code": f.code, "message": f.message} for f in self.items]


class ConversionError(Exception):
    """A memo line cannot be converted. ``code`` is a stable identifier."""

    def __init__(self, code: str, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# Small utilities
# --------------------------------------------------------------------------


def sha256_file(path: str | Path, bufsize: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def utc_iso(epoch: float, ms: bool = True) -> str:
    """Unix epoch seconds -> 'YYYY-MM-DDTHH:MM:SS.fffZ' (contract UTC format)."""
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return dt.isoformat(timespec="milliseconds" if ms else "seconds").replace("+00:00", "Z")


def now_utc_iso() -> str:
    return utc_iso(datetime.now(timezone.utc).timestamp(), ms=False)


def write_json(path: str | Path, obj: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fmt_num(v: float, nd: int = 9) -> str:
    """Fixed-point text without exponent, trailing zeros or '-0' (same style as contract examples)."""
    if not math.isfinite(v):
        raise ValueError(f"non-finite value {v}")
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise ConversionError(
            "E_TOOL_MISSING",
            f"'{name}' not found on PATH. On a Mac: `brew install ffmpeg` (provides ffmpeg and ffprobe). See recon/README.md.",
        )
    return path


def run(cmd: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ConversionError("E_TOOL_TIMEOUT", f"{Path(cmd[0]).name} did not finish within {timeout:.0f} s") from exc


def tool_version(name: str) -> str:
    """'ffmpeg 6.1.1' style version string (first line of `name -version`)."""
    exe = require_tool(name)
    out = run([exe, "-version"], timeout=30).stdout.decode("utf-8", "replace").splitlines()
    first = out[0] if out else name
    parts = first.split()
    ver = parts[2] if len(parts) > 2 and parts[1] == "version" else "unknown"
    ver = ver.split("-")[0] if ver[:1].isdigit() else ver
    return f"{name} {ver}"[:80]


MIN_FFMPEG = (4, 4)  # oldest supported ffmpeg/ffprobe (Ubuntu 22.04 apt); README "ffmpeg 최소 버전"


def parse_ffmpeg_version(text: str) -> tuple[int, int] | None:
    """(major, minor) from the first line of `ffmpeg -version` ('ffmpeg version 4.4.2-0ubuntu0.22.04.1', '6.1.1-3ubuntu5',
    'n7.0', 'N-113000-gabc' or 'git-2024-...'). None for git/nightly builds without a release number (treated as new)."""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    m = re.search(r"version\s+[nN]?(\d+)\.(\d+)", first)
    return (int(m.group(1)), int(m.group(2))) if m else None


@lru_cache(maxsize=8)
def ffmpeg_version(name: str = "ffmpeg") -> tuple[int, int] | None:
    """Detected (major, minor) of the ffmpeg/ffprobe on PATH; None = unknown/nightly (callers assume a recent build)."""
    exe = require_tool(name)
    out = run([exe, "-version"], timeout=30).stdout.decode("utf-8", "replace")
    return parse_ffmpeg_version(out)


def ffmpeg_at_least(major: int, minor: int = 0, name: str = "ffmpeg") -> bool:
    v = ffmpeg_version(name)
    return True if v is None else v >= (major, minor)


def check_ffmpeg_supported(name: str = "ffmpeg") -> None:
    v = ffmpeg_version(name)
    if v is not None and v < MIN_FFMPEG:
        raise ConversionError("E_TOOL_OLD", f"{name} {v[0]}.{v[1]} is older than the supported minimum {MIN_FFMPEG[0]}.{MIN_FFMPEG[1]}. Upgrade ffmpeg.")


def region_timezone(region_id: str) -> str | None:
    return (REGIONS.get(region_id) or {}).get("timezone")


def local_tz_offset_s(epoch: float, tz: str) -> float:
    from zoneinfo import ZoneInfo

    off = datetime.fromtimestamp(epoch, tz=ZoneInfo(tz)).utcoffset()
    return off.total_seconds() if off is not None else 0.0


_ZONES: list[tuple[float, float, str]] | None = None


def _parse_coord(c: str) -> tuple[float, float]:
    import re

    m = re.match(r"^([+-])(\d{2})(\d{2})(\d{2})?([+-])(\d{3})(\d{2})(\d{2})?$", c)
    if not m:
        raise ValueError(c)
    s1, d1, m1, x1, s2, d2, m2, x2 = m.groups()
    lat = (int(d1) + int(m1) / 60 + int(x1 or 0) / 3600) * (1 if s1 == "+" else -1)
    lon = (int(d2) + int(m2) / 60 + int(x2 or 0) / 3600) * (1 if s2 == "+" else -1)
    return lat, lon


def zone_coordinates() -> list[tuple[float, float, str]]:
    """Representative coordinates of IANA zones from zone1970.tab / zone.tab (system zoneinfo or tzdata package)."""
    global _ZONES
    if _ZONES is not None:
        return _ZONES
    files = [Path("/usr/share/zoneinfo/zone1970.tab"), Path("/usr/share/zoneinfo/zone.tab"), Path("/var/db/timezone/zoneinfo/zone.tab")]
    try:
        import importlib.resources as ir

        import tzdata  # noqa: F401

        files += [Path(str(ir.files("tzdata").joinpath(f"zoneinfo/{n}"))) for n in ("zone1970.tab", "zone.tab")]
    except Exception:  # noqa: BLE001 - optional source
        pass
    zones: dict[str, tuple[float, float]] = {}
    for f in files:
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("#") or not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) >= 3:
                try:
                    zones.setdefault(parts[2], _parse_coord(parts[1]))
                except ValueError:
                    continue
    _ZONES = [(la, lo, z) for z, (la, lo) in zones.items()]
    return _ZONES


def tz_location_mismatch(lat: float, lon: float, epoch: float, tz: str, max_km: float = 600.0) -> dict | None:
    """If the zone nearest to (lat, lon) has a different UTC offset than ``tz`` at ``epoch``, describe it."""
    zones = zone_coordinates()
    if not zones:
        return None
    from contracts.validate import haversine_km

    d, z = min((haversine_km(lat, lon, la, lo), z) for la, lo, z in zones)
    if d > max_km:
        return None
    try:
        want, given = local_tz_offset_s(epoch, z), local_tz_offset_s(epoch, tz)
    except Exception:  # noqa: BLE001 - unknown zone on this machine
        return None
    if abs(want - given) < 1:
        return None
    return {"nearest_zone": z, "distance_km": round(d), "offset_nearest_h": want / 3600, "offset_given_h": given / 3600}
