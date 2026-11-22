"""QA review 1 follow-ups: first-run checks in meta.json, geoid failure paths (F-1),
naming-rule diagnosis (F-2), ENU height note (F-4), grid mirror, QC GeoJSON (FR-8)."""

import json
import os
import subprocess
import sys

import pytest

from gtlidar import cli, grids, synthetic
from gtlidar.clip import inspect_file

from conftest import REAL_ES, REAL_SE
from test_clip import make_malmo_tile, make_sapobla_tiles

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _clip(root, region, *extra):
    return cli.main(["clip", "--region", region, "--out-root", root, *extra])


def _meta(root, region):
    with open(os.path.join(root, region, "meta.json"), encoding="utf-8") as f:
        return json.load(f)


def _raw(root, region):
    d = os.path.join(root, region, "raw")
    os.makedirs(d, exist_ok=True)
    return d


# -- first-run checks, height sanity, QC GeoJSON, ENU note ----------------------

def test_meta_first_run_checks_sapobla(tmp_path, mallorca_grid):
    root = str(tmp_path)
    make_sapobla_tiles(_raw(root, "es-sapobla"), spacing=20.0)
    assert _clip(root, "es-sapobla", "--geoid-grid", mallorca_grid) == 0
    m = _meta(root, "es-sapobla")
    st = {c["id"]: c for c in m["first_run_checks"]}
    assert set(st) == {"FR-2", "FR-3", "FR-4", "FR-5", "FR-6", "FR-7", "FR-8"}
    # synthetic geoid (48.14 m) is outside the QA range for the real grid -> flagged
    assert st["FR-2"]["status"] == "check" and "48.94..48.96" in st["FR-2"]["expected"]
    assert st["FR-4"]["status"] == "ok"
    assert st["FR-5"]["status"] == "ok"                   # LAS 1.4 fmt 8 like the spec
    assert st["FR-6"]["status"] == "check"                # 0.0025 pts/m2 << 5
    assert st["FR-7"]["status"] == "manual" and "median" in st["FR-7"]["observed"]
    assert st["FR-3"]["status"] == "ok" and m["warnings"] == []
    hs = m["height_sanity"]["ground_H_m"]
    # synthetic terrain H = 10 + 0.002 (x mod 10 km) + 0.001 (y mod 10 km) = 15.0 .. 17.7 m here
    assert 15.0 < hs["p05"] < hs["median"] < hs["p95"] < 17.8
    assert m["kept_class_counts"]["2"] > 0 and "7" not in m["kept_class_counts"]
    # F-4: ENU u is ellipsoidal, say so
    assert "NOT orthometric" in m["enu_frame"]["up_axis"]
    # FR-8 sample for the OSM overlay
    q = m["outputs"]["qc_geojson"]
    gj = json.load(open(q["path"], encoding="utf-8"))
    classes = {f["properties"]["class"] for f in gj["features"]}
    assert classes == {2, 6} and len(gj["features"]) == q["point_count"]
    lon, lat = gj["features"][0]["geometry"]["coordinates"]
    assert 3.01 < lon < 3.04 and 39.76 < lat < 39.78


def test_stac_point_count_check(tmp_path, malmo_grid):
    root = str(tmp_path)
    raw = _raw(root, "se-malmo")
    p = make_malmo_tile(raw, spacing=50.0)
    n = inspect_file(p)["point_count"]
    with open(os.path.join(raw, "stac_items.json"), "w") as f:
        json.dump({"selected": {"61625_3725_25": {
            "data_href": "https://dl1.lantmateriet.se/x/y25a003-61625_3725_25.copc.laz",
            "pc_count": n}}}, f)
    assert _clip(root, "se-malmo", "--geoid-grid", malmo_grid, "--frames", "ecef") == 0
    fr5 = {c["id"]: c for c in _meta(root, "se-malmo")["first_run_checks"]}["FR-5"]
    assert f"points {n} vs STAC {n}" in fr5["observed"][0]
    # synthetic file is plain LAZ, not COPC -> still flagged for a human look
    assert fr5["status"] == "check"


@pytest.mark.skipif(not (REAL_ES and REAL_SE), reason="real geoid grids not installed")
@pytest.mark.parametrize("region,lo,hi", [("es-sapobla", 48.94, 48.96),
                                          ("se-malmo", 35.69, 35.71)])
def test_real_grid_geoid_in_qa_range(tmp_path, region, lo, hi):
    """With the real PROJ grids the preset areas give the QA-measured N (FR-2 ok)."""
    root = str(tmp_path)
    if region == "es-sapobla":
        make_sapobla_tiles(_raw(root, region), spacing=20.0)
    else:
        make_malmo_tile(_raw(root, region), spacing=25.0)
    assert _clip(root, region) == 0
    m = _meta(root, region)
    g = m["transform"]["geoid_undulation_m"]
    assert lo <= g["mean"] <= hi
    assert {c["id"]: c for c in m["first_run_checks"]}["FR-2"]["status"] == "ok"


# -- F-1: geoid grid that cannot deliver values -> exit 3 with the right cause --------

def test_wrong_grid_file_exits_3_with_cause(tmp_path, malmo_grid, capsys):
    root = str(tmp_path)
    make_sapobla_tiles(_raw(root, "es-sapobla"), spacing=50.0)
    rc = _clip(root, "es-sapobla", "--geoid-grid", malmo_grid)    # Swedish grid in Mallorca
    err = capsys.readouterr().err
    assert rc == cli.EXIT_GEOID
    assert "gave no value" in err and "does not cover this area" in err
    assert not os.path.exists(os.path.join(root, "es-sapobla", "meta.json"))


def test_proj_network_failure_exits_3_with_cause(tmp_path):
    """PROJ_NETWORK=ON but the CDN is unreachable (empty PROJ user dir, dead endpoint)."""
    if REAL_ES:
        pytest.skip("real grid installed: the network path would not be used")
    root = str(tmp_path / "data")
    make_sapobla_tiles(_raw(root, "es-sapobla"), spacing=50.0)
    empty = tmp_path / "proj_empty"
    empty.mkdir()
    env = dict(os.environ, PROJ_NETWORK="ON", PROJ_NETWORK_ENDPOINT="http://127.0.0.1:9",
               PROJ_USER_WRITABLE_DIRECTORY=str(empty), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "fetch.py", "clip", "--region", "es-sapobla",
                        "--out-root", root], cwd=TOOL, env=env, capture_output=True,
                       text=True, timeout=300)
    assert p.returncode == cli.EXIT_GEOID, p.stdout + p.stderr
    assert "PROJ network is ON" in p.stderr and "Traceback" not in p.stderr


# -- F-2: naming rule diagnosis -------------------------------------------------------

def _sw_named_tiles(d, keys):
    """Files whose names follow the SW-corner rule: 'EEE-NNNN' = lower-left km."""
    for k in keys:
        e, n = (int(v) for v in k.split("-"))
        synthetic.make_tile(os.path.join(d, f"PNOA_2024_BAL_{k}_H31_NPC03.LAZ"),
                            "EPSG:25831+9392", e * 1000.0, n * 1000.0, 1000.0, spacing=100.0)


def test_sw_rule_detected_by_naming_check(tmp_path):
    _sw_named_tiles(str(tmp_path), ["501-4401"])
    info = inspect_file(str(tmp_path / "PNOA_2024_BAL_501-4401_H31_NPC03.LAZ"))
    assert info["naming_check"] == "consistent_sw_rule"
    assert info["nominal_bounds"] == [501000.0, 4401000.0, 502000.0, 4402000.0]


def test_fetch_reports_name_mismatch_not_just_missing(tmp_path, capsys):
    """QA 4.7 scenario: real rule = SW, user downloaded the planned (NW-rule) names."""
    root = str(tmp_path)
    _sw_named_tiles(_raw(root, "es-sapobla"), ["501-4402", "501-4403", "502-4402", "502-4403"])
    rc = cli.main(["fetch", "--region", "es-sapobla", "--out-root", root])
    out = capsys.readouterr().out
    assert rc == cli.EXIT_MISSING_TILES
    assert "501-4402: NAMING RULE MISMATCH SUSPECTED" in out
    assert "...501-4401..." in out and "PNOA names use the SW corner" in out
    assert "501-4403:" not in out            # covered by the file named 501-4402


def test_sw_rule_files_clip_fine(tmp_path, mallorca_grid):
    root = str(tmp_path)
    _sw_named_tiles(_raw(root, "es-sapobla"), ["501-4401", "501-4402", "502-4401", "502-4402"])
    assert cli.main(["fetch", "--region", "es-sapobla", "--out-root", root]) == 0
    assert _clip(root, "es-sapobla", "--geoid-grid", mallorca_grid) == 0
    m = _meta(root, "es-sapobla")
    assert m["coverage"]["covered_fraction"] == 1.0
    assert any("naming rule is SW" in w for w in m["warnings"])


# -- grids: CDN first, GitHub mirror second -------------------------------------------

def test_grid_download_falls_back_to_mirror(tmp_path):
    from test_stac import FakeResp

    class S:
        def __init__(self):
            self.urls = []

        def get(self, url, **kw):
            self.urls.append(url)
            if "cdn.proj.org" in url:
                return FakeResp(status=403)
            return FakeResp(body=b"II*\0fake")

    s = S()
    res = grids.download(["es_ign_egm08-rednap.tif"], dest_dir=str(tmp_path), session=s)
    assert res[0]["status"] == "downloaded" and "raw.githubusercontent.com" in res[0]["url"]
    assert res[0]["url"].endswith("/es_ign/es_ign_egm08-rednap.tif")
    assert res[0]["sha256_matches_checked_value"] is False      # fake body
    assert s.urls[0] == "https://cdn.proj.org/es_ign_egm08-rednap.tif"
