"""GPX day tracks -> gps.csv (ADR 0001 3.6, 5.4).

* Track points (``trkpt``) become gps.csv rows: ``t_utc`` = Unix epoch seconds
  (UTC), ``alt`` = GPX ``<ele>`` as written by the phone. GPX elevation from a
  phone logger is above mean sea level with an unknown geoid model, so the
  session declares ``gps.altitude_reference = msl_device_unknown``.
* Only fixes within the session window +/- 5 min are kept; no interpolation.
* Waypoints (``wpt``: Open GPX Tracker pins added at each capture spot) are not
  written to gps.csv; they are used only as a cross-check and in previews.
* GPX 1.0 and 1.1 namespaces; times with ``Z`` or a UTC offset.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from recon.io.common import GPS_MARGIN_S, ConversionError, fmt_num

GPS_HEADER = "t_utc,lat,lon,alt,h_acc,v_acc,speed,heading"
ALTITUDE_REFERENCE = "msl_device_unknown"
_MAX_GPX_BYTES = 200 * 1024 * 1024


@dataclass
class GpxPoint:
    t_utc: float
    lat: float
    lon: float
    ele: float | None = None
    speed: float | None = None
    course: float | None = None
    name: str | None = None


@dataclass
class GpxData:
    path: Path
    creator: str
    track: list[GpxPoint] = field(default_factory=list)
    waypoints: list[GpxPoint] = field(default_factory=list)

    def summary(self) -> dict:
        ts = [p.t_utc for p in self.track]
        return {
            "creator": self.creator,
            "trkpt": len(self.track),
            "wpt": len(self.waypoints),
            "first_utc": min(ts) if ts else None,
            "last_utc": max(ts) if ts else None,
        }


def _parse_time(s: str) -> float:
    s = s.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.*[T ]\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}:?\d{2})?$", s)
    if not m:
        raise ValueError(f"bad GPX time {s!r}")
    base, frac, off = m.group(1), m.group(2) or "", m.group(3)
    dt = datetime.fromisoformat(base.replace(" ", "T"))
    if off is None:
        dt = dt.replace(tzinfo=timezone.utc)  # GPX times are UTC by the standard
    else:
        if ":" not in off:
            off = off[:3] + ":" + off[3:]
        dt = datetime.fromisoformat(base.replace(" ", "T") + off)
    return dt.astimezone(timezone.utc).timestamp() + (float(frac) if frac else 0.0)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(el: ET.Element, name: str) -> str | None:
    for c in el:
        if _local(c.tag) == name and c.text is not None:
            return c.text.strip()
    # extensions (e.g. gpxtpx:speed / course)
    for c in el:
        if _local(c.tag) == "extensions":
            for d in c.iter():
                if _local(d.tag) == name and d.text is not None:
                    return d.text.strip()
    return None


def _point(el: ET.Element) -> GpxPoint | None:
    t = _child_text(el, "time")
    if t is None:
        return None
    lat, lon = float(el.attrib["lat"]), float(el.attrib["lon"])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"lat/lon out of range: {lat}, {lon}")

    def num(name):
        v = _child_text(el, name)
        try:
            return float(v) if v not in (None, "") else None
        except ValueError:
            return None

    course = num("course")
    return GpxPoint(_parse_time(t), lat, lon, num("ele"), num("speed"), course % 360 if course is not None else None, _child_text(el, "name"))


def read_gpx(path: str | Path) -> GpxData:
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > _MAX_GPX_BYTES:
        raise ConversionError("E_GPX", f"{path.name}: larger than {_MAX_GPX_BYTES // 1e6:.0f} MB")
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ConversionError("E_GPX", f"{path.name}: DTD/entity declarations are not accepted in GPX files")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ConversionError("E_GPX", f"{path.name}: not valid XML ({exc})") from exc
    if _local(root.tag) != "gpx":
        raise ConversionError("E_GPX", f"{path.name}: root element is not <gpx>")
    data = GpxData(path, root.attrib.get("creator", "unknown")[:80])
    try:
        for el in root.iter():
            name = _local(el.tag)
            if name in ("trkpt", "rtept"):
                p = _point(el)
                if p:
                    data.track.append(p)
            elif name == "wpt":
                p = _point(el)
                if p:
                    data.waypoints.append(p)
    except (ValueError, KeyError) as exc:
        raise ConversionError("E_GPX", f"{path.name}: {exc}") from exc
    data.track.sort(key=lambda p: p.t_utc)
    data.waypoints.sort(key=lambda p: p.t_utc)
    return data


def read_day_gpx(day_dir: str | Path) -> list[GpxData]:
    return [read_gpx(p) for p in sorted(Path(day_dir).iterdir()) if p.is_file() and p.suffix.lower() == ".gpx"]


def window_points(gpx: list[GpxData], start_u: float, end_u: float, margin_s: float = GPS_MARGIN_S) -> list[GpxPoint]:
    """Track fixes within [start - margin, end + margin], sorted, one per timestamp."""
    seen: dict[float, GpxPoint] = {}
    for g in gpx:
        for p in g.track:
            if start_u - margin_s <= p.t_utc <= end_u + margin_s:
                seen.setdefault(round(p.t_utc, 3), p)
    return [seen[k] for k in sorted(seen)]


def gps_csv_text(points: list[GpxPoint]) -> str:
    lines = [GPS_HEADER]
    for p in points:
        lines.append(
            ",".join(
                [
                    f"{p.t_utc:.3f}",
                    f"{p.lat:.7f}",
                    f"{p.lon:.7f}",
                    "" if p.ele is None else fmt_num(p.ele, 2),
                    "",  # h_acc: GPX has no metric accuracy (hdop is unitless)
                    "",
                    "" if p.speed is None else fmt_num(p.speed, 3),
                    "" if p.course is None else fmt_num(p.course, 2),
                ]
            )
        )
    return "\n".join(lines) + "\n"


def nearest_fix_gap_s(gpx: list[GpxData], start_u: float, end_u: float) -> float | None:
    """Seconds from the session window to the nearest track fix (0 if inside), None if no fixes."""
    best = None
    for g in gpx:
        for p in g.track:
            d = 0.0 if start_u <= p.t_utc <= end_u else min(abs(p.t_utc - start_u), abs(p.t_utc - end_u))
            best = d if best is None else min(best, d)
    return best


def pin_before(gpx: list[GpxData], start_u: float, max_s: float = 1200.0) -> GpxPoint | None:
    """Latest waypoint at most ``max_s`` before the session start (the pin the guide asks for)."""
    cands = [w for g in gpx for w in g.waypoints if 0 <= start_u - w.t_utc <= max_s]
    return max(cands, key=lambda w: w.t_utc) if cands else None
