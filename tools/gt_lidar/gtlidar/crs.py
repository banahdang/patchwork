"""Coordinate transformations: national CRS -> ETRS89 (lon, lat, h) -> ECEF -> ENU.

Frames used by the tool
-----------------------
native : the source's projected CRS + orthometric/normal height
         (PNOA Mallorca: EPSG:25831+9392, Lantmäteriet: EPSG:5845)
geog3d : ETRS89 geographic 3D, ellipsoidal height (EPSG:4937)
ecef   : ETRS89 geocentric (EPSG:4936). EPSG treats ETRS89 -> WGS 84 as a null
         transformation with 1 m accuracy (EPSG:1149), so this is also the
         "WGS84 ECEF" frame at the 1 m level. See ``to_itrf2020`` for the
         time-dependent alternative.
enu    : local East-North-Up tangent frame at a chosen origin (GRS80 ellipsoid).

The orthometric -> ellipsoidal step needs a geoid grid. PROJ silently falls
back to a "ballpark" vertical transformation (no geoid at all, ~50 m error in
Mallorca) when the grid file is missing, so this module checks grid
availability explicitly and raises ``GeoidGridMissing`` instead.
"""

from __future__ import annotations

import os
import warnings
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
import pyproj
from pyproj import Transformer
from pyproj.transformer import TransformerGroup

GEOG3D = "EPSG:4937"   # ETRS89 geographic 3D
GEOG2D = "EPSG:4258"   # ETRS89 geographic 2D
ECEF = "EPSG:4936"     # ETRS89 geocentric
ETRF2000_ECEF = "EPSG:7930"
ITRF2020_ECEF = "EPSG:9988"

# GRS80 (used by ETRS89)
GRS80_A = 6378137.0
GRS80_F = 1.0 / 298.257222101


class GeoidGridMissing(RuntimeError):
    """The geoid grid needed for orthometric -> ellipsoidal heights is not installed."""


class GeoidGridUnusable(GeoidGridMissing):
    """A geoid grid was selected but returned no value (network fetch failed, or the
    grid does not cover the area). Subclass of GeoidGridMissing -> same exit code 3."""


def _geoid_failure(lon, lat, h, grid_label: str) -> None:
    """Raise GeoidGridUnusable if the horizontal part is fine but heights are not."""
    lon, lat, h = (np.atleast_1d(np.asarray(v, dtype=float)) for v in (lon, lat, h))
    bad = ~np.isfinite(h)
    if not bad.any():
        return
    ok_h = np.isfinite(lon[bad]) & np.isfinite(lat[bad])
    if not ok_h.any():
        return       # horizontal failure too -> generic error from _finite_or_raise
    net = pyproj.network.is_network_enabled()
    where = (f"lon {np.nanmin(lon[bad]):.5f}..{np.nanmax(lon[bad]):.5f}, "
             f"lat {np.nanmin(lat[bad]):.5f}..{np.nanmax(lat[bad]):.5f}")
    cause = ("PROJ network is ON, so the grid was to be fetched from the PROJ CDN and that "
             "download failed (no internet / proxy / blocked host)" if net else
             "the grid file does not cover this area (wrong grid?) or is damaged")
    raise GeoidGridUnusable(
        f"Geoid grid {grid_label} gave no value at {int(bad.sum())} point(s) ({where}). "
        f"Likely cause: {cause}. Fix: run `python fetch.py grids` on a machine with "
        "internet (installs the grids locally), or pass --geoid-grid with the right file.")


@dataclass
class NativeTransform:
    """Callable wrapper around native -> geog3d with provenance information."""

    forward: Callable          # (x, y, H) -> (lon, lat, h)
    inverse: Callable          # (lon, lat, h) -> (x, y, H)
    description: str
    geoid_applied: bool
    geoid_grid: Optional[str]
    definitions: list = field(default_factory=list)


def _finite_or_raise(*arrays, what: str):
    for a in arrays:
        a = np.asarray(a)
        if not np.all(np.isfinite(a)):
            bad = int(np.count_nonzero(~np.isfinite(a)))
            raise ValueError(f"{what}: {bad} non-finite coordinates (outside grid / CRS area?)")


def _vgridshift_pipeline(grid_path: str) -> Transformer:
    """Orthometric -> ellipsoidal: h = H + N(lon, lat), N read from a PROJ grid file."""
    p = ("+proj=pipeline "
         "+step +proj=unitconvert +xy_in=deg +xy_out=rad "
         f"+step +proj=vgridshift +grids={grid_path} +multiplier=1 "
         "+step +proj=unitconvert +xy_in=rad +xy_out=deg")
    return Transformer.from_pipeline(p)


def grid_available(grid_name: str) -> bool:
    """True if PROJ can open the grid (local file or PROJ network enabled)."""
    try:
        Transformer.from_pipeline(
            f"+proj=vgridshift +grids={grid_name} +multiplier=1")
    except pyproj.exceptions.ProjError:
        return False
    return True


def native_to_geog3d(horizontal_crs: str, compound_crs: str,
                     geoid_grid_name: Optional[str] = None,
                     geoid_grid_path: Optional[str] = None,
                     allow_no_geoid: bool = False) -> NativeTransform:
    """Build native (x, y, H) <-> ETRS89 (lon, lat, h) transforms.

    - ``geoid_grid_path`` given: horizontal EPSG transform + explicit vgridshift on that
      file (used by tests with a synthetic grid, or to force a specific grid file).
    - otherwise: the EPSG compound CRS operation chosen by PROJ; raises
      ``GeoidGridMissing`` unless the best (grid-based) operation is available.
    - ``allow_no_geoid``: keep H as h (WRONG by the geoid undulation, ~35-50 m);
      only for debugging, recorded in meta.json.
    """
    hor_fwd = Transformer.from_crs(horizontal_crs, GEOG2D, always_xy=True, only_best=True)
    hor_inv = Transformer.from_crs(GEOG2D, horizontal_crs, always_xy=True, only_best=True)

    if geoid_grid_path is not None:
        if not os.path.exists(geoid_grid_path):
            raise GeoidGridMissing(f"geoid grid file not found: {geoid_grid_path}")
        vt = _vgridshift_pipeline(os.path.abspath(geoid_grid_path))

        label = os.path.basename(geoid_grid_path)

        def fwd(x, y, z):
            lon, lat = hor_fwd.transform(x, y)
            _, _, h = vt.transform(lon, lat, z)
            _geoid_failure(lon, lat, h, label)
            _finite_or_raise(lon, lat, h, what="native->geog3d")
            return np.asarray(lon), np.asarray(lat), np.asarray(h)

        def inv(lon, lat, h):
            _, _, z = vt.transform(lon, lat, h, direction="INVERSE")
            x, y = hor_inv.transform(lon, lat)
            _finite_or_raise(x, y, z, what="geog3d->native")
            return np.asarray(x), np.asarray(y), np.asarray(z)

        return NativeTransform(fwd, inv,
                               f"{hor_fwd.description} + vgridshift({os.path.basename(geoid_grid_path)})",
                               True, os.path.abspath(geoid_grid_path),
                               [hor_fwd.definition, vt.definition])

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")   # pyproj warns about the missing grid; we raise below
        group = TransformerGroup(compound_crs, GEOG3D, always_xy=True)
    if group.best_available and group.transformers:
        t = group.transformers[0]
        t_inv = Transformer.from_crs(GEOG3D, compound_crs, always_xy=True, only_best=True)

        def fwd(x, y, z):
            lon, lat, h = t.transform(x, y, z)
            if not np.all(np.isfinite(h)):
                lon2, lat2 = hor_fwd.transform(x, y)      # tell geoid from CRS failures
                _geoid_failure(lon2, lat2, h, geoid_grid_name or "(PROJ choice)")
            _finite_or_raise(lon, lat, h, what="native->geog3d")
            return np.asarray(lon), np.asarray(lat), np.asarray(h)

        def inv(lon, lat, h):
            x, y, z = t_inv.transform(lon, lat, h)
            _finite_or_raise(x, y, z, what="geog3d->native")
            return np.asarray(x), np.asarray(y), np.asarray(z)

        return NativeTransform(fwd, inv, t.description, True,
                               geoid_grid_name, [t.definition])

    missing = sorted({g.short_name for op in group.unavailable_operations for g in op.grids})
    if not allow_no_geoid:
        raise GeoidGridMissing(
            f"Geoid grid(s) {missing or [geoid_grid_name]} needed for {compound_crs} -> "
            f"{GEOG3D} are not installed. Run `python fetch.py grids` (downloads from "
            "cdn.proj.org into the PROJ user data dir), set PROJ_NETWORK=ON, or pass "
            "--geoid-grid PATH.")

    def fwd(x, y, z):
        lon, lat = hor_fwd.transform(x, y)
        return np.asarray(lon), np.asarray(lat), np.asarray(z, dtype=float).copy()

    def inv(lon, lat, h):
        x, y = hor_inv.transform(lon, lat)
        return np.asarray(x), np.asarray(y), np.asarray(h, dtype=float).copy()

    return NativeTransform(fwd, inv, f"{hor_fwd.description} + NO GEOID (h := H)",
                           False, None, [hor_fwd.definition])


# --------------------------------------------------------------------------
# geographic <-> ECEF
# --------------------------------------------------------------------------

_T_G2E = Transformer.from_crs(GEOG3D, ECEF, always_xy=True)
_T_E2G = Transformer.from_crs(ECEF, GEOG3D, always_xy=True)


def geog3d_to_ecef(lon, lat, h):
    X, Y, Z = _T_G2E.transform(lon, lat, h)
    _finite_or_raise(X, Y, Z, what="geog3d->ecef")
    return np.asarray(X), np.asarray(Y), np.asarray(Z)


def ecef_to_geog3d(X, Y, Z):
    lon, lat, h = _T_E2G.transform(X, Y, Z)
    return np.asarray(lon), np.asarray(lat), np.asarray(h)


# --------------------------------------------------------------------------
# ENU
# --------------------------------------------------------------------------

def enu_rotation(lat0_deg: float, lon0_deg: float) -> np.ndarray:
    """Rotation matrix R so that enu = R @ (ecef - ecef0)."""
    lat = np.radians(lat0_deg)
    lon = np.radians(lon0_deg)
    sl, cl = np.sin(lat), np.cos(lat)
    so, co = np.sin(lon), np.cos(lon)
    return np.array([
        [-so, co, 0.0],
        [-sl * co, -sl * so, cl],
        [cl * co, cl * so, sl],
    ])


@dataclass
class EnuFrame:
    lat0: float
    lon0: float
    h0: float

    def __post_init__(self):
        X0, Y0, Z0 = geog3d_to_ecef(self.lon0, self.lat0, self.h0)
        self.origin_ecef = np.array([float(X0), float(Y0), float(Z0)])
        self.R = enu_rotation(self.lat0, self.lon0)

    def from_ecef(self, X, Y, Z):
        d = np.vstack([np.asarray(X) - self.origin_ecef[0],
                       np.asarray(Y) - self.origin_ecef[1],
                       np.asarray(Z) - self.origin_ecef[2]])
        e, n, u = self.R @ d
        return e, n, u

    def to_ecef(self, e, n, u):
        d = self.R.T @ np.vstack([np.asarray(e), np.asarray(n), np.asarray(u)])
        return (d[0] + self.origin_ecef[0], d[1] + self.origin_ecef[1],
                d[2] + self.origin_ecef[2])

    def as_dict(self) -> dict:
        return {
            "definition": "enu = R @ (ecef_etrs89 - origin_ecef); GRS80 ellipsoid",
            "origin_lat_deg": self.lat0,
            "origin_lon_deg": self.lon0,
            "origin_h_ellipsoidal_m": self.h0,
            "origin_ecef_m": self.origin_ecef.tolist(),
            "R_ecef_to_enu": self.R.tolist(),
            "proj_equivalent": (f"+proj=topocentric +ellps=GRS80 +X_0={self.origin_ecef[0]:.4f} "
                                f"+Y_0={self.origin_ecef[1]:.4f} +Z_0={self.origin_ecef[2]:.4f}"),
            "up_axis": ("u is measured along the ellipsoid normal at the origin from a plane at "
                        f"ellipsoidal height {self.h0:g} m: u ~ ELLIPSOIDAL height - {self.h0:g} "
                        "(minus earth curvature, ~2 cm at 500 m). It is NOT orthometric H: "
                        "u ~ H + N (Sa Pobla N ~ 48.95 m, Malmö N ~ 35.70 m) when h0 = 0. "
                        "Use --enu-origin LAT,LON,H_ELL to move the zero."),
        }


# --------------------------------------------------------------------------
# Optional: ETRS89 ECEF -> ITRF2020 at an observation epoch
# --------------------------------------------------------------------------

def to_itrf2020(X, Y, Z, epoch: float):
    """ETRS89 ECEF -> ITRF2020 ECEF at ``epoch`` (decimal year).

    Assumes the national ETRS89 realisation is close to ETRF2000 (cm level). This
    moves points by ~0.9 m in 2026 (plate motion since 1989), which matters when
    the reconstruction was georeferenced with phone GNSS (WGS 84 ~ ITRF, current
    epoch) and absolute position error is evaluated.
    """
    t = Transformer.from_crs(ETRF2000_ECEF, ITRF2020_ECEF, always_xy=True)
    ep = np.full(np.shape(X), float(epoch))
    x2, y2, z2, _ = t.transform(X, Y, Z, ep)
    return np.asarray(x2), np.asarray(y2), np.asarray(z2), t.definition


def scale_factor(horizontal_crs: str, lon: float, lat: float) -> float:
    """Point scale factor of a projected CRS (used to size the native search radius)."""
    f = pyproj.Proj(horizontal_crs).get_factors(lon, lat)
    return float(f.meridional_scale)
