import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from gtlidar import synthetic  # noqa: E402
from gtlidar.crs import grid_available  # noqa: E402


@pytest.fixture(scope="session")
def geoid_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("geoid")
    synthetic.write_gtx(str(d / "syn_mallorca.gtx"), 39.0, 2.0, 0.25, 0.25, 9, 9,
                        synthetic.geoid_mallorca)
    synthetic.write_gtx(str(d / "syn_malmo.gtx"), 55.0, 12.0, 0.25, 0.25, 9, 9,
                        synthetic.geoid_malmo)
    return d


@pytest.fixture(scope="session")
def mallorca_grid(geoid_dir):
    return str(geoid_dir / "syn_mallorca.gtx")


@pytest.fixture(scope="session")
def malmo_grid(geoid_dir):
    return str(geoid_dir / "syn_malmo.gtx")


REAL_ES = grid_available("es_ign_egm08-rednap.tif")
REAL_SE = grid_available("se_lantmateriet_SWEN17_RH2000.tif")
