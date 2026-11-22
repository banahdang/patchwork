"""Lantmäteriet STAC API: search 'Laserdata Skog' COPC tiles and download them.

Search is anonymous. Downloading the data asset needs a Geotorget account that
has ordered "Laserdata Nedladdning, skog" (free) - see README section 3.2.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from typing import Iterable, Optional

from .sources import LM_COLLECTION, LM_STAC_ROOT

USER_AGENT = "patchwork-gt-lidar/0.1 (research tool)"


@dataclass(frozen=True)
class LmItem:
    id: str
    tile_key: str
    scan: str
    datetime: str
    year: int
    proj_bbox: tuple
    density: Optional[float]
    point_count: Optional[int]
    data_href: str
    raw: dict

    @property
    def filename(self) -> str:
        return self.data_href.rsplit("/", 1)[-1]

    def as_dict(self) -> dict:
        return {"id": self.id, "tile_key": self.tile_key, "scan": self.scan,
                "datetime": self.datetime, "proj_bbox": list(self.proj_bbox),
                "punkttathet": self.density, "pc_count": self.point_count,
                "data_href": self.data_href}


def parse_item(feat: dict) -> LmItem:
    props = feat.get("properties", {})
    fid = feat["id"]
    scan, _, tile = fid.partition("-")
    dt = props.get("datetime") or props.get("start_datetime") or ""
    year = int(dt[:4]) if dt[:4].isdigit() else 2000 + int(scan[:2])
    return LmItem(
        id=fid, tile_key=tile, scan=scan.lower(), datetime=dt, year=year,
        proj_bbox=tuple(props.get("proj:bbox", ())),
        density=props.get("punkttathet"),
        point_count=props.get("pc:count"),
        data_href=feat["assets"]["data"]["href"],
        raw=feat,
    )


def _session(session=None):
    if session is not None:
        return session
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def search(bbox_lonlat: Iterable[float], session=None, collection: str = LM_COLLECTION,
           limit: int = 100, max_pages: int = 50) -> list:
    """GET /collections/{collection}/items?bbox=... and follow 'next' links."""
    s = _session(session)
    url = f"{LM_STAC_ROOT}/collections/{collection}/items"
    params = {"bbox": ",".join(f"{v:.7f}" for v in bbox_lonlat), "limit": str(limit)}
    items = []
    for _ in range(max_pages):
        r = s.get(url, params=params, timeout=60)
        r.raise_for_status()
        js = r.json()
        items.extend(parse_item(f) for f in js.get("features", []))
        nxt = next((ln["href"] for ln in js.get("links", []) if ln.get("rel") == "next"), None)
        if not nxt:
            break
        url, params = nxt, None
    return items


def intersects(item: LmItem, native_bounds) -> bool:
    if len(item.proj_bbox) != 4:
        return True
    a0, a1, a2, a3 = item.proj_bbox
    b0, b1, b2, b3 = native_bounds
    return a0 < b2 and b0 < a2 and a1 < b3 and b1 < a3


def select(items: list, scan: Optional[str] = None, year: Optional[int] = None) -> dict:
    """One item per tile: the requested scan/year, else the most recent acquisition."""
    by_tile: dict = {}
    for it in items:
        if scan and it.scan != scan.lower():
            continue
        if year and it.year != year:
            continue
        cur = by_tile.get(it.tile_key)
        if cur is None or (it.datetime, it.scan) > (cur.datetime, cur.scan):
            by_tile[it.tile_key] = it
    return by_tile


class AuthError(RuntimeError):
    pass


def credentials_from_env() -> Optional[tuple]:
    u = os.environ.get("LM_USERNAME")
    p = os.environ.get("LM_PASSWORD")
    if u and p:
        return (u, p)
    return None


def download(url: str, dest: str, auth=None, session=None, chunk: int = 1 << 20,
             retries: int = 3) -> dict:
    """Stream ``url`` to ``dest`` (via dest.part, resumable). Returns size + sha256."""
    s = _session(session)
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + ".part"
    for attempt in range(1, retries + 1):
        headers = {}
        done = os.path.getsize(part) if os.path.exists(part) else 0
        if done:
            headers["Range"] = f"bytes={done}-"
        try:
            with s.get(url, auth=auth, headers=headers, stream=True, timeout=120) as r:
                if r.status_code in (401, 403):
                    raise AuthError(
                        f"HTTP {r.status_code} for {url}. Lantmäteriet needs a Geotorget account "
                        "that has ordered 'Laserdata Nedladdning, skog'. Set LM_USERNAME / "
                        "LM_PASSWORD (README 3.2).")
                if r.status_code == 416:      # already complete
                    break
                r.raise_for_status()
                mode = "ab" if (done and r.status_code == 206) else "wb"
                with open(part, mode) as f:
                    for block in r.iter_content(chunk_size=chunk):
                        if block:
                            f.write(block)
            break
        except AuthError:
            raise
        except Exception:
            if attempt == retries:
                raise
            time.sleep(2 * attempt)
    os.replace(part, dest)
    return {"path": dest, "bytes": os.path.getsize(dest), "sha256": sha256_file(dest)}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()
