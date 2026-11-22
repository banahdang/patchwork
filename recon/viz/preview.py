"""Inspection previews of one session (T-002): trajectory + view cones from above,
thumbnail mosaic of the (blurred) frames, GPS track.

    python -m recon.viz.preview SESSION_DIR [--out DIR]

Writes ``derived/preview_{version}/{trajectory,mosaic,gps,preview}.png``
(``preview.png`` = the three panels side by side). Only files that may leave
the Mac are read (``rgb/`` is already blurred; GPS comes from ``gps.csv``), so
the previews can be exported with the session.

Top view: world +Y is up (patchwork-gl-c2w-v1), so the plot shows X to the
right and -Z upwards. Each cone is the image's four corner rays cut at a fixed
depth; red rectangles in the mosaic are blur boxes from privacy/blur_report.json.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from recon import __version__

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from contracts import conventions as cv  # noqa: E402
from recon.privacy.blur import rotate_boxes  # noqa: E402


def _read_poses(p: Path):
    rows = []
    with open(p, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            m = cv.pose_to_matrix([float(r["tx"]), float(r["ty"]), float(r["tz"])], [float(r["qx"]), float(r["qy"]), float(r["qz"]), float(r["qw"])])
            rows.append((int(r["frame_id"]), float(r["t_device"]), m))
    return rows


def _pose_source(session: Path):
    if (session / "poses.csv").is_file():
        return "poses.csv (device)", _read_poses(session / "poses.csv"), session / "intrinsics.json"
    for d in sorted((session / "derived").glob("sfm_*")) if (session / "derived").is_dir() else []:
        if (d / "poses.csv").is_file():
            intr = d / "intrinsics.json" if (d / "intrinsics.json").is_file() else session / "intrinsics.json"
            return f"derived/{d.name} (SfM, arbitrary scale)", _read_poses(d / "poses.csv"), intr
    return None, [], None


def draw_trajectory(ax, session: Path, meta: dict) -> None:
    label, poses, intr_path = _pose_source(session)
    ax.set_title("camera path + view cones (top view)", fontsize=10)
    if not poses:
        ps = meta.get("capture", {}).get("pose_source")
        ax.text(0.5, 0.5, f"no poses yet\npose_source = {ps}\n(SfM writes derived/sfm_*)", ha="center", va="center", transform=ax.transAxes, fontsize=10, color="#555")
        ax.set_xticks([])
        ax.set_yticks([])
        return
    if intr_path and intr_path.is_file():
        k = json.loads(intr_path.read_text(encoding="utf-8"))
        w, h, fx, fy, cx, cy = k["width"], k["height"], k["fx"], k["fy"], k["cx"], k["cy"]
    else:
        w, h = 1920, 1080
        fx = fy = 0.8 * w
        cx, cy = w / 2, h / 2
    c = np.array([m[:3, 3] for _, _, m in poses])
    extent = float(np.ptp(c[:, [0, 2]], axis=0).max()) if len(c) > 1 else 1.0
    depth = max(0.15 * extent, 0.3)
    corners = [((u - cx) / fx, -(v - cy) / fy, -1.0) for u, v in ((0, 0), (w, 0), (w, h), (0, h))]
    step = max(1, len(poses) // 25)
    cmap = __import__("matplotlib").colormaps["viridis"]
    for i, (_, _, m) in enumerate(poses):
        if i % step:
            continue
        col = cmap(i / max(1, len(poses) - 1))
        o = m[:3, 3]
        pts = [m[:3, :3] @ (np.array(r) * depth) + o for r in corners]
        for p in pts:
            ax.plot([o[0], p[0]], [o[2], p[2]], color=col, lw=0.6, alpha=0.8)
        poly = pts + [pts[0]]
        ax.plot([p[0] for p in poly], [p[2] for p in poly], color=col, lw=0.6, alpha=0.8)
        fwd = m[:3, :3] @ np.array([0, 0, -1.0]) * depth * 0.6 + o
        ax.annotate("", xy=(fwd[0], fwd[2]), xytext=(o[0], o[2]), arrowprops=dict(arrowstyle="->", color=col, lw=1.0))
    ax.scatter(c[:, 0], c[:, 2], c=np.linspace(0, 1, len(c)), cmap="viridis", s=10, zorder=3)
    ax.plot(c[0, 0], c[0, 2], "^", color="green", ms=9, label="start", zorder=4)
    ax.plot(c[-1, 0], c[-1, 2], "s", color="red", ms=7, label="end", zorder=4)
    ax.set_aspect("equal", adjustable="datalim")
    ax.invert_yaxis()  # -Z (initial viewing direction of ARKit/WebXR) points up in the plot
    ax.set_xlabel("X [m]")
    ax.set_ylabel("Z [m]  (up = -Z)")
    path = float(np.linalg.norm(np.diff(c, axis=0), axis=1).sum()) if len(c) > 1 else 0.0
    dy = float(np.ptp(c[:, 1])) if len(c) > 1 else 0.0
    ax.legend(loc="lower right", fontsize=8, title=f"{label}\n{len(poses)} poses, path {path:.1f}, height range {dy:.2f}", title_fontsize=7)
    ax.grid(alpha=0.3)


def mosaic_image(session: Path, max_tiles: int = 24, tile: int = 160) -> Image.Image:
    rgb = session / "rgb"
    files = sorted(p for p in rgb.iterdir() if p.suffix in (".jpg", ".png")) if rgb.is_dir() else []
    rep_p = session / "privacy" / "blur_report.json"
    per = {}
    if rep_p.is_file():
        per = {r["frame_id"]: r for r in json.loads(rep_p.read_text(encoding="utf-8")).get("per_frame", [])}
    if not files:
        return Image.new("RGB", (tile * 4, tile), "white")
    idx = np.unique(np.linspace(0, len(files) - 1, min(max_tiles, len(files))).round().astype(int))
    cols = min(6, len(idx))
    rows = math.ceil(len(idx) / cols)
    sheet = Image.new("RGB", (cols * tile, rows * (tile + 14)), "white")
    d = ImageDraw.Draw(sheet)
    for n, i in enumerate(idx):
        f = files[i]
        fid = int(f.stem)
        rec = per.get(fid, {})
        k = rec.get("k", 0)
        with Image.open(f) as im:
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
        x, y = (n % cols) * tile, (n // cols) * (tile + 14)
        sheet.paste(im, (x + (tile - im.size[0]) // 2, y + (tile - im.size[1]) // 2))
        if rec.get("boxes"):
            d.rectangle([x, y, x + tile - 1, y + tile - 1], outline=(255, 0, 0), width=3)
        d.text((x + 3, y + tile), f"{fid}" + (f"  blur {len(rec['boxes'])}" if rec.get("boxes") else ""), fill=(0, 0, 0))
    return sheet


def draw_mosaic(ax, session: Path) -> None:
    rep_p = session / "privacy" / "blur_report.json"
    sub = ""
    if rep_p.is_file():
        r = json.loads(rep_p.read_text(encoding="utf-8"))
        sub = f"\nblur {r['backend'].get('name')}: {r['detections']['face']} face / {r['detections']['license_plate']} plate boxes in {r['frames_with_detections']}/{r['frames_total']} frames"
    ax.imshow(mosaic_image(session))
    ax.set_title("frames (upright, blurred; red = blur box)" + sub, fontsize=10)
    ax.axis("off")


def draw_gps(ax, session: Path, meta: dict) -> None:
    ax.set_title("GPS (gps.csv, session +/- 5 min)", fontsize=10)
    p = session / "gps.csv"
    if not p.is_file():
        ax.text(0.5, 0.5, f"no gps.csv\ngps.source = {(meta.get('gps') or {}).get('source', 'none')}", ha="center", va="center", transform=ax.transAxes, color="#555")
        ax.set_xticks([])
        ax.set_yticks([])
        return
    with open(p, newline="", encoding="utf-8-sig") as f:
        rows = [(float(r["t_utc"]), float(r["lat"]), float(r["lon"])) for r in csv.DictReader(f)]
    t = np.array([r[0] for r in rows])
    lat0, lon0 = rows[0][1], rows[0][2]
    e = np.array([(r[2] - lon0) * 111_320 * math.cos(math.radians(lat0)) for r in rows])
    n = np.array([(r[1] - lat0) * 111_320 for r in rows])
    from contracts.validate import parse_utc

    s0 = parse_utc(meta["time"]["start_utc"]).timestamp()
    s1 = parse_utc(meta["time"]["end_utc"]).timestamp()
    inside = (t >= s0) & (t <= s1)
    ax.plot(e, n, "-", color="#bbb", lw=1, label="+/- 5 min")
    ax.scatter(e, n, c=t - s0, cmap="coolwarm", s=8, zorder=2)
    if inside.any():
        ax.plot(e[inside], n[inside], "-", color="black", lw=2.0, label="during capture", zorder=3)
    for tt, mk, col, lab in ((s0, "^", "green", "start"), (s1, "s", "red", "end")):
        if t.min() <= tt <= t.max():
            ax.plot(np.interp(tt, t, e), np.interp(tt, t, n), mk, color=col, ms=9, label=lab, zorder=4)
    ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel("east [m]")
    ax.set_ylabel("north [m]")
    ax.legend(fontsize=8, loc="best", title=f"{len(rows)} fixes, {int(inside.sum())} during capture\norigin {lat0:.5f}, {lon0:.5f}", title_fontsize=7)
    ax.grid(alpha=0.3)


def make_previews(session_dir: str | Path, out_dir: str | Path | None = None) -> dict:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    session = Path(session_dir)
    meta = json.loads((session / "meta.json").read_text(encoding="utf-8"))
    out = Path(out_dir) if out_dir else session / "derived" / f"preview_{__version__}"
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, fn, size in (("trajectory", lambda ax: draw_trajectory(ax, session, meta), (6, 6)), ("gps", lambda ax: draw_gps(ax, session, meta), (6, 6))):
        fig, ax = plt.subplots(figsize=size)
        fn(ax)
        fig.tight_layout()
        fig.savefig(out / f"{name}.png", dpi=110)
        plt.close(fig)
        paths[name] = str(out / f"{name}.png")
    mosaic_image(session).save(out / "mosaic.png")
    paths["mosaic"] = str(out / "mosaic.png")
    fig, axes = plt.subplots(1, 3, figsize=(19, 6.6), gridspec_kw={"width_ratios": [1, 1.5, 1]})
    draw_trajectory(axes[0], session, meta)
    draw_mosaic(axes[1], session)
    draw_gps(axes[2], session, meta)
    cap = meta.get("capture", {})
    fig.suptitle(
        f"{meta['region_id']}/{meta['session_id']}  {meta['scene_code']} {meta['method_code']}  {meta['app']['name']}  "
        f"pose_source={cap.get('pose_source')}  {cap.get('rgb', {}).get('count')} frames  {meta['time']['start_utc']} .. {meta['time']['end_utc']}",
        fontsize=11,
    )
    fig.tight_layout()
    fig.savefig(out / "preview.png", dpi=100)
    plt.close(fig)
    paths["sheet"] = str(out / "preview.png")
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.viz.preview", description=__doc__.split("\n\n")[0])
    ap.add_argument("sessions", nargs="+")
    ap.add_argument("--out", help="output folder (default: SESSION/derived/preview_<version>/)")
    args = ap.parse_args(argv)
    for s in args.sessions:
        paths = make_previews(s, args.out)
        print(f"{s}: {paths['sheet']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
