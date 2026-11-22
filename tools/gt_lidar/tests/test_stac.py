"""Lantmäteriet STAC search / selection / download with a fake HTTP session.

The canned features copy the real response of
https://api.lantmateriet.se/stac-hojd/v1/collections/dsm-skoglig-copc/items?bbox=12.99,55.60,13.01,55.61
(fetched 2026-11-21): two scans of tile 61625_3725_25 (2018 and 2025).
"""

import io
import json
import os

import pytest

from gtlidar import stac
from gtlidar.aoi import AOI
from gtlidar.sources import LM_STAC_ROOT, resolve

BASE = "https://dl1.lantmateriet.se/hojd/data/pointcloud/sls"


def feature(scan, dt, dens, count):
    return {
        "type": "Feature", "id": f"{scan}-61625_3725_25", "collection": "dsm-skoglig-copc",
        "bbox": [12.975642903143406, 55.59173617088638, 13.016442815433916, 55.61483441438784],
        "properties": {"datetime": dt, "skanningsomrade": scan.upper(), "punkttathet": dens,
                       "pc:count": count, "proj:code": "EPSG:5845",
                       "proj:bbox": [372500.0, 6162500.0, 375000.0, 6165000.0]},
        "assets": {"data": {"href": f"{BASE}/{scan}/y{scan}-61625_3725_25.copc.laz",
                            "type": "application/vnd.laszip+copc"}},
    }


PAGE1 = {"type": "FeatureCollection",
         "features": [feature("25a003", "2025-03-07T12:00:00Z", 1.8, 15707967)],
         "links": [{"rel": "next", "href": LM_STAC_ROOT + "/collections/dsm-skoglig-copc/items?token=p2"}]}
PAGE2 = {"type": "FeatureCollection",
         "features": [feature("18a003", "2018-11-27T00:00:00Z", 1.2, 20145079)],
         "links": []}


class FakeResp:
    def __init__(self, status=200, payload=None, body=b""):
        self.status_code = status
        self._payload = payload
        self._body = body

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        bio = io.BytesIO(self._body)
        while True:
            b = bio.read(chunk_size)
            if not b:
                break
            yield b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeSession:
    def __init__(self, status_for_data=200, body=b"LASF" + b"\0" * 100):
        self.calls = []
        self.status_for_data = status_for_data
        self.body = body

    def get(self, url, params=None, timeout=None, auth=None, headers=None, stream=False):
        self.calls.append({"url": url, "params": params, "auth": auth})
        if "token=p2" in url:
            return FakeResp(payload=PAGE2)
        if url.endswith("/items"):
            return FakeResp(payload=PAGE1)
        if url.startswith(BASE):
            return FakeResp(status=self.status_for_data, body=self.body)
        raise AssertionError(url)


def test_search_follows_pagination_and_parses():
    s = FakeSession()
    items = stac.search((12.99, 55.60, 13.01, 55.61), session=s)
    assert [i.id for i in items] == ["25a003-61625_3725_25", "18a003-61625_3725_25"]
    assert s.calls[0]["url"] == LM_STAC_ROOT + "/collections/dsm-skoglig-copc/items"
    assert s.calls[0]["params"]["bbox"].startswith("12.9900000,55.6000000")
    it = items[0]
    assert it.tile_key == "61625_3725_25" and it.year == 2025 and it.density == 1.8
    assert it.filename == "y25a003-61625_3725_25.copc.laz"


def test_select_latest_or_requested_scan():
    items = stac.search((0, 0, 1, 1), session=FakeSession())
    assert stac.select(items)["61625_3725_25"].scan == "25a003"
    assert stac.select(items, scan="18A003")["61625_3725_25"].scan == "18a003"
    assert stac.select(items, year=2018)["61625_3725_25"].year == 2018
    assert stac.select(items, year=2030) == {}


def test_intersects_uses_native_bbox():
    src = resolve("lm-skog", 55.605, 13.0)
    aoi = AOI.circle(55.605, 13.0, 500.0)
    it = stac.search((0, 0, 1, 1), session=FakeSession())[0]
    assert stac.intersects(it, aoi.native_bounds(src.horizontal_crs))
    assert not stac.intersects(it, (380000, 6170000, 381000, 6171000))


def test_download_with_basic_auth_and_sha(tmp_path):
    s = FakeSession()
    dest = str(tmp_path / "y25a003-61625_3725_25.copc.laz")
    res = stac.download(f"{BASE}/25a003/y25a003-61625_3725_25.copc.laz", dest,
                        auth=("user", "pw"), session=s)
    assert os.path.getsize(dest) == 104 and len(res["sha256"]) == 64
    assert s.calls[-1]["auth"] == ("user", "pw")
    assert not os.path.exists(dest + ".part")


def test_download_401_gives_geotorget_hint(tmp_path):
    with pytest.raises(stac.AuthError, match="Geotorget"):
        stac.download(f"{BASE}/x/y.laz", str(tmp_path / "y.laz"), auth=("u", "p"),
                      session=FakeSession(status_for_data=401))


def test_credentials_from_env(monkeypatch):
    monkeypatch.delenv("LM_USERNAME", raising=False)
    monkeypatch.delenv("LM_PASSWORD", raising=False)
    assert stac.credentials_from_env() is None
    monkeypatch.setenv("LM_USERNAME", "a")
    monkeypatch.setenv("LM_PASSWORD", "b")
    assert stac.credentials_from_env() == ("a", "b")


def test_fetch_lantmateriet_end_to_end_with_fake_http(tmp_path, monkeypatch):
    """CLI fetch path: search -> select newest -> download -> stac_items.json."""
    from gtlidar import cli
    monkeypatch.setenv("LM_USERNAME", "u")
    monkeypatch.setenv("LM_PASSWORD", "p")
    a = cli.build_parser().parse_args(["fetch", "--region", "se-malmo",
                                       "--out-root", str(tmp_path)])
    aoi, src, region_id, region_dir = cli._resolve_area(a)
    res = cli.fetch_lantmateriet(a, aoi, src, region_dir, session=FakeSession())
    assert [os.path.basename(r["path"]) for r in res] == ["y25a003-61625_3725_25.copc.laz"]
    with open(os.path.join(region_dir, "raw", "stac_items.json")) as f:
        js = json.load(f)
    assert list(js["selected"]) == ["61625_3725_25"] and len(js["all"]) == 2


def test_cli_fetch_auth_failure_exit_code(tmp_path, monkeypatch):
    from gtlidar import cli
    monkeypatch.setenv("LM_USERNAME", "u")
    monkeypatch.setenv("LM_PASSWORD", "bad")
    real = stac._session
    monkeypatch.setattr(stac, "_session", lambda session=None: FakeSession(status_for_data=401))
    try:
        rc = cli.main(["fetch", "--region", "se-malmo", "--out-root", str(tmp_path)])
    finally:
        monkeypatch.setattr(stac, "_session", real)
    assert rc == cli.EXIT_AUTH
