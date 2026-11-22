"""Read national LiDAR tiles, clip to the AOI and write native / ECEF / ENU LAZ files."""

from __future__ import annotations

import copy
import json
import math
import os
import platform
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import laspy
import numpy as np
import pyproj
from pyproj import CRS

from . import __version__
from . import crs as crsmod
from .aoi import AOI, parse_name
from .sources import ResolvedSource

# point format upgrade so every output is LAS 1.4 with an OGC WKT CRS
_PF_UPGRADE = {0: 6, 1: 6, 2: 7, 3: 7, 4: 9, 5: 10, 6: 6, 7: 7, 8: 8, 9: 9, 10: 10}

VLR_USER_ID = "PATCHWORK"


class CoverageError(RuntimeError):
    pass


class InputCrsMismatch(RuntimeError):
    pass


@dataclass
class ClipOptions:
    frames: tuple = ("native", "ecef", "enu")
    drop_classes: Optional[tuple] = None     # None -> dataset noise classes
    keep_classes: Optional[tuple] = None     # if set: keep only these classes
    geoid_grid_path: Optional[str] = None
    allow_no_geoid: bool = False
    allow_partial: bool = False
    ignore_file_crs: bool = False
    enu_origin: Optional[tuple] = None       # (lat, lon, h_ellipsoidal)
    itrf2020_epoch: Optional[float] = None
    chunk_size: int = 2_000_000
    xyz_scale: float = 1e-4                  # ECEF / ENU quantisation (m)
    compute_sha256: bool = True
    drop_withheld: bool = True               # LAS 'withheld' flag = point should be ignored
    expected_point_counts: Optional[dict] = None   # file name -> STAC pc:count (FR-5)
    expected_geoid_mean_m: Optional[tuple] = None  # (lo, hi) for the preset area (FR-2)
    qc_geojson: bool = True                  # qc/points_lonlat.geojson for the FR-8 overlay
    qc_max_points_per_class: int = 10000


# --------------------------------------------------------------------------
# input inspection and selection
# --------------------------------------------------------------------------

def _horizontal_epsg(c: Optional[CRS]) -> Optional[int]:
    if c is None:
        return None
    h = c.sub_crs_list[0] if c.is_compound else c
    try:
        return h.to_epsg(min_confidence=70)
    except Exception:
        return None


def inspect_file(path: str, with_sha: bool = False) -> dict:
    with laspy.open(path) as r:
        h = r.header
        try:
            file_crs = h.parse_crs()
        except Exception:
            file_crs = None
        info = {
            "path": os.path.abspath(path),
            "name": os.path.basename(path),
            "bytes": os.path.getsize(path),
            "las_version": f"{h.version.major}.{h.version.minor}",
            "point_format": h.point_format.id,
            "extra_dims": list(h.point_format.extra_dimension_names),
            "point_count": int(h.point_count),
            "mins": [float(v) for v in h.mins],
            "maxs": [float(v) for v in h.maxs],
            "scales": [float(v) for v in h.scales],
            "offsets": [float(v) for v in h.offsets],
            "file_crs_name": file_crs.name if file_crs is not None else None,
            "file_crs_horizontal_epsg": _horizontal_epsg(file_crs),
            "is_copc": any(getattr(v, "user_id", "") == "copc" for v in h.vlrs),
        }
    p = parse_name(path)
    info.update({"parsed_dataset": p.dataset, "tile_key": p.tile_key, "year": p.year,
                 "acquisition": p.acquisition})
    info["naming_check"] = check_naming(info)
    nb = nominal_bounds(info, "sw" if info["naming_check"] == "consistent_sw_rule" else "default")
    info["nominal_bounds"] = list(nb) if nb is not None else None
    if with_sha:
        from .stac import sha256_file
        info["sha256"] = sha256_file(path)
    return info


_NOMINAL_SIZE = {"pnoa-cob3": 1000.0, "pnoa-cob2": 2000.0, "lm-skog": 2500.0}


def nominal_bounds(info: dict, rule: str = "default"):
    """Tile extent implied by the file name (None if the name is not recognised).

    PNOA: EEE-NNNN read as the upper-left (NW) corner in km (assumption, ``rule='default'``)
          or, with ``rule='sw'``, as the lower-left (SW) corner (the alternative to test).
    Lantmäteriet: NNNNN_EEEE_25 = SW corner in hectometres (confirmed by STAC proj:bbox).
    """
    ds, key = info.get("parsed_dataset"), info.get("tile_key")
    if not ds or not key:
        return None
    size = _NOMINAL_SIZE[ds]
    if ds.startswith("pnoa"):
        e, n = key.split("-")
        x0, yk = float(e) * 1000.0, float(n) * 1000.0
        return (x0, yk, x0 + size, yk + size) if rule == "sw" else (x0, yk - size, x0 + size, yk)
    n, e, _ = key.split("_")
    x0, y0 = float(e) * 100.0, float(n) * 100.0
    return (x0, y0, x0 + size, y0 + size)


def _fits(info: dict, nb, tol: float) -> bool:
    mn, mx = info["mins"], info["maxs"]
    inside = (mn[0] >= nb[0] - tol and mn[1] >= nb[1] - tol and
              mx[0] <= nb[2] + tol and mx[1] <= nb[3] + tol)
    fill = ((min(mx[0], nb[2]) - max(mn[0], nb[0])) * (min(mx[1], nb[3]) - max(mn[1], nb[1]))
            / ((nb[2] - nb[0]) * (nb[3] - nb[1])))
    return inside and fill > 0.5


def check_naming(info: dict, tol: float = 1.0) -> str:
    """Compare header bounds with the tile implied by the file name.

    'consistent'          : fits the assumed rule (PNOA NW corner / Lantmäteriet SW corner)
    'consistent_sw_rule'  : PNOA only - fits the SW-corner reading instead (assumption wrong)
    'inconsistent'        : fits neither; 'unparsed': name not recognised
    """
    nb = nominal_bounds(info)
    if nb is None:
        return "unparsed"
    if _fits(info, nb, tol):
        return "consistent"
    if info.get("parsed_dataset", "").startswith("pnoa") and _fits(
            info, nominal_bounds(info, "sw"), tol):
        return "consistent_sw_rule"
    return "inconsistent"


def _bounds_overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def select_inputs(paths: list, dataset_key: str, native_bounds,
                  scan: Optional[str] = None, year: Optional[int] = None):
    """Pick one file per tile for the dataset (newest acquisition unless scan/year given).

    Returns (chosen_infos, skipped[(name, reason)]).
    """
    infos, skipped = [], []
    for p in sorted(paths):
        try:
            info = inspect_file(p)
        except Exception as exc:  # unreadable / not LAS
            skipped.append((os.path.basename(p), f"unreadable: {exc}"))
            continue
        if info["parsed_dataset"] and info["parsed_dataset"] != dataset_key:
            skipped.append((info["name"], f"belongs to dataset {info['parsed_dataset']}"))
            continue
        fb = (info["mins"][0], info["mins"][1], info["maxs"][0], info["maxs"][1])
        if not _bounds_overlap(fb, native_bounds):
            skipped.append((info["name"], "header bounds do not overlap the AOI"))
            continue
        if scan and (info["acquisition"] or "").lower().find(scan.lower()) < 0:
            skipped.append((info["name"], f"not scan {scan}"))
            continue
        if year and info["year"] and info["year"] != year:
            skipped.append((info["name"], f"not year {year}"))
            continue
        infos.append(info)

    by_tile: dict = {}
    for info in infos:
        key = info["tile_key"] or "bounds:{:.0f},{:.0f}".format(info["mins"][0], info["mins"][1])
        cur = by_tile.get(key)
        rank = (info["year"] or 0, info["acquisition"] or "", info["name"])
        if cur is None or rank > (cur["year"] or 0, cur["acquisition"] or "", cur["name"]):
            if cur is not None:
                skipped.append((cur["name"], f"older acquisition of tile {key}"))
            by_tile[key] = info
        else:
            skipped.append((info["name"], f"older acquisition of tile {key}"))
    return [by_tile[k] for k in sorted(by_tile)], skipped


def coverage(aoi: AOI, src: ResolvedSource, infos: list, spacing_m: float = 5.0,
             tol_m: float = 1.0) -> dict:
    """Fraction of AOI sample points that fall inside some input file's header bounds."""
    from pyproj import Transformer
    t = Transformer.from_crs(crsmod.GEOG2D, src.horizontal_crs, always_xy=True)
    if aoi.kind == "circle":
        frame = crsmod.EnuFrame(aoi.center_lat, aoi.center_lon, 0.0)
        r = aoi.radius_m
        g = np.arange(-r, r + spacing_m, spacing_m)
        ee, nn = np.meshgrid(g, g)
        m = ee ** 2 + nn ** 2 <= r ** 2
        X, Y, Z = frame.to_ecef(ee[m], nn[m], np.zeros(int(m.sum())))
        lon, lat, _ = crsmod.ecef_to_geog3d(X, Y, Z)
    else:
        mnx, mny, mxx, mxy = aoi.bbox
        step = spacing_m / 111000.0
        lon, lat = np.meshgrid(np.arange(mnx, mxx + step, step), np.arange(mny, mxy + step, step))
        lon, lat = lon.ravel(), lat.ravel()
    x, y = t.transform(lon, lat)
    x, y = np.asarray(x), np.asarray(y)
    inside = np.zeros(x.shape, bool)
    for info in infos:
        # nominal tile extent when the name agrees with the header, else the header bounds
        if info.get("naming_check", "").startswith("consistent") and info.get("nominal_bounds"):
            b = info["nominal_bounds"]
        else:
            b = (info["mins"][0], info["mins"][1], info["maxs"][0], info["maxs"][1])
        inside |= ((x >= b[0] - tol_m) & (x <= b[2] + tol_m) &
                   (y >= b[1] - tol_m) & (y <= b[3] + tol_m))
    frac = float(inside.mean()) if inside.size else 0.0
    out = {"samples": int(inside.size), "covered_fraction": frac, "spacing_m": spacing_m}
    if frac < 1.0:
        out["uncovered_native_bounds"] = [float(x[~inside].min()), float(y[~inside].min()),
                                          float(x[~inside].max()), float(y[~inside].max())]
    return out


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------

def _choose_scale(lo: np.ndarray, hi: np.ndarray, preferred: float) -> float:
    span = float(np.max(hi - lo)) if lo.size else 0.0
    s = preferred
    while span / 2.0 / s > 2.0e9:
        s *= 10.0
    return s


def _frame_vlr(frame_info: dict) -> laspy.VLR:
    data = json.dumps(frame_info, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return laspy.VLR(user_id=VLR_USER_ID, record_id=1, description="frame definition (JSON)",
                     record_data=data)


def _write_las(path: str, point_format, arr: np.ndarray, x, y, z, scale: float,
               crs: Optional[CRS], frame_info: dict, offsets=None) -> dict:
    x, y, z = (np.asarray(v, dtype=np.float64) for v in (x, y, z))
    hdr = laspy.LasHeader(point_format=point_format, version="1.4")
    if offsets is None:
        offsets = [math.floor(float(np.median(v))) if v.size else 0.0 for v in (x, y, z)]
    hdr.offsets = np.asarray(offsets, dtype=np.float64)
    hdr.scales = np.asarray(
        [_choose_scale(np.atleast_1d(v.min() if v.size else 0.0),
                       np.atleast_1d(v.max() if v.size else 0.0), scale) for v in (x, y, z)])
    hdr.generating_software = f"patchwork gt_lidar {__version__}"[:32]
    hdr.system_identifier = "PATCHWORK T-004"[:32]
    if crs is not None:
        hdr.add_crs(crs)
    hdr.vlrs.append(_frame_vlr(frame_info))
    out = laspy.LasData(hdr)
    out.points = laspy.ScaleAwarePointRecord(arr.copy(), hdr.point_format, hdr.scales, hdr.offsets)
    out.x, out.y, out.z = x, y, z
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    out.write(path)
    q = max(float(np.max(np.abs(np.asarray(out.x) - x))) if x.size else 0.0,
            float(np.max(np.abs(np.asarray(out.y) - y))) if y.size else 0.0,
            float(np.max(np.abs(np.asarray(out.z) - z))) if z.size else 0.0)
    return {"path": os.path.abspath(path), "point_count": int(x.size),
            "las_version": "1.4", "point_format": int(hdr.point_format.id),
            "scales": hdr.scales.tolist(), "offsets": hdr.offsets.tolist(),
            "crs": crs.to_string() if crs is not None else None,
            "max_quantisation_error_m": q,
            "bounds": ([float(x.min()), float(y.min()), float(z.min()),
                        float(x.max()), float(y.max()), float(z.max())] if x.size else None)}


# --------------------------------------------------------------------------
# main processing
# --------------------------------------------------------------------------

def clip(aoi: AOI, src: ResolvedSource, inputs: list, out_dir: str, region_id: str,
         opts: Optional[ClipOptions] = None, skipped: Optional[list] = None) -> dict:
    """Clip the chosen input files to the AOI and write outputs + meta.json.

    ``inputs`` are info dicts from ``select_inputs`` (or plain paths).
    """
    opts = opts or ClipOptions()
    infos = [i if isinstance(i, dict) else inspect_file(i) for i in inputs]
    if not infos:
        raise CoverageError("no input files")
    warnings_list = []

    # 1. CRS sanity: the file header CRS must agree with the dataset definition
    want = int(src.horizontal_crs.split(":")[1])
    for info in infos:
        got = info["file_crs_horizontal_epsg"]
        if got is None:
            warnings_list.append(f"{info['name']}: no recognisable CRS in header; using "
                                 f"{src.compound_crs} from the dataset definition")
        elif got != want:
            msg = (f"{info['name']}: header CRS EPSG:{got} != expected {src.horizontal_crs}")
            if not opts.ignore_file_crs:
                raise InputCrsMismatch(msg + " (use --ignore-file-crs to override)")
            warnings_list.append(msg)

    for info in infos:
        if info.get("naming_check") == "inconsistent":
            warnings_list.append(
                f"{info['name']}: header bounds do not match the tile implied by the file name "
                f"({info['nominal_bounds']}); naming assumption wrong? header bounds used")
        elif info.get("naming_check") == "consistent_sw_rule":
            warnings_list.append(
                f"{info['name']}: header bounds match the SW-corner reading of the name, not the "
                "assumed NW-corner one -> PNOA naming rule is SW; update README / tile names "
                "(the data itself is fine)")

    # 2. coverage
    cov = coverage(aoi, src, infos)
    if cov["covered_fraction"] < 0.999 and not opts.allow_partial:
        raise CoverageError(
            f"input tiles cover only {cov['covered_fraction']:.1%} of the AOI "
            f"(uncovered native bounds {cov.get('uncovered_native_bounds')}); "
            "download the missing tiles or pass --allow-partial")
    if cov["covered_fraction"] < 0.999:
        warnings_list.append(f"partial coverage {cov['covered_fraction']:.1%}")

    # 3. common output point format
    pf_ids = {_PF_UPGRADE[i["point_format"]] for i in infos}
    extras = {tuple(i["extra_dims"]) for i in infos}
    if len(pf_ids) != 1 or len(extras) != 1:
        raise ValueError(f"inputs have different point formats / extra dims: {pf_ids} {extras}")
    target_pf_id = pf_ids.pop()

    # 4. transforms
    nt = crsmod.native_to_geog3d(src.horizontal_crs, src.compound_crs, src.geoid_grid,
                                 opts.geoid_grid_path, opts.allow_no_geoid)
    if not nt.geoid_applied:
        warnings_list.append("GEOID NOT APPLIED: ellipsoidal h was set to the orthometric H "
                             "(error = geoid undulation, ~35-50 m). Do not use as ground truth.")
    # preflight: one point at the AOI centre, so a geoid grid that cannot be read (PROJ
    # network failure, wrong grid file) stops here with GeoidGridUnusable (exit code 3)
    cx, cy = aoi.native_center(src.horizontal_crs)
    nt.forward(np.array([cx]), np.array([cy]), np.array([0.0]))
    aoi_frame = crsmod.EnuFrame(aoi.center_lat, aoi.center_lon, 0.0)
    if opts.enu_origin is not None:
        out_frame = crsmod.EnuFrame(*[float(v) for v in opts.enu_origin])
    else:
        out_frame = aoi_frame
    nb = aoi.native_bounds(src.horizontal_crs, margin_m=2.0)
    drop = set(src.dataset.noise_classes if opts.drop_classes is None else opts.drop_classes)
    keep = set(opts.keep_classes) if opts.keep_classes else None

    # 5. stream inputs
    arrays, nat, ecef, kept_cls = [], [], [], []
    n_stats = {"min": math.inf, "max": -math.inf, "sum": 0.0, "n": 0}   # geoid N = h - H
    stats = {"read": 0, "in_native_box": 0, "dropped_in_box_by_class": {},
             "dropped_in_box_withheld": 0, "kept": 0}
    point_format = None
    for info in infos:
        with laspy.open(info["path"]) as reader:
            for ch in reader.chunk_iterator(opts.chunk_size):
                stats["read"] += len(ch)
                x, y, z = np.asarray(ch.x), np.asarray(ch.y), np.asarray(ch.z)
                m = (x >= nb[0]) & (x <= nb[2]) & (y >= nb[1]) & (y <= nb[3])
                stats["in_native_box"] += int(m.sum())
                if not m.any():
                    continue
                cls = np.asarray(ch.classification)
                mc = np.ones_like(m)
                if keep is not None:
                    mc &= np.isin(cls, list(keep))
                if drop:
                    mc &= ~np.isin(cls, list(drop))
                dropped = cls[m & ~mc]
                for c in np.unique(dropped):
                    k = str(int(c))
                    d = stats["dropped_in_box_by_class"]
                    d[k] = d.get(k, 0) + int(np.sum(dropped == c))
                if opts.drop_withheld:
                    wh = np.asarray(ch.withheld).astype(bool)
                    stats["dropped_in_box_withheld"] += int(np.sum(m & mc & wh))
                    mc &= ~wh
                m &= mc
                if not m.any():
                    continue
                xs, ys, zs = x[m], y[m], z[m]
                lon, lat, h = nt.forward(xs, ys, zs)
                X, Y, Z = crsmod.geog3d_to_ecef(lon, lat, h)
                if aoi.kind == "circle":
                    e, n, _ = aoi_frame.from_ecef(X, Y, Z)
                    fm = e * e + n * n <= aoi.radius_m ** 2
                else:
                    mnx, mny, mxx, mxy = aoi.bbox
                    fm = (lon >= mnx) & (lon <= mxx) & (lat >= mny) & (lat <= mxy)
                if not fm.any():
                    continue
                sub = ch[m][fm]
                if (reader.header.point_format.id != target_pf_id
                        or reader.header.version.minor < 4):
                    tmp = laspy.LasData(header=copy.deepcopy(reader.header), points=sub)
                    tmp = laspy.convert(tmp, point_format_id=target_pf_id, file_version="1.4")
                    point_format = tmp.point_format
                    arrays.append(np.asarray(tmp.points.array).copy())
                else:
                    point_format = reader.header.point_format
                    arrays.append(np.asarray(sub.array).copy())
                nat.append(np.vstack([xs[fm], ys[fm], zs[fm]]))
                ecef.append(np.vstack([X[fm], Y[fm], Z[fm]]))
                kept_cls.append(cls[m][fm].astype(np.uint8))
                N = h[fm] - zs[fm]
                n_stats["min"] = min(n_stats["min"], float(N.min()))
                n_stats["max"] = max(n_stats["max"], float(N.max()))
                n_stats["sum"] += float(N.sum())
                n_stats["n"] += int(N.size)

    if not arrays:
        raise CoverageError("no points inside the AOI after filtering")
    arr = np.concatenate(arrays)
    del arrays
    nat = np.hstack(nat)
    ecef_xyz = np.hstack(ecef)
    del ecef
    kept_cls = np.concatenate(kept_cls)
    stats["kept"] = int(arr.shape[0])
    uniq, cnt = np.unique(kept_cls, return_counts=True)
    class_counts = {str(int(c)): int(n) for c, n in zip(uniq, cnt)}
    height_sanity = _height_sanity(nat[2], kept_cls, src)

    # 6. outputs
    os.makedirs(out_dir, exist_ok=True)
    stem = f"{region_id}_{src.key}_{aoi.label()}"
    outputs = {}
    first = infos[0]
    if "native" in opts.frames:
        outputs["native"] = _write_las(
            os.path.join(out_dir, "clip", f"{stem}_native.laz"), point_format, arr,
            nat[0], nat[1], nat[2], min(first["scales"]), CRS(src.compound_crs),
            {"frame": "native", "crs": src.compound_crs,
             "height": src.dataset.height_reference}, offsets=first["offsets"])
    if "ecef" in opts.frames:
        X, Y, Z = ecef_xyz
        ecef_crs, ecef_info = CRS(crsmod.ECEF), {
            "frame": "ecef", "crs": crsmod.ECEF,
            "note": "ETRS89 geocentric; = WGS 84 ECEF within 1 m (EPSG:1149 null transformation)"}
        if opts.itrf2020_epoch is not None:
            X, Y, Z, defn = crsmod.to_itrf2020(X, Y, Z, opts.itrf2020_epoch)
            ecef_crs = CRS(crsmod.ITRF2020_ECEF)
            ecef_info = {"frame": "ecef", "crs": crsmod.ITRF2020_ECEF,
                         "epoch": opts.itrf2020_epoch, "pipeline": defn,
                         "assumption": "national ETRS89 realisation ~ ETRF2000"}
        name = (f"{stem}_ecef.laz" if opts.itrf2020_epoch is None
                else f"{stem}_ecef-itrf2020-e{opts.itrf2020_epoch:g}.laz")
        outputs["ecef"] = _write_las(os.path.join(out_dir, "clip", name), point_format, arr,
                                     X, Y, Z, opts.xyz_scale, ecef_crs, ecef_info)
    if "enu" in opts.frames:
        e = np.vstack(out_frame.from_ecef(*ecef_xyz))      # ETRS89 ECEF -> ENU
        outputs["enu"] = _write_las(os.path.join(out_dir, "clip", f"{stem}_enu.laz"),
                                    point_format, arr, e[0], e[1], e[2], opts.xyz_scale, None,
                                    {"frame": "enu", **out_frame.as_dict()}, offsets=[0, 0, 0])
    if opts.qc_geojson:
        outputs["qc_geojson"] = _write_qc_geojson(
            os.path.join(out_dir, "qc", f"{stem}_points_lonlat.geojson"), ecef_xyz, nat[2],
            kept_cls, opts.qc_max_points_per_class, src)

    if opts.compute_sha256:
        from .stac import sha256_file
        for info in infos:
            info.setdefault("sha256", sha256_file(info["path"]))
        for o in outputs.values():
            o["sha256"] = sha256_file(o["path"])

    area = (math.pi * aoi.radius_m ** 2) if aoi.kind == "circle" else None
    geoid_stats = ({"min": n_stats["min"], "mean": n_stats["sum"] / n_stats["n"],
                    "max": n_stats["max"]} if n_stats["n"] else None)
    meta = {
        "schema": "patchwork.gt_lidar.meta/v1",
        "tool": f"gt_lidar {__version__}",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "region_id": region_id,
        "dataset": src.key,
        "dataset_title": src.dataset.title,
        "aoi": aoi.as_dict(),
        "aoi_native_bounds_with_margin": list(nb),
        "native_crs": src.compound_crs,
        "inputs": infos,
        "skipped_inputs": [{"name": n, "reason": r} for n, r in (skipped or [])],
        "coverage": cov,
        "class_filter": {"dropped": sorted(drop), "kept_only": sorted(keep) if keep else None},
        "counts": stats,
        "kept_class_counts": class_counts,
        "height_sanity": height_sanity,
        "density_points_per_m2": (stats["kept"] / area) if area else None,
        "transform": {
            "native_to_etrs89_geog3d": nt.description,
            "proj_definitions": nt.definitions,
            "geoid_applied": nt.geoid_applied,
            "geoid_grid": nt.geoid_grid,
            "geoid_undulation_m": geoid_stats,
            "etrs89_vs_wgs84": "EPSG:1149 null transformation, 1 m accuracy",
            "itrf2020_epoch": opts.itrf2020_epoch,
        },
        "enu_frame": out_frame.as_dict(),
        "outputs": outputs,
        "warnings": warnings_list,
        "versions": {"python": platform.python_version(), "laspy": laspy.__version__,
                     "pyproj": pyproj.__version__, "proj": pyproj.proj_version_str,
                     "numpy": np.__version__},
    }
    meta["first_run_checks"] = first_run_checks(meta, src, opts)
    with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


# --------------------------------------------------------------------------
# first-run sanity information (README 6 / QA review 1, FR list)
# --------------------------------------------------------------------------

GROUND_CLASS = 2
BUILDING_CLASS = 6


def _height_sanity(H: np.ndarray, cls: np.ndarray, src: ResolvedSource) -> dict:
    """Orthometric heights of kept points (FR-7: compare ground median with a topo map)."""
    def q(v):
        if v.size == 0:
            return None
        p = np.percentile(v, [5, 50, 95])
        return {"n": int(v.size), "p05": float(p[0]), "median": float(p[1]), "p95": float(p[2])}
    return {
        "height_system": src.dataset.height_reference,
        "note": "native z = orthometric/normal height H (not ellipsoidal)",
        "ground_class": GROUND_CLASS,
        "ground_H_m": q(H[cls == GROUND_CLASS]),
        "all_H_m": q(H),
    }


def _write_qc_geojson(path: str, ecef_xyz: np.ndarray, H: np.ndarray, cls: np.ndarray,
                      max_per_class: int, src: ResolvedSource) -> dict:
    """Sub-sampled points in WGS84/ETRS89 lon/lat for a quick overlay on OSM building outlines
    (FR-8, e.g. QGIS + OpenStreetMap layer). Classes: 2 ground, 6 building (PNOA), 1
    unclassified (Lantmäteriet has no building class: buildings and trees are class 1)."""
    feats = []
    rng = np.random.default_rng(0)
    for c in (GROUND_CLASS, BUILDING_CLASS, 1):
        idx = np.flatnonzero(cls == c)
        if idx.size > max_per_class:
            idx = np.sort(rng.choice(idx, max_per_class, replace=False))
        if idx.size == 0:
            continue
        lon, lat, _ = crsmod.ecef_to_geog3d(ecef_xyz[0][idx], ecef_xyz[1][idx], ecef_xyz[2][idx])
        for lo, la, hh in zip(lon, lat, H[idx]):
            feats.append({"type": "Feature",
                          "geometry": {"type": "Point", "coordinates": [round(float(lo), 8),
                                                                        round(float(la), 8)]},
                          "properties": {"class": int(c), "H": round(float(hh), 2)}})
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection",
                   "name": "gt_lidar QC sample (lon/lat ETRS89 ~ WGS84)",
                   "features": feats}, f, separators=(",", ":"))
    return {"path": os.path.abspath(path), "point_count": len(feats),
            "use": "FR-8: overlay on OSM building outlines (QGIS); expect < 1 m offset",
            "classes": "2 ground, 6 building, 1 unclassified"}


def _chk(cid, what, expected, observed, ok):
    status = "manual" if ok is None else ("ok" if ok else "check")
    return {"id": cid, "what": what, "expected": expected, "observed": observed,
            "status": status}


def first_run_checks(meta: dict, src: ResolvedSource, opts: ClipOptions) -> list:
    """Automatable part of the first-run checklist (README 6). 'check' = look at it before
    using the data as ground truth; 'manual' = needs a human (topo map, OSM overlay)."""
    ds = src.dataset
    out = []
    g = meta["transform"]["geoid_undulation_m"]
    if g:
        lo, hi = ds.geoid_plausible_m or (-1e9, 1e9)
        exp = f"{lo:g}..{hi:g} m (country-wide plausibility)"
        ok = lo <= g["mean"] <= hi
        if opts.expected_geoid_mean_m:
            elo, ehi = opts.expected_geoid_mean_m
            exp = f"mean {elo:g}..{ehi:g} m (QA, real PROJ grid)"
            ok = elo <= g["mean"] <= ehi
        out.append(_chk("FR-2", "geoid undulation N = h - H", exp,
                        f"mean {g['mean']:.3f} (min {g['min']:.3f}, max {g['max']:.3f})",
                        ok and meta["transform"]["geoid_applied"]))
    want = int(src.horizontal_crs.split(":")[1])
    epsg = sorted({i["file_crs_horizontal_epsg"] for i in meta["inputs"]}, key=str)
    names = sorted({i.get("naming_check") for i in meta["inputs"]}, key=str)
    out.append(_chk("FR-4", "header CRS EPSG and file-name/extent agreement",
                    f"EPSG {want}; naming 'consistent'", f"EPSG {epsg}; naming {names}",
                    epsg == [want] and names == ["consistent"]))
    ver, pf, copc = ds.las_expected or (None, None, None)
    obs, ok = [], True
    for i in meta["inputs"]:
        o = f"{i['name']}: LAS {i['las_version']} fmt {i['point_format']} copc={i['is_copc']}"
        if ver and i["las_version"] != ver:
            ok = False
        if pf is not None and i["point_format"] != pf:
            ok = False
        if copc is not None and i["is_copc"] != copc:
            ok = False
        exp_n = (opts.expected_point_counts or {}).get(i["name"])
        if exp_n is not None:
            o += f" points {i['point_count']} vs STAC {exp_n}"
            ok = ok and i["point_count"] == exp_n
        obs.append(o)
    out.append(_chk("FR-5", "input headers",
                    f"LAS {ver or 'any'} fmt {pf if pf is not None else 'any'} "
                    f"copc={copc if copc is not None else 'any'}; point count = STAC pc:count",
                    obs, ok))
    d = meta["density_points_per_m2"]
    if d is not None and ds.density_expected:
        lo, hi = ds.density_expected
        inbox = max(meta["counts"]["in_native_box"], 1)
        noise = sum(v for k, v in meta["counts"]["dropped_in_box_by_class"].items()
                    if int(k) in ds.noise_classes) / inbox
        out.append(_chk("FR-6", "kept density (all returns, noise removed) and noise share",
                        f"{lo:g}..{hi if hi is not None else 'inf'} pts/m2; noise <= 5 %",
                        f"{d:.2f} pts/m2; noise {noise:.1%}",
                        (d >= lo) and (hi is None or d <= hi) and noise <= 0.05))
    gh = meta["height_sanity"]["ground_H_m"]
    out.append(_chk("FR-7", "ground (class 2) orthometric height H vs topographic map",
                    "difference < 2 m (tens of m = height datum mix-up)",
                    f"median {gh['median']:.2f} m (p05 {gh['p05']:.2f}, p95 {gh['p95']:.2f})"
                    if gh else "no ground points", None))
    out.append(_chk("FR-8", "horizontal absolute position: qc GeoJSON over OSM buildings",
                    "offset < 1 m", meta["outputs"].get("qc_geojson", {}).get("path"), None))
    out.append(_chk("FR-3", "processing warnings", "none", meta["warnings"],
                    len(meta["warnings"]) == 0))
    return out
