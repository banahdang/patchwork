"""Human blur confirmation: sample, sheet, record, check (T-014b; QA D2 / D15).

The blur detector's recall on real footage is unknown and the person looking at the blurred frames is the only
gate that can see a missed face. So:

* ``pick_sample``: the frames the person must look at are fixed - **20 random frames + the 5 frames whose weakest
  detection has the lowest confidence** (all frames when the session has <= 25). The random choice is seeded with the
  session_id, so the sample is the same every time and cannot be re-rolled until it looks good.
* ``prepare``: writes the contact sheet (blur boxes in red, low-confidence frames marked) and ``sample.json`` into
  ``PATCHWORK_data/admin/blur_samples/<region>__<session_id>/``. The sheet shows blurred frames only; it stays on the Mac.
* ``purge_raw --confirm-blur`` refuses to record a confirmation without that sample file and without the two explicit
  statements (``--sample-viewed``: every tile looked at, no readable face/plate; ``--preview-upright``: the picture stands
  upright, E10). The record in ``admin/blur_confirmations.json`` carries the sha256 of ``privacy/blur_report.json``.
* ``export`` and ``push_guard`` call ``check_record``: no record, a record from before this rule, or a blur report whose
  hash differs from the record -> blocked.

Limit (unchanged): this proves that a record exists for exactly this blur report, not who made it (D2: whoever can write
the admin folder can forge it). Not a second detector - see the T-014b report for the design of the optional re-scan.

    python -m recon.io.blur_confirm --sessions PATCHWORK_data/sessions --sheet all
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

from recon.io.common import sha256_file, write_json

CONFIRM_NAME = "blur_confirmations.json"
SAMPLES_DIR = "blur_samples"
N_RANDOM = 20
N_LOW = 5
RECORD_VERSION = 2


def report_sha256(session: Path) -> str:
    return sha256_file(Path(session) / "privacy" / "blur_report.json")


def _rng(session_id: str) -> random.Random:
    return random.Random(int.from_bytes(hashlib.sha256(session_id.encode("utf-8")).digest()[:8], "big"))


def _weakest(rec: dict) -> float | None:
    sc = [b[5] for b in rec.get("boxes", []) if len(b) > 5]
    if not rec.get("boxes"):
        return None
    return min((0.5 if s is None else float(s)) for s in sc) if sc else 0.5


def pick_sample(report: dict, session_id: str, n_random: int = N_RANDOM, n_low: int = N_LOW) -> dict:
    """Fixed review sample: ``low_conf`` (<= n_low frames with the lowest weakest-detection score) + ``random`` (n_random of the
    rest, seeded by session_id). Frame ids as in the blur report; ``frames`` = both, sorted."""
    per = {int(r["frame_id"]): r for r in report.get("per_frame", [])}
    ids = sorted(per)
    scored = sorted(((_weakest(per[i]), i) for i in ids if _weakest(per[i]) is not None))
    low = [i for _, i in scored[:n_low]]
    rest = [i for i in ids if i not in set(low)]
    if len(low) < n_low:  # too few frames with detections: the remaining low-confidence slots are random frames too
        extra = _rng(session_id + "/low").sample(rest, min(n_low - len(low), len(rest)))
        low += sorted(extra)
        rest = [i for i in rest if i not in set(extra)]
    rnd = sorted(_rng(session_id).sample(rest, min(n_random, len(rest))))
    return {"seed": session_id, "low_conf": sorted(low), "random": rnd, "frames": sorted(set(low) | set(rnd))}


def sample_dir(admin: Path, label: str) -> Path:
    return Path(admin) / SAMPLES_DIR / label.replace("/", "__")


def make_sheet(session: Path, sample: dict, out_png: Path, cols: int = 4, tile: int = 480) -> Path:
    import numpy as np
    from PIL import Image, ImageDraw

    from recon.privacy.blur import rotate_boxes

    rep = json.loads((session / "privacy" / "blur_report.json").read_text(encoding="utf-8"))
    per = {int(r["frame_id"]): r for r in rep["per_frame"]}
    files = {int(p.stem): p for p in (session / "rgb").iterdir() if p.stem.isdigit()}
    ids = sample["frames"]
    rows = max(1, -(-len(ids) // cols))
    label_h = 16
    sheet = Image.new("RGB", (cols * tile, rows * (tile + label_h)), "white")
    d = ImageDraw.Draw(sheet)
    for n, fid in enumerate(ids):
        rec = per.get(fid, {})
        k = rec.get("k", 0)
        with Image.open(files[fid]) as im:
            im = im.convert("RGB")
            w, h = im.size
            arr = np.rot90(np.asarray(im), k) if k else np.asarray(im)
            boxes = rotate_boxes([tuple(b[:4]) for b in rec.get("boxes", [])], k, w, h) if k else [tuple(b[:4]) for b in rec.get("boxes", [])]
            im = Image.fromarray(np.ascontiguousarray(arr))
            uw, uh = im.size
            s = tile / max(uw, uh)
            im = im.resize((max(1, int(uw * s)), max(1, int(uh * s))))
            dd = ImageDraw.Draw(im)
            for b in boxes:
                dd.rectangle([b[0] * s, b[1] * s, b[2] * s, b[3] * s], outline=(255, 0, 0), width=2)
        x, y = (n % cols) * tile, (n // cols) * (tile + label_h)
        sheet.paste(im, (x + (tile - im.size[0]) // 2, y + (tile - im.size[1]) // 2))
        low = fid in sample["low_conf"]
        d.rectangle([x, y, x + tile - 1, y + tile - 1], outline=(255, 140, 0) if low else (200, 200, 200), width=4 if low else 1)
        wk = _weakest(rec)
        d.text((x + 3, y + tile + 2), f"frame {fid}  " + ("LOW-CONF " if low else "random ") + (f"weakest box {wk:.2f}" if wk is not None else "no box"), fill=(0, 0, 0))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_png)
    return out_png


def prepare(session: Path, admin: Path, label: str) -> dict:
    """Write sample.json + sheet.png for one session (idempotent: same report -> same sample)."""
    session = Path(session)
    rep = json.loads((session / "privacy" / "blur_report.json").read_text(encoding="utf-8"))
    sid = session.name
    sample = pick_sample(rep, sid)
    d = sample_dir(admin, label)
    sheet = make_sheet(session, sample, d / "sample_sheet.png")
    info = {"session": label, "blur_report_sha256": report_sha256(session), "sample": sample, "sheet": str(sheet)}
    write_json(d / "sample.json", info)
    return info


def read_sample(admin: Path, label: str) -> dict | None:
    p = sample_dir(admin, label) / "sample.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def make_record(session: Path, sample: dict, *, now_stamp: str, by: str = "", first: str | None = None) -> dict:
    rec = {
        "confirmed_utc": first or now_stamp,
        "record_version": RECORD_VERSION,
        "blur_report_sha256": report_sha256(session),
        "sample": {k: sample[k] for k in ("seed", "low_conf", "random")},
        "checks": {"sample_viewed": True, "preview_upright": True},
    }
    if first and first != now_stamp:
        rec["reconfirmed_utc"] = now_stamp
    if by:
        rec["by"] = by
    return rec


def check_record(session: Path, entry: dict | None) -> list[str]:
    """Reasons why ``entry`` (the record of this session) is not a valid human confirmation of this session's blur report."""
    session = Path(session)
    if not isinstance(entry, dict) or not entry.get("confirmed_utc"):
        return ["no human blur confirmation record (admin/blur_confirmations.json): look at the sample sheet and run purge_raw --confirm-blur"]
    if entry.get("record_version", 1) < RECORD_VERSION or not all((entry.get("checks") or {}).get(k) is True for k in ("sample_viewed", "preview_upright")):
        return ["the blur confirmation is from before the sample/upright rule (T-014b): look at the sample sheet and confirm again"]
    try:
        have = report_sha256(session)
    except OSError:
        return ["privacy/blur_report.json missing"]
    if entry.get("blur_report_sha256") != have:
        return ["blur_report.json differs from the one that was confirmed (re-converted or edited): confirm again after looking at the sample"]
    try:
        rep = json.loads((session / "privacy" / "blur_report.json").read_text(encoding="utf-8"))
        want = pick_sample(rep, session.name)
    except (OSError, ValueError, KeyError):
        return ["blur_report.json unreadable"]
    got = entry.get("sample") or {}
    if got.get("low_conf") != want["low_conf"] or got.get("random") != want["random"]:
        return ["the confirmed sample is not the fixed sample of this session (20 random + 5 low-confidence frames, seed = session_id)"]
    return []


def read_confirmations(path: Path) -> dict:
    p = Path(path)
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def check_session_confirmation(session: Path, label: str, confirmations: Path) -> list[str]:
    return check_record(session, read_confirmations(confirmations).get(label))


def default_confirmations(sessions_root: Path) -> Path:
    return Path(sessions_root).parent / "admin" / CONFIRM_NAME


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.io.blur_confirm", description="Make the fixed blur review sample (20 random + 5 low-confidence frames) as a contact sheet.")
    ap.add_argument("--sessions", required=True)
    ap.add_argument("--sheet", nargs="+", required=True, metavar="REGION/SESSION", help="sessions to prepare ('all' = every session without a valid confirmation)")
    ap.add_argument("--admin", help="admin folder (default: <sessions>/../admin)")
    args = ap.parse_args(argv)
    root = Path(args.sessions).expanduser().resolve()
    admin = Path(args.admin) if args.admin else root.parent / "admin"
    every = sorted(p.parents[1] for p in root.glob("*/*/privacy/blur_report.json") if not p.parents[2].name.startswith(("_", ".")))
    if args.sheet == ["all"]:
        conf = read_confirmations(admin / CONFIRM_NAME)
        todo = [s for s in every if check_record(s, conf.get(f"{s.parent.name}/{s.name}"))]
    else:
        todo = [root / x for x in args.sheet]
    bad = 0
    for s in todo:
        label = f"{s.parent.name}/{s.name}"
        try:
            info = prepare(s, admin, label)
            print(f"SHEET  {label}  {len(info['sample']['frames'])} frames  {info['sheet']}")
        except (OSError, KeyError, ValueError) as exc:
            bad += 1
            print(f"FAILED {label}: {exc}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
