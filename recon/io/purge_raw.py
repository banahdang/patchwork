"""Delete unblurred originals once the blur is confirmed - within 7 days (HUB HD-12, T-009 4.3-3).

    python -m recon.io.purge_raw --sessions PATCHWORK_data/sessions                  # status: what is confirmed / deletable / overdue
    python -m recon.io.purge_raw --sessions PATCHWORK_data/sessions --confirm-blur all   # record "blur checked" (after looking at the previews)
    python -m recon.io.purge_raw --sessions PATCHWORK_data/sessions --yes            # delete

HD-12: "after the blur is confirmed, delete the originals **within 7 days**". So:

* A session is deletable as soon as its blur confirmation is recorded
  (``PATCHWORK_data/admin/blur_confirmations.json``, written by ``--confirm-blur``, which first
  re-checks the blur report and (T-014b) needs the sample sheet of ``recon.io.blur_confirm`` plus ``--sample-viewed`` and
  ``--preview-upright``; export and push_guard require the same record; kept outside the session because the contract allows only
  ``present``/``purged_utc`` to change in raw_manifest.json and never exports it). ``--min-days-after-confirm`` (default 0) can hold deletion back.
* No confirmation record -> never deleted (listed as ``skip ... blur not confirmed``).
* Originals still present more than ``--deadline-days`` (default 7) after the confirmation are
  reported as ``WARNING OVERDUE`` (the list/status output; exit code stays 0, ``--strict`` makes it 3).

Deletable files: media in each session's ``raw/`` (video, NeRFCapture zip, spike zip; with
``--include-gpx`` also the day GPX copies). The SHA-256 is re-checked against ``raw/raw_manifest.json``
before deleting; the entry is then marked ``present: false`` with ``purged_utc``. The same originals
still in ``_inbox/<day>/`` (only files listed in converted.csv whose SHA-256 matches a confirmed
session's manifest) go too. A day folder whose capture files are all gone is moved to
``PATCHWORK_data/inbox_archive/`` so ``contracts/inbox.py --all`` stays clean.

Without ``--yes`` nothing is deleted. Every deletion is appended to the purge log (default
``PATCHWORK_data/admin/raw_purge_log.csv``). Look at the previews (blur boxes) before you confirm.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from recon.io import blur_confirm
from recon.io import raw_manifest as rawman
from recon.io.common import cinbox, parse_utc, sha256_file, write_json
from recon.io.export import ExportError, check_blurred

CONFIRM_NAME = "blur_confirmations.json"
LOG_HEADER = ["purged_utc", "path", "sha256", "bytes", "session"]


def _now(override: str | None) -> datetime:
    return parse_utc(override) if override else datetime.now(timezone.utc)


def confirm_path(root: Path) -> Path:
    return root.parent / "admin" / CONFIRM_NAME


def read_confirmations(root: Path) -> dict:
    p = confirm_path(root)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _days_since(iso: str | None, now: datetime) -> float | None:
    return None if not iso else (now - parse_utc(iso)).total_seconds() / 86400


def scan(root: Path, include_gpx: bool, now: datetime) -> tuple[list[dict], list[dict], list[str]]:
    """-> (sessions, files, skipped). ``files``: every original still on disk that belongs to a session
    (raw/ media, matching _inbox copies); each carries the session's confirmation age (None = not confirmed)."""
    roles = set(rawman.MEDIA_ROLES) | ({"gpx_day_track"} if include_gpx else set())
    sessions, files, skipped = [], [], []
    conf = read_confirmations(root)
    sha_to_session: dict[str, dict] = {}
    for mp in sorted(root.glob(f"*/*/raw/{rawman.MANIFEST_NAME}")):
        s = mp.parents[1]
        if s.parent.name.startswith(("_", ".")):
            continue
        man = json.loads(mp.read_text(encoding="utf-8"))
        label = f"{s.parent.name}/{s.name}"
        confirmed = (conf.get(label) or {}).get("confirmed_utc")
        info = {"label": label, "dir": s, "confirmed_utc": confirmed, "confirmed_days": _days_since(confirmed, now), "present": 0, "blur_ok": True}
        if confirmed:
            try:
                check_blurred(s)
            except ExportError as exc:
                info["blur_ok"] = False
                skipped.append(f"{label}: {exc}")
            else:
                bad = blur_confirm.check_record(s, conf.get(label))  # T-014b: an old/other record does not allow deleting the originals
                if bad:
                    info["blur_ok"] = False
                    skipped.append(f"{label}: {bad[0]} - originals not deleted")
        for f in man["files"]:
            sha_to_session[f["sha256"]] = info
        for f in man["files"]:
            if f.get("present", True) and f["role"] in roles:
                info["present"] += 1
                files.append({"path": s / "raw" / f["name"], "sha256": f["sha256"], "bytes": f["bytes"], "session": label, "info": info})
        if not confirmed and info["present"]:
            skipped.append(f"{label}: blur not confirmed (no record in admin/blur_confirmations.json) - not deleted; after checking the preview run --confirm-blur")
        sessions.append(info)
    inbox = root / "_inbox"
    for day in sorted(inbox.iterdir()) if inbox.is_dir() else []:
        cc = day / "converted.csv"
        if not day.is_dir() or not cc.is_file():
            continue
        with open(cc, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            p = day / r["file"]
            if not p.is_file():
                continue
            sha = sha256_file(p)
            if sha not in sha_to_session:
                skipped.append(f"{day.name}/{r['file']}: sha256 not found in any session manifest - not deleted")
                continue
            info = sha_to_session[sha]
            info["present"] += 1
            files.append({"path": p, "sha256": sha, "bytes": p.stat().st_size, "session": info["label"], "info": info})
        if include_gpx and rows:
            for g in day.glob("*.gpx"):
                sha = sha256_file(g)
                if sha in sha_to_session:
                    files.append({"path": g, "sha256": sha, "bytes": g.stat().st_size, "session": sha_to_session[sha]["label"], "info": sha_to_session[sha]})
    return sessions, files, skipped


def candidates(root: Path, min_days: float, include_gpx: bool, now: datetime) -> tuple[list[dict], list[str]]:
    """Files that may be deleted now: blur confirmed (and the blur report still complete), >= min_days after the confirmation."""
    _, files, skipped = scan(root, include_gpx, now)
    out = []
    for f in files:
        i = f["info"]
        if i["confirmed_utc"] and i["blur_ok"] and i["confirmed_days"] >= min_days:
            out.append({k: f[k] for k in ("path", "sha256", "bytes", "session")} | {"age_days": round(i["confirmed_days"], 1)})
    return out, skipped


def overdue(root: Path, deadline_days: float, include_gpx: bool, now: datetime) -> list[dict]:
    """Sessions whose originals are still on disk more than ``deadline_days`` after the blur confirmation (HD-12)."""
    sessions, _, _ = scan(root, include_gpx, now)
    return [s for s in sessions if s["present"] and s["confirmed_days"] is not None and s["confirmed_days"] > deadline_days]


def confirm_blur(root: Path, which: list[str], now: datetime, by: str = "", sample_viewed: bool = False, preview_upright: bool = False) -> int:
    """Record the human blur check in admin/blur_confirmations.json (T-014b: only after the fixed sample sheet exists and the
    person states that every sample tile was looked at and the picture stands upright; the record carries the sha256 of
    the blur report). The first confirmation date is kept (HD-12 deadline)."""
    sessions, _, _ = scan(root, False, now)
    by_label = {s["label"]: s for s in sessions}
    labels = sorted(by_label) if which == ["all"] else which
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    admin = root.parent / "admin"
    bad = 0
    conf = read_confirmations(root)
    if not (sample_viewed and preview_upright):
        print("REFUSED  the blur confirmation needs both statements: --sample-viewed (every tile of the sample sheet looked at: no readable "
              "face or plate) and --preview-upright (the picture stands upright). Make the sheet: python -m recon.io.blur_confirm --sessions "
              f"{root} --sheet all")
        return 1
    for lab in labels:
        s = by_label.get(lab)
        if s is None:
            print(f"REFUSED  {lab}: no such session with raw/raw_manifest.json")
            bad += 1
            continue
        try:
            check_blurred(s["dir"])
        except ExportError as exc:
            print(f"REFUSED  {lab}: {exc}")
            bad += 1
            continue
        info = blur_confirm.read_sample(admin, lab)
        if info is None or info.get("blur_report_sha256") != blur_confirm.report_sha256(s["dir"]):
            print(f"REFUSED  {lab}: no sample sheet for this blur report yet - make it, look at it, then confirm: "
                  f"python -m recon.io.blur_confirm --sessions {root} --sheet {lab}")
            bad += 1
            continue
        old = conf.get(lab)
        if old and not blur_confirm.check_record(s["dir"], old):
            print(f"already confirmed  {lab}  ({old['confirmed_utc']})")
            continue
        rec = blur_confirm.make_record(s["dir"], info["sample"], now_stamp=stamp, by=by, first=(old or {}).get("confirmed_utc"))
        conf[lab] = rec
        print(f"CONFIRMED  {lab}  at {stamp}  ({len(info['sample']['low_conf'])} low-confidence + {len(info['sample']['random'])} random frames; delete the originals within 7 days)")
    write_json(confirm_path(root), conf)
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.io.purge_raw", description="Status / confirm blur / delete unblurred originals (HD-12: delete within 7 days of the blur check).")
    ap.add_argument("--sessions", required=True)
    ap.add_argument("--confirm-blur", nargs="+", metavar="REGION/SESSION", help="record that the blur was checked ('all' = every session whose blur report is complete)")
    ap.add_argument("--confirmed-by", default="", help="optional note stored with --confirm-blur")
    ap.add_argument("--sample-viewed", action="store_true", help="with --confirm-blur: I looked at every tile of the sample sheet (20 random + 5 low-confidence frames) and no face/plate is readable")
    ap.add_argument("--preview-upright", action="store_true", help="with --confirm-blur: the picture stands upright (not upside down / mirrored)")
    ap.add_argument("--min-days-after-confirm", type=float, default=0.0, help="hold deletion back this many days after the confirmation (default 0 = delete at once)")
    ap.add_argument("--deadline-days", type=float, default=7.0, help="HD-12 deadline after the confirmation; originals still present later are reported OVERDUE (default 7)")
    ap.add_argument("--strict", action="store_true", help="exit code 3 when something is overdue")
    ap.add_argument("--include-gpx", action="store_true", help="also delete the day GPX copies")
    ap.add_argument("--yes", action="store_true", help="really delete (otherwise list only)")
    ap.add_argument("--log", help="purge log CSV (default: <sessions>/../admin/raw_purge_log.csv)")
    ap.add_argument("--now", help=argparse.SUPPRESS)  # tests: fixed 'now'
    args = ap.parse_args(argv)
    root = Path(args.sessions).expanduser().resolve()
    now = _now(args.now)
    if args.confirm_blur:
        return confirm_blur(root, args.confirm_blur, now, args.confirmed_by, args.sample_viewed, args.preview_upright)
    cands, skipped = candidates(root, args.min_days_after_confirm, args.include_gpx, now)
    total = sum(c["bytes"] for c in cands)
    late = overdue(root, args.deadline_days, args.include_gpx, now)
    for c in cands:
        print(f"{'DELETE' if args.yes else 'would delete'}  {c['path']}  {c['bytes'] / 1e6:.1f} MB  ({c['session']}, {c['age_days']} d after blur check)")
    for s in skipped:
        print(f"skip  {s}")
    for s in late:
        print(f"WARNING OVERDUE  {s['label']}: originals still present {s['confirmed_days']:.1f} days after the blur check ({s['confirmed_utc']}); HD-12 deadline is {args.deadline_days:g} days")
    if not args.yes:
        print(f"\n{len(cands)} file(s), {total / 1e6:.1f} MB deletable now" + (f"; {len(late)} session(s) OVERDUE" if late else "") + ". Check the previews / --confirm-blur, then re-run with --yes.")
        return 3 if (late and args.strict) else 0
    log = Path(args.log) if args.log else root.parent / "admin" / "raw_purge_log.csv"
    log.parent.mkdir(parents=True, exist_ok=True)
    new = not log.is_file()
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    bad = 0
    with open(log, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(LOG_HEADER)
        for c in cands:
            p = Path(c["path"])
            if sha256_file(p) != c["sha256"]:
                print(f"NOT DELETED (sha256 changed): {p}")
                bad += 1
                continue
            p.unlink()
            if p.parent.name == "raw":
                rawman.mark_purged(p.parent.parent, [p.name], stamp)
            w.writerow([stamp, str(p), c["sha256"], c["bytes"], c["session"]])
    inbox = root / "_inbox"
    for day in sorted(inbox.iterdir()) if inbox.is_dir() else []:
        if not (day.is_dir() and (day / "converted.csv").is_file()):
            continue
        captures = [f for f in day.iterdir() if f.suffix.lower() in cinbox.CAPTURE_SUFFIXES]
        if not captures:
            dst = root.parent / "inbox_archive" / day.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.move(str(day), str(dst))
                print(f"archived {day.name} -> {dst}")
    print(f"\ndeleted {len(cands) - bad} file(s), {total / 1e6:.1f} MB; log {log}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
