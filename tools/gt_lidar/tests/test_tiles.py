"""Tile planning for the two T-004 areas and file-name parsing."""

from gtlidar.aoi import AOI, lm_tile_key, parse_name, plan_tiles, pnoa_tile_key
from gtlidar.sources import REGIONS, resolve


def _plan(region):
    p = REGIONS[region]
    aoi = AOI.circle(p.center_lat, p.center_lon, p.radius_m)
    src = resolve(p.dataset, p.center_lat, p.center_lon)
    return aoi, src, plan_tiles(aoi, src)


def test_sapobla_resolves_to_utm31_mallorca_height():
    _, src, _ = _plan("es-sapobla")
    assert src.horizontal_crs == "EPSG:25831"
    assert src.compound_crs == "EPSG:25831+9392"     # Mallorca height, not Alicante
    assert src.geoid_grid == "es_ign_egm08-rednap.tif"


def test_sapobla_needs_four_1km_tiles():
    aoi, src, tiles = _plan("es-sapobla")
    # centre ~ (501969.8, 4402230.2): the 500 m circle crosses x=502 km and y=4402 km
    cx, cy = aoi.native_center(src.horizontal_crs)
    assert abs(cx - 501969.84) < 0.05 and abs(cy - 4402230.23) < 0.05
    assert sorted(t.key for t in tiles) == ["501-4402", "501-4403", "502-4402", "502-4403"]
    assert all(t.max_x - t.min_x == 1000.0 for t in tiles)


def test_malmo_needs_one_lm_tile_matching_stac():
    aoi, src, tiles = _plan("se-malmo")
    assert src.compound_crs == "EPSG:5845"
    assert [t.key for t in tiles] == ["61625_3725_25"]
    # STAC item 25a003-61625_3725_25 has proj:bbox [372500, 6162500, 375000, 6165000]
    t = tiles[0]
    assert (t.min_x, t.min_y, t.max_x, t.max_y) == (372500.0, 6162500.0, 375000.0, 6165000.0)


def test_corner_tile_excluded_when_circle_misses_it():
    # (a) circle fully inside one tile -> one tile
    # (b) circle near a tile corner: its bbox touches 4 tiles, the circle only 3
    src = resolve("pnoa-cob3", 39.77, 3.023)
    from pyproj import Transformer
    t = Transformer.from_crs("EPSG:25831", "EPSG:4258", always_xy=True)
    lon, lat = t.transform(501600.0, 4402500.0)       # 400 m from x=502 km, mid-tile in y
    aoi = AOI.circle(lat, lon, 300.0)
    keys = sorted(x.key for x in plan_tiles(aoi, src))
    assert keys == ["501-4403"]
    lon, lat = t.transform(501800.0, 4402200.0)       # 200 m from x=502 km and y=4402 km
    aoi = AOI.circle(lat, lon, 250.0)                 # corner (502000, 4402000) at 283 m
    keys = sorted(x.key for x in plan_tiles(aoi, src))
    assert keys == ["501-4402", "501-4403", "502-4403"]


def test_bbox_aoi_tiles():
    src = resolve("lm-skog", 55.605, 13.0)
    aoi = AOI.from_bbox(12.99, 55.60, 13.01, 55.61)
    assert [t.key for t in plan_tiles(aoi, src)] == ["61625_3725_25"]


def test_tile_key_formats():
    assert pnoa_tile_key(501000.0, 4402000.0, 1000.0) == "501-4403"
    assert pnoa_tile_key(352000.0, 4634000.0, 2000.0) == "352-4636"
    assert lm_tile_key(372500.0, 6162500.0, 2500.0) == "61625_3725_25"


def test_parse_names():
    p = parse_name("PNOA_2021_CAT_259-4514_H31_NPC02.LAZ")
    assert (p.dataset, p.tile_key, p.year) == ("pnoa-cob3", "259-4514", 2021)
    p = parse_name("PNOA-2021-CAT-259-4513-H31-NPC02.LAZ")      # listing spelling
    assert (p.dataset, p.tile_key) == ("pnoa-cob3", "259-4513")
    p = parse_name("PNOA_2019_CYL_C_352-4636_ORT-CLA-RGB.laz")
    assert (p.dataset, p.tile_key, p.acquisition) == ("pnoa-cob2", "352-4636", "CYL_C-RGB")
    p = parse_name("y25a003-61625_3725_25.copc.laz")
    assert (p.dataset, p.tile_key, p.year, p.acquisition) == ("lm-skog", "61625_3725_25", 2025,
                                                              "25a003")
    assert parse_name("random.laz").dataset is None
