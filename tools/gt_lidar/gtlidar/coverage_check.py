"""FR-0: do the ground-truth areas cover where the sessions were actually captured?

Reads session GPS (``sessions/{region}/{session}/meta.json`` + ``gps.csv``), the
``_inbox`` day folders (GPX + memo.txt) or loose GPX / gps.csv files, and checks each
outdoor capture against the GT areas produced (or planned) under ``<out-root>``.

A capture is "ok" when the disk of ``margin`` metres around its start point (the
per-session cut used by the P0 evaluation, p0_eval 5.5: 150 m) and every GPS point
recorded during the capture lie inside a GT area.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from pyproj import Geod

from . import crs as crsmod
from .aoi import AOI
from .sources import GT_SOURCE_DEFAULT_DATASET, REGIONS

DEFAULT_MARGIN_M = 150.0
INBOX_WINDOW_S = 300.0          # memo start= is only a human hint (contracts/inbox.md) -> +-5 min
_GEOD = Geod(ellps="GRS80")

# used when contracts/regions.json cannot be found (same values as T-001 v1.1)
_BUILTIN_REGIONS = {
    "se-malmo": {"gt_lidar": "lantmateriet", "timezone": "Europe/Stockholm"},
    "es-sapobla": {"gt_lidar": "pnoa", "timezone": "Europe/Madrid"},
    "kr-seoul": {"gt_lidar": "none", "timezone": "Asia/Seoul"},
    "zz-misc": {"gt_lidar": "none", "timezone": None},
}


# --------------------------------------------------------------------------
# region registry
# --------------------------------------------------------------------------

def find_regions_json(explicit: Optional[str] = None) -> Optional[str]:
    cands = [explicit] if explicit else []
    here = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(here, "..", "..", "..", "contracts", "regions.json"))
    for c in cands:
        if c and os.path.exists(c):
            return os.path.abspath(c)
    return None


def load_regions(path: Optional[str]) -> dict:
    if not path:
        return {k: dict(v) for k, v in _BUILTIN_REGIONS.items()}
    with open(path, encoding="utf-8") as f:
        js = json.load(f)
    return {r["id"]: {"gt_lidar": r.get("gt_lidar", "none"), "timezone": r.get("timezone")}
            for r in js["regions"]}


# --------------------------------------------------------------------------
# GT areas
# --------------------------------------------------------------------------

def aoi_from_dict(d: dict) -> AOI:
    if d["kind"] == "circle":
        return AOI.circle(d["center_lat"], d["center_lon"], d["radius_m"])
    return AOI.from_bbox(*d["bbox_lonlat"])


def gt_areas(region_id: str, out_root: str) -> list:
    """GT areas for a region: every '<out-root>/<region>' or '<region>-*' folder with a
    meta.json (produced) or tile_plan.json (planned), plus the built-in preset circle when
    the main '<region>' folder does not exist yet."""
    areas = []
    root = os.path.expanduser(out_root)
    if os.path.isdir(root):
        for d in sorted(os.listdir(root)):
            if not (d == region_id or d.startswith(region_id + "-")):
                continue
            for fname, state in (("meta.json", "produced"), ("tile_plan.json", "planned")):
                p = os.path.join(root, d, fname)
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        areas.append({"name": d, "state": state,
                                      "aoi": aoi_from_dict(json.load(f)["aoi"])})
                    break
    if region_id in REGIONS and not any(a["name"] == region_id for a in areas):
        p = REGIONS[region_id]
        areas.append({"name": region_id, "state": "preset (not produced yet)",
                      "aoi": AOI.circle(p.center_lat, p.center_lon, p.radius_m)})
    return areas


def inside_any(areas: list, lat, lon) -> np.ndarray:
    lat = np.atleast_1d(np.asarray(lat, dtype=float))
    lon = np.atleast_1d(np.asarray(lon, dtype=float))
    res = np.zeros(lat.shape, bool)
    for a in areas:
        aoi = a["aoi"]
        if aoi.kind == "circle":
            fr = crsmod.EnuFrame(aoi.center_lat, aoi.center_lon, 0.0)
            e, n, _ = fr.from_ecef(*crsmod.geog3d_to_ecef(lon, lat, np.zeros_like(lat)))
            res |= e * e + n * n <= aoi.radius_m ** 2
        else:
            mnx, mny, mxx, mxy = aoi.bbox
            res |= (lon >= mnx) & (lon <= mxx) & (lat >= mny) & (lat <= mxy)
    return res


def disk_samples(lat: float, lon: float, r: float, n_az: int = 72):
    """Centre + rings at r/2 and r (geodesic) - used to test that a disk lies inside."""
    az = np.linspace(0, 360, n_az, endpoint=False)
    lats, lons = [lat], [lon]
    for rr in (r / 2.0, r):
        lo, la, _ = _GEOD.fwd(np.full(n_az, lon), np.full(n_az, lat), az, np.full(n_az, rr))
        lats.extend(la)
        lons.extend(lo)
    return np.array(lats), np.array(lons)


def _distance_to_nearest_centre(areas, lat, lon) -> Optional[float]:
    ds = [_GEOD.inv(lon, lat, a["aoi"].center_lon, a["aoi"].center_lat)[2] for a in areas]
    return float(min(ds)) if ds else None


# --------------------------------------------------------------------------
# GPS readers
# --------------------------------------------------------------------------

def _parse_time(s: str) -> Optional[float]:
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def read_gps_csv(path: str) -> list:
    pts = []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                pts.append((float(row["t_utc"]) if row.get("t_utc") else None,
                            float(row["lat"]), float(row["lon"])))
            except (KeyError, ValueError):
                continue
    return pts


def read_gpx(path: str) -> list:
    pts = []
    for el in ET.parse(path).iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("trkpt", "rtept", "wpt"):
            continue
        t = None
        for ch in el:
            if ch.tag.rsplit("}", 1)[-1] == "time":
                t = _parse_time(ch.text or "")
        pts.append((t, float(el.attrib["lat"]), float(el.attrib["lon"])))
    return pts


def read_points(path: str) -> list:
    return read_gpx(path) if path.lower().endswith(".gpx") else read_gps_csv(path)


# --------------------------------------------------------------------------
# evaluation
# --------------------------------------------------------------------------

@dataclass
class Result:
    capture: str
    region_id: Optional[str]
    source: str                      # session | inbox | file
    status: str                      # ok | partial | outside | no_gps | no_gt | indoor
    detail: str = ""
    start: Optional[tuple] = None    # (lat, lon)
    n_points: int = 0
    track_inside_fraction: Optional[float] = None
    start_disk_inside_fraction: Optional[float] = None
    distance_to_gt_centre_m: Optional[float] = None
    gt_areas: list = field(default_factory=list)
    suggestion: Optional[str] = None

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["start"] = list(self.start) if self.start else None
        return d


PROBLEMS = ("partial", "outside", "no_gps")


def evaluate(capture: str, region_id: str, source: str, pts: list, start: Optional[tuple],
             areas: list, margin_m: float, dataset: Optional[str], how: str = "") -> Result:
    res = Result(capture, region_id, source, "no_gps", how,
                 gt_areas=[f"{a['name']} ({a['state']})" for a in areas])
    if not pts and start is None:
        res.detail = (how + "; " if how else "") + "no GPS points"
        return res
    lat = np.array([p[1] for p in pts]) if pts else np.zeros(0)
    lon = np.array([p[2] for p in pts]) if pts else np.zeros(0)
    res.n_points = int(lat.size)
    if lat.size:
        res.track_inside_fraction = float(inside_any(areas, lat, lon).mean())
    if start is not None:
        res.start = (round(start[0], 7), round(start[1], 7))
        dl, dn = disk_samples(start[0], start[1], margin_m)
        res.start_disk_inside_fraction = float(inside_any(areas, dl, dn).mean())
        res.distance_to_gt_centre_m = _distance_to_nearest_centre(areas, *start)
        start_in = bool(inside_any(areas, [start[0]], [start[1]])[0])
        if not start_in:
            res.status = "outside"
        elif res.start_disk_inside_fraction < 1.0 or (
                res.track_inside_fraction is not None and res.track_inside_fraction < 1.0):
            res.status = "partial"
        else:
            res.status = "ok"
    else:   # whole-day track only (no capture time): can only say where the track went
        f = res.track_inside_fraction
        res.status = "ok" if f == 1.0 else ("outside" if f == 0.0 else "partial")
        c = (float(np.mean(lat)), float(np.mean(lon)))
        res.distance_to_gt_centre_m = _distance_to_nearest_centre(areas, *c)
    if res.status in ("partial", "outside") and dataset:
        res.suggestion = suggest(start, lat, lon, margin_m, dataset, region_id, capture)
    return res


def suggest(start, lat, lon, margin_m, dataset, region_id, capture) -> str:
    """A `plan` command whose circle covers the start disk and the capture's GPS points."""
    if start is not None:
        c = start
    else:
        c = (float(np.mean(lat)), float(np.mean(lon)))
    r = margin_m
    if lat.size:
        d = _GEOD.inv(np.full(lat.size, c[1]), np.full(lat.size, c[0]), lon, lat)[2]
        r = max(r, float(np.max(d)))
    r = math.ceil((r + 25.0) / 50.0) * 50.0          # 25 m slack, rounded up to 50 m
    name = capture[len(region_id) + 1:] if capture.startswith(f"{region_id}/") else capture
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[-32:].strip("-") or "extra"
    return (f"python fetch.py plan --center {c[0]:.6f},{c[1]:.6f} --radius {r:g} "
            f"--dataset {dataset} --name {region_id}-{slug}")


def _region_dataset(regions: dict, region_id: Optional[str]) -> Optional[str]:
    gt = (regions.get(region_id) or {}).get("gt_lidar", "none")
    return GT_SOURCE_DEFAULT_DATASET.get(gt)


def _no_gt(capture, region_id, source, regions) -> Optional[Result]:
    if region_id not in regions:
        return Result(capture, region_id, source, "no_gt",
                      f"region '{region_id}' not in contracts/regions.json")
    if _region_dataset(regions, region_id) is None:
        return Result(capture, region_id, source, "no_gt",
                      f"gt_lidar: {regions[region_id].get('gt_lidar')} (no national LiDAR GT)")
    return None


# -- sessions ---------------------------------------------------------------

def scan_sessions(sessions_root: str, regions: dict, out_root: str,
                  margin_m: float = DEFAULT_MARGIN_M) -> list:
    out = []
    root = os.path.expanduser(sessions_root)
    for reg in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        rdir = os.path.join(root, reg)
        if reg.startswith("_") or not os.path.isdir(rdir):
            continue
        for sess in sorted(os.listdir(rdir)):
            sdir = os.path.join(rdir, sess)
            mpath = os.path.join(sdir, "meta.json")
            if not os.path.exists(mpath):
                continue
            with open(mpath, encoding="utf-8") as f:
                meta = json.load(f)
            region_id = meta.get("region_id", reg)
            cap = f"{region_id}/{sess}"
            if meta.get("environment") == "indoor":
                out.append(Result(cap, region_id, "session", "indoor", "indoor: no C2C"))
                continue
            ng = _no_gt(cap, region_id, "session", regions)
            if ng:
                out.append(ng)
                continue
            gpath = os.path.join(sdir, "gps.csv")
            pts = read_gps_csv(gpath) if os.path.exists(gpath) else []
            t0 = _parse_time((meta.get("time") or {}).get("start_utc", ""))
            t1 = _parse_time((meta.get("time") or {}).get("end_utc", ""))
            if t0 is not None and t1 is not None:
                during = [p for p in pts if p[0] is not None and t0 - 1 <= p[0] <= t1 + 1]
                pts_used = during or pts
            else:
                pts_used = pts
            start, how = None, ""
            sp = (meta.get("gps") or {}).get("start_point")
            if sp:
                start, how = (sp["lat"], sp["lon"]), "meta.gps.start_point"
            elif pts:
                if t0 is not None:
                    p = min((q for q in pts if q[0] is not None), key=lambda q: abs(q[0] - t0),
                            default=pts[0])
                    how = "gps.csv point nearest time.start_utc"
                else:
                    p, how = pts[0], "first gps.csv point"
                start = (p[1], p[2])
            out.append(evaluate(cap, region_id, "session", pts_used, start,
                                gt_areas(region_id, out_root), margin_m,
                                _region_dataset(regions, region_id), how))
    return out


# -- _inbox -------------------------------------------------------------------

def parse_memo(path: str) -> list:
    """contracts/inbox.md section 2: key=value pairs, note= takes the rest of the line."""
    lines = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            note = None
            if " note=" in f" {line}":
                i = f" {line}".index(" note=")
                note = f" {line}"[i + 6:]
                line = f" {line}"[:i].strip()
            d = dict(kv.split("=", 1) for kv in line.split() if "=" in kv)
            if note is not None:
                d["note"] = note
            lines.append(d)
    return lines


def _local_to_utc(day: str, hhmm: str, tz: Optional[str]) -> Optional[float]:
    if not tz or not re.fullmatch(r"\d{8}", day or "") or not re.fullmatch(r"\d{1,2}:\d{2}",
                                                                           hhmm or ""):
        return None
    try:
        from zoneinfo import ZoneInfo
        h, m = (int(v) for v in hhmm.split(":"))
        dt = datetime(int(day[:4]), int(day[4:6]), int(day[6:8]), h, m, tzinfo=ZoneInfo(tz))
    except Exception:
        return None
    return dt.timestamp()


def scan_inbox(inbox_root: str, regions: dict, out_root: str,
               margin_m: float = DEFAULT_MARGIN_M) -> list:
    out = []
    root = os.path.expanduser(inbox_root)
    for day in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        ddir = os.path.join(root, day)
        memo = os.path.join(ddir, "memo.txt")
        if not os.path.isdir(ddir) or not os.path.exists(memo):
            continue
        track = []
        for g in sorted(os.listdir(ddir)):
            if g.lower().endswith(".gpx"):
                track += read_gpx(os.path.join(ddir, g))
        for entry in parse_memo(memo):
            cap = f"_inbox/{day}/{entry.get('file', '?')}"
            region_id = entry.get("region")
            if entry.get("env") == "indoor":
                out.append(Result(cap, region_id, "inbox", "indoor", "indoor: no C2C"))
                continue
            ng = _no_gt(cap, region_id, "inbox", regions)
            if ng:
                out.append(ng)
                continue
            tz = entry.get("tz") or regions[region_id].get("timezone")
            t = _local_to_utc(day.split("_")[0], entry.get("start", ""), tz)
            timed = [p for p in track if p[0] is not None]
            if t is not None and timed:
                win = [p for p in timed if abs(p[0] - t) <= INBOX_WINDOW_S]
                if win:
                    p = min(win, key=lambda q: abs(q[0] - t))
                    out.append(evaluate(cap, region_id, "inbox", win, (p[1], p[2]),
                                        gt_areas(region_id, out_root), margin_m,
                                        _region_dataset(regions, region_id),
                                        "approximate: GPX +-5 min around memo start= "
                                        "(T-002 sets the real capture time)"))
                    continue
            out.append(evaluate(cap, region_id, "inbox", track, None,
                                gt_areas(region_id, out_root), margin_m,
                                _region_dataset(regions, region_id),
                                "whole-day GPX track (no usable start= time)"))
    return out


def check_files(paths: list, region_id: str, regions: dict, out_root: str,
                margin_m: float = DEFAULT_MARGIN_M, each_point: bool = False) -> list:
    """Loose gps.csv / GPX files. ``each_point``: every point is its own capture site
    (planned S1-S4 locations before capture: one row lat,lon per site, or GPX waypoints)."""
    out = []
    for p in paths:
        cap = os.path.basename(p)
        ng = _no_gt(cap, region_id, "file", regions)
        if ng:
            out.append(ng)
            continue
        pts = read_points(p)
        if each_point:
            areas = gt_areas(region_id, out_root)
            for k, q in enumerate(pts, 1):
                out.append(evaluate(f"{cap}#{k}", region_id, "file", [], (q[1], q[2]), areas,
                                    margin_m, _region_dataset(regions, region_id),
                                    "planned site"))
            continue
        start = (pts[0][1], pts[0][2]) if pts else None
        out.append(evaluate(cap, region_id, "file", pts, start, gt_areas(region_id, out_root),
                            margin_m, _region_dataset(regions, region_id),
                            "first point taken as start"))
    return out


def summarise(results: list) -> dict:
    counts: dict = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    return {"counts": counts, "problems": sum(counts.get(s, 0) for s in PROBLEMS)}
