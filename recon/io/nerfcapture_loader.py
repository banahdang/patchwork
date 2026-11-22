"""NeRFCapture offline zip loader (D1-N, ADR 0001 2 and 5.1, HUB HD-13).

What NeRFCapture writes (source commit 312cb01, see ADR 0001 section 2):
``{project}/transforms.json`` + ``{project}/images/{N}.png``; frame entries have
``file_path = "images/{N}"`` (no extension), ``transform_matrix`` (ARKit
camera-to-world, row-major nested list), ``timestamp`` (ARFrame time, s) and
per-frame ``fl_x, fl_y, cx, cy, w, h``. Entries are appended to the manifest
asynchronously, so **manifest order is not capture order**.

Rules implemented here:

* Frames are ordered by the file number N (HD-13), not by manifest position.
  ``frame_id = N``. Timestamps must increase with N; if they do not, the zip
  is rejected (``E_NC_ORDER``) instead of being silently re-sorted.
* Poses: ``contracts.conventions.nerfcapture_matrix_to_c2w`` then
  ``matrix_to_pose`` (no re-implementation of any convention here).
* Clock: per-frame zip entry times (``file_mtime``) fitted with
  ``contracts.conventions.fit_file_mtime_offset``. The zip *name* is never used.
* PNGs without a manifest entry (End pressed while writing) are not imported
  and are reported; manifest entries without a PNG are dropped (risk).

Images are read into memory only; nothing is extracted to disk here.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from recon.io.common import ConversionError, cv

_FILE_RE = re.compile(r"(?:^|/)images/([0-9]+)(?:\.(png|jpg|jpeg))?$", re.IGNORECASE)
_MAX_ENTRY_BYTES = 256 * 1024 * 1024
_MAX_ENTRIES = 50_000


@dataclass
class NcFrame:
    frame_id: int
    image_name: str  # entry name inside the zip
    timestamp: float
    c2w: np.ndarray
    fx: float
    fy: float
    cx: float
    cy: float
    w: int
    h: int
    entry_utc: float  # zip entry time (local DOS time -> UTC with the session time zone)
    manifest_index: int


@dataclass
class NcDataset:
    zip_path: Path
    prefix: str
    frames: list[NcFrame]
    manifest_order: list[int]
    orphan_images: list[str] = field(default_factory=list)
    missing_images: list[int] = field(default_factory=list)
    has_depth_entries: bool = False
    n_entries: int = 0

    @property
    def shuffled(self) -> bool:
        return self.manifest_order != sorted(self.manifest_order)

    def summary(self) -> dict:
        return {
            "project_prefix": self.prefix,
            "entries": self.n_entries,
            "manifest_frames": len(self.manifest_order),
            "frames_imported": len(self.frames),
            "manifest_order_shuffled": self.shuffled,
            "orphan_images": self.orphan_images,
            "missing_images": self.missing_images,
            "depth_entries_ignored": self.has_depth_entries,
        }


def is_nerfcapture_zip(zf: zipfile.ZipFile) -> bool:
    return any(n.endswith("transforms.json") for n in zf.namelist())


def _check_zip(zf: zipfile.ZipFile, path: Path) -> None:
    infos = zf.infolist()
    if len(infos) > _MAX_ENTRIES:
        raise ConversionError("E_ZIP", f"{path.name}: {len(infos)} entries (limit {_MAX_ENTRIES})")
    for zi in infos:
        if zi.file_size > _MAX_ENTRY_BYTES:
            raise ConversionError("E_ZIP", f"{path.name}: entry {zi.filename} is {zi.file_size} bytes (limit {_MAX_ENTRY_BYTES})")


def load_nerfcapture_zip(path: str | Path, tz: str) -> NcDataset:
    path = Path(path)
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ConversionError("E_ZIP", f"{path.name}: not a zip file ({exc})") from exc
    with zf:
        _check_zip(zf, path)
        names = zf.namelist()
        manifests = [n for n in names if n.endswith("transforms.json") and not n.startswith("__MACOSX/")]
        if len(manifests) != 1:
            raise ConversionError("E_NC_MANIFEST", f"{path.name}: expected exactly one transforms.json, found {len(manifests)}")
        man_name = manifests[0]
        prefix = man_name[: -len("transforms.json")]
        try:
            man = json.loads(zf.read(man_name))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ConversionError("E_NC_MANIFEST", f"{path.name}: transforms.json is not valid JSON ({exc})") from exc
        if not isinstance(man, dict) or not isinstance(man.get("frames"), list) or not man["frames"]:
            raise ConversionError("E_NC_MANIFEST", f"{path.name}: transforms.json has no frames")

        images: dict[int, zipfile.ZipInfo] = {}
        for zi in zf.infolist():
            if not zi.filename.startswith(prefix) or zi.is_dir():
                continue
            m = _FILE_RE.search(zi.filename[len(prefix):])
            if m and m.group(2):
                n = int(m.group(1))
                if n in images:
                    raise ConversionError("E_NC_DUPLICATE", f"{path.name}: two image entries with number {n}")
                images[n] = zi
        tzinfo = ZoneInfo(tz)

        frames: list[NcFrame] = []
        order: list[int] = []
        missing: list[int] = []
        seen: set[int] = set()
        top = {k: man.get(k) for k in ("fl_x", "fl_y", "cx", "cy", "w", "h")}
        has_depth = any("depth_path" in f for f in man["frames"] if isinstance(f, dict))
        for idx, fr in enumerate(man["frames"]):
            if not isinstance(fr, dict) or "file_path" not in fr:
                raise ConversionError("E_NC_MANIFEST", f"{path.name}: frame #{idx} has no file_path")
            m = _FILE_RE.search(str(fr["file_path"]))
            if not m:
                raise ConversionError("E_NC_MANIFEST", f"{path.name}: frame #{idx} file_path {fr['file_path']!r} is not images/<N>")
            n = int(m.group(1))
            if n in seen:
                raise ConversionError("E_NC_DUPLICATE", f"{path.name}: file number {n} appears twice in transforms.json")
            seen.add(n)
            order.append(n)
            if n not in images:
                missing.append(n)
                continue
            try:
                c2w = cv.nerfcapture_matrix_to_c2w(fr["transform_matrix"])
            except (KeyError, ValueError) as exc:
                raise ConversionError("E_NC_POSE", f"{path.name}: frame {n}: transform_matrix invalid ({exc})") from exc

            def val(k):
                v = fr.get(k, top.get(k))
                if v is None:
                    raise ConversionError("E_NC_INTRINSICS", f"{path.name}: frame {n}: {k} missing")
                return float(v)

            zi = images[n]
            try:
                entry_local = datetime(*zi.date_time, tzinfo=tzinfo)
            except ValueError as exc:
                raise ConversionError("E_NC_TIME", f"{path.name}: entry time of {zi.filename} invalid ({exc})") from exc
            if zi.date_time[0] <= 1980:
                raise ConversionError("E_NC_TIME", f"{path.name}: {zi.filename} has no entry time (1980): cannot synchronise the clock")
            frames.append(
                NcFrame(
                    frame_id=n,
                    image_name=zi.filename,
                    timestamp=float(fr["timestamp"]),
                    c2w=c2w,
                    fx=val("fl_x"),
                    fy=val("fl_y"),
                    cx=val("cx"),
                    cy=val("cy"),
                    w=int(val("w")),
                    h=int(val("h")),
                    entry_utc=entry_local.timestamp(),
                    manifest_index=idx,
                )
            )
        if not frames:
            raise ConversionError("E_NC_EMPTY", f"{path.name}: no frame has both a manifest entry and an image")
        frames.sort(key=lambda f: f.frame_id)  # HD-13: file number order
        for a, b in zip(frames, frames[1:]):
            if not b.timestamp > a.timestamp:
                raise ConversionError(
                    "E_NC_ORDER",
                    f"{path.name}: file number order and ARKit timestamps disagree (images/{a.frame_id} t={a.timestamp}, "
                    f"images/{b.frame_id} t={b.timestamp}); not re-sorting silently (HD-13)",
                )
        orphans = sorted(zi.filename for n, zi in images.items() if n not in seen)
        return NcDataset(path, prefix, frames, order, orphans, sorted(missing), has_depth, len(names))


def fit_clock(ds: NcDataset) -> dict:
    """file_mtime clock (ADR 0001 3.4) -> offset, rms, start/end UTC and the two pairs."""
    t = [f.timestamp for f in ds.frames]
    u = [f.entry_utc for f in ds.frames]
    offset, rms = cv.fit_file_mtime_offset(t, u)
    return {"offset": offset, "rms": rms, "start_u": t[0] + offset, "end_u": t[-1] + offset, "t_first": t[0], "t_last": t[-1]}


def read_image_bytes(zip_path: str | Path, names: list[str]):
    """Yield (name, bytes) for the given entries, in order, without touching the disk."""
    with zipfile.ZipFile(zip_path) as zf:
        for n in names:
            yield n, zf.read(n)


def image_header_size(data: bytes) -> tuple[int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        return im.size
