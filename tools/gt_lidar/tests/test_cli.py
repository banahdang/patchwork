"""CLI flows: plan -> (manual PNOA download) -> import -> clip, attribution.json, grids."""

import json
import os

import laspy
import pytest

from gtlidar import cli, grids, synthetic
from gtlidar.clip import inspect_file

from test_clip import make_malmo_tile, make_sapobla_tiles


def _main(*args):
    return cli.main(list(args))


def test_plan_writes_plan_and_manual(tmp_path):
    assert _main("plan", "--region", "es-sapobla", "--out-root", str(tmp_path)) == 0
    d = tmp_path / "es-sapobla"
    plan = json.loads((d / "tile_plan.json").read_text(encoding="utf-8"))
    assert [t["key"] for t in plan["tiles"]] == ["501-4402", "501-4403", "502-4402", "502-4403"]
    assert plan["native_crs"] == "EPSG:25831+9392" and not plan["automatic_download"]
    md = (d / "MANUAL_DOWNLOAD.md").read_text(encoding="utf-8")
    assert "catalogo.do?Serie=LIDA3" in md and "501-4403" in md and "import" in md


def test_pnoa_fetch_reports_missing_then_import_then_clip(tmp_path, mallorca_grid):
    root = str(tmp_path / "data")
    assert _main("fetch", "--region", "es-sapobla", "--out-root", root) == cli.EXIT_MISSING_TILES
    dl = tmp_path / "Downloads"
    dl.mkdir()
    make_sapobla_tiles(str(dl), spacing=20.0)
    # an unrelated tile far away must not be imported
    synthetic.make_tile(str(dl / "PNOA_2024_BAL_480-4390_H31_NPC03.LAZ"), "EPSG:25831+9392",
                        480000.0, 4389000.0, 1000.0, spacing=100.0)
    assert _main("import", "--region", "es-sapobla", "--out-root", root, "--from", str(dl)) == 0
    raw = os.listdir(os.path.join(root, "es-sapobla", "raw"))
    assert len([r for r in raw if r.upper().endswith(".LAZ")]) == 4
    assert _main("fetch", "--region", "es-sapobla", "--out-root", root) == 0
    rc = _main("clip", "--region", "es-sapobla", "--out-root", root, "--geoid-grid", mallorca_grid)
    assert rc == 0
    d = os.path.join(root, "es-sapobla")
    att = json.load(open(os.path.join(d, "attribution.json"), encoding="utf-8"))
    s = att["sources"][0]
    assert s["license"].startswith("CC BY 4.0")
    assert s["attribution_text"] == "LiDAR-PNOA-cob3 2022-2025 CC-BY 4.0 scne.es"
    assert s["derived_work_attribution_text"].startswith("Obra derivada de")
    assert len(s["input_files"]) == 4 and all(len(f["sha256"]) == 64 for f in s["input_files"])
    assert s["unverified_items"]
    meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    assert set(meta["outputs"]) == {"native", "ecef", "enu", "qc_geojson"}
    assert all(i["naming_check"] == "consistent" for i in meta["inputs"])


def test_clip_without_geoid_grid_exits_with_geoid_code(tmp_path):
    from conftest import REAL_ES
    if REAL_ES:
        pytest.skip("real grid installed")
    root = str(tmp_path)
    raw = os.path.join(root, "es-sapobla", "raw")
    os.makedirs(raw)
    make_sapobla_tiles(raw, spacing=50.0)
    assert _main("clip", "--region", "es-sapobla", "--out-root", root) == cli.EXIT_GEOID
    assert not os.path.exists(os.path.join(root, "es-sapobla", "attribution.json"))


def test_malmo_clip_attribution_lantmateriet(tmp_path, malmo_grid):
    root = str(tmp_path)
    raw = os.path.join(root, "se-malmo", "raw")
    os.makedirs(raw)
    make_malmo_tile(raw, spacing=25.0)
    with open(os.path.join(raw, "stac_items.json"), "w") as f:
        json.dump({"selected": {"61625_3725_25": {
            "data_href": "https://dl1.lantmateriet.se/hojd/data/pointcloud/sls/25a003/"
                         "y25a003-61625_3725_25.copc.laz"}}}, f)
    assert _main("clip", "--region", "se-malmo", "--out-root", root,
                 "--geoid-grid", malmo_grid, "--frames", "ecef") == 0
    att = json.load(open(os.path.join(root, "se-malmo", "attribution.json"), encoding="utf-8"))
    s = att["sources"][0]
    assert s["license"] == "CC BY 4.0"
    assert "©Lantmäteriet" in s["attribution_text"] and "bearbetats" in s["derived_work_attribution_text"]
    assert s["input_files"][0]["source_url"].endswith("y25a003-61625_3725_25.copc.laz")
    assert s["retrieved_from"]
    meta = json.load(open(os.path.join(root, "se-malmo", "meta.json"), encoding="utf-8"))
    assert list(meta["outputs"]) == ["ecef", "qc_geojson"]


def test_itrf_epoch_option_labels_output(tmp_path, malmo_grid):
    root = str(tmp_path)
    raw = os.path.join(root, "se-malmo", "raw")
    os.makedirs(raw)
    make_malmo_tile(raw, spacing=50.0)
    assert _main("clip", "--region", "se-malmo", "--out-root", root, "--geoid-grid", malmo_grid,
                 "--frames", "ecef", "--itrf2020-epoch", "2026.9") == 0
    meta = json.load(open(os.path.join(root, "se-malmo", "meta.json"), encoding="utf-8"))
    las = laspy.read(meta["outputs"]["ecef"]["path"])
    assert las.header.parse_crs().to_epsg() == 9988
    assert "itrf2020-e2026.9" in meta["outputs"]["ecef"]["path"]


def test_inconsistent_name_falls_back_to_header(tmp_path):
    # name says NW corner 4403 km, content actually covers 4400-4401 km
    p = str(tmp_path / "PNOA_2024_BAL_501-4403_H31_NPC03.LAZ")
    synthetic.make_tile(p, "EPSG:25831+9392", 501000.0, 4400000.0, 1000.0, spacing=100.0)
    info = inspect_file(p)
    assert info["naming_check"] == "inconsistent"


def test_grid_in_user_dir_is_found(tmp_path, monkeypatch):
    """PROJ searches its user-writable dir; `fetch.py grids` relies on that."""
    d = grids.user_dir()
    name = "zz_patchwork_selftest.gtx"
    path = os.path.join(d, name)
    synthetic.write_gtx(path, 39.0, 2.0, 0.5, 0.5, 3, 3, synthetic.geoid_mallorca)
    try:
        from gtlidar.crs import grid_available
        assert grid_available(name)
    finally:
        os.remove(path)
