#!/usr/bin/env python3
"""Checker for _inbox day folders and their one-line memos (contracts/inbox.md).

The phone owner never names session folders (HUB decision HD-07). They copy the
day's original files into ``_inbox/{YYYYMMDD}_{device}/`` and write one memo
line per capture in ``memo.txt``. The converter (T-002) turns each memo line
into a session folder and assigns the UTC date, seq and session_id.

Usage::

    python contracts/inbox.py _inbox/20261207_iph13mini [...]
    python contracts/inbox.py --all PATCHWORK_data/sessions/_inbox

Library::

    from contracts.inbox import parse_memo_line, validate_inbox_day
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from contracts.validate import META_SCHEMA, REGIONS, Report, _tz_known, region_prefix, strip_region_prefixes
except ImportError:  # run as a script: python contracts/inbox.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from contracts.validate import META_SCHEMA, REGIONS, Report, _tz_known, region_prefix, strip_region_prefixes

DAY_DIR_RE = re.compile(r"^(?P<date>[0-9]{8})_(?P<device>[a-z0-9][a-z0-9-]{1,23})$")
KNOWN_DEVICES = {"iph13mini": "ios", "s23": "android"}
CAPTURE_SUFFIXES = {".zip", ".mov", ".mp4", ".m4v"}
MEMO_NAME = "memo.txt"

_props = META_SCHEMA["properties"]
_cap = _props["capture"]["properties"]
REQUIRED_KEYS = ("file", "scene", "method", "env", "region", "who")
OPTIONAL_KEYS = ("len", "area", "tz", "stab", "app", "start", "note")
IGNORED_KEYS = ("seq", "date", "session", "device")  # assigned by the converter / taken from the folder name
VALUE_RULES = {
    "scene": set(_props["scene_code"]["enum"]),
    "method": set(_props["method_code"]["enum"]),
    "env": set(_props["environment"]["enum"]),
    "region": set(REGIONS),
    "len": {str(v) for v in _cap["target_duration_s"]["enum"]},
    "stab": set(_cap["stabilization"]["enum"]),
}
PATTERNS = {
    "who": re.compile(_props["contributor"]["properties"]["pseudonym_id"]["pattern"]),
    "area": re.compile(r"^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$"),  # ASCII; lower-cased by the converter
    "file": re.compile(r"^[^/\\\s]+$"),
    "app": re.compile(r"^[A-Za-z0-9._-]{1,40}$"),
    "start": re.compile(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$"),
}
AREA_ID_RE = re.compile(_props["area_id"]["pattern"])


def parse_memo_line(line: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Parse one memo line into {key: value}. Returns (fields, [(code, message)]).

    Format: space-separated key=value tokens; values have no spaces; note=
    takes the rest of the line and must come last.
    """
    issues: list[tuple[str, str]] = []
    fields: dict[str, str] = {}
    text = line.strip()
    note_at = re.search(r"(^|\s)note=", text)
    if note_at:
        fields["note"] = text[note_at.end():].strip()
        text = text[: note_at.start()].strip()
    for tok in text.split():
        if "=" not in tok:
            issues.append(("E_INBOX_MEMO", f"token {tok!r} is not key=value"))
            continue
        k, v = tok.split("=", 1)
        k = k.lower()
        if k in fields:
            issues.append(("E_INBOX_MEMO", f"key {k!r} given twice"))
            continue
        fields[k] = v
    for k in list(fields):
        if k in IGNORED_KEYS:
            issues.append(("W_INBOX_IGNORED_KEY", f"{k}={fields.pop(k)} ignored: the converter assigns it"))
        elif k not in REQUIRED_KEYS + OPTIONAL_KEYS:
            issues.append(("E_INBOX_MEMO", f"unknown key {k!r}"))
    for k in REQUIRED_KEYS:
        if not fields.get(k):
            issues.append(("E_INBOX_MEMO", f"{k}= is required"))
    for k, allowed in VALUE_RULES.items():
        if k in fields and fields[k] not in allowed:
            issues.append(("E_INBOX_MEMO", f"{k}={fields[k]} not in {sorted(allowed)}"))
    for k, rx in PATTERNS.items():
        if fields.get(k) and not rx.match(fields[k]):
            issues.append(("E_INBOX_MEMO", f"{k}={fields[k]!r} has the wrong format"))
    region = fields.get("region")
    if region in REGIONS:
        if REGIONS[region].get("timezone") is None and not fields.get("tz"):
            issues.append(("E_INBOX_MEMO", f"region={region} needs tz=<IANA zone> (e.g. tz=Europe/Stockholm)"))
        if "area_id" in REGIONS[region].get("requires", []) and not fields.get("area"):
            issues.append(("E_INBOX_MEMO", f"region={region} needs area=<free slug> (e.g. area=lund)"))
        if fields.get("area") and PATTERNS["area"].match(fields["area"]) and not AREA_ID_RE.match(f"{region}-{fields['area'].lower()}"):
            issues.append(("E_INBOX_MEMO", f"area_id {region}-{fields['area'].lower()} is not valid"))
    area = fields.get("area")
    hit = region_prefix(area) if area else None
    if hit:  # T-007 CR-T007-8: every region, error (a warning would pass unnoticed)
        place = strip_region_prefixes(area).lower()
        fix = f"area={place} - the converter adds the region ({region or hit}-{place})" if place else "area=<place> (e.g. area=lund)"
        issues.append((
            "E_INBOX_MEMO",
            f"area={area} starts with the region id {hit!r}. 장소 이름만 쓰세요 (write the place name only): {fix}",
        ))
    if fields.get("tz") and not _tz_known(fields["tz"]):
        issues.append(("E_INBOX_MEMO", f"tz={fields['tz']} is not an IANA time zone"))
    return fields, issues


def memo_to_meta_hints(fields: dict[str, str], device: str) -> dict:
    """The meta.json values a memo line determines (the converter adds the rest)."""
    hints: dict = {
        "region_id": fields["region"],
        "scene_code": fields["scene"],
        "method_code": fields["method"],
        "environment": fields["env"],
        "contributor": {"pseudonym_id": fields["who"]},
        "device": {"id": device},
        "raw_file": f"raw/{fields['file']}",
    }
    if "area" in fields:
        hints["area_id"] = f"{fields['region']}-{fields['area'].lower()}"
    if "tz" in fields:
        hints["time"] = {"timezone": fields["tz"]}
    capture: dict = {}
    if "len" in fields:
        capture["target_duration_s"] = int(fields["len"])
    if "stab" in fields:
        capture["stabilization"] = fields["stab"]
    if capture:
        hints["capture"] = capture
    if fields.get("note"):
        hints["notes"] = fields["note"]
    return hints


def validate_inbox_day(day_dir: str | Path) -> Report:
    day_dir = Path(day_dir)
    rep = Report(str(day_dir))
    if not day_dir.is_dir():
        rep.error("E_INBOX_DIR", f"{day_dir} is not a directory")
        return rep
    m = DAY_DIR_RE.match(day_dir.name)
    device = None
    if not m:
        rep.error("E_INBOX_DIR", f"{day_dir.name!r} is not {{YYYYMMDD}}_{{device}} (e.g. 20261207_iph13mini)")
    else:
        device = m.group("device")
        try:
            datetime.strptime(m.group("date"), "%Y%m%d")
        except ValueError:
            rep.error("E_INBOX_DIR", f"{m.group('date')} is not a calendar date")
        if device not in KNOWN_DEVICES:
            rep.warn("W_INBOX_DEVICE", f"device token {device!r}; known: {', '.join(KNOWN_DEVICES)}")
    memo = day_dir / MEMO_NAME
    if not memo.is_file():
        rep.error("E_INBOX_MEMO", f"{MEMO_NAME} is required (one line per capture)", MEMO_NAME)
        return rep
    referenced: dict[str, int] = {}
    n_lines = 0
    for ln, line in enumerate(memo.read_text(encoding="utf-8-sig").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        n_lines += 1
        fields, issues = parse_memo_line(line)
        for code, msg in issues:
            (rep.warn if code.startswith("W_") else rep.error)(code, f"line {ln}: {msg}", MEMO_NAME)
        f = fields.get("file")
        if f:
            if f in referenced:
                rep.error("E_INBOX_FILE", f"line {ln}: {f} already used on line {referenced[f]}", MEMO_NAME)
            referenced.setdefault(f, ln)
            if not (day_dir / f).is_file():
                rep.error("E_INBOX_FILE", f"line {ln}: file {f} not found in the day folder", MEMO_NAME)
    if n_lines == 0:
        rep.error("E_INBOX_MEMO", "memo.txt has no capture lines", MEMO_NAME)
    for f in sorted(day_dir.iterdir()):
        if f.suffix.lower() in CAPTURE_SUFFIXES and f.name not in referenced:
            rep.warn("W_INBOX_UNREFERENCED", f"{f.name} has no memo line", f.name)
    if not any(f.suffix.lower() == ".gpx" for f in day_dir.iterdir()):
        rep.warn("W_INBOX_NO_GPX", "no *.gpx day track; positions will be missing")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check _inbox day folders (contracts/inbox.md).")
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--all", metavar="INBOX", help="check every day folder under INBOX")
    args = ap.parse_args(argv)
    targets = [Path(p) for p in args.paths]
    if args.all:
        targets += sorted(p for p in Path(args.all).iterdir() if p.is_dir())
    if not targets:
        ap.print_usage(sys.stderr)
        return 2
    bad = 0
    for t in targets:
        rep = validate_inbox_day(t)
        bad += not rep.ok
        print(f"{'OK  ' if rep.ok else 'FAIL'} {t}  ({len(rep.errors)} error(s), {len(rep.warnings)} warning(s))")
        for i in rep.issues:
            print(f"  {i.level:7s} {i}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
