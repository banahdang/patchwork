"""Load analysis switches/thresholds from JSON (p0_eval 7.1, 8.2, 8.3, 9.5)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

DEFAULT_PATH = Path(__file__).with_name("thresholds_v0.json")


def load(path: str | Path | None = None, **overrides) -> dict:
    """Return a config dict. ``overrides`` use dotted keys, e.g. ``**{"selection.min_tie_sessions": 2}``."""
    cfg = json.loads(Path(path or DEFAULT_PATH).read_text(encoding="utf-8"))
    cfg = copy.deepcopy(cfg)
    for k, v in overrides.items():
        cur = cfg
        parts = k.split(".")
        for p in parts[:-1]:
            cur = cur[p]
        cur[parts[-1]] = v
    return cfg
