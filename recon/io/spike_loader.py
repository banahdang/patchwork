"""Galaxy S23 WebXR spike export loader (D2, ADR 0001 5.2, T-005).

The spike already writes a contract session folder inside its zip:
``{region_id}/{session_id}/meta.json, poses.csv, intrinsics.json,
[intrinsics_frames.csv], rgb/{frame_id:06d}.jpg, [imu.csv], [gps.csv]``.
The converter checks it against the memo line, re-assigns the seq if the id is
already taken on the Mac, blurs ``rgb/`` in memory and keeps the zip in
``raw/``. Contract files are copied byte for byte.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from recon.io.common import ConversionError

_SESSION_DIR_RE = re.compile(r"^(?:(?P<region>[a-z]{2}-[a-z0-9-]+)/)?(?P<sid>[0-9]{8}_[a-z0-9][a-z0-9-]{1,23}_[0-9]{3})/$")
_CONTRACT_FILES = {"meta.json", "poses.csv", "intrinsics.json", "intrinsics_frames.csv", "imu.csv", "gps.csv"}
_RGB_RE = re.compile(r"^rgb/([0-9]{6})\.(jpg|png)$")


@dataclass
class SpikeExport:
    zip_path: Path
    prefix: str
    meta: dict
    files: dict[str, str] = field(default_factory=dict)  # contract file name -> zip entry
    images: list[tuple[int, str, str]] = field(default_factory=list)  # (frame_id, ext, zip entry)
    ignored: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "prefix": self.prefix,
            "session_id_in_zip": self.meta.get("session_id"),
            "files": sorted(self.files),
            "images": len(self.images),
            "ignored_entries": self.ignored[:20],
        }


def _session_prefix(names: list[str]) -> str | None:
    metas = [n for n in names if n.endswith("/meta.json") or n == "meta.json"]
    if len(metas) != 1:
        return None
    pre = metas[0][: -len("meta.json")]
    return pre if (pre == "" or _SESSION_DIR_RE.match(pre)) and (pre + "poses.csv") in names else None


def is_spike_zip(zf: zipfile.ZipFile) -> bool:
    return _session_prefix(zf.namelist()) is not None


def load_spike_zip(path: str | Path) -> SpikeExport:
    path = Path(path)
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ConversionError("E_ZIP", f"{path.name}: not a zip file ({exc})") from exc
    with zf:
        names = zf.namelist()
        pre = _session_prefix(names)
        if pre is None:
            raise ConversionError("E_SPIKE_LAYOUT", f"{path.name}: expected one {{region}}/{{session_id}}/ folder with meta.json and poses.csv")
        try:
            meta = json.loads(zf.read(pre + "meta.json"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ConversionError("E_SPIKE_LAYOUT", f"{path.name}: meta.json is not valid JSON ({exc})") from exc
        exp = SpikeExport(path, pre, meta)
        for n in names:
            if n.endswith("/") or not n.startswith(pre):
                continue
            rel = n[len(pre):]
            if rel in _CONTRACT_FILES:
                exp.files[rel] = n
                continue
            m = _RGB_RE.match(rel)
            if m:
                exp.images.append((int(m.group(1)), m.group(2), n))
            else:
                exp.ignored.append(rel)
        exp.images.sort()
        if not exp.images:
            raise ConversionError("E_SPIKE_LAYOUT", f"{path.name}: no rgb/ frames")
        return exp


def read_member(zip_path: str | Path, name: str) -> bytes:
    with zipfile.ZipFile(zip_path) as zf:
        return zf.read(name)
