import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

EXAMPLES = REPO / "contracts" / "examples"
IPHONE = EXAMPLES / "valid" / "sessions" / "es-sapobla" / "20261205_iph13mini_001"
S23 = EXAMPLES / "valid" / "sessions" / "se-malmo" / "20261206_s23_001"
VIDEO = EXAMPLES / "valid" / "sessions" / "zz-misc" / "20261207_iph13mini_001"
INBOX = EXAMPLES / "inbox"


@pytest.fixture
def iphone_session():
    return IPHONE


@pytest.fixture
def s23_session():
    return S23
