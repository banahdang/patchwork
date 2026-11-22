"""End-to-end clipping on synthetic LAZ tiles (laspy-generated).

Expected values are computed independently of the tool: geoid from the analytic
function (not the grid file), ENU via PROJ +proj=topocentric (not our rotation).
"""

import json
import os

import laspy
import numpy as np
import pytest
from pyproj import Transformer

from gtlidar import synthetic
from gtlidar.aoi import AOI
from gtlidar.clip import (ClipOptions, CoverageError, InputCrsMismatch, clip,
                          select_inputs)
from gtlidar.sources import REGIONS, resolve

MM = 1e-3


def _pnoa_name(e_km, n_nw_km):
    return f"PNOA_2024_BAL_{e_km:03d}-{n_nw_km:04d}_H31_NPC03.LAZ"


def make_sapobla_tiles(d, version="1.4", pf=8, skip=(), crs="EPSG:25831+9392", spacing=5.0):
    paths = []
    for i, (e, n) in enumerate([(501, 4401), (501, 4402), (502, 4401), (502, 4402)]):
        name = _pnoa_name(e, n + 1)
        if name in skip or f"{e}-{n + 1}" in skip:
            continue
        p = os.path.join(d, name)
        synthetic.make_tile(p, crs, e * 1000.0, n * 1000.0, 1000.0, spacing=spacing,
                            version=version, point_format=pf, seed=i)
        paths.append(p)
    return paths


def make_malmo_tile(d, scan="25a003", seed=0, spacing=8.0):
    p = os.path.join(d, f"y{scan}-61625_3725_25.copc.laz")
    synthetic.make_tile(p, "EPSG:5845", 372500.0, 6162500.0, 2500.0, spacing=spacing,
                        version="1.4", point_format=6, seed=seed)
    return p


def _read_all(paths):
    xs, ys, zs, cls, amp = [], [], [], [], []
    for p in paths:
        las = laspy.read(p)
        xs.append(np.asarray(las.x)); ys.append(np.asarray(las.y)); zs.append(np.asarray(las.z))
        cls.append(np.asarray(las.classification)); amp.append(np.asarray(las.Amplitude))
    return [np.concatenate(v) for v in (xs, ys, zs, cls, amp)]


def _expected_mask(region, x, y, H, cls, geoid_fn, noise=(7,)):
    """Independent re-implementation of the selection: analytic geoid + PROJ topocentric."""
    p = REGIONS[region]
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    lon, lat = Transformer.from_crs(src.horizontal_crs, "EPSG:4258",
                                    always_xy=True).transform(x, y)
    h = H + geoid_fn(lat, lon)
    X, Y, Z = Transformer.from_crs("EPSG:4937", "EPSG:4936",
                                   always_xy=True).transform(lon, lat, h)
    X0, Y0, Z0 = Transformer.from_crs("EPSG:4937", "EPSG:4936",
                                      always_xy=True).transform(p.center_lon, p.center_lat, 0.0)
    topo = Transformer.from_pipeline(f"+proj=topocentric +ellps=GRS80 +X_0={X0} +Y_0={Y0} +Z_0={Z0}")
    e, n, _ = topo.transform(X, Y, Z)
    return (e ** 2 + n ** 2 <= p.radius_m ** 2) & ~np.isin(cls, noise)


def _run(region, paths, out, grid, **kw):
    p = REGIONS[region]
    aoi = AOI.circle(p.center_lat, p.center_lon, p.radius_m)
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    nb = aoi.native_bounds(src.horizontal_crs)
    chosen, skipped = select_inputs(paths, src.key, nb)
    opts = ClipOptions(geoid_grid_path=grid, **kw)
    return clip(aoi, src, chosen, str(out), region, opts, skipped), aoi, src


@pytest.fixture(scope="module")
def sapobla(tmp_path_factory, request):
    d = tmp_path_factory.mktemp("sapobla_raw")
    out = tmp_path_factory.mktemp("sapobla_out")
    paths = make_sapobla_tiles(str(d))
    grid = request.getfixturevalue("mallorca_grid")
    meta, aoi, src = _run("es-sapobla", paths, out, grid)
    return {"paths": paths, "out": out, "meta": meta, "aoi": aoi, "src": src}


def test_sapobla_selects_exactly_the_points_in_the_circle(sapobla):
    x, y, H, cls, _ = _read_all(sapobla["paths"])
    m = _expected_mask("es-sapobla", x, y, H, cls, synthetic.geoid_mallorca)
    nat = laspy.read(sapobla["meta"]["outputs"]["native"]["path"])
    assert len(nat.x) == int(m.sum()) > 30000
    got = np.lexsort((np.round(nat.z, 2), np.round(nat.y, 2), np.round(nat.x, 2)))
    exp = np.lexsort((np.round(H[m], 2), np.round(y[m], 2), np.round(x[m], 2)))
    assert np.array_equal(np.round(np.asarray(nat.x)[got], 2), np.round(x[m][exp], 2))
    assert np.array_equal(np.round(np.asarray(nat.y)[got], 2), np.round(y[m][exp], 2))
    assert np.array_equal(np.round(np.asarray(nat.z)[got], 2), np.round(H[m][exp], 2))
    # all four tiles contributed, noise removed
    assert sapobla["meta"]["counts"]["dropped_in_box_by_class"].get("7", 0) > 0
    assert 7 not in np.unique(nat.classification)


def test_sapobla_ecef_heights_and_positions(sapobla):
    meta = sapobla["meta"]
    nat = laspy.read(meta["outputs"]["native"]["path"])
    ecef = laspy.read(meta["outputs"]["ecef"]["path"])
    assert ecef.header.parse_crs().to_epsg() == 4936
    lon, lat, h = Transformer.from_crs("EPSG:4936", "EPSG:4937", always_xy=True).transform(
        np.asarray(ecef.x), np.asarray(ecef.y), np.asarray(ecef.z))
    # heights: h - H == N(lat, lon) of the analytic synthetic geoid
    dN = (h - np.asarray(nat.z)) - synthetic.geoid_mallorca(lat, lon)
    assert np.max(np.abs(dN)) < 1 * MM
    # positions: back-projected lon/lat equal the native easting/northing
    x2, y2 = Transformer.from_crs("EPSG:4258", "EPSG:25831", always_xy=True).transform(lon, lat)
    assert np.max(np.hypot(x2 - np.asarray(nat.x), y2 - np.asarray(nat.y))) < 1 * MM
    gu = meta["transform"]["geoid_undulation_m"]
    assert 48.0 < gu["min"] < gu["max"] < 49.0 and meta["transform"]["geoid_applied"]


def test_sapobla_enu_output(sapobla):
    meta = sapobla["meta"]
    ecef = laspy.read(meta["outputs"]["ecef"]["path"])
    enu = laspy.read(meta["outputs"]["enu"]["path"])
    X0, Y0, Z0 = meta["enu_frame"]["origin_ecef_m"]
    topo = Transformer.from_pipeline(f"+proj=topocentric +ellps=GRS80 +X_0={X0} +Y_0={Y0} +Z_0={Z0}")
    e, n, u = topo.transform(np.asarray(ecef.x), np.asarray(ecef.y), np.asarray(ecef.z))
    d = np.vstack([e - enu.x, n - enu.y, u - enu.z])
    assert np.max(np.abs(d)) < 1 * MM
    assert np.max(np.hypot(enu.x, enu.y)) <= 500.0 + 1 * MM
    vlr = [v for v in enu.header.vlrs if v.user_id == "PATCHWORK"][0]
    info = json.loads(vlr.record_data.decode())
    assert info["frame"] == "enu" and abs(info["origin_lat_deg"] - 39.77) < 1e-12


def test_sapobla_native_preserves_attributes(sapobla):
    meta = sapobla["meta"]
    nat = laspy.read(meta["outputs"]["native"]["path"])
    assert nat.header.version.minor == 4 and nat.point_format.id == 8
    assert "Amplitude" in nat.point_format.extra_dimension_names
    crs = nat.header.parse_crs()
    assert crs.is_compound and "Mallorca height" in crs.name
    x, y, H, cls, amp = _read_all(sapobla["paths"])
    key = {(round(a, 2), round(b, 2), round(c, 2)): v for a, b, c, v in zip(x, y, H, amp)}
    got = [key[(round(a, 2), round(b, 2), round(c, 2))]
           for a, b, c in zip(nat.x[:500], nat.y[:500], nat.z[:500])]
    assert np.allclose(got, nat.Amplitude[:500])
    assert meta["outputs"]["native"]["max_quantisation_error_m"] < 1e-6
    for k in ("ecef", "enu"):
        assert meta["outputs"][k]["max_quantisation_error_m"] <= 0.5e-4 + 1e-9


def test_meta_records_provenance(sapobla):
    meta = sapobla["meta"]
    with open(os.path.join(sapobla["out"], "meta.json"), encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk["native_crs"] == "EPSG:25831+9392"
    assert on_disk["coverage"]["covered_fraction"] == 1.0
    assert len(on_disk["inputs"]) == 4 and all(len(i["sha256"]) == 64 for i in on_disk["inputs"])
    assert "vgridshift" in on_disk["transform"]["native_to_etrs89_geog3d"]
    assert meta["density_points_per_m2"] == pytest.approx(0.04 * (1 - 1 / 97), rel=0.05)


def test_missing_tile_raises_coverage_error(tmp_path, mallorca_grid):
    paths = make_sapobla_tiles(str(tmp_path), skip=("502-4402",), spacing=20.0)
    with pytest.raises(CoverageError):
        _run("es-sapobla", paths, tmp_path / "out", mallorca_grid)
    meta, _, _ = _run("es-sapobla", paths, tmp_path / "out2", mallorca_grid, allow_partial=True)
    assert 0.0 < meta["coverage"]["covered_fraction"] < 1.0 and meta["warnings"]


def test_las12_format3_inputs_upgraded(tmp_path, mallorca_grid):
    paths = make_sapobla_tiles(str(tmp_path), version="1.2", pf=3, crs=None, spacing=20.0)
    meta, _, _ = _run("es-sapobla", paths, tmp_path / "out", mallorca_grid)
    for k in ("native", "ecef", "enu"):
        las = laspy.read(meta["outputs"][k]["path"])
        assert las.header.version.minor == 4 and las.point_format.id == 7
        assert "Amplitude" in las.point_format.extra_dimension_names
    assert any("no recognisable CRS" in w for w in meta["warnings"])


def test_wrong_header_crs_is_rejected(tmp_path, mallorca_grid):
    paths = make_sapobla_tiles(str(tmp_path), crs="EPSG:25830+5782", spacing=20.0)
    with pytest.raises(InputCrsMismatch):
        _run("es-sapobla", paths, tmp_path / "out", mallorca_grid)


def test_malmo_latest_scan_selected_and_clipped(tmp_path, malmo_grid):
    old = make_malmo_tile(str(tmp_path), scan="18a003", seed=1, spacing=10.0)
    new = make_malmo_tile(str(tmp_path), scan="25a003", seed=2, spacing=10.0)
    meta, aoi, src = _run("se-malmo", [old, new], tmp_path / "out", malmo_grid)
    assert [i["name"] for i in meta["inputs"]] == [os.path.basename(new)]
    assert any("older acquisition" in s["reason"] for s in meta["skipped_inputs"])
    x, y, H, cls, _ = _read_all([new])
    m = _expected_mask("se-malmo", x, y, H, cls, synthetic.geoid_malmo, noise=(7, 18))
    assert meta["counts"]["kept"] == int(m.sum())
    ecef = laspy.read(meta["outputs"]["ecef"]["path"])
    nat = laspy.read(meta["outputs"]["native"]["path"])
    lon, lat, h = Transformer.from_crs("EPSG:4936", "EPSG:4937", always_xy=True).transform(
        np.asarray(ecef.x), np.asarray(ecef.y), np.asarray(ecef.z))
    assert np.max(np.abs(h - nat.z - synthetic.geoid_malmo(lat, lon))) < 1 * MM
    assert nat.header.parse_crs().to_epsg() == 5845


def test_scan_override_picks_older(tmp_path):
    old = make_malmo_tile(str(tmp_path), scan="18a003", seed=1, spacing=50.0)
    new = make_malmo_tile(str(tmp_path), scan="25a003", seed=2, spacing=50.0)
    p = REGIONS["se-malmo"]
    aoi = AOI.circle(p.center_lat, p.center_lon, p.radius_m)
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    chosen, _ = select_inputs([old, new], src.key, aoi.native_bounds(src.horizontal_crs),
                              scan="18a003")
    assert [c["name"] for c in chosen] == [os.path.basename(old)]


def test_bbox_aoi(tmp_path, mallorca_grid):
    paths = make_sapobla_tiles(str(tmp_path), spacing=20.0)
    aoi = AOI.from_bbox(3.020, 39.768, 3.026, 39.772)
    src = resolve("pnoa-cob3", aoi.center_lat, aoi.center_lon)
    chosen, skipped = select_inputs(paths, src.key, aoi.native_bounds(src.horizontal_crs))
    meta = clip(aoi, src, chosen, str(tmp_path / "out"), "bbox-test",
                ClipOptions(geoid_grid_path=mallorca_grid), skipped)
    ecef = laspy.read(meta["outputs"]["ecef"]["path"])
    lon, lat, _ = Transformer.from_crs("EPSG:4936", "EPSG:4937", always_xy=True).transform(
        np.asarray(ecef.x), np.asarray(ecef.y), np.asarray(ecef.z))
    assert lon.min() >= 3.020 and lon.max() <= 3.026 and lat.min() >= 39.768 and lat.max() <= 39.772
    assert meta["counts"]["kept"] > 100


def test_withheld_points_are_dropped(tmp_path, malmo_grid):
    p = make_malmo_tile(str(tmp_path), spacing=25.0)
    las = laspy.read(p)
    wh = np.zeros(len(las.x), dtype=bool)
    wh[::5] = True
    las.withheld = wh
    las.write(p)
    x, y, H, cls, _ = _read_all([p])
    m = _expected_mask("se-malmo", x, y, H, cls, synthetic.geoid_malmo, noise=(7, 18)) & ~wh
    meta, _, _ = _run("se-malmo", [p], tmp_path / "out", malmo_grid, frames=("native",))
    assert meta["counts"]["kept"] == int(m.sum())
    assert meta["counts"]["dropped_in_box_withheld"] > 0
    assert not np.any(laspy.read(meta["outputs"]["native"]["path"]).withheld)
