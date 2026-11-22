"""Geoid grids needed for orthometric -> ellipsoidal heights (PROJ CDN, open licence)."""

from __future__ import annotations

import os

import pyproj

from .crs import grid_available

CDN = "https://cdn.proj.org/"
# Same files in the PROJ-data repository (reachable where only GitHub is allowed)
MIRROR = "https://raw.githubusercontent.com/OSGeo/PROJ-data/master/"

# from proj.db grid_alternatives (PROJ 9.8.1): PROJ name -> (description, PROJ-data dir,
# sha256 checked by S5 and S8 QA on 2026-11-21)
GRIDS = {
    "es_ign_egm08-rednap.tif": (
        "EGM08-REDNAP (IGN Spain), used by EPSG:9410-9413 (mainland/Balearics)", "es_ign",
        "d1758a580c2acc7cddcb814c2aebe1e5ab83f74dfaed8c1a885355bb3f85df58"),
    "se_lantmateriet_SWEN17_RH2000.tif": (
        "SWEN17_RH2000 (Lantmäteriet), SWEREF 99 -> RH 2000", "se_lantmateriet",
        "c5160019c9d2f64e0379e7725be795952b5005759e6f51e5322f6607af92a5a3"),
}


def user_dir() -> str:
    return pyproj.datadir.get_user_data_dir(True)


def status() -> dict:
    return {name: grid_available(name) for name in GRIDS}


def download(names=None, dest_dir=None, session=None) -> list:
    """Download grids into the PROJ user-writable data dir (searched by PROJ automatically).

    Tries cdn.proj.org, then the PROJ-data GitHub mirror. The sha256 is compared with the
    value checked on 2026-11-21; a different hash is reported (newer grid release?).
    """
    from .stac import download as http_download
    dest_dir = dest_dir or user_dir()
    done = []
    for name in names or list(GRIDS):
        _desc, sub, sha_known = GRIDS[name]
        dest = os.path.join(dest_dir, name)
        if os.path.exists(dest):
            done.append({"name": name, "path": dest, "status": "exists"})
            continue
        errors = []
        for url in (CDN + name, f"{MIRROR}{sub}/{name}"):
            try:
                res = http_download(url, dest, session=session)
            except Exception as exc:          # noqa: BLE001 - try the next source
                errors.append(f"{url}: {exc}")
                continue
            res.update({"name": name, "status": "downloaded", "url": url,
                        "sha256_matches_checked_value": res["sha256"] == sha_known})
            done.append(res)
            break
        else:
            done.append({"name": name, "path": dest, "status": "failed", "errors": errors})
    return done
