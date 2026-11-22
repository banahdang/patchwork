"""Coordinate transformation accuracy.

1. Known reference points published by the national agencies / EPSG.
2. pyproj round trips native -> ETRS89 geographic -> ECEF -> back, < 1 mm.
3. Height handling with a synthetic geoid (exact expected values) and, when the
   real PROJ grids are installed, with official geoid control points.
"""

import numpy as np
import pytest
from pyproj import Transformer

from gtlidar import crs as C
from gtlidar import synthetic
from gtlidar.sources import resolve

from conftest import REAL_ES, REAL_SE

MM = 1e-3


def dms(d, m, s):
    return d + m / 60.0 + s / 3600.0


# --------------------------------------------------------------------------
# 1. known reference points
# --------------------------------------------------------------------------

def test_ign_vertex_son_fe_utm31():
    """IGN geodetic vertex 67189 'Son Fe' (Alcúdia, ~7 km from Sa Pobla).

    Source: https://datos-geodesia.ign.es/Red_Geodesica/Hoja0671/067189.pdf
    ETRS89: lat 39°49'24.50738", lon 3°04'06.86832"  ->  UTM31 X 505868.547, Y 4408167.138,
    scale factor 0.999600424. (The sheet's other set, X 505962.55 / Y 4408372.40, is ED50.)
    """
    t = Transformer.from_crs("EPSG:4258", "EPSG:25831", always_xy=True)
    lon, lat = dms(3, 4, 6.86832), dms(39, 49, 24.50738)
    x, y = t.transform(lon, lat)
    assert abs(x - 505868.547) < 0.6 * MM      # published to 1 mm
    assert abs(y - 4408167.138) < 0.6 * MM
    assert abs(C.scale_factor("EPSG:25831", lon, lat) - 0.999600424) < 1e-9


@pytest.mark.parametrize("lat,lon,N,E", [
    (55.0, 12.75, 6097487.637, 102004.871),
    (55.0, 14.25, 6097487.637, 197995.129),
    (57.0, 12.75, 6320164.077, 104421.390),
])
def test_lantmateriet_control_points_sweref99_1330(lat, lon, N, E):
    """Lantmäteriet 'Kontrollpunkter för de lokala SWEREF 99-zonerna' (2007-11-20), zone 13 30
    (EPSG:3008, the local zone that contains Malmö).
    https://www.lantmateriet.se/contentassets/a7ddfc3b7821498da8b55cd3f71b5150/kontrollpunkter_sweref99proj.pdf
    """
    t = Transformer.from_crs("EPSG:4619", "EPSG:3008", always_xy=True)
    e, n = t.transform(lon, lat)
    assert abs(n - N) < 0.6 * MM and abs(e - E) < 0.6 * MM


def test_lantmateriet_gauss_kruger_worked_example():
    """Lantmäteriet 'Gauss Conformal Projection (Transverse Mercator), Krüger's Formulas'
    (2008-08-01) worked example on GRS 80: lon0 13°35'7.692", k0 1.000002540,
    FN -6226307.8640, FE 84182.8790; (66°N, 24°E) -> x 1135809.413803, y 555304.016555.
    https://www2.lantmateriet.se/globalassets/geodata/gps-och-geodetisk-matning/gauss_conformal_projection.pdf
    """
    p = (f"+proj=tmerc +lat_0=0 +lon_0={dms(13, 35, 7.692):.12f} +k=1.00000254 "
         "+x_0=84182.879 +y_0=-6226307.864 +ellps=GRS80 +units=m")
    t = Transformer.from_crs("+proj=longlat +ellps=GRS80", p, always_xy=True)
    e, n = t.transform(24.0, 66.0)
    assert abs(n - 1135809.413803) < 0.01 * MM
    assert abs(e - 555304.016555) < 0.01 * MM


def test_epsg_guidance_note_geocentric_example():
    """EPSG Guidance Note 7-2, method 9602 example (WGS 84):
    53°48'33.82"N 2°07'46.38"E h=73.0 m -> X 3771793.97, Y 140253.34, Z 5124304.35.
    https://epsg.io/9602-method
    """
    t = Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)
    X, Y, Z = t.transform(dms(2, 7, 46.38), dms(53, 48, 33.82), 73.0)
    assert abs(X - 3771793.97) < 5.1 * MM
    assert abs(Y - 140253.34) < 5.1 * MM
    assert abs(Z - 5124304.35) < 5.1 * MM


def test_ergnss_mall_station_log_geocentric():
    """IGN ERGNSS station MALL (Palma de Mallorca) site log: lat +393309.45,
    lon +0023728.38, h 62.0 m  <->  X 4919369.645 Y 225499.596 Z 4039849.560.
    Log values are rounded (0.01", 0.1 m) so the tolerance is 0.25 m; this guards
    against axis/sign mistakes at the Mallorca site, not mm accuracy.
    https://datos-geodesia.ign.es/ERGNSS/log/mall00esp_20230725.log
    """
    X, Y, Z = C.geog3d_to_ecef(dms(2, 37, 28.38), dms(39, 33, 9.45), 62.0)
    assert np.hypot(np.hypot(X - 4919369.645, Y - 225499.596), Z - 4039849.560) < 0.25


# --------------------------------------------------------------------------
# 2. round trips (< 1 mm)
# --------------------------------------------------------------------------

def _random_native(src, cx, cy, n=2000, seed=1):
    rng = np.random.default_rng(seed)
    x = cx + rng.uniform(-600, 600, n)
    y = cy + rng.uniform(-600, 600, n)
    H = rng.uniform(-5, 300, n)
    return x, y, H


@pytest.mark.parametrize("region,grid_fixture", [("es-sapobla", "mallorca_grid"),
                                                 ("se-malmo", "malmo_grid")])
def test_roundtrip_native_geog_ecef_native(region, grid_fixture, request):
    from gtlidar.aoi import AOI
    from gtlidar.sources import REGIONS
    p = REGIONS[region]
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    grid = request.getfixturevalue(grid_fixture)
    nt = C.native_to_geog3d(src.horizontal_crs, src.compound_crs, geoid_grid_path=grid)
    cx, cy = AOI.circle(p.center_lat, p.center_lon, 500).native_center(src.horizontal_crs)
    x, y, H = _random_native(src, cx, cy)
    lon, lat, h = nt.forward(x, y, H)
    X, Y, Z = C.geog3d_to_ecef(lon, lat, h)
    lon2, lat2, h2 = C.ecef_to_geog3d(X, Y, Z)
    x2, y2, H2 = nt.inverse(lon2, lat2, h2)
    err = np.sqrt((x2 - x) ** 2 + (y2 - y) ** 2 + (H2 - H) ** 2)
    assert err.max() < 1 * MM, err.max()
    # and the ECEF -> geog -> ECEF leg on its own
    X3, Y3, Z3 = C.geog3d_to_ecef(lon2, lat2, h2)
    assert np.max(np.abs(np.r_[X3 - X, Y3 - Y, Z3 - Z])) < 1 * MM


def test_enu_matches_proj_topocentric_and_roundtrips():
    f = C.EnuFrame(39.77, 3.023, 0.0)
    rng = np.random.default_rng(3)
    lon = 3.023 + rng.uniform(-0.01, 0.01, 500)
    lat = 39.77 + rng.uniform(-0.01, 0.01, 500)
    h = rng.uniform(0, 300, 500)
    X, Y, Z = C.geog3d_to_ecef(lon, lat, h)
    e, n, u = f.from_ecef(X, Y, Z)
    topo = Transformer.from_pipeline(
        f"+proj=topocentric +ellps=GRS80 +X_0={f.origin_ecef[0]} +Y_0={f.origin_ecef[1]} "
        f"+Z_0={f.origin_ecef[2]}")
    e2, n2, u2 = topo.transform(X, Y, Z)
    assert np.max(np.abs(np.r_[e - e2, n - n2, u - u2])) < 1e-6
    Xb, Yb, Zb = f.to_ecef(e, n, u)
    assert np.max(np.abs(np.r_[Xb - X, Yb - Y, Zb - Z])) < 1e-6
    # the origin maps to (0, 0, 0) and 'up' at the origin is the ellipsoid normal
    e0, n0, u0 = f.from_ecef(*C.geog3d_to_ecef(3.023, 39.77, 10.0))
    assert abs(e0) < 1e-6 and abs(n0) < 1e-6 and abs(u0 - 10.0) < 1e-6


# --------------------------------------------------------------------------
# 3. heights
# --------------------------------------------------------------------------

@pytest.mark.parametrize("region,grid_fixture,geoid", [
    ("es-sapobla", "mallorca_grid", synthetic.geoid_mallorca),
    ("se-malmo", "malmo_grid", synthetic.geoid_malmo)])
def test_synthetic_geoid_applied_exactly(region, grid_fixture, geoid, request):
    """h = H + N(lat, lon) with a known planar N (bilinear interpolation is exact)."""
    from gtlidar.aoi import AOI
    from gtlidar.sources import REGIONS
    p = REGIONS[region]
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    nt = C.native_to_geog3d(src.horizontal_crs, src.compound_crs,
                            geoid_grid_path=request.getfixturevalue(grid_fixture))
    cx, cy = AOI.circle(p.center_lat, p.center_lon, 500).native_center(src.horizontal_crs)
    x, y, H = _random_native(src, cx, cy, n=500, seed=5)
    lon, lat, h = nt.forward(x, y, H)
    assert np.max(np.abs(h - (H + geoid(lat, lon)))) < 1 * MM
    assert nt.geoid_applied


def test_missing_geoid_raises_instead_of_ballpark():
    """PROJ would silently drop the geoid (~49 m error in Mallorca). We must refuse."""
    if REAL_ES:
        pytest.skip("real EGM08-REDNAP grid installed")
    with pytest.raises(C.GeoidGridMissing):
        C.native_to_geog3d("EPSG:25831", "EPSG:25831+9392", "es_ign_egm08-rednap.tif")


def test_no_geoid_debug_mode_is_flagged():
    nt = C.native_to_geog3d("EPSG:25831", "EPSG:25831+9392", allow_no_geoid=True) \
        if not REAL_ES else None
    if nt is None:
        pytest.skip("real grid installed")
    assert nt.geoid_applied is False
    _, _, h = nt.forward(np.array([501969.84]), np.array([4402230.23]), np.array([10.0]))
    assert h[0] == 10.0


@pytest.mark.skipif(not REAL_ES, reason="es_ign_egm08-rednap.tif not installed (run fetch.py grids)")
def test_real_geoid_son_fe_vertex():
    """IGN vertex 67189 Son Fe: h 316.012 m (±0.05), H 267.116 m -> N = 48.896 m.
    EGM08-REDNAP accuracy 0.05 m (EPSG op 9411) -> tolerance 0.10 m."""
    nt = C.native_to_geog3d("EPSG:25831", "EPSG:25831+9392", "es_ign_egm08-rednap.tif")
    x, y = 505868.547, 4408167.138
    lon, lat, h = nt.forward(np.array([x]), np.array([y]), np.array([267.116]))
    assert abs(h[0] - 316.012) < 0.10


@pytest.mark.skipif(not REAL_SE, reason="SWEN17_RH2000 grid not installed (run fetch.py grids)")
def test_real_geoid_lantmateriet_control_point_15():
    """Lantmäteriet 'Control points for the SWEN17 geoid models' (2017-10-16), point 15:
    55°20'13.271996"N 13°21'34.213201"E, N(SWEN17_RH2000, bilinear) = 35.2955 m."""
    nt = C.native_to_geog3d("EPSG:3006", "EPSG:5845", "se_lantmateriet_SWEN17_RH2000.tif")
    lon, lat = dms(13, 21, 34.213201), dms(55, 20, 13.271996)
    x, y = Transformer.from_crs("EPSG:4258", "EPSG:3006", always_xy=True).transform(lon, lat)
    _, _, h = nt.forward(np.array([x]), np.array([y]), np.array([0.0]))
    assert abs(h[0] - 35.2955) < 2 * MM


def test_itrf2020_epoch_shift_is_plausible():
    """ETRS89 -> ITRF2020 at 2026.9 moves Mallorca/Malmö by ~0.8-1.0 m to the NE."""
    for lon, lat in [(3.023, 39.77), (13.0, 55.605)]:
        X, Y, Z = C.geog3d_to_ecef(lon, lat, 50.0)
        X2, Y2, Z2, _ = C.to_itrf2020(np.array([X]), np.array([Y]), np.array([Z]), 2026.9)
        f = C.EnuFrame(lat, lon, 50.0)
        e, n, u = f.from_ecef(X2, Y2, Z2)
        d = float(np.hypot(e[0], n[0]))
        assert 0.6 < d < 1.2 and e[0] > 0 and n[0] > 0 and abs(u[0]) < 0.1
