"""``raw/raw_manifest.json``: what was received, so the originals can leave (HUB HD-12).

Written by the converter when a session is created. It records every file in
``raw/`` with byte size, SHA-256 and a small metadata summary (ffprobe values
for a video, entry counts for a zip, time range for a GPX). ``export`` ships
the manifest instead of the media; ``purge-raw`` deletes the media after
re-checking the hash and marks the entry ``present: false``.

Location ``raw/raw_manifest.json`` and the export/purge semantics are proposed
to S1 as a contract change (T-002 CR-1); until then the validator reports the
missing ``capture.video.file`` of an exported/purged video session, and
``recon.io.export.validate_exported`` accepts exactly that error when the
manifest lists the file.
"""

from __future__ import annotations

import json
from pathlib import Path

from recon.io.common import CONVERTER_NAME, CONVERTER_VERSION, now_utc_iso, sha256_file, write_json

MANIFEST_NAME = "raw_manifest.json"
MANIFEST_VERSION = "1.0.0"
MEDIA_ROLES = {"capture_video", "capture_nerfcapture_zip", "capture_spike_zip"}


def manifest_path(session_dir: str | Path) -> Path:
    return Path(session_dir) / "raw" / MANIFEST_NAME


def build_manifest(raw_dir: str | Path, roles: dict[str, str], metadata: dict[str, dict], session_id: str) -> dict:
    raw_dir = Path(raw_dir)
    files = []
    for p in sorted(raw_dir.iterdir()):
        if p.name == MANIFEST_NAME or not p.is_file():
            continue
        files.append(
            {
                "name": p.name,
                "role": roles.get(p.name, "other"),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
                "present": True,
                "metadata": metadata.get(p.name, {}),
            }
        )
    return {
        "manifest_version": MANIFEST_VERSION,
        "session_id": session_id,
        "created_utc": now_utc_iso(),
        "converter": {"name": CONVERTER_NAME, "version": CONVERTER_VERSION},
        "files": files,
    }


def write_manifest(session_dir: str | Path, manifest: dict) -> None:
    write_json(manifest_path(session_dir), manifest)


def read_manifest(session_dir: str | Path) -> dict | None:
    p = manifest_path(session_dir)
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def entry(manifest: dict, name: str) -> dict | None:
    return next((f for f in manifest.get("files", []) if f["name"] == name), None)


def verify(session_dir: str | Path) -> list[str]:
    """Problems between raw/ and its manifest (empty list = consistent)."""
    session_dir = Path(session_dir)
    man = read_manifest(session_dir)
    if man is None:
        return ["raw/raw_manifest.json missing"]
    out = []
    raw = session_dir / "raw"
    for f in man.get("files", []):
        p = raw / f["name"]
        if f.get("present", True):
            if not p.is_file():
                out.append(f"{f['name']}: listed as present but missing")
            elif p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
                out.append(f"{f['name']}: size or sha256 differs from the manifest")
        elif p.exists():
            out.append(f"{f['name']}: marked purged but still on disk")
    listed = {f["name"] for f in man.get("files", [])}
    for p in raw.iterdir() if raw.is_dir() else []:
        if p.name != MANIFEST_NAME and p.name not in listed:
            out.append(f"{p.name}: on disk but not in the manifest")
    return out


def mark_purged(session_dir: str | Path, names: list[str], when_utc: str) -> None:
    man = read_manifest(session_dir)
    assert man is not None
    for f in man["files"]:
        if f["name"] in names:
            f["present"] = False
            f["purged_utc"] = when_utc
    write_manifest(session_dir, man)

