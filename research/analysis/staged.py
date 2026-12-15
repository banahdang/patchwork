"""Stage-by-stage analysis with real rater forms (p0_eval 6.2, 3.6; rc5: "동결 전 필수").

The study needs ratings in stages (calibration -> confirmatory A -> model selection -> gate -> map). ``FileRater`` is a ``rate(items, stage)``
callable backed by files: when the forms for a stage are not there yet it writes the item list (blind: item id and block only), appends the items to
a cumulative key file and raises ``NeedRatings``. Raters fill the forms, the analysis is run again, and it goes one stage further.

Files in ``workdir``: ``key.csv`` (item_id -> session, method, config, duration; S7 only, never shared with raters),
``rater_*.csv`` (forms as in p0_rater_form.csv), ``stage_<stage>_items.csv`` and ``stage_<stage>_order.csv`` (what the raters get).
Items are matched to forms through the run they stand for, so item ids need not be reproduced by a re-run.
"""
from __future__ import annotations

import csv
from pathlib import Path

from . import human as H
from . import items as IT


class NeedRatings(Exception):
    def __init__(self, stage: str, n_missing: int, path: Path):
        super().__init__(f"stage '{stage}': {n_missing} items need ratings; item list written to {path}")
        self.stage, self.n_missing, self.path = stage, n_missing, path


def _run(d) -> tuple:
    return (d["session_id"], d["method"], d["config"], int(d["duration_s"]))


class FileRater:
    def __init__(self, workdir, rater_ids: list[str]):
        self.dir = Path(workdir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.rater_ids = list(rater_ids)

    def _key(self) -> dict[str, dict]:
        p = self.dir / "key.csv"
        return IT.read_key(p) if p.exists() else {}

    def _rows_by_run(self, key):
        by = {}
        for r in H.read_forms(sorted(self.dir.glob("rater_*.csv"))):
            k = key.get(r["item_id"])
            if k is not None:
                by.setdefault(_run(k), []).append(r)
        return by

    def __call__(self, items, stage):
        key = self._key()
        by_run = self._rows_by_run(key)
        known = {_run(k): iid for iid, k in key.items()}
        out, missing = [], []
        for it in items:
            rows = by_run.get(_run(it), [])
            if {r["rater_id"] for r in rows} >= set(self.rater_ids):
                out += [{**r, "item_id": it["item_id"]} for r in rows]
            else:
                missing.append(it)
        if missing:
            send = [{**it, "item_id": known.get(_run(it), it["item_id"])} for it in missing]
            new = [i for i in send if _run(i) not in known]
            if new:
                IT.write_key(self.dir / "key.csv", [{**k, "item_id": iid} for iid, k in key.items()] + new)
            sess = {i["item_id"]: i["session_id"] for i in send}
            path = self.dir / f"stage_{stage}_items.csv"
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["item_id", "block_id"])
                for i in send:
                    w.writerow([i["item_id"], i.get("block_id", stage)])
            orders = IT.rater_orders(send, sess, self.rater_ids)
            with open(self.dir / f"stage_{stage}_order.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["rater_id", "item_order", "item_id", "block_id"])
                bid = {i["item_id"]: i.get("block_id", stage) for i in send}
                for rid, order in orders.items():
                    for k, iid in enumerate(order, 1):
                        w.writerow([rid, k, iid, bid[iid]])
            raise NeedRatings(stage, len(missing), path)
        return out
