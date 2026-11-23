#!/usr/bin/env python3
"""T-005 acceptance-3 evidence: spike export zips -> T-001 validator + extra checks.

For every test/out/*.zip written by test/export.test.mjs (or a real export passed
on the command line):
  1. "convert" = unpack into a sessions/ root (ADR 0001 5.2: the spike exports the
     session folder as-is; T-002 only has to unpack it and keep the zip in raw/),
  2. run contracts/validate.py on the session folder (exit code + JSON report),
  3. (test zips with a *.check.json sidecar) independent checks:
     - HUD saved-frame count == poses.csv rows == rgb/ images
     - no frame time (mapped to UTC with the validator's ClockMap) inside a
       shutter-closed interval
     - marker re-projection: every JPEG holds a red and a blue disc rendered from
       known world points with WebXR math in JS; here they are projected again with
       contracts/conventions.py from the EXPORTED poses.csv + intrinsics.json and
       compared with the disc centroids found in the decoded JPEG (< 1.5 px).
       Negative controls (wxyz quaternion order, upside-down image, OpenCV camera
       axes) must fail the same test, proving it is sensitive to convention bugs.

Usage:  python3 test/validate_export.py [ZIP ...]      (default: test/out/*.zip)
Exit 0 only if every zip passes.
"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]  # /home/claude/patchwork
VALIDATOR = REPO / "contracts" / "validate.py"
sys.path.insert(0, str(REPO))
from contracts import conventions as cv  # noqa: E402
from contracts.validate import ClockMap, parse_utc  # noqa: E402

PX_TOL = 1.5


def find_disc(img: np.ndarray, color: str) -> tuple[float, float] | None:
    r, g, b = (img[..., i].astype(int) for i in range(3))
    if color == "red":
        m = (r > 170) & (g < 90) & (b < 90)
    else:
        m = (b > 170) & (r < 90) & (g < 90)
    if m.sum() < 6:
        return None
    ys, xs = np.nonzero(m)
    return float(xs.mean() + 0.5), float(ys.mean() + 0.5)  # pixel-corner coordinates


def read_poses(path: Path) -> dict[int, tuple[float, np.ndarray, np.ndarray]]:
    out = {}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            out[int(row["frame_id"])] = (
                float(row["t_device"]),
                np.array([float(row["tx"]), float(row["ty"]), float(row["tz"])]),
                np.array([float(row["qx"]), float(row["qy"]), float(row["qz"]), float(row["qw"])]),
            )
    return out


def marker_errors(sdir: Path, check: dict, poses, intr, variant: str = "ok") -> list[float]:
    errs = []
    for fid_s, mk in check["markers"].items():
        fid = int(fid_s)
        if fid not in poses:
            continue  # dropped (shutter / rotation)
        _, t, q = poses[fid]
        if variant == "wxyz":  # misread the quaternion as scalar-first
            q = np.array([q[1], q[2], q[3], q[0]])
        t_wc = cv.pose_to_matrix(t, q / np.linalg.norm(q))
        if variant == "opencv_axes":  # treat the GL camera as an OpenCV camera
            t_wc = cv.cv_c2w_to_gl_c2w(t_wc)
        img = np.asarray(Image.open(sdir / "rgb" / f"{fid:06d}.jpg").convert("RGB"))
        if variant == "flipped":
            img = img[::-1]
        for color in ("red", "blue"):
            uv = cv.project_points_canonical(t_wc, intr["fx"], intr["fy"], intr["cx"], intr["cy"], [mk[color]])[0]
            found = find_disc(img, color)
            if found is None:
                errs.append(float("inf"))
            else:
                errs.append(float(np.hypot(uv[0] - found[0], uv[1] - found[1])))
    return errs


def check_zip(zpath: Path, work: Path) -> bool:
    print(f"\n=== {zpath.name}")
    root = work / zpath.stem / "sessions"
    root.mkdir(parents=True)
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        bad = [n for n in names if n.startswith("/") or ".." in Path(n).parts]
        if bad:
            print(f"FAIL unsafe zip entries: {bad[:3]}")
            return False
        z.extractall(root)
    metas = sorted(root.glob("*/*/meta.json"))
    if len(metas) != 1:
        print(f"FAIL expected exactly one {{region}}/{{session}}/meta.json, found {len(metas)}")
        return False
    sdir = metas[0].parent
    print(f"session folder: {sdir.relative_to(root)}  ({len(names)} zip entries)")
    proc = subprocess.run([sys.executable, str(VALIDATOR), str(sdir)], capture_output=True, text=True)
    print(proc.stdout.strip())
    rep = json.loads(subprocess.run([sys.executable, str(VALIDATOR), "--json", str(sdir)], capture_output=True, text=True).stdout)
    ok = proc.returncode == 0
    warnings = [i for s in rep.get("sessions", [rep]) for i in s.get("warnings", [])] if isinstance(rep, dict) else []
    print(f"validator exit={proc.returncode}  warnings={len(warnings)}")

    check_path = zpath.with_name(zpath.name + ".check.json")
    if not check_path.exists():
        return ok
    check = json.loads(check_path.read_text())
    meta = json.loads((sdir / "meta.json").read_text())
    intr = json.loads((sdir / "intrinsics.json").read_text())
    poses = read_poses(sdir / "poses.csv")
    n_img = len(list((sdir / "rgb").glob("*.jpg")))
    counts_ok = check["hud_saved_frames"] == len(poses) == n_img == meta["capture"]["rgb"]["count"]
    print(f"counts: HUD saved={check['hud_saved_frames']} poses={len(poses)} images={n_img} meta={meta['capture']['rgb']['count']} -> {'OK' if counts_ok else 'FAIL'}")
    ok &= counts_ok

    cmap = ClockMap([(p["t_device"], parse_utc(p["utc"]).timestamp()) for p in meta["clock_sync"]["pairs"]])
    inside = [fid for fid, (t, _, _) in poses.items() if any(a <= cmap(t) <= b for a, b in check["shutter_utc"])]
    print(f"shutter: {len(check['shutter_utc'])} closed interval(s), frames inside (UTC) = {len(inside)} -> {'OK' if not inside else 'FAIL'}")
    ok &= not inside
    print(f"clock: {len(meta['clock_sync']['pairs'])} pairs, scale={cmap.scale:.9f}, start={meta['time']['start_utc']} end={meta['time']['end_utc']}")

    errs = marker_errors(sdir, check, poses, intr)
    e = np.array(errs)
    mk_ok = len(e) > 0 and bool(np.all(e < PX_TOL))
    print(f"marker re-projection (conventions.py vs JPEG): n={len(e)} median={np.median(e):.3f}px max={e.max():.3f}px -> {'OK' if mk_ok else 'FAIL'}")
    ok &= mk_ok
    for variant in ("wxyz", "flipped", "opencv_axes"):
        ev = np.array(marker_errors(sdir, check, poses, intr, variant))
        detected = bool(np.mean(ev > PX_TOL) > 0.5)
        print(f"  negative control {variant:12s}: {100 * np.mean(ev > PX_TOL):.0f}% of markers off by > {PX_TOL}px -> {'detected' if detected else 'NOT DETECTED'}")
        ok &= detected
    return ok


def main(argv: list[str]) -> int:
    zips = [Path(a) for a in argv] or sorted((HERE / "out").glob("*.zip"))
    if not zips:
        print("no zips: run `node --test test/export.test.mjs` first")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        results = {z.name: check_zip(z, Path(tmp)) for z in zips}
    print("\nSUMMARY")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
