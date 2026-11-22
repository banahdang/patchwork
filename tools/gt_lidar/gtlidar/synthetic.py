"""Synthetic LAS/LAZ tiles and geoid grids for tests (and for QA re-measurement).

Nothing here touches the network. Heights follow a known analytic function so the
expected ellipsoidal height of every point is known exactly.
"""

from __future__ import annotations

import struct
from typing import Callable, Optional

import laspy
import numpy as np
from pyproj import CRS


def terrain_H(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Orthometric test terrain: gentle slope + 8 m 'buildings' on a 100 m checkerboard."""
    base = 10.0 + 0.002 * (x % 10000.0) + 0.001 * (y % 10000.0)
    bld = ((np.floor(x / 100.0) + np.floor(y / 100.0)) % 7 == 0)
    return base + 8.0 * bld


def make_tile(path: str, compound_crs: Optional[str], x0: float, y0: float, size: float,
              spacing: float = 5.0, version: str = "1.4", point_format: int = 6,
              extra_dim: bool = True, seed: int = 0, scale: float = 0.01,
              offsets: Optional[tuple] = None, noise_every: int = 97,
              height_fn: Callable = terrain_H) -> dict:
    """Write a tile covering [x0, x0+size) x [y0, y0+size) in the native CRS.

    Classes: 2 ground, 6 on 'buildings', every ``noise_every``-th point is class 7
    with +60 m (a fake bird/noise return) so noise filtering is observable.
    """
    rng = np.random.default_rng(seed)
    g = np.arange(spacing / 2.0, size, spacing)
    xx, yy = np.meshgrid(x0 + g, y0 + g)
    x = xx.ravel() + rng.uniform(-spacing / 4, spacing / 4, xx.size)
    y = yy.ravel() + rng.uniform(-spacing / 4, spacing / 4, yy.size)
    x = np.clip(x, x0, x0 + size - 0.01)
    y = np.clip(y, y0, y0 + size - 0.01)
    z = height_fn(x, y)
    cls = np.full(x.size, 2, dtype=np.uint8)
    cls[(np.floor(x / 100.0) + np.floor(y / 100.0)) % 7 == 0] = 6
    noise = np.arange(x.size) % noise_every == 0
    cls[noise] = 7
    z = z + 60.0 * noise

    hdr = laspy.LasHeader(point_format=point_format, version=version)
    hdr.scales = np.array([scale, scale, scale])
    hdr.offsets = np.array(offsets if offsets is not None else
                           [np.floor(x0 / 1000.0) * 1000.0, np.floor(y0 / 1000.0) * 1000.0, 0.0])
    if extra_dim:
        hdr.add_extra_dim(laspy.ExtraBytesParams(name="Amplitude", type=np.float32))
    if compound_crs is not None and version == "1.4":
        hdr.add_crs(CRS(compound_crs))
    las = laspy.LasData(hdr)
    las.x, las.y, las.z = x, y, z
    las.classification = cls
    las.intensity = (np.arange(x.size) % 65535).astype(np.uint16)
    las.point_source_id = np.full(x.size, 7, dtype=np.uint16)
    if extra_dim:
        las.Amplitude = np.linspace(0, 1, x.size).astype(np.float32)
    if point_format in (2, 3, 5, 7, 8, 10):
        las.red = (np.arange(x.size) % 255 * 256).astype(np.uint16)
    las.write(path)
    return {"path": path, "n": int(x.size), "n_noise": int(noise.sum())}


def write_gtx(path: str, lat0: float, lon0: float, dlat: float, dlon: float,
              nrows: int, ncols: int, fn: Callable) -> str:
    """Write a PROJ-readable GTX vertical grid with N = fn(lat, lon) (metres)."""
    lats = lat0 + dlat * np.arange(nrows)
    lons = lon0 + dlon * np.arange(ncols)
    vals = fn(lats[:, None], lons[None, :]).astype(">f4")
    with open(path, "wb") as f:
        f.write(struct.pack(">4d2i", lat0, lon0, dlat, dlon, nrows, ncols))
        f.write(np.ascontiguousarray(vals).tobytes())
    return path


# analytic synthetic geoids (bilinear interpolation of a plane is exact)
def geoid_mallorca(lat, lon):
    return 48.0 + 0.5 * (lat - 39.5) + 0.3 * (lon - 3.0)


def geoid_malmo(lat, lon):
    return 35.0 + 0.4 * (lat - 55.5) - 0.2 * (lon - 13.0)
