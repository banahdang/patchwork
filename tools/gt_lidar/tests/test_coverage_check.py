"""FR-0: `fetch.py check-coverage` - are captures inside the GT areas?

Synthetic session folders (contracts v1.1 layout: sessions/{region}/{id}/meta.json + gps.csv),
_inbox day folders (GPX + memo.txt) and loose files, placed at known distances from the
GT circle centres.
"""

import json
import os
from datetime import datetime, timezone

import numpy as np
import pytest
from pyproj import Geod

from gtlidar import cli
from gtlidar import coverage_check as cc
from gtlidar.sources import GT_SOURCE_DEFAULT_DATASET, REGIONS, DATASETS

G = Geod(ellps="GRS80")
T0 = datetime(2026, 12, 5, 10, 15, tzinfo=timezone.utc).timestamp()


def offset(region, dist_m, az=90.0):
    p = REGIONS[region]
    lon, lat, _ = G.fwd(p.center_lon, p.center_lat, az, dist_m)
    return lat, lon


def write_session(root, region, sid, env="outdoor", start=None, walk_m=20.0, gps=True,
                  start_point=None):
    d = os.path.join(root, region, sid)
    os.makedirs(d)
    meta = {"session_id": sid, "region_id": region, "environment": env,
            "time": {"start_utc": datetime.fromtimestamp(T0, timezone.utc).isoformat(),
                     "end_utc": datetime.fromtimestamp(T0 + 30, timezone.utc).isoformat()},
            "gps": {"source": "gpx_logger" if gps else "none"}}
    if start_point:
        meta["gps"] = {"source": "manual_start_point",
                       "start_point": {"lat": start_point[0], "lon": start_point[1]}}
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump(meta, f)
    if gps and start is not None:
        with open(os.path.join(d, "gps.csv"), "w") as f:
            f.write("t_utc,lat,lon,alt,h_acc,v_acc,speed,heading\n")
            # 5 min before (walking in from far away - must be ignored), then the capture
            far = G.fwd(start[1], start[0], 0.0, 3000.0)
            f.write(f"{T0 - 300:.3f},{far[1]:.7f},{far[0]:.7f},10,,,,\n")
            for k in range(31):
                lon, lat, _ = G.fwd(start[1], start[0], 45.0, walk_m * k / 30.0)
                f.write(f"{T0 + k:.3f},{lat:.7f},{lon:.7f},10,,,,\n")
    return d


def write_gpx(path, pts):
    with open(path, "w") as f:
        f.write('<?xml version="1.0"?>\n<gpx version="1.1" '
                'xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>\n')
        for t, lat, lon in pts:
            tt = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            f.write(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}"><ele>14</ele>'
                    f'<time>{tt}</time></trkpt>\n')
        f.write("</trkseg></trk></gpx>\n")


@pytest.fixture()
def tree(tmp_path):
    s = str(tmp_path / "sessions")
    write_session(s, "es-sapobla", "20261205_iph13mini_001", start=offset("es-sapobla", 100))
    write_session(s, "es-sapobla", "20261205_iph13mini_002", start=offset("es-sapobla", 420))
    write_session(s, "es-sapobla", "20261205_iph13mini_003", start=offset("es-sapobla", 2000))
    write_session(s, "se-malmo", "20261206_s23_001", env="indoor", start=offset("se-malmo", 50))
    write_session(s, "se-malmo", "20261206_s23_002", gps=False)
    write_session(s, "se-malmo", "20261206_s23_003", gps=False,
                  start_point=offset("se-malmo", 200, az=180))
    write_session(s, "zz-misc", "20261207_iph13mini_001", start=(55.7047, 13.1910))
    return {"sessions": s, "out": str(tmp_path / "gt")}


def _by_capture(results):
    return {r.capture.split("/")[-1]: r for r in results}


def test_sessions_statuses(tree):
    regions = cc.load_regions(cc.find_regions_json())
    res = _by_capture(cc.scan_sessions(tree["sessions"], regions, tree["out"]))
    assert res["20261205_iph13mini_001"].status == "ok"
    # start 420 m from centre: inside the 500 m circle, but the 150 m disk sticks out
    r2 = res["20261205_iph13mini_002"]
    assert r2.status == "partial" and 0.5 < r2.start_disk_inside_fraction < 1.0
    r3 = res["20261205_iph13mini_003"]
    assert r3.status == "outside" and abs(r3.distance_to_gt_centre_m - 2000) < 1
    assert r3.suggestion.startswith("python fetch.py plan --center ")
    assert "--dataset pnoa-cob3" in r3.suggestion and "--name es-sapobla-" in r3.suggestion
    assert res["20261206_s23_001"].status == "indoor"
    assert res["20261206_s23_002"].status == "no_gps"
    assert res["20261206_s23_003"].status == "ok"            # manual_start_point
    assert res["20261207_iph13mini_001"].status == "no_gt"   # zz-misc: gt_lidar none
    # the walk-in point 5 min before start_utc is ignored (only the capture window counts)
    assert res["20261205_iph13mini_001"].n_points == 31
    assert res["20261205_iph13mini_001"].track_inside_fraction == 1.0


def test_cli_exit_code_report_and_suggestion_closes_gap(tree):
    rc = cli.main(["check-coverage", "--sessions", tree["sessions"], "--no-inbox",
                   "--out-root", tree["out"]])
    assert rc == cli.EXIT_COVERAGE
    rep = json.load(open(os.path.join(tree["out"], "coverage_check.json")))
    assert rep["summary"]["problems"] == 3      # partial + outside + no_gps
    sug = [r["suggestion"] for r in rep["results"] if r["status"] == "outside"][0]
    # run the suggested plan: the new GT area folder es-sapobla-<slug> is picked up
    args = sug.split()[2:] + ["--out-root", tree["out"]]
    assert cli.main(args) == 0
    res = _by_capture(cc.scan_sessions(tree["sessions"], cc.load_regions(None), tree["out"]))
    assert res["20261205_iph13mini_003"].status == "ok"
    assert any("es-sapobla-" in a for a in res["20261205_iph13mini_003"].gt_areas)


def test_produced_meta_aoi_is_used(tree):
    # a produced GT with a larger radius covers the 420 m session completely
    d = os.path.join(tree["out"], "es-sapobla")
    os.makedirs(d)
    p = REGIONS["es-sapobla"]
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump({"aoi": {"kind": "circle", "center_lat": p.center_lat,
                           "center_lon": p.center_lon, "radius_m": 700.0}}, f)
    res = _by_capture(cc.scan_sessions(tree["sessions"], cc.load_regions(None), tree["out"]))
    assert res["20261205_iph13mini_002"].status == "ok"
    assert res["20261205_iph13mini_002"].gt_areas == ["es-sapobla (produced)"]


def test_inbox_memo_start_window_and_whole_day(tmp_path):
    inbox = tmp_path / "_inbox"
    day = inbox / "20261205_iph13mini"
    day.mkdir(parents=True)
    inside = offset("es-sapobla", 50)
    outside = offset("es-sapobla", 5000)
    # 10:00-10:30 UTC near the centre, 10:30-11:00 UTC far away
    pts = [(T0 - 900 + 10 * k, *(inside if k < 180 else outside)) for k in range(360)]
    write_gpx(str(day / "track.gpx"), pts)
    # 11:15 Madrid = 10:15 UTC -> inside; 11:50 Madrid = 10:50 UTC -> outside; none -> day track
    (day / "memo.txt").write_text(
        "# test\n"
        "file=a.zip scene=S3 method=M1 env=outdoor region=es-sapobla who=p-abcdef start=11:15 "
        "note=inside\n"
        "file=b.MOV scene=S1 method=M3 env=outdoor region=es-sapobla who=p-abcdef start=11:50\n"
        "file=c.MOV scene=S1 method=M3 env=outdoor region=es-sapobla who=p-abcdef\n"
        "file=d.MOV scene=S5 method=M1 env=indoor region=es-sapobla who=p-abcdef start=11:20\n",
        encoding="utf-8")
    res = _by_capture(cc.scan_inbox(str(inbox), cc.load_regions(None), str(tmp_path / "gt")))
    assert res["a.zip"].status == "ok" and "approximate" in res["a.zip"].detail
    assert res["b.MOV"].status == "outside"
    assert res["c.MOV"].status == "partial" and "whole-day" in res["c.MOV"].detail
    assert res["d.MOV"].status == "indoor"


def test_parse_memo_note_keeps_spaces(tmp_path):
    p = tmp_path / "memo.txt"
    p.write_text("file=x.zip region=se-malmo env=outdoor note=D1-N 파사드, 사람 적음\n",
                 encoding="utf-8")
    (e,) = cc.parse_memo(str(p))
    assert e["note"] == "D1-N 파사드, 사람 적음" and e["region"] == "se-malmo"


def test_loose_gpx_file(tmp_path):
    g = str(tmp_path / "walk.gpx")
    a = offset("se-malmo", 100)
    write_gpx(g, [(T0 + k, a[0], a[1]) for k in range(10)])
    rc = cli.main(["check-coverage", "--gps", g, "--region", "se-malmo",
                   "--out-root", str(tmp_path / "gt")])
    assert rc == 0


def test_contract_examples_are_covered():
    """T-001 v1.1 example sessions + inbox (if present) are inside the preset GT circles."""
    here = os.path.dirname(os.path.abspath(__file__))
    ex = os.path.join(here, "..", "..", "..", "contracts", "examples")
    if not os.path.isdir(ex):
        pytest.skip("contracts/examples not present")
    regions = cc.load_regions(cc.find_regions_json())
    res = (cc.scan_sessions(os.path.join(ex, "valid", "sessions"), regions, "/nonexistent")
           + cc.scan_inbox(os.path.join(ex, "inbox"), regions, "/nonexistent"))
    assert res and all(r.status in ("ok", "no_gt", "indoor") for r in res), \
        [(r.capture, r.status) for r in res]


def test_region_ids_match_contract_registry():
    """contracts/regions.json (T-001 v1.1) is the source of truth for region ids."""
    path = cc.find_regions_json()
    if path is None:
        pytest.skip("contracts/regions.json not present")
    regions = cc.load_regions(path)
    for rid, preset in REGIONS.items():
        assert rid in regions
        src = DATASETS[preset.dataset].source
        assert regions[rid]["gt_lidar"] == src
        assert GT_SOURCE_DEFAULT_DATASET[src] == preset.dataset
    assert regions["zz-misc"]["gt_lidar"] == "none"
    # built-in fallback copy agrees with the file
    builtin = cc.load_regions(None)
    for rid in regions:
        assert builtin[rid]["gt_lidar"] == regions[rid]["gt_lidar"]


def test_disk_samples_geometry():
    lat, lon = 39.77, 3.023
    la, lo = cc.disk_samples(lat, lon, 150.0, n_az=8)
    d = G.inv(np.full(la.size, lon), np.full(la.size, lat), lo, la)[2]
    assert la.size == 17 and abs(d.max() - 150.0) < 1e-6 and d.min() == 0.0


def test_planned_sites_each_point(tmp_path):
    """Before capture: one CSV row per planned site (no time column needed)."""
    a, b = offset("es-sapobla", 100), offset("es-sapobla", 900)
    f = tmp_path / "sites.csv"
    f.write_text(f"lat,lon\n{a[0]},{a[1]}\n{b[0]},{b[1]}\n")
    res = cc.check_files([str(f)], "es-sapobla", cc.load_regions(None), str(tmp_path / "gt"),
                         each_point=True)
    assert [r.status for r in res] == ["ok", "outside"]
    assert res[1].suggestion and "--radius 200" in res[1].suggestion
    rc = cli.main(["check-coverage", "--gps", str(f), "--region", "es-sapobla",
                   "--each-point", "--out-root", str(tmp_path / "gt")])
    assert rc == cli.EXIT_COVERAGE
