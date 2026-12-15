"""Synthetic airborne LiDAR for the rehearsal, cut by the real T-004 tool (tools/gt_lidar clip).

For every outdoor place: the scene's surfaces are sampled at airborne-like densities (ground and roofs
~2 pts/m2, facades ~0.3 pts/m2, no cars, no indoor), moved from the place's local ENU to SWEREF 99 TM +
RH 2000 heights (synthetic analytic geoid ``gtlidar.synthetic.geoid_malmo``) and written as a
Lantmaeteriet-named 2.5 km tile (plus a 20 m background ground grid so the tile covers the area).
Then ``fetch.py plan --center --radius --name se-malmo-<place>`` and ``fetch.py clip`` run unchanged.
"""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
GT_TOOL = REPO / "tools" / "gt_lidar"
H_GROUND = 10.0  # orthometric ground height of every synthetic place (Malmo: a few metres)
RADIUS_M = 250  # area radius: the 150 m start disk of p0_eval 5.5 (check-coverage) must fit around starts near the centre


def _gtlidar():
    if str(GT_TOOL) not in sys.path:
        sys.path.insert(0, str(GT_TOOL))
    from gtlidar import cli, synthetic

    return cli, synthetic


def geoid_grid(path: Path) -> Path:
    _, synthetic = _gtlidar()
    path.parent.mkdir(parents=True, exist_ok=True)
    synthetic.write_gtx(str(path), 55.0, 12.0, 0.25, 0.25, 9, 9, synthetic.geoid_malmo)
    return path


def place_points_native(place, rng):
    """(x, y, H, cls) in EPSG:3006 / RH2000 for one place."""
    from pyproj import Transformer

    from tools.sim import world
    from tools.sim.capture import enu_to_latlon

    _, synthetic = _gtlidar()
    P, _, L = world.sample_surface(place, 0.0, rng, lidar=True)
    n0 = float(synthetic.geoid_malmo(place.lat, place.lon))
    lat, lon, h = enu_to_latlon(place.lat, place.lon, P, h0=H_GROUND + n0)
    H = h - synthetic.geoid_malmo(lat, lon)
    x, y = Transformer.from_crs("EPSG:4258", "EPSG:3006", always_xy=True).transform(lon, lat)
    return np.asarray(x), np.asarray(y), np.asarray(H), L.astype(np.uint8)


def tile_index(x, y):
    return int(np.floor(y / 2500.0) * 25), int(np.floor(x / 2500.0) * 25)  # N/100, E/100 of the SW corner


def write_tiles(places, out_dir: Path, rng, scan: str = "25a003") -> dict:
    """One synthetic Lantmaeteriet tile per 2.5 km cell that holds a place. Returns {tile_name: path}."""
    import laspy
    from pyproj import CRS

    parts, cells = [], set()
    for pl in places:
        x, y, H, c = place_points_native(pl, rng)
        parts.append((x, y, H, c))
        cx, cy = float(np.mean(x)), float(np.mean(y))
        for dx in (-RADIUS_M - 150, 0, RADIUS_M + 150):  # every tile the evaluation circle (+ margin) touches
            for dy in (-RADIUS_M - 150, 0, RADIUS_M + 150):
                cells.add(tile_index(cx + dx, cy + dy))
    per = {cell: parts for cell in cells}
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles = {}
    for (nn, ee), parts in per.items():
        x0, y0 = ee * 100.0, nn * 100.0
        g = np.arange(10.0, 2500.0, 20.0)
        gx, gy = np.meshgrid(x0 + g, y0 + g)
        bx, by = gx.ravel(), gy.ravel()
        x = np.concatenate([bx] + [p[0] for p in parts])
        y = np.concatenate([by] + [p[1] for p in parts])
        H = np.concatenate([np.full(bx.size, H_GROUND)] + [p[2] for p in parts])
        c = np.concatenate([np.full(bx.size, 2, np.uint8)] + [p[3] for p in parts])
        inside = (x >= x0) & (x < x0 + 2500) & (y >= y0) & (y < y0 + 2500)
        x, y, H, c = x[inside], y[inside], H[inside], c[inside]
        hdr = laspy.LasHeader(point_format=6, version="1.4")
        hdr.scales = np.array([0.01, 0.01, 0.01])
        hdr.offsets = np.array([np.floor(x0 / 1000) * 1000, np.floor(y0 / 1000) * 1000, 0.0])
        hdr.add_crs(CRS("EPSG:5845"))
        las = laspy.LasData(hdr)
        las.x, las.y, las.z = x, y, H
        las.classification = c
        name = f"y{scan}-{nn}_{ee}_25.copc.laz"
        las.write(str(out_dir / name))
        tiles[name] = out_dir / name
    return tiles


def _run(args) -> tuple[int, str]:
    cli, _ = _gtlidar()
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            rc = cli.main([str(a) for a in args])
        except SystemExit as exc:  # argparse
            rc = int(exc.code or 0)
    return rc, buf.getvalue()


def build_areas(places, gt_root: Path, tiles: dict, grid: Path, region: str = "se-malmo") -> dict:
    """plan + clip per outdoor place -> <gt_root>/se-malmo-<place>/clip/*_enu.laz. Returns per-area status."""
    out = {}
    for pl in places:
        name = f"{region}-{pl.key}"
        center = f"{pl.lat:.6f},{pl.lon:.6f}"
        rc, log = _run(["plan", "--center", center, "--radius", RADIUS_M, "--dataset", "lm-skog", "--name", name, "--out-root", gt_root])
        raw = gt_root / name / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for tname, tp in tiles.items():
            dst = raw / tname
            if not dst.exists():
                os.link(tp, dst) if hasattr(os, "link") else dst.write_bytes(tp.read_bytes())
        rc2, log2 = _run(["clip", "--center", center, "--radius", RADIUS_M, "--dataset", "lm-skog", "--name", name, "--out-root", gt_root,
                          "--geoid-grid", grid, "--frames", "enu", "--no-qc"])
        meta = gt_root / name / "meta.json"
        fr = json.loads(meta.read_text()).get("first_run_checks") if meta.is_file() else None
        out[name] = {"plan_rc": rc, "clip_rc": rc2, "log_tail": (log + log2)[-600:], "first_run_checks": fr}
    return out


def preset_plan(gt_root: Path) -> int:
    """The preset r500 area only (what exists before the per-place areas are added)."""
    rc, _ = _run(["plan", "--region", "se-malmo", "--out-root", gt_root])
    return rc


def check_coverage(gt_root: Path, sessions: Path, region: str = "se-malmo") -> tuple[int, dict]:
    rep = gt_root / "coverage_check.json"
    rc, log = _run(["check-coverage", "--region", region, "--out-root", gt_root, "--sessions", sessions, "--no-inbox", "--report", rep])
    return rc, (json.loads(rep.read_text()) if rep.is_file() else {"log": log[-800:]})
