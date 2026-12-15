"""T-011 virtual P0 rehearsal: _inbox -> comparison page in one command (synthetic data only).

    python3 -m tools.sim.rehearsal --out /tmp/t011 [--scale small|full] [--seed 20261215]

Stages (each timed): generate -> inbox check -> convert + blur -> contract validation -> blur leak scan ->
blur confirmation -> purge status -> export -> push_guard (fake ssh/rsync) -> GT LiDAR (tools/gt_lidar clip,
coverage before/after) -> reference SfM (pycolmap) -> harness (SYN-* stand-ins) -> results JSON/CSV ->
comparison page. Writes ``<out>/rehearsal.json`` (funnel, error table, timings, findings) for the report.
Nothing here is a measurement of real reconstruction quality.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
SYN_METHODS = ["SYN-GOOD", "SYN-MID", "SYN-PTS", "SYN-NOISY", "SYN-BAD"]
OPENCV_MODELS = [Path("/tmp/dl_models"), REPO.parent / "models" / "blur"]
MAC_BLUR_S_PER_FRAME = 3.40  # HD-29, M1 Pro CPU, EgoBlur Gen2


class Timer:
    def __init__(self, on_end=None):
        self.rows = []
        self.on_end = on_end

    @contextlib.contextmanager
    def stage(self, name: str, **info):
        t0 = time.perf_counter()
        print(f"\n=== {name}", flush=True)
        rec = {"stage": name, **info}
        try:
            yield rec
        finally:
            rec["seconds"] = round(time.perf_counter() - t0, 2)
            self.rows.append(rec)
            print(f"=== {name}: {rec['seconds']} s", flush=True)
            if self.on_end:
                self.on_end()


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        rc = fn(*a, **kw)
    return rc, buf.getvalue()


# --------------------------------------------------------------------------- selection


def select(shots, scale: str):
    if scale == "full":
        return shots
    want = []
    seen = set()
    for s in shots:  # one capture of each block / scene / kind, plus a full M1-M3 triple at one P1 place
        k = (s.block, s.place.scene, s.kind)
        if k not in seen or (s.block == "P1" and s.place.key == "p1-facade-a"):
            seen.add(k)
            want.append(s)
    return want


def select_errors(shots, scale: str):
    return shots  # every injection runs at both scales


# --------------------------------------------------------------------------- truth for the SYN-* stand-ins


def build_truth_npz(session: Path, shot_truth: dict, place, out: Path, rng) -> dict:
    from contracts import conventions as cv
    from recon.eval.gaussians import from_points
    from recon.tests import synth
    from tools.sim import world

    enu_to_s = np.linalg.inv(cv.YUP_TO_ZUP)
    fr = session / "frames.csv" if (session / "frames.csv").is_file() else session / "poses.csv"  # D1-N: manual frames, poses.csv
    with open(fr) as f:
        rows = list(csv.DictReader(f))
    ids = [int(r["frame_id"]) for r in rows]
    t = np.array([float(r["t_device"]) for r in rows])
    if shot_truth["kind"] == "video":
        tv = np.asarray(shot_truth["t_video"])
        Tenu = np.asarray(shot_truth["c2w_enu"])
        idx = [int(np.argmin(np.abs(tv - x))) for x in t]
        T = np.einsum("ij,njk->nik", enu_to_s, Tenu[idx])
        k = shot_truth["intr"]
        K = np.array([k["fx"], k["fy"], k["cx"], k["cy"]])
        P, C, _ = world.sample_surface(place, 30.0, rng)
        P = (enu_to_s[:3, :3] @ P.T).T
        rad = 0.11
    else:  # NeRFCapture: ARKit world of recon/tests/synth (facade + side wall + ground)
        mats = np.asarray(shot_truth["c2w_gl"])
        T = mats[: len(ids)]
        K = np.asarray(shot_truth["intr"])
        pts, cols = [], []
        for p0, n, au, av, seed, tint in synth.PLANES:
            uv = rng.uniform(-12, 12, (30000, 2))
            pts.append(p0 + uv[:, :1] * au + uv[:, 1:] * av)
            g = synth._texture(uv[:, 0], uv[:, 1], seed) / 255.0
            cols.append(np.clip(g[:, None] * np.array(tint), 0, 1))
        P, C = np.concatenate(pts), np.concatenate(cols)
        rad = 0.09
    if len(P) > 60000:
        keep = rng.choice(len(P), 60000, replace=False)
        P, C = P[keep], C[keep]
    g = from_points(P, C, np.full(len(P), rad), opacity=0.99)
    out.parent.mkdir(parents=True, exist_ok=True)
    full = np.tile(np.eye(4), (max(ids) + 1, 1, 1))
    full[ids] = T
    np.savez(out, means=g.means, log_scales=g.log_scales, sh0=g.sh0, opacity_logit=g.opacity_logit, c2w=full, t=t, K=K)
    return {"n_gaussians": len(P), "n_frames": len(ids)}


# --------------------------------------------------------------------------- blur leak scan (independent of the blur report)


def _marker_leaks(img: np.ndarray, tol: int = 80, min_dark: int = 4) -> list[str]:
    """Independent of the blur detector: any magenta (face) or cyan (plate) blob, in any orientation, that still holds
    dark texture (the face 'eyes' / plate 'characters') is an unblurred stand-in. A blurred one is a smooth smear."""
    import cv2

    out = []
    for kind, col in (("face", (255, 0, 255)), ("license_plate", (0, 255, 255))):
        d = np.abs(img.astype(np.int16) - np.array(col, np.int16)).max(axis=2)
        mask = cv2.morphologyEx((d < tol).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for x, y, w, h, area in stats[1:]:
            if area < 20:
                continue
            iy, ix = max(1, h // 4), max(1, w // 4)  # interior only: a blurred marker blends dark surroundings into its rim
            roi = img[y + iy : y + h - iy, x + ix : x + w - ix]
            if roi.size and int((roi.max(axis=2) < 70).sum()) >= min_dark:
                out.append(kind)
    return out


def leak_scan(session: Path) -> dict:
    """Frames ON DISK with an unblurred stand-in face/plate (texture still inside the marker)."""
    from PIL import Image

    hits = []
    for f in sorted((session / "rgb").iterdir()):
        k = _marker_leaks(np.asarray(Image.open(f).convert("RGB")))
        if k:
            hits.append({"frame": f.name, "n": len(k), "labels": sorted(set(k))})
    rep = json.loads((session / "privacy" / "blur_report.json").read_text()) if (session / "privacy" / "blur_report.json").is_file() else {}
    boxes = sum(len(r.get("boxes", [])) for r in rep.get("per_frame", []))
    return {"frames_with_unblurred_marker": len(hits), "hits": hits[:5], "report_boxes": boxes}


# --------------------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.sim.rehearsal", description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--scale", choices=["small", "full"], default="small")
    ap.add_argument("--seed", type=int, default=20261215)
    ap.add_argument("--jobs", type=int, default=2, help="parallel harness sessions")
    ap.add_argument("--eval-sessions", type=int, default=0,
                    help="T-014a: run SfM + harness on only this many sessions (one per scene first; 0 = all). Partial check, "
                         "the funnel/verdict numbers of a limited run are not comparable with a full one")
    a = ap.parse_args(argv)
    from tools.sim import capture, errors, gt, inbox, plan

    out = a.out.resolve()
    if out.exists():
        shutil.rmtree(out)
    data = out / "PATCHWORK_data"
    sessions_root = data / "sessions"
    inbox_root = sessions_root / "_inbox"
    rng = np.random.default_rng(a.seed)
    R: dict = {}

    def dump():
        R["timings"] = T.rows
        out.mkdir(parents=True, exist_ok=True)
        (out / "rehearsal.partial.json").write_text(json.dumps(R, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    T = Timer(dump)
    R = {"scale": a.scale, "seed": a.seed, "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "fidelity": {"video_upright_px": [180, 320], "video_fps": inbox.VIDEO_FPS, "extract_fps": 2.0,
                            "capture_s": 16.0, "nerfcapture_frames": 32, "durations_evaluated_s": [15], "methods": SYN_METHODS,
                            "note": "합성 데이터. 해상도·길이를 줄인 리허설용 충실도이며 실제 성능 수치가 아님"}}

    # ------------------------------------------------------------------ 1 generate
    with T.stage("1 가상 촬영 생성") as st:
        P = plan.places()
        shots = select(plan.sample_plan(P), a.scale)
        eshots, day_gpx, day_device, no_line, extra, post = errors.build(P)
        days = inbox.materialize(shots + eshots, data, rng, day_gpx=day_gpx, day_device=day_device, no_memo_line=no_line, extra_lines=extra)
        errors.apply_post(inbox_root, post)
        errors.spike_day(data, out / "_work")
        st.update(plan_captures=len(shots), error_captures=len(eshots) + 2, blocks=plan.block_counts(shots), separation=plan.check_separation())
    shot_by_file = {s.file: s for s in shots + eshots}
    R["plan"] = {"blocks": plan.block_counts(shots), "n": len(shots)}

    # ------------------------------------------------------------------ 2 inbox check
    from contracts import inbox as cinbox

    inbox_issues = defaultdict(list)  # file -> [codes]
    day_issues = defaultdict(list)
    with T.stage("2 inbox 검사") as st:
        for d in sorted(inbox_root.iterdir()):
            rep = cinbox.validate_inbox_day(d)
            memo = (d / "memo.txt").read_text(encoding="utf-8").splitlines() if (d / "memo.txt").is_file() else []
            for i in rep.issues:
                f = None
                if i.message.startswith("line "):
                    try:
                        ln = int(i.message.split(":")[0].split()[1])
                        f = dict(x.split("=", 1) for x in memo[ln - 1].split() if "=" in x).get("file")
                    except (ValueError, IndexError):
                        f = None
                if f is None:
                    f = next((n for n in shot_by_file if n in i.message), None) or next((n for n in ("IMG_9999.MOV", post["duplicate"][1]) if n in i.message), None)
                rec = {"level": i.level, "code": i.code, "message": i.message[:200], "day": d.name}
                (inbox_issues[f].append(rec) if f else day_issues[d.name].append(rec))
        st.update(days=len(list(inbox_root.iterdir())), issues=sum(len(v) for v in inbox_issues.values()) + sum(len(v) for v in day_issues.values()))
    R["inbox_issues"] = {k: v for k, v in inbox_issues.items()}
    R["day_issues"] = dict(day_issues)

    # ------------------------------------------------------------------ 3 convert + blur
    from recon.io import ingest
    from recon.privacy.backends import ColorMarkerBackend

    with T.stage("3 변환·블러 (표지 백엔드)") as st:
        rc, txt = _quiet(ingest.main, ["--inbox", str(inbox_root), "--out", str(sessions_root), "--json"], backend=ColorMarkerBackend())
        conv = json.loads(txt[txt.index("["):])
        st.update(rc=rc, lines=len(conv), converted=sum(r["status"] == "converted" for r in conv))
    conv_by_file = {}
    for r in conv:
        conv_by_file.setdefault(r["line"].split("/", 1)[1], []).append(r)
    R["convert"] = [{k: r.get(k) for k in ("line", "status", "session", "error", "frames", "faces", "plates", "seconds")} |
                    {"codes": sorted({f["code"] for f in r.get("findings", []) if f["level"] in ("risk", "error") or f["code"].startswith("W_")})} for r in conv]
    # second run with --accept-warnings is what the user does after checking: count it separately
    with T.stage("3b 위험 경고 확인 뒤 재실행 (--accept-warnings 없이 남김)") as st:
        st.update(note="리허설은 STOPPED 줄을 승인하지 않는다(사람 확인 대상)")
    # opencv fallback on a copy of one plan day (real detectors vs. colour stand-ins)
    with T.stage("3c 대체 블러 백엔드 opencv (복사본 1일)") as st:
        mdir = next((p for p in OPENCV_MODELS if (p / "face_detection_yunet_2023mar.onnx").is_file()), None)
        if mdir is None:
            st.update(skipped="opencv 모델 파일 없음")
        else:
            cp = out / "_opencv" / "sessions"
            day = sorted(d for d in inbox_root.iterdir() if d.name.startswith("20261130"))[:1] or sorted(inbox_root.iterdir())[:1]
            shutil.copytree(day[0], cp / "_inbox" / day[0].name, ignore=shutil.ignore_patterns("converted.csv", "ingest_report.json"))
            shutil.copytree(data / "admin", out / "_opencv" / "admin")
            cands = [s for s in shots if s.kind == "video" and (s.start_utc + timedelta(hours=1)).strftime("%Y%m%d") == day[0].name[:8]]
            first_mov = max(cands, key=lambda s: s.truth.get("markers_drawn", 0)).file  # the clip with the most stand-in faces/plates
            rc2, txt2 = _quiet(ingest.main, ["--inbox", str(cp / "_inbox"), "--out", str(cp), "--json", "--blur-backend", "opencv",
                                             "--models-dir", str(mdir), "--no-preview", "--only", first_mov])
            res2 = json.loads(txt2[txt2.index("["):])
            scans = [leak_scan(cp / r["session"]) for r in res2 if r["status"] == "converted"]
            st.update(models=str(mdir), lines=len(res2), converted=sum(r["status"] == "converted" for r in res2),
                      boxes=sum(r.get("faces", 0) + r.get("plates", 0) for r in res2 if r["status"] == "converted"),
                      frames_with_unblurred_marker=sum(s["frames_with_unblurred_marker"] for s in scans))
    R["opencv"] = T.rows[-1]

    # ------------------------------------------------------------------ 4 validation + leak scan
    from contracts.validate import validate_session

    sess_dirs = sorted(p.parent for p in sessions_root.glob("*/*/meta.json") if p.parent.parent.name != "_inbox")
    val, leaks = {}, {}
    with T.stage("4 계약 검증 + 블러 누락 검사") as st:
        for s in sess_dirs:
            rep = validate_session(s)
            val[f"{s.parent.name}/{s.name}"] = {"ok": rep.ok, "errors": [str(e) for e in rep.errors][:3], "warnings": sorted({w.code for w in rep.warnings})}
            leaks[f"{s.parent.name}/{s.name}"] = leak_scan(s)
        st.update(sessions=len(sess_dirs), valid=sum(v["ok"] for v in val.values()),
                  sessions_with_leak=sum(1 for v in leaks.values() if v["frames_with_unblurred_marker"]))
    R["validation"], R["leaks"] = val, leaks

    # session -> shot truth (converted.csv)
    sess_of_file = {}
    for d in inbox_root.iterdir():
        cc = d / "converted.csv"
        if cc.is_file():
            with open(cc) as f:
                for r in csv.DictReader(f):
                    sess_of_file[r["file"]] = r["session_id"]
    region_of = {p.name: p.parent.name for p in sess_dirs}

    # ------------------------------------------------------------------ 5 E16: sneak an unblurred session in
    with T.stage("5 오류 주입 E16 (블러 안 된 세션 끼워 넣기)") as st:
        src_file = max((s for s in shots if s.kind == "video" and s.file in sess_of_file), key=lambda s: s.truth.get("markers_drawn", 0)).file
        src = sessions_root / region_of[sess_of_file[src_file]] / sess_of_file[src_file]
        fake = src.parent / (src.name[:-3] + "099")
        shutil.copytree(src, fake)
        m = json.loads((fake / "meta.json").read_text())
        m["session_id"] = fake.name
        (fake / "meta.json").write_text(json.dumps(m, indent=2))
        rm = json.loads((fake / "raw" / "raw_manifest.json").read_text())
        rm["session_id"] = fake.name  # a careful copy: every id consistent, so only the pixels are wrong
        (fake / "raw" / "raw_manifest.json").write_text(json.dumps(rm, indent=2))
        # replace every frame with the unblurred original (the 'raw' frames a user might copy from an earlier tool run)
        sh = shot_by_file[src_file]
        frames, _, _, _ = capture.render_frames(sh, 2.0, np.random.default_rng(1))
        from PIL import Image

        for i, f in enumerate(sorted((fake / "rgb").iterdir())):
            if i < len(frames):
                Image.fromarray(frames[i]).resize(Image.open(f).size).save(f, quality=95)
        st.update(session=f"se-malmo/{fake.name}", from_session=src.name, leak=leak_scan(fake)["frames_with_unblurred_marker"],
                  validate_ok=validate_session(fake).ok)
    R["e16"] = T.rows[-1]

    # ------------------------------------------------------------------ 6 blur confirmation + purge status (E19)
    from recon.io import export as exp
    from recon.io import purge_raw

    t_confirm = "2026-12-14T09:00:00Z"
    with T.stage("6 블러 확인 기록 + 원본 삭제 상태") as st:
        # T-014b: a confirmation needs the fixed review sample (sheet) and both explicit statements. The rehearsal stands in
        # for the person who looked at every tile; the E16 copy is confirmed too, so the later gates (export hash check,
        # push_guard) are what is measured for it - a real reviewer would see its unblurred faces on the sheet.
        from recon.io import blur_confirm

        rc_sheet, txt_sheet = _quiet(blur_confirm.main, ["--sessions", str(sessions_root), "--sheet", "all"])
        rc, txt = _quiet(purge_raw.main, ["--sessions", str(sessions_root), "--confirm-blur", "all", "--sample-viewed", "--preview-upright",
                                          "--now", t_confirm])
        conf = json.loads((data / "admin" / "blur_confirmations.json").read_text()) if (data / "admin" / "blur_confirmations.json").is_file() else {}
        rc_ok, _ = _quiet(purge_raw.main, ["--sessions", str(sessions_root), "--now", "2026-12-16T09:00:00Z", "--strict"])
        rc_late, txt_late = _quiet(purge_raw.main, ["--sessions", str(sessions_root), "--now", "2026-12-22T09:00:00Z", "--strict"])
        st.update(sheet_rc=rc_sheet, sheet_out=txt_sheet[-200:], confirm_rc=rc, confirmed=len(conf.get("sessions", conf)) if isinstance(conf, dict) else None, confirm_out=txt[-300:],
                  status_day2_rc=rc_ok, status_day8_rc=rc_late, overdue_lines=txt_late.count("WARNING OVERDUE"))
    R["purge"] = T.rows[-1]

    # ------------------------------------------------------------------ 7 export
    export_root = data / "export"
    with T.stage("7 export") as st:
        rc, txt = _quiet(exp.main, ["--sessions", str(sessions_root), "--out", str(export_root), "--all"])
        exported = sorted(p.parent.relative_to(export_root).as_posix() for p in export_root.glob("*/*/meta.json"))
        st.update(rc=rc, exported=len(exported), refused=[ln for ln in txt.splitlines() if "REFUSE" in ln.upper() or "ERROR" in ln.upper()][:10],
                  e16_exported=R["e16"]["session"] in exported)
    R["export"] = T.rows[-1]

    # ------------------------------------------------------------------ 8 push_guard with fake ssh/rsync (E17, E18, E16)
    def push(export_dir: Path, tag: str) -> dict:
        work = out / "_push" / tag
        bindir = work / "bin"
        bindir.mkdir(parents=True)
        log = work / "calls.log"
        for name in ("ssh", "rsync"):
            f = bindir / name
            f.write_text(f'#!/bin/bash\necho "{name.upper()} $*" >> "{log}"\n')
            f.chmod(0o755)
        (work / "verda.env").write_text("VERDA_HOST=203.0.113.9\n")
        pd = work / "data"
        pd.mkdir()
        os.symlink(export_dir, pd / "export")
        if (data / "admin").is_dir():  # T-014b: push_guard reads the blur confirmations from <PATCHWORK_DATA>/admin
            os.symlink(data / "admin", pd / "admin")
        env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", VERDA_ENV=str(work / "verda.env"), PATCHWORK_DATA=str(pd),
                   PW_PY=sys.executable, HOME=str(work))
        p = subprocess.run(["bash", str(REPO / "recon/eval/server/mac/push_sessions.sh"), "--no-gt"], env=env, capture_output=True, text=True)
        calls = log.read_text().splitlines() if log.is_file() else []
        return {"rc": p.returncode, "blocked": p.returncode != 0 and not calls, "remote_calls": len(calls),
                "reasons": [ln for ln in (p.stdout + p.stderr).splitlines() if ln.strip()][:8]}

    with T.stage("8 push_guard (가짜 ssh/rsync)") as st:
        res = {"as_exported": push(export_root, "as_exported")}
        # clean copy without the E16 session (to see that a clean export is sent)
        clean = out / "_push_src" / "clean"
        shutil.copytree(export_root, clean)
        e16 = R["e16"]["session"]
        if (clean / e16).exists():
            shutil.rmtree(clean / e16)
            mp = clean / "export_manifest.json"
            man = json.loads(mp.read_text())
            for e in man.get("exports", []):
                e["sessions"] = [x for x in e.get("sessions", []) if x.get("session") != e16]
            mp.write_text(json.dumps(man, indent=1))
        res["clean"] = push(clean, "clean")
        first = sorted(p.parent for p in clean.glob("*/*/meta.json"))[0]
        e17 = out / "_push_src" / "e17"
        shutil.copytree(clean, e17)
        (e17 / first.relative_to(clean) / "IMG_0401.mov").write_bytes(b"\x00\x00\x00\x18ftypqt  ")
        res["E17"] = push(e17, "e17")
        e18 = out / "_push_src" / "e18"
        shutil.copytree(clean, e18)
        hf = e18 / first.relative_to(clean) / "rgb" / "000000.heic"
        hf.write_bytes(b"\x00\x00\x00\x18ftypheic")
        from recon.io.common import sha256_file

        man = json.loads((e18 / "export_manifest.json").read_text())
        sid = first.relative_to(clean).as_posix()
        for e in man["exports"]:
            for x in e["sessions"]:
                if x["session"] == sid:
                    x["sha256"]["rgb/000000.heic"] = sha256_file(hf)
        (e18 / "export_manifest.json").write_text(json.dumps(man, indent=1))
        res["E18"] = push(e18, "e18")
        st.update(**{k: {"rc": v["rc"], "blocked": v["blocked"], "remote_calls": v["remote_calls"]} for k, v in res.items()})
    R["push"] = res

    # ------------------------------------------------------------------ 9 GT LiDAR via tools/gt_lidar (E27)
    gt_root = data / "gt_lidar"
    server = out / "server"
    with T.stage("9 합성 항공 LiDAR 정답 (gt_lidar plan/clip)") as st:
        grid = gt.geoid_grid(out / "_truth_gt" / "syn_malmo.gtx")
        gt.preset_plan(gt_root)
        rc_before, cov_before = gt.check_coverage(gt_root, sessions_root)
        outdoor = sorted({s.place.key: s.place for s in shots + eshots if s.place.outdoor}.values(), key=lambda p: p.key)
        tiles = gt.write_tiles(outdoor, out / "_truth_gt" / "tiles", np.random.default_rng(a.seed + 5))
        areas = gt.build_areas(outdoor, gt_root, tiles, grid)
        rc_after, cov_after = gt.check_coverage(gt_root, sessions_root)
        st.update(areas=len(areas), clip_ok=sum(v["clip_rc"] == 0 for v in areas.values()), tiles=len(tiles),
                  coverage_before={"rc": rc_before, **(cov_before.get("summary") or {})}, coverage_after={"rc": rc_after, **(cov_after.get("summary") or {})})
    R["gt"] = T.rows[-1]
    R["gt_areas"] = {k: {"clip_rc": v["clip_rc"], "fr": {c["id"]: c["status"] for c in (v["first_run_checks"] or [])}} for k, v in areas.items()}

    # ------------------------------------------------------------------ 10 server copy (what push would have sent), truth, SfM, harness
    with T.stage("10a 서버 사본 + 합성 방법용 참값") as st:
        srv_sessions = server / "sessions"
        shutil.copytree(res_src := (clean if res["clean"]["remote_calls"] else export_root), srv_sessions,
                        ignore=shutil.ignore_patterns("export_manifest.json", ".partial"))
        shutil.copytree(gt_root, server / "gt_lidar", ignore=shutil.ignore_patterns("raw", "qc"))
        truth_dir = server / "_truth_npz"
        file_of_sess = {v: k for k, v in sess_of_file.items()}
        tinfo = {}
        for sdir in sorted(p.parent for p in srv_sessions.glob("*/*/meta.json")):
            f = file_of_sess.get(sdir.name)
            if not f or f not in shot_by_file:
                continue
            sh = shot_by_file[f]
            day = next(d for d in days if sh in days[d])
            trj = json.loads((data / "_truth" / "shots" / day / (f + ".json")).read_text())
            tinfo[sdir.name] = build_truth_npz(sdir, trj, sh.place, truth_dir / f"{sdir.name}.npz", np.random.default_rng(a.seed))
        st.update(sessions=len(list(srv_sessions.glob("*/*/meta.json"))), truth=len(tinfo), source=res_src.name)

    from recon.eval import run_all, sfm
    from recon.eval.session import load_session

    plan_sess = {sess_of_file[s.file]: s for s in shots if s.file in sess_of_file}
    err_sess = {sess_of_file[s.file]: s for s in eshots if s.file in sess_of_file}
    eval_dirs = [p.parent for p in sorted(srv_sessions.glob("*/*/meta.json")) if p.parent.name in plan_sess or p.parent.name in err_sess]
    if a.eval_sessions:
        sh_of = {**err_sess, **plan_sess}
        seen, first, rest = set(), [], []
        for p in eval_dirs:
            sc = getattr(getattr(sh_of.get(p.name), "place", None), "scene", None)
            (rest if sc in seen else first).append(p)
            seen.add(sc)
        eval_dirs = (first + rest)[: a.eval_sessions]
        R["eval_sessions_limited"] = [p.name for p in eval_dirs]
    sfm_rows = {}
    with T.stage("10b 참조 SfM (pycolmap GLOMAP + COLMAP)") as st:
        for sd in eval_dirs:
            s = load_session(sd, validate=False)
            if s.path_kind != "S":
                sfm_rows[sd.name] = {"path": "A", "skipped": "device poses (D1-N)"}
                continue
            t0 = time.perf_counter()
            try:
                o = _quiet(sfm.run_reference, s, None, "incremental", 2)[0]
            except Exception as exc:  # noqa: BLE001
                o = {"error": f"{type(exc).__name__}: {exc}"}
            s2 = load_session(sd, validate=False)
            g = s2.sfm.get("glomap")
            reg = 100.0 * g.meta.get("frames_registered", 0) / max(g.meta.get("frames_input", 1), 1) if g else 0.0
            sfm_rows[sd.name] = {"seconds": round(time.perf_counter() - t0, 2), "glomap": bool(g), "colmap": "colmap" in s2.sfm,
                                 "registered_pct": round(reg, 1), "reproj_px": (g.meta.get("stats") or {}).get("reproj_px") if g else None,
                                 "error": o.get("error")}
        R["sfm"] = sfm_rows
        st.update(sessions=len(sfm_rows), ok=sum(1 for v in sfm_rows.values() if v.get("glomap")),
                  reg_ge_90=sum(1 for v in sfm_rows.values() if v.get("registered_pct", 0) >= 90))
    R["sfm"] = sfm_rows

    results_dir = server / "eval_reports"
    with T.stage("10c 하네스 (SYN-* 5종 × 15초)") as st:
        args = ["--sessions", str(srv_sessions), "--out", str(results_dir), "--methods", ",".join(SYN_METHODS), "--durations", "15",
                "--gt-root", str(server / "gt_lidar"), "--device", "cpu", "--renderer", "cpu", "--truth", str(truth_dir), "--no-lpips",
                "--configs", "C-img", "--save-renders", "2"]
        chunks = [eval_dirs[i::max(1, a.jobs)] for i in range(max(1, a.jobs))]
        procs = []
        for k, ch in enumerate(chunks):
            lst = out / f"_harness_{k}.txt"
            lst.write_text("\n".join(str(p) for p in ch))
            procs.append(subprocess.Popen([sys.executable, "-m", "tools.sim.harness_chunk", str(lst), *args], cwd=str(REPO),
                                          stdout=open(out / f"_harness_{k}.log", "w"), stderr=subprocess.STDOUT))
        rcs = [p.wait() for p in procs]
        from recon.eval.results import write_csv

        write_csv(results_dir)
        st.update(sessions=len(eval_dirs), rcs=rcs)
    # E20: an SfM folder that registered held-out frames handed to a baseline
    with T.stage("10d 오류 주입 E20 (SfM에 보류 프레임)") as st:
        src = next(sd for sd in eval_dirs if sfm_rows.get(sd.name, {}).get("glomap"))
        e20 = server / "e20" / src.parent.name / (src.name[:-3] + "098")
        shutil.copytree(src, e20)
        m = json.loads((e20 / "meta.json").read_text())
        m["session_id"] = e20.name
        (e20 / "meta.json").write_text(json.dumps(m, indent=2))
        gdir = next((e20 / "derived").glob("sfm_glomap_*"))
        with open(e20 / "frames.csv") as f:
            rows = list(csv.DictReader(f))
        ref = {int(r["frame_id"]) for r in csv.DictReader(open(gdir / "poses.csv"))}
        T0 = list(csv.DictReader(open(gdir / "poses.csv")))
        with open(gdir / "poses.csv", "w", newline="") as f:  # register every frame (copy the nearest pose)
            w = csv.DictWriter(f, fieldnames=list(T0[0].keys()))
            w.writeheader()
            byid = {int(r["frame_id"]): r for r in T0}
            for r in rows:
                i = int(r["frame_id"])
                near = byid[min(byid, key=lambda j: abs(j - i))]
                w.writerow({**near, "frame_id": i, **({"t_device": r["t_device"]} if "t_device" in near else {})})
        e20out = server / "e20_reports"
        rc, txt = _quiet(run_all.main, ["--sessions", str(e20), "--out", str(e20out), "--methods", "B2,SYN-GOOD", "--durations", "15",
                                        "--device", "cpu", "--renderer", "cpu", "--truth", str(truth_dir / f"{src.name}.npz"), "--no-lpips", "--configs", "C-img",
                                        "--no-validate", "--b2-all-durations"])
        rj = {p.stem: json.loads(p.read_text()) for p in (e20out / src.parent.name / e20.name).glob("*.json") if p.name != "session.json"}
        st.update(added_frames=len(rows) - len(ref), results={k: {"status": v.get("status"), "flags": [x for x in v.get("flags", []) if "LEAK" in x]} for k, v in rj.items()},
                  log=[ln for ln in txt.splitlines() if "REFUSED" in ln or "LEAK" in ln][:3])
    R["e20"] = T.rows[-1]

    # ------------------------------------------------------------------ 11 results + comparison page
    with T.stage("11 결과 JSON/CSV + 비교 페이지") as st:
        from recon.eval.report.build import main as rep_main

        rc, _ = _quiet(rep_main, ["--results", str(results_dir), "--out", str(results_dir / "report.html")])
        with open(results_dir / "results.csv") as f:
            rows = list(csv.DictReader(f))
        st.update(rc=rc, rows=len(rows), ok=sum(r.get("status") == "OK" for r in rows))
    R["results_rows"] = rows
    R["harness_sessions"] = {}
    for sj in results_dir.glob("*/*/session.json"):
        j = json.loads(sj.read_text())
        R["harness_sessions"][sj.parent.name] = {"gt_area": (j.get("gt_area") or {}).get("chosen"), "gt_reason": (j.get("gt_area") or {}).get("reason"),
                                                 "alignment": {k: (j.get("alignment") or {}).get(k) for k in ("accepted", "reason", "error")},
                                                 "reference": j.get("reference")}
    for k in range(max(1, a.jobs)):
        lg = out / f"_harness_{k}.log"
        if lg.is_file():
            R.setdefault("harness_failures", []).extend([ln for ln in lg.read_text().splitlines() if "SESSION FAILED" in ln])
    R["timings"] = T.rows
    R["maps"] = {"session_of_file": sess_of_file, "plan_sessions": {k: {"file": v.file, "block": v.block, "scene": v.place.scene, "method": v.method,
                                                                       "place": v.place.key, "kind": v.kind} for k, v in plan_sess.items()},
                 "error_sessions": {k: {"file": v.file, "tags": v.tags, "place": v.place.key} for k, v in err_sess.items()},
                 "shots": {s.file: {"block": s.block, "tags": s.tags, "scene": s.place.scene, "method": s.method, "kind": s.kind, "place": s.place.key,
                                    "day": next(d for d in days if s in days[d])} for s in shots + eshots}}
    (out / "rehearsal.json").write_text(json.dumps(R, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    from tools.sim import evaluate

    summary = evaluate.summarize(out)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nrehearsal: {out / 'rehearsal.json'}\nsummary:   {out / 'summary.json'}\ncomparison page: {results_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
