"""Export blurred sessions for the cloud (GPU server, Claude workspace) - HUB HD-12.

    python -m recon.io.export --sessions PATCHWORK_data/sessions --out PATCHWORK_data/export --all
    python -m recon.io.export --sessions ... --out ... se-malmo/20261208_iph13mini_001 [...]

Copies each session **without the media in raw/** (original video, NeRFCapture
zip, spike zip, day GPX): ``raw/`` in the copy holds only ``raw_manifest.json``
(sha256, size, metadata). Refuses a session unless meta.privacy says faces and
plates are blurred, privacy/blur_report.json covers every frame and a person's blur confirmation for exactly that
report exists (admin/blur_confirmations.json, T-014b; see recon/io/blur_confirm.py). Each copy
is re-validated; until contract CR-1 is accepted the validator reports the
missing ``capture.video.file`` of video sessions, which is accepted here only
when the manifest lists that exact file. Writes ``export_manifest.json``
(sha256 of every exported file).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from recon.io import blur_confirm
from recon.io import raw_manifest as rawman
from recon.io.common import now_utc_iso, sha256_file, validate_session, write_json


class ExportError(Exception):
    pass


FRAME_HASH_KEY = "sha256"  # per_frame[i].sha256 = sha256 of rgb/<frame> as written after the blur (T-011)


def stamp_frame_hashes(session: Path, report: dict) -> None:
    """Add the sha256 of every written rgb/ file to the blur report's per-frame entries (converter side)."""
    files = {int(p.stem): p for p in (session / "rgb").iterdir() if p.stem.isdigit()}
    for r in report.get("per_frame", []):
        f = files.get(int(r["frame_id"]))
        if f is not None:
            r[FRAME_HASH_KEY] = sha256_file(f)


def frames_not_from_blur(session: Path, rep: dict) -> list[str]:
    """rgb/ files whose bytes differ from the hash the converter recorded after blurring (or that have none).
    A blur report without any frame hashes (made before T-011) counts as unverifiable: every frame is listed."""
    want = {int(r["frame_id"]): r.get(FRAME_HASH_KEY) for r in rep.get("per_frame", [])}
    bad = []
    for p in sorted((session / "rgb").iterdir()):
        if not p.stem.isdigit():
            continue
        h = want.get(int(p.stem))
        if not h or sha256_file(p) != h:
            bad.append(p.name)
    return bad


def not_blurred_reasons(meta: dict, rep: dict) -> list[str]:
    """T-015 (QA T-013 d): markers meaning "no blur was applied" (public-dataset sessions made by tools/open_data:
    blur_report.status 'not_required...', per_frame blurred:false, privacy.method 'NOT BLURRED...'). Such a session
    is never exported or pushed; open data takes its own path (HF Jobs, region zz-misc) and does not use export/push_guard."""
    why = []
    st = rep.get("status")
    if isinstance(st, str) and st.strip().lower().startswith(("not_required", "not required", "none", "skipped")):
        why.append(f"blur_report.status is '{st}'")
    n = sum(1 for r in rep.get("per_frame", []) if isinstance(r, dict) and r.get("blurred") is False)
    if n:
        why.append(f"{n} per_frame entr{'y has' if n == 1 else 'ies have'} blurred:false")
    method = str((meta.get("privacy") or {}).get("method", ""))
    if method.upper().startswith("NOT BLURRED"):
        why.append("privacy.method says NOT BLURRED")
    return why


def check_blurred(session: Path) -> dict:
    meta = json.loads((session / "meta.json").read_text(encoding="utf-8"))
    pv = meta.get("privacy") or {}
    if not (pv.get("faces_blurred") and pv.get("plates_blurred")):
        raise ExportError(f"{session.name}: meta.privacy does not say faces and plates are blurred")
    rp = session / "privacy" / "blur_report.json"
    if not rp.is_file():
        raise ExportError(f"{session.name}: privacy/blur_report.json missing")
    rep = json.loads(rp.read_text(encoding="utf-8"))
    nb = not_blurred_reasons(meta, rep)
    if nb:
        raise ExportError(f"{session.name}: this session was NOT blurred ({'; '.join(nb)}). Public open-data sessions never go through "
                          "export / push / purge; a user capture must be converted again with the blur (T-015)")
    n = meta["capture"]["rgb"]["count"]
    ids = {r["frame_id"] for r in rep.get("per_frame", [])}
    on_disk = {int(p.stem) for p in (session / "rgb").iterdir() if p.stem.isdigit()}
    if rep.get("frames_processed") != n or not on_disk <= ids:
        raise ExportError(f"{session.name}: blur report covers {len(ids)} frames but rgb/ has {len(on_disk)} (count {n})")
    bad = frames_not_from_blur(session, rep)
    if bad:
        raise ExportError(f"{session.name}: {len(bad)} rgb/ file(s) are not the bytes the converter wrote after the blur "
                          f"(e.g. {', '.join(bad[:3])}): frames were replaced or the session was not made by recon.io.ingest. "
                          "Convert the original again; never copy frames into a session by hand (HD-12)")
    if rawman.read_manifest(session) is None:
        raise ExportError(f"{session.name}: raw/raw_manifest.json missing")
    return meta


def check_human_confirmation(session: Path, confirmations: Path | None = None) -> None:
    """T-014b (QA D2/D15): the person's blur check is the only gate that sees a missed face, so nothing is exported or sent
    without a valid record for exactly this blur report in admin/blur_confirmations.json."""
    session = Path(session)
    meta = json.loads((session / "meta.json").read_text(encoding="utf-8"))
    label = f"{meta['region_id']}/{meta['session_id']}"
    conf = Path(confirmations) if confirmations else blur_confirm.default_confirmations(session.parent.parent)
    errs = blur_confirm.check_session_confirmation(session, label, conf)
    if errs:
        raise ExportError(f"{session.name}: {errs[0]} (record file {conf})")


def validate_exported(path: Path, meta: dict):
    """validate.py report for an exported session.

    Contract 1.2.0 (CR-1) accepts raw_manifest.json in place of raw media, so no
    error is tolerated any more. The 'accepted' list is kept for API compatibility
    and is always empty.
    """
    rep = validate_session(path, check_parent=True)
    return list(rep.errors), [], rep.warnings


def export_session(session: Path, out_root: Path, confirmations: Path | None = None) -> dict:
    meta = check_blurred(session)
    check_human_confirmation(session, confirmations)
    dst = out_root / meta["region_id"] / meta["session_id"]
    if dst.exists():
        raise ExportError(f"{dst} already exists (delete it to export again)")
    work = out_root / ".partial" / meta["region_id"]
    tmp = work / meta["session_id"]  # validated under its real name and region
    shutil.rmtree(tmp, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    def ignore(d, names):
        if Path(d) == session / "raw":
            return [n for n in names if n != rawman.MANIFEST_NAME]
        return []

    shutil.copytree(session, tmp, ignore=ignore)
    errors, accepted, warnings = validate_exported(tmp, meta)
    if errors:
        shutil.rmtree(tmp)
        raise ExportError(f"{session.name}: exported copy fails validation: " + "; ".join(str(e) for e in errors[:5]))
    leaked = [p.name for p in (tmp / "raw").iterdir() if p.name != rawman.MANIFEST_NAME]
    assert not leaked, leaked
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp.rename(dst)
    shutil.rmtree(out_root / ".partial", ignore_errors=True)
    files = {p.relative_to(dst).as_posix(): sha256_file(p) for p in sorted(dst.rglob("*")) if p.is_file()}
    return {"session": f"{meta['region_id']}/{meta['session_id']}", "files": len(files), "sha256": files, "accepted_pending_cr": accepted, "warnings": [str(w) for w in warnings]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.io.export", description="Copy blurred sessions without raw/ media for upload.")
    ap.add_argument("--sessions", required=True, help="sessions root on the Mac")
    ap.add_argument("--out", required=True, help="export folder (upload this)")
    ap.add_argument("ids", nargs="*", help="region/session_id ... (or --all)")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--confirmations", help="blur confirmation records (default: <sessions>/../admin/blur_confirmations.json)")
    args = ap.parse_args(argv)
    root, out = Path(args.sessions).expanduser(), Path(args.out).expanduser()
    if args.all:
        sessions = sorted(p.parent for p in root.glob("*/*/meta.json") if not p.parent.parent.name.startswith(("_", ".")))
    else:
        sessions = [root / i for i in args.ids]
    if not sessions:
        ap.error("no sessions given (ids or --all)")
    out.mkdir(parents=True, exist_ok=True)
    done, bad = [], 0
    for s in sessions:
        try:
            r = export_session(s, out, Path(args.confirmations).expanduser() if args.confirmations else None)
            done.append(r)
            print(f"EXPORTED {r['session']}  ({r['files']} files" + (f"; pending CR-1: {len(r['accepted_pending_cr'])} accepted" if r["accepted_pending_cr"] else "") + ")")
        except (ExportError, OSError, json.JSONDecodeError, KeyError) as exc:
            bad += 1
            print(f"REFUSED  {s}: {exc}")
    mp = out / "export_manifest.json"
    old = json.loads(mp.read_text(encoding="utf-8")) if mp.is_file() else {"exports": []}
    old["exports"].append({"exported_utc": now_utc_iso(), "sessions": done})
    write_json(mp, old)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
