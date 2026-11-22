"""attribution.json: licence and source credit that must travel with every derived product."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Optional

from . import __version__
from .sources import Dataset

SCHEMA = "patchwork.gt_lidar.attribution/v1"


def build(dataset: Dataset, region_id: str, input_files: list,
          modifications: list, retrieved_from: Optional[list] = None) -> dict:
    """Attribution record for one region folder.

    ``input_files``: list of dicts with at least ``name`` (and ideally ``sha256``).
    ``modifications``: human-readable list of what was done to the data.
    """
    return {
        "schema": SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generator": f"patchwork tools/gt_lidar {__version__}",
        "region_id": region_id,
        "sources": [{
            "dataset_key": dataset.key,
            "dataset": dataset.title,
            "producer": dataset.provider,
            "distributor": dataset.distributor,
            "license": dataset.license,
            "license_urls": list(dataset.license_urls),
            "attribution_required": True,
            "attribution_text": dataset.attribution_text,
            "derived_work_attribution_text": dataset.derived_attribution_text,
            "where_to_show": ("next to the data / map / image / viewer; if impossible, in "
                              "credits, legend, metadata or documentation (both licences allow "
                              "this fallback)"),
            "modifications": modifications,
            "input_files": [{k: f.get(k) for k in ("name", "sha256", "bytes", "source_url")
                             if f.get(k) is not None} for f in input_files],
            "retrieved_from": retrieved_from or [],
            "evidence_urls": list(dataset.evidence),
            "unverified_items": list(dataset.unverified),
        }],
        "notice": ("Every product derived from this folder (meshes, splats, metrics, figures) "
                   "must carry derived_work_attribution_text. Keep this file next to the data."),
    }


def write(path: str, record: dict) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    return path
