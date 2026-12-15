"""HD-12 last gate before anything leaves the Mac (called by server/mac/push_sessions.sh).

    python -m recon.eval.server.push_guard <export root> [region/session_id ...] [--confirmations FILE]

Exit 0 = every session to be sent passed; non-zero = send NOTHING. Per session:

1. ``export_manifest.json`` is read (not only checked for existence): the session must be listed by
   the export step and every file's sha256 must match; an unlisted or changed file is a forgery/stale copy.
2. ``meta.privacy`` says faces and plates are blurred, ``privacy/blur_report.json`` covers every frame and
   ``raw/raw_manifest.json`` exists (``recon.io.export.check_blurred``, the same check the export used). T-015: a session marked
   "not blurred" (blur_report.status not_required, per_frame blurred:false, privacy.method NOT BLURRED) is refused, no override.
3. The session passes the contract validator (``contracts.validate``, 1.2.1).
3b. (T-014b, QA D2/D15) A person's blur confirmation exists for exactly this ``blur_report.json``
   (``admin/blur_confirmations.json``: default ``<export root>/../admin/``, or ``--confirmations``): sample sheet
   (20 random + 5 low-confidence frames) looked at and picture upright. Missing record, a record from before this rule
   or a different report hash blocks the whole push.
4. Extension whitelist: images jpg/png, others csv/json/txt (``.npy`` only below ``derived/``).
   Everything else (heic, m4v, avi, mkv, webm, dng, mov, mp4, zip, gpx, ...), files without an extension,
   symlinks and anything in ``raw/`` except ``raw_manifest.json`` are refused.

The whitelist is applied to the whole export folder, also when only some sessions are named, because the
folder may be copied later.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from recon.io import blur_confirm
from recon.io import raw_manifest as rawman
from recon.io.common import sha256_file, validate_session
from recon.io.export import ExportError, check_blurred

IMAGE_EXT = {".jpg", ".png"}
OTHER_EXT = {".csv", ".json", ".txt"}
DERIVED_ONLY_EXT = {".npy"}  # reference-SfM point arrays under derived/ (numeric arrays, no media)
MANIFEST = "export_manifest.json"
SKIP_DIRS = {".partial"}


def _files(root: Path):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if rel.parts[0] in SKIP_DIRS:
            continue
        if p.is_symlink() or p.is_file():
            yield p, rel


def check_extensions(root: Path) -> list[str]:
    errs = []
    for p, rel in _files(root):
        if rel.as_posix() == MANIFEST:
            continue
        ext = p.suffix.lower()
        parts = rel.parts
        if p.is_symlink():
            errs.append(f"{rel}: symlink")
        elif "raw" in parts[:-1] and p.name != rawman.MANIFEST_NAME:
            errs.append(f"{rel}: raw media must never leave the Mac")
        elif ext in IMAGE_EXT or ext in OTHER_EXT:
            continue
        elif ext in DERIVED_ONLY_EXT and "derived" in parts[:-1]:
            continue
        else:
            errs.append(f"{rel}: extension '{ext or '(none)'}' is not allowed (jpg, png, csv, json, txt)")
    return errs


def _listed(manifest: dict) -> dict[str, dict[str, str]]:
    """session -> sha256 map of its LAST export entry."""
    out: dict[str, dict[str, str]] = {}
    exports = manifest.get("exports")
    if not isinstance(exports, list):
        return out
    for e in exports:
        for s in (e.get("sessions") or []) if isinstance(e, dict) else []:
            if isinstance(s, dict) and isinstance(s.get("session"), str) and isinstance(s.get("sha256"), dict):
                out[s["session"]] = s["sha256"]
    return out


def find_sessions(root: Path) -> list[str]:
    return sorted(p.parent.relative_to(root).as_posix() for p in root.glob("*/*/meta.json") if p.parent.parent.name not in SKIP_DIRS)


def check_session(root: Path, sid: str, listed: dict[str, dict[str, str]], confirmations: Path | None = None) -> list[str]:
    errs = []
    sdir = root / sid
    if sid not in listed:
        return [f"{sid}: not listed in {MANIFEST} (not made by the export step)"]
    want = listed[sid]
    have = {q.relative_to(sdir).as_posix(): q for q in sorted(sdir.rglob("*")) if q.is_file() or q.is_symlink()}
    for rel in sorted(set(have) - set(want)):
        errs.append(f"{sid}: {rel} is not in the export manifest")
    for rel in sorted(set(want) - set(have)):
        errs.append(f"{sid}: {rel} is in the export manifest but missing")
    for rel in sorted(set(have) & set(want)):
        if have[rel].is_symlink() or sha256_file(have[rel]) != want[rel]:
            errs.append(f"{sid}: {rel} differs from the export manifest (sha256)")
    if errs:
        return errs[:10]
    try:
        check_blurred(sdir)
    except (ExportError, OSError, KeyError, ValueError) as exc:
        return [f"{sid}: {exc}"]
    conf = Path(confirmations) if confirmations else blur_confirm.default_confirmations(root)
    # root = <PATCHWORK_data>/export, so the default record file is <PATCHWORK_data>/admin/blur_confirmations.json
    bad = blur_confirm.check_session_confirmation(sdir, sid, conf)
    if bad:
        return [f"{sid}: {bad[0]} (record file {conf})"]
    rep = validate_session(sdir, check_parent=True)
    if rep.errors:
        errs.append(f"{sid}: contract validation failed: " + "; ".join(str(e) for e in list(rep.errors)[:3]))
    return errs


def check_push(root: Path, ids: list[str] | None = None, confirmations: Path | None = None) -> list[str]:
    """All reasons to refuse sending (empty list = OK). Never raises for bad data."""
    root = Path(root)
    mp = root / MANIFEST
    if not mp.is_file():
        return [f"{root} has no {MANIFEST}: this is not an export folder"]
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{MANIFEST} unreadable: {exc}"]
    if not isinstance(manifest, dict):
        return [f"{MANIFEST} is not a JSON object"]
    errs = check_extensions(root)
    if ids:
        for i in ids:
            parts = i.split("/")
            if len(parts) != 2 or any(x in ("", ".", "..") for x in parts) or i.startswith("/"):
                errs.append(f"{i}: session id must look like region/session_id")
        if errs:
            return errs
        sessions = list(ids)
        for i in sessions:
            if not (root / i / "meta.json").is_file():
                errs.append(f"{i}: not found in the export folder")
    else:
        sessions = find_sessions(root)
        known = {s.split("/")[0] for s in sessions}
        for p in root.iterdir():
            if p.name in SKIP_DIRS or p.name == MANIFEST:
                continue
            if p.is_file() or p.name not in known:
                errs.append(f"{p.name}: is not a session region folder (would be sent with 'all')")
        if not sessions:
            errs.append("no sessions in the export folder")
    if errs:
        return errs
    listed = _listed(manifest)
    for sid in sessions:
        errs += check_session(root, sid, listed, confirmations)
    return errs


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    confirmations = None
    if "--confirmations" in args:
        i = args.index("--confirmations")
        if i + 1 >= len(args):
            print("--confirmations needs a file", file=sys.stderr)
            return 2
        confirmations = Path(args[i + 1]).expanduser()
        del args[i : i + 2]
    if not args:
        print("usage: python -m recon.eval.server.push_guard <export root> [region/session_id ...] [--confirmations FILE]", file=sys.stderr)
        return 2
    root, ids = Path(args[0]).expanduser(), args[1:]
    try:
        errs = check_push(root, ids, confirmations)
    except Exception as exc:  # noqa: BLE001 - fail closed
        errs = [f"guard crashed: {type(exc).__name__}: {exc}"]
    if errs:
        print("PUSH BLOCKED (HD-12): nothing was sent.", file=sys.stderr)
        for e in errs[:30]:
            print(f"  - {e}", file=sys.stderr)
        if len(errs) > 30:
            print(f"  ... and {len(errs) - 30} more", file=sys.stderr)
        return 2
    n = len(ids) if ids else len(find_sessions(root))
    print(f"push guard OK: {n} session(s) pass (manifest, blur, human blur confirmation, contract, extensions)")
    for s in (ids or find_sessions(root)):
        print(f"  will send: {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
