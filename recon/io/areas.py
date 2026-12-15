"""Area place registry and GPX plausibility checks (T-014b, QA E08).

A GPX logger whose clock is off by whole hours (typically the phone's local time written as UTC) puts a session
at a wrong place and nothing else notices. Two cheap checks catch it:

* ``area_check``: the median GPX position of the session must lie within ``radius_m`` of the registry row for the
  memo ``area=`` (R_AREA_FAR). An area that is not in the registry only gives W_AREA_UNKNOWN.
* ``clock_check``: the session window must lie inside the GPX track (overlap >= 50 %), and when it does not (or the
  area is far) a shift of the GPX by exactly +-1 h or +-2 h that repairs the overlap / brings the track into the area
  is reported as R_GPX_CLOCK_SUSPECT.

Registry: ``recon/io/areas.json`` (shipped) overlaid by ``PATCHWORK_data/admin/areas.json`` (yours; rows there win).
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path

from recon.io import gpx as gpxmod
from recon.io.common import ConversionError

SHIPPED = Path(__file__).with_name("areas.json")
HOUR_SHIFTS_S = (-7200.0, -3600.0, 3600.0, 7200.0)
MIN_OVERLAP = 0.5  # share of the session window that must lie inside the GPX track span
SHIFT_FIT_OVERLAP = 0.9


@dataclass(frozen=True)
class AreaEntry:
    region: str
    area: str
    lat: float
    lon: float
    radius_m: float


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000.0 * math.asin(min(1.0, math.sqrt(a)))


def _read_rows(path: Path) -> dict[tuple[str, str], AreaEntry]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["areas"] if isinstance(data, dict) else data
        out = {}
        for r in rows:
            e = AreaEntry(str(r["region"]), str(r["area"]).lower(), float(r["lat"]), float(r["lon"]), float(r["radius_m"]))
            if not (-90 <= e.lat <= 90 and -180 <= e.lon <= 180 and e.radius_m > 0):
                raise ValueError(f"row out of range: {r}")
            out[(e.region, e.area)] = e
        return out
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConversionError("E_AREAS", f"area registry {path} is not usable ({type(exc).__name__}: {exc})") from exc


def load_registry(user_file: str | Path | None = None) -> dict[tuple[str, str], AreaEntry]:
    reg = _read_rows(SHIPPED)
    if user_file and Path(user_file).is_file():
        reg.update(_read_rows(Path(user_file)))
    return reg


def median_position(points) -> tuple[float, float]:
    return statistics.median(p.lat for p in points), statistics.median(p.lon for p in points)


def area_check(entry: AreaEntry, points) -> dict:
    lat, lon = median_position(points)
    d = haversine_m(lat, lon, entry.lat, entry.lon)
    return {"median_lat": round(lat, 6), "median_lon": round(lon, 6), "distance_m": round(d, 1), "radius_m": entry.radius_m, "far": d > entry.radius_m}


def span_overlap(gpx, start_u: float, end_u: float) -> float:
    """Share of [start_u, end_u] that lies within the time span of a GPX track (union over the day's files)."""
    dur = max(end_u - start_u, 1e-9)
    spans = [(g.track[0].t_utc, g.track[-1].t_utc) for g in gpx if g.track]
    if not spans:
        return 0.0
    covered = 0.0
    for a, b in sorted(spans):
        lo, hi = max(a, start_u), min(b, end_u)
        if hi > lo:
            covered += hi - lo
    return min(1.0, covered / dur)


def clock_check(gpx, start_u: float, end_u: float, entry: AreaEntry | None, area_is_far: bool) -> dict:
    """-> {"overlap": share, "shift_h": +-1/+-2 or None, "reason": text or None, "suspect": bool}."""
    ov = span_overlap(gpx, start_u, end_u)
    out = {"overlap": round(ov, 3), "shift_h": None, "reason": None, "suspect": False}
    fits = []
    for h in HOUR_SHIFTS_S:
        sov = span_overlap(gpx, start_u + h, end_u + h)
        pts = gpxmod.window_points(gpx, start_u + h, end_u + h)
        in_area = bool(entry and pts and not area_check(entry, pts)["far"])
        if (ov < MIN_OVERLAP and sov >= SHIFT_FIT_OVERLAP) or (area_is_far and in_area):
            fits.append((h, in_area, sov))
    if fits:
        # the smallest shift that explains the problem
        h, in_area, _ = min(fits, key=lambda f: abs(f[0]))
        out["shift_h"] = h / 3600.0
        what = "ahead of" if h > 0 else "behind"
        out["reason"] = (f"the GPX looks {abs(h) / 3600:g} h {what} the video clock: "
                         + ("moving the GPX by that amount puts the track inside the area" if in_area else "moving the GPX by that amount makes it cover the video")
                         + " (typical cause: GPX written in local time but read as UTC)")
        out["suspect"] = True
    elif ov < MIN_OVERLAP:
        out["reason"] = (f"only {ov * 100:.0f} % of the video lies inside the GPX track time span (logger started late / stopped early, "
                         "or the GPX clock is off by a non-whole-hour amount)")
        out["suspect"] = True
    return out
