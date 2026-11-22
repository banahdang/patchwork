"""Area of interest (circle or lon/lat box) and tile planning."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional

import numpy as np
from pyproj import Geod, Transformer

from . import crs as crsmod
from .sources import ResolvedSource

_GEOD = Geod(ellps="GRS80")


@dataclass(frozen=True)
class AOI:
    """Circle (center + radius, metres on the ground) or lon/lat bounding box."""

    kind: str                       # "circle" | "bbox"
    center_lat: float
    center_lon: float
    radius_m: Optional[float] = None
    bbox: Optional[tuple] = None    # (min_lon, min_lat, max_lon, max_lat)

    @staticmethod
    def circle(lat: float, lon: float, radius_m: float) -> "AOI":
        if radius_m <= 0:
            raise ValueError("radius must be > 0")
        return AOI("circle", float(lat), float(lon), float(radius_m))

    @staticmethod
    def from_bbox(min_lon: float, min_lat: float, max_lon: float, max_lat: float) -> "AOI":
        if not (min_lon < max_lon and min_lat < max_lat):
            raise ValueError("bbox must be min_lon,min_lat,max_lon,max_lat with min < max")
        return AOI("bbox", (min_lat + max_lat) / 2.0, (min_lon + max_lon) / 2.0,
                   None, (float(min_lon), float(min_lat), float(max_lon), float(max_lat)))

    # -- geometry ---------------------------------------------------------
    def boundary_lonlat(self, n: int = 720):
        """Densified boundary polygon in lon/lat (geodesic circle for circles)."""
        if self.kind == "circle":
            az = np.linspace(0.0, 360.0, n, endpoint=False)
            lon, lat, _ = _GEOD.fwd(np.full(n, self.center_lon), np.full(n, self.center_lat),
                                    az, np.full(n, self.radius_m))
            return np.asarray(lon), np.asarray(lat)
        mnx, mny, mxx, mxy = self.bbox
        k = max(n // 4, 2)
        t = np.linspace(0.0, 1.0, k, endpoint=False)
        lon = np.concatenate([mnx + (mxx - mnx) * t, np.full(k, mxx),
                              mxx - (mxx - mnx) * t, np.full(k, mnx)])
        lat = np.concatenate([np.full(k, mny), mny + (mxy - mny) * t,
                              np.full(k, mxy), mxy - (mxy - mny) * t])
        return lon, lat

    def lonlat_bounds(self, margin_deg: float = 0.0):
        lon, lat = self.boundary_lonlat()
        return (float(lon.min()) - margin_deg, float(lat.min()) - margin_deg,
                float(lon.max()) + margin_deg, float(lat.max()) + margin_deg)

    def native_bounds(self, horizontal_crs: str, margin_m: float = 2.0):
        t = Transformer.from_crs(crsmod.GEOG2D, horizontal_crs, always_xy=True)
        lon, lat = self.boundary_lonlat()
        x, y = t.transform(lon, lat)
        return (float(np.min(x)) - margin_m, float(np.min(y)) - margin_m,
                float(np.max(x)) + margin_m, float(np.max(y)) + margin_m)

    def native_center(self, horizontal_crs: str):
        t = Transformer.from_crs(crsmod.GEOG2D, horizontal_crs, always_xy=True)
        x, y = t.transform(self.center_lon, self.center_lat)
        return float(x), float(y)

    def label(self) -> str:
        if self.kind == "circle":
            return f"r{int(round(self.radius_m))}"
        return "bbox"

    def as_dict(self) -> dict:
        d = {"kind": self.kind, "center_lat": self.center_lat, "center_lon": self.center_lon}
        if self.kind == "circle":
            d["radius_m"] = self.radius_m
            d["distance_definition"] = ("horizontal distance in the local ENU plane at the "
                                        "centre (ellipsoidal origin height 0)")
        else:
            d["bbox_lonlat"] = list(self.bbox)
        return d


# --------------------------------------------------------------------------
# tiles
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Tile:
    key: str            # dataset-specific tile code, e.g. "501-4403" or "61625_3725_25"
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    def as_dict(self) -> dict:
        return {"key": self.key, "native_bounds": [self.min_x, self.min_y, self.max_x, self.max_y]}


def pnoa_tile_key(min_x: float, min_y: float, size: float) -> str:
    """EEE-NNNN in km; NNNN = northing of the upper-left (NW) corner (assumption, see README)."""
    return f"{int(round(min_x / 1000.0)):03d}-{int(round((min_y + size) / 1000.0)):04d}"


def lm_tile_key(min_x: float, min_y: float, size: float) -> str:
    """'61625_3725_25' = SW corner N/100, E/100, size 2.5 km (matches STAC proj:bbox)."""
    return f"{int(round(min_y / 100.0))}_{int(round(min_x / 100.0))}_{int(round(size / 100.0))}"


def _rect_distance(px: float, py: float, t: Tile) -> float:
    dx = max(t.min_x - px, 0.0, px - t.max_x)
    dy = max(t.min_y - py, 0.0, py - t.max_y)
    return math.hypot(dx, dy)


def plan_tiles(aoi: AOI, src: ResolvedSource) -> list:
    """Tiles of the dataset grid that intersect the AOI (in the native projected CRS)."""
    size = src.dataset.tile_size_m
    minx, miny, maxx, maxy = aoi.native_bounds(src.horizontal_crs, margin_m=0.0)
    ix0, ix1 = math.floor(minx / size), math.floor(maxx / size)
    iy0, iy1 = math.floor(miny / size), math.floor(maxy / size)
    keyf = pnoa_tile_key if src.dataset.source == "pnoa" else lm_tile_key
    tiles = []
    if aoi.kind == "circle":
        cx, cy = aoi.native_center(src.horizontal_crs)
        k = crsmod.scale_factor(src.horizontal_crs, aoi.center_lon, aoi.center_lat)
        r_native = aoi.radius_m * k + 0.5        # 0.5 m slack for the plane approximation
    for ix in range(ix0, ix1 + 1):
        for iy in range(iy0, iy1 + 1):
            t = Tile(keyf(ix * size, iy * size, size), ix * size, iy * size,
                     (ix + 1) * size, (iy + 1) * size)
            if aoi.kind == "circle" and _rect_distance(cx, cy, t) > r_native:
                continue
            tiles.append(t)
    return tiles


# --------------------------------------------------------------------------
# file name parsing
# --------------------------------------------------------------------------

# third coverage: PNOA_2021_CAT_259-4514_H31_NPC02.LAZ (also seen with '-' separators)
PNOA3_RE = re.compile(
    r"PNOA[_-](?P<year>\d{4})[_-](?P<lot>[A-Za-z0-9_-]+?)[_-](?P<e>\d{3})-(?P<n>\d{4})"
    r"[_-]H(?P<zone>\d{2})[_-](?P<level>NPC\d{2})\.la[sz]$", re.IGNORECASE)
# second coverage: PNOA_2019_CYL_C_352-4636_ORT-CLA-RGB.laz
PNOA2_RE = re.compile(
    r"PNOA[_-](?P<year>\d{4})[_-](?P<lot>[A-Za-z0-9_-]+?)[_-](?P<e>\d{3})-(?P<n>\d{4})"
    r"[_-]ORT-CLA-(?P<colour>RGB|CIR|IRC|COL)\.la[sz]$", re.IGNORECASE)
# Lantmäteriet: y25a003-61625_3725_25.copc.laz
LM_RE = re.compile(r"^y?(?P<scan>\d{2}[a-z]\d{3})-(?P<tile>\d{5}_\d{4}_25)(\.copc)?\.la[sz]$",
                   re.IGNORECASE)


@dataclass(frozen=True)
class ParsedName:
    dataset: Optional[str]    # "pnoa-cob3" | "pnoa-cob2" | "lm-skog" | None
    tile_key: Optional[str]
    year: Optional[int]
    acquisition: Optional[str]   # scan id / lot / level


def parse_name(filename: str) -> ParsedName:
    base = filename.rsplit("/", 1)[-1]
    m = PNOA3_RE.search(base)
    if m:
        return ParsedName("pnoa-cob3", f"{m['e']}-{m['n']}", int(m["year"]),
                          f"{m['lot'].upper()}-{m['level'].upper()}")
    m = PNOA2_RE.search(base)
    if m:
        return ParsedName("pnoa-cob2", f"{m['e']}-{m['n']}", int(m["year"]),
                          f"{m['lot'].upper()}-{m['colour'].upper()}")
    m = LM_RE.search(base)
    if m:
        return ParsedName("lm-skog", m["tile"], 2000 + int(m["scan"][:2]), m["scan"].lower())
    return ParsedName(None, None, None, None)
