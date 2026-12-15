"""`_inbox` -> standard sessions (T-002). Runs on the Mac (HUB HD-12).

    python -m recon.io.ingest --inbox PATCHWORK_data/sessions/_inbox --out PATCHWORK_data/sessions
    python -m recon.io.ingest --inbox PATCHWORK_data/sessions/_inbox/20261208_iph13mini --out ... --dry-run

For every memo line (contracts/inbox.md): plan (metadata only, time and
position checks) -> stop on risk warnings unless --accept-warnings -> build in
a staging folder with frames blurred in memory -> contracts/validate.py ->
move into sessions/{region}/{session_id}/ -> append converted.csv -> previews.
Lines that fail stay in _inbox and are reported; nothing half-built remains.

Hard stops (T-014b): ``--accept-warnings`` does NOT release R_AREA_FAR (GPX position far from the memo area=),
R_GPX_CLOCK_SUSPECT (GPX does not cover the video / looks shifted by whole hours) and R_ROTATION_CONTENT (picture
upside down); each has its own option (--allow-area-far, --allow-gpx-clock-suspect, --allow-upside-down). A capture
file in a day folder without a memo line is listed as UNREFERENCED at the end and makes the exit status 1
(--allow-unreferenced to accept it).

Exit status: 0 = every line converted or already converted, 1 = some line
failed or was stopped (or a capture file has no memo line), 2 = usage error / blur backend unavailable.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
import uuid
from pathlib import Path

from recon.io import gpx as gpxmod
from recon.io import raw_manifest as rawman
from recon.io import areas as areasmod
from recon.io.common import CONVERTER_VERSION, HARD_RISKS, ConversionError, Findings, cinbox, now_utc_iso, risk_released, sha256_file, utc_iso, write_json
from recon.io.registry import load_contributors
from recon.io.to_session import LineContext, Options, SessionPlan, allocate_ids, build_session, plan_line
from recon.privacy.backends import make_backend
from recon.privacy.blur import BlurUnavailable

CONVERTED_CSV = "converted.csv"
CONVERTED_HEADER = ["file", "session_id", "converter_version", "converted_utc"]
PLACE_GAP_S = 20 * 60  # HD-15: M1 -> M2 -> M3 -> D1-N at one place within minutes


def day_dirs(inbox: Path) -> list[Path]:
    if cinbox.DAY_DIR_RE.match(inbox.name):
        return [inbox]
    return sorted(p for p in inbox.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))


def read_converted(day: Path) -> dict[str, str]:
    p = day / CONVERTED_CSV
    if not p.is_file():
        return {}
    with open(p, newline="", encoding="utf-8") as f:
        return {r["file"]: r["session_id"] for r in csv.DictReader(f)}


def append_converted(day: Path, file: str, session: str) -> None:
    p = day / CONVERTED_CSV
    new = not p.is_file()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(CONVERTED_HEADER)
        w.writerow([file, session, CONVERTER_VERSION, now_utc_iso()])


def sha_index(out_root: Path) -> dict[str, str]:
    """sha256 of every capture file already converted -> region/session_id (re-run safety)."""
    idx = {}
    for m in out_root.glob(f"*/*/raw/{rawman.MANIFEST_NAME}"):
        try:
            man = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for f in man.get("files", []):
            if f.get("role", "").startswith("capture_"):
                idx[f["sha256"]] = f"{m.parents[2].name}/{m.parents[1].name}"
    return idx


def link_places(plans: list[SessionPlan]) -> None:
    """HD-15: chain captures of one place (same day folder, region, area, scene, person; gaps <= 20 min)
    under one place key, and record the time from the D1-V M1 video to each D1-N session."""
    groups: list[list[SessionPlan]] = []
    keyf = lambda p: (p.ctx.day_dir, p.region_id, p.area_id, p.ctx.fields["scene"], p.ctx.fields["who"])  # noqa: E731
    for p in sorted(plans, key=lambda p: (keyf(p)[0].name, p.start_u)):
        g = next((g for g in groups if keyf(g[-1]) == keyf(p) and p.start_u - g[-1].end_u <= PLACE_GAP_S), None)
        (g.append(p) if g is not None else groups.append([p]))
    for g in groups:
        first = g[0]
        key = f"{first.ctx.day_date}_{first.ctx.device_token}_{first.ctx.fields['scene']}_{time.strftime('%H%M', time.gmtime(first.start_u))}Z"
        m1v = [p for p in g if p.kind == "video" and p.ctx.fields["method"] == "M1"]
        for p in g:
            link = {"place_key": key, "sessions": [q.session_id for q in g]}
            if p.kind == "nerfcapture" and m1v:
                v = min(m1v, key=lambda q: abs(p.start_u - q.start_u))
                link.update({"d1v_m1_session": v.session_id, "dt_from_d1v_m1_start_s": round(p.start_u - v.start_u, 1)})
            p.evidence["place_link"] = link


def main(argv=None, *, backend=None) -> int:
    """``backend`` is for the test-suite only (a detector object); the CLI always builds a real one."""
    ap = argparse.ArgumentParser(prog="python -m recon.io.ingest", description="Convert _inbox day folders into contract sessions (blurred, validated).")
    ap.add_argument("--inbox", required=True, help="_inbox folder or one day folder _inbox/YYYYMMDD_device")
    ap.add_argument("--out", required=True, help="sessions root (PATCHWORK_data/sessions)")
    ap.add_argument("--accept-warnings", action="store_true", help="convert lines with risk warnings (after you checked them)")
    ap.add_argument("--allow-area-far", action="store_true", help="convert lines whose GPX position is farther from area= than its radius (R_AREA_FAR) after you checked the GPX clock / area=")
    ap.add_argument("--allow-gpx-clock-suspect", action="store_true", help="convert lines whose GPX does not cover the video or looks shifted by whole hours (R_GPX_CLOCK_SUSPECT)")
    ap.add_argument("--allow-upside-down", action="store_true", help="convert videos whose picture looks upside down (R_ROTATION_CONTENT) after you looked at the file")
    ap.add_argument("--allow-unreferenced", action="store_true", help="accept capture files without a memo line (listed, exit status stays 0)")
    ap.add_argument("--areas", help="your area registry (default: <out>/../admin/areas.json; rows there win over recon/io/areas.json)")
    ap.add_argument("--dry-run", action="store_true", help="plan and check only; write nothing")
    ap.add_argument("--only", action="append", default=[], metavar="FILE", help="convert only this memo file= (repeatable)")
    ap.add_argument("--contributors", help="contributor registry (default: <out>/../admin/contributors.json)")
    ap.add_argument("--blur-backend", default="egoblur", choices=["egoblur", "opencv"])
    ap.add_argument("--models-dir", help="blur model folder (default: <out>/../models/blur)")
    ap.add_argument("--face-model", help="explicit face model file")
    ap.add_argument("--lp-model", help="explicit licence-plate model file")
    ap.add_argument("--egoblur-gen", type=int, default=2, choices=[1, 2])
    # HD-29: EgoBlur on Apple MPS returned zero detections without raising (M1 Pro, 2026-11-23),
    # so mps is not offered for conversion. The selftest keeps it for diagnosis only.
    ap.add_argument("--blur-device", default="auto", choices=["auto", "cpu", "cuda"])
    ap.add_argument("--extract-fps", type=float, default=2.0, help="video frames per second into rgb/ (ADR 3.8: 2)")
    ap.add_argument("--video-time-anchor", choices=["start", "end"], default="start", help="container creation time = start (default) or end of recording")
    ap.add_argument("--video-pose-source", choices=["sfm", "none"], default="sfm", help="ADR 5.3: D1-V = sfm")
    ap.add_argument("--jpeg-quality", type=int, default=95)
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--json", action="store_true", help="print the run report as JSON")
    args = ap.parse_args(argv)

    inbox, out_root = Path(args.inbox).expanduser().resolve(), Path(args.out).expanduser().resolve()
    if not inbox.is_dir():
        ap.error(f"--inbox {inbox} is not a folder")
    out_root.mkdir(parents=True, exist_ok=True)
    allow = frozenset(c for c, flag in HARD_RISKS.items() if getattr(args, flag[2:].replace("-", "_")))
    areas_path = Path(args.areas) if args.areas else out_root.parent / "admin" / "areas.json"
    try:
        area_reg = areasmod.load_registry(areas_path)
    except ConversionError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    opts = Options(args.extract_fps, args.video_time_anchor, args.video_pose_source, args.jpeg_quality, args.accept_warnings, allow, area_reg)
    contributors_path = Path(args.contributors) if args.contributors else out_root.parent / "admin" / "contributors.json"
    models_dir = Path(args.models_dir) if args.models_dir else out_root.parent / "models" / "blur"
    results: list[dict] = []

    try:
        contributors = load_contributors(contributors_path)
    except ConversionError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2

    done_sha = sha_index(out_root)
    seen_sha: dict[str, str] = {}  # sha256 -> first line label in this run
    todo: list[SessionPlan] = []
    days = day_dirs(inbox)
    for day in days:
        rep = cinbox.validate_inbox_day(day)
        m = cinbox.DAY_DIR_RE.match(day.name)
        if not m:
            results.append({"line": day.name, "status": "failed", "error": "; ".join(str(i) for i in rep.errors)})
            continue
        bad_lines = {}
        for i in rep.errors:
            if i.message.startswith("line "):
                bad_lines.setdefault(int(i.message.split(":")[0].split()[1]), []).append(str(i))
        converted = read_converted(day)
        try:
            gpx = gpxmod.read_day_gpx(day)
            gpx_err = None
        except ConversionError as exc:
            gpx, gpx_err = [], str(exc)
        memo = (day / cinbox.MEMO_NAME).read_text(encoding="utf-8-sig").splitlines() if (day / cinbox.MEMO_NAME).is_file() else []
        referenced = set()
        for line in memo:
            if line.strip() and not line.lstrip().startswith("#"):
                referenced.add((cinbox.parse_memo_line(line)[0].get("file") or "").lower())
        for f in sorted(day.iterdir()):  # T-014b / QA E04: a capture file without a memo line used to vanish from the output
            if f.is_file() and f.suffix.lower() in cinbox.CAPTURE_SUFFIXES and f.name.lower() not in referenced and not args.only:
                results.append({"line": f"{day.name}/{f.name}", "status": "unreferenced_allowed" if args.allow_unreferenced else "unreferenced",
                                "error": "capture file has no memo line (memo.txt): it was NOT converted. Add a line `file=" + f.name + " scene=.. method=.. ...` or move the file out of the day folder"})
        for ln, line in enumerate(memo, start=1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            fields, _ = cinbox.parse_memo_line(line)
            label = f"{day.name}/{fields.get('file', f'line {ln}')}"
            if args.only and fields.get("file") not in args.only:
                continue
            if ln in bad_lines:
                results.append({"line": label, "status": "failed", "error": "memo: " + "; ".join(bad_lines[ln])})
                continue
            if fields["file"] in converted:
                results.append({"line": label, "status": "already", "session": converted[fields["file"]]})
                continue
            if gpx_err:
                results.append({"line": label, "status": "failed", "error": gpx_err})
                continue
            ctx = LineContext(day, m.group("date"), m.group("device"), ln, fields, gpx)
            try:
                if ctx.source.is_file():
                    sha = sha256_file(ctx.source)
                    if sha in done_sha:
                        results.append({"line": label, "status": "already", "session": done_sha[sha], "note": "same sha256 already converted (converted.csv missing this line)"})
                        continue
                    if sha in seen_sha:  # T-011 E13: the same recording under two names became two sessions
                        results.append({"line": label, "status": "failed", "error": f"[E_DUPLICATE_SOURCE] {fields['file']} has the same content (sha256) as "
                                        f"{seen_sha[sha]} in this run: one recording must give one session. Delete the copy and its memo line."})
                        continue
                    seen_sha[sha] = label
                plan = plan_line(ctx, contributors, opts)
            except ConversionError as exc:
                results.append({"line": label, "status": "failed", "error": str(exc)})
                continue
            todo.append(plan)

    stopped = [p for p in todo if any(not risk_released(r.code, opts.accept_warnings, opts.allow) for r in p.findings.risks)]
    go = [p for p in todo if p not in stopped]
    allocate_ids(go, out_root)  # stopped lines get no id, so seq has no gaps
    link_places(go)
    for p in stopped:
        open_risks = [r for r in p.findings.risks if not risk_released(r.code, opts.accept_warnings, opts.allow)]
        hard = sorted({HARD_RISKS[r.code] for r in open_risks if r.code in HARD_RISKS})
        how = "check, then re-run with " + " ".join(([] if not any(r.code not in HARD_RISKS for r in open_risks) else ["--accept-warnings"]) + hard)
        results.append(_plan_result(p, "stopped", f"risk warnings ({how}): " + "; ".join(str(f) for f in open_risks)))

    if args.dry_run:
        for p in go:
            results.append(_plan_result(p, "planned"))
        return _finish(results, args.json, dry=True)

    if go and backend is None:
        try:
            backend = make_backend(args.blur_backend, models_dir, face_model=args.face_model, lp_model=args.lp_model, gen=args.egoblur_gen, device=args.blur_device)
        except BlurUnavailable as exc:
            print(f"ERROR blur unavailable - nothing converted: {exc}", file=sys.stderr)
            for p in go:
                results.append(_plan_result(p, "failed", f"blur unavailable: {exc}"))
            _finish(results, args.json)
            return 2

    staging = out_root.parent / "_recon_staging" / uuid.uuid4().hex[:12]
    try:
        for p in go:
            t0 = time.time()
            try:
                res = build_session(p, out_root, staging, backend, opts)
            except ConversionError as exc:
                results.append(_plan_result(p, "failed", str(exc)))
                continue
            append_converted(p.ctx.day_dir, p.ctx.fields["file"], p.session_id)  # inbox.md 3-8: bare session_id (unique over regions)
            if not args.no_preview:
                try:
                    from recon.viz.preview import make_previews

                    res["preview"] = make_previews(res["path"])["sheet"]
                except Exception as exc:  # noqa: BLE001 - a preview problem never undoes a valid session
                    res["preview_error"] = str(exc)
            res["seconds"] = round(time.time() - t0, 1)
            results.append(_plan_result(p, "converted", **res))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        try:
            staging.parent.rmdir()
        except OSError:
            pass
    for day in days:
        if not cinbox.DAY_DIR_RE.match(day.name):
            continue
        write_json(day / "ingest_report.json", {"run_utc": now_utc_iso(), "converter_version": CONVERTER_VERSION, "results": [r for r in results if r["line"].startswith(day.name + "/")]})
    return _finish(results, args.json)


def _plan_result(p: SessionPlan, status: str, error: str | None = None, **kw) -> dict:
    r = {
        "line": p.ctx.label,
        "status": status,
        "kind": p.kind,
        "session": f"{p.region_id}/{p.session_id}" if p.session_id else None,
        "start_utc": utc_iso(p.start_u),
        "end_utc": utc_iso(p.end_u),
        "findings": p.findings.to_list(),
    }
    if error:
        r["error"] = error
    r.update(kw)
    return r


OK_STATUSES = ("converted", "already", "planned", "unreferenced_allowed")


def _finish(results: list[dict], as_json: bool, dry: bool = False) -> int:
    unref = [r for r in results if r["status"] in ("unreferenced", "unreferenced_allowed")]
    if as_json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for r in results:
            st = r["status"].upper()
            extra = ""
            if r["status"] == "converted":
                extra = f"-> {r['session']}  {r['frames']} frames, blur {r['faces']} face / {r['plates']} plate boxes, {r['seconds']} s"
            elif r["status"] in ("planned", "already"):
                extra = f"-> {r.get('session')}"
            else:
                extra = r.get("error", "")
            print(f"{st:9s} {r['line']}  {extra}")
            for f in r.get("findings", []):
                if f["level"] != "error" and (r["status"] != "converted" or f["level"] == "risk" or f["code"].startswith("W_")):
                    print(f"          {f['level']:5s} [{f['code']}] {f['message']}")
        n_line = [r for r in results if r not in unref]
        n_ok = sum(r["status"] in ("converted", "already", "planned") for r in n_line)
        print(f"\n{n_ok}/{len(n_line)} line(s) {'planned' if dry else 'converted or already converted'}")
        if unref:  # T-014b / QA E04
            print(f"\n== capture files WITHOUT a memo line ({len(unref)}) - not converted" + ("" if all(r["status"] == "unreferenced" for r in unref) else " (accepted by --allow-unreferenced)"))
            for r in unref:
                print(f"   {r['line']}")
            if any(r["status"] == "unreferenced" for r in unref):
                print("   -> add a memo line for each (or move the file out of the day folder), then run again. Exit status 1.")
    return 0 if all(r["status"] in OK_STATUSES for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
