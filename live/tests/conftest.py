import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


@pytest.fixture(scope="session")
def synth(tmp_path_factory):
    """12 s synthetic session at 4 fps (48 frames) + truth, built once (CPU, ~2 s)."""
    from recon.eval import synth_scene

    root = tmp_path_factory.mktemp("live_synth")
    return synth_scene.build(root, duration_s=12.0, fps=4.0)
