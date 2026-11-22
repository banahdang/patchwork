#!/usr/bin/env python3
"""Build the rejection examples of contracts/examples/invalid/cases.json as real folders.

    python contracts/examples/materialize_invalid.py OUT_DIR [--check]
    python contracts/examples/materialize_invalid.py OUT_DIR --variants [--check]

Each case becomes OUT_DIR/{case_id}/sessions/{region}/{session}/ so the
layout checks behave exactly as in the real data store. With --check the
validator is run on every case and the script fails unless each case is
rejected with its expected error code. With --variants the valid variants of
contracts/examples/valid_variants.json are built instead (export copy, purged
raw/, 1.1.0 compatibility); --check then requires no errors and exactly the
expected warnings.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import sys
from pathlib import Path
from typing import Any

EXAMPLES = Path(__file__).resolve().parent
CASES_FILE = EXAMPLES / "invalid" / "cases.json"
VARIANTS_FILE = EXAMPLES / "valid_variants.json"


def load_cases() -> dict:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def load_variants() -> dict:
    return json.loads(VARIANTS_FILE.read_text(encoding="utf-8"))


def _walk(obj: Any, path: str):
    parts = path.split("/")
    for p in parts[:-1]:
        obj = obj[int(p)] if isinstance(obj, list) else obj[p]
    last = parts[-1]
    return obj, (int(last) if isinstance(obj, list) else last)


def _json_edit(file: Path, fn) -> None:
    data = json.loads(file.read_text(encoding="utf-8"))
    fn(data)
    file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _csv_edit(file: Path, fn) -> None:
    with open(file, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    rows = fn(rows)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    file.write_text(buf.getvalue(), encoding="utf-8")


def apply_op(session: Path, op: dict) -> Path:
    """Apply one mutation; returns the (possibly moved) session path."""
    kind = op["op"]
    if kind in ("meta_set", "meta_delete", "json_set"):
        target = session / op.get("file", "meta.json")

        def edit(data):
            parent, key = _walk(data, op["path"])
            if kind == "meta_delete":
                del parent[key]
            else:
                parent[key] = op["value"]

        _json_edit(target, edit)
    elif kind == "csv_header":
        _csv_edit(session / op["file"], lambda rows: [op["header"].split(",")] + rows[1:])
    elif kind == "csv_set":

        def edit_rows(rows):
            col = rows[0].index(op["column"])
            rows[1 + op["row"]][col] = op["value"]
            return rows

        _csv_edit(session / op["file"], edit_rows)
    elif kind == "csv_scale":

        def scale_rows(rows):
            col = rows[0].index(op["column"])
            for r in rows[1:]:
                r[col] = repr(float(r[col]) * op["factor"])
            return rows

        _csv_edit(session / op["file"], scale_rows)
    elif kind == "csv_swap":

        def swap_rows(rows):
            a, b = rows[0].index(op["a"]), rows[0].index(op["b"])
            for r in rows[1:]:
                r[a], r[b] = r[b], r[a]
            return rows

        _csv_edit(session / op["file"], swap_rows)
    elif kind == "copy":
        shutil.copy2(session / op["src"], session / op["dst"])
    elif kind == "image_rotate":
        from PIL import Image

        for f in sorted((session / op["dir"]).iterdir()):
            with Image.open(f) as im:
                rotated = im.rotate(op["degrees"], expand=True)
            rotated.save(f)
    elif kind == "delete":
        p = session / op["file"]
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    elif kind == "rename_session":
        new = session.with_name(op["name"])
        session.rename(new)
        session = new
    elif kind == "move_region":
        dest = session.parent.parent / op["region"] / session.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        session.rename(dest)
        session = dest
    else:
        raise ValueError(f"unknown op {kind!r}")
    return session


def materialize(case: dict, out_root: Path, spec: dict | None = None) -> Path:
    """Create the mutated session for one case under out_root/{case_id}/ and return its path."""
    spec = spec or load_cases()
    base_rel = Path(spec["bases"][case["base"]])
    base = EXAMPLES / base_rel
    dest = Path(out_root) / case["id"] / "sessions" / base.parent.name / base.name
    if dest.parent.parent.parent.exists():
        shutil.rmtree(dest.parent.parent.parent)
    shutil.copytree(base, dest)
    for op in case["ops"]:
        dest = apply_op(dest, op)
    return dest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_dir")
    ap.add_argument("--check", action="store_true", help="run the validator and require the expected codes")
    ap.add_argument("--variants", action="store_true", help="build the valid variants (valid_variants.json) instead of the rejection cases")
    args = ap.parse_args(argv)
    spec = load_variants() if args.variants else load_cases()
    failures = 0
    if args.check:
        sys.path.insert(0, str(EXAMPLES.parents[1]))
        from contracts.validate import validate_session
    for case in spec["cases"]:
        path = materialize(case, Path(args.out_dir), spec)
        line = f"{case['id']:34s} -> {path}"
        if args.check and args.variants:
            rep = validate_session(path)
            warns = sorted(i.code for i in rep.warnings)
            hit = rep.ok and warns == sorted(case["expect_warnings"])
            failures += not hit
            line = f"{'VALID   ' if hit else 'WRONG   '} {case['id']:34s} errors {sorted(rep.error_codes)} warnings {warns}"
        elif args.check:
            rep = validate_session(path)
            hit = case["expect"] in rep.error_codes
            failures += not hit
            line = f"{'REJECTED' if hit else 'MISSED  '} {case['id']:34s} expect {case['expect']:22s} got {sorted(rep.error_codes)}"
        print(line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
