"""Synthetic inputs for the T-002 tests (no real people: 'faces' are colour markers).

* ``make_video``: small QuickTime/MP4 with display rotation, QuickTime and Apple
  creation times, an asymmetric gradient (so the rotation-sign check is decisive)
  and marker 'faces' (magenta + yellow strip on top, upright only) and 'plates' (cyan).
* ``make_gpx``: GPX 1.1 day track (+ waypoints) walking north-east.
* ``make_nerfcapture_zip``: NeRFCapture layout rendered from a textured 3D scene
  (facade + side wall + ground) with ARKit c2w poses, phone held in portrait
  (sensor-landscape images), manifest order shuffled, per-frame zip entry times.
* ``make_spike_zip``: T-005 export layout from a contract example session.
* ``make_contributors``.
"""

from __future__ import annotations

import io
import json
import math
import shutil
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image

from contracts import conventions as cv

MAGENTA, YELLOW, CYAN = (255, 0, 255), (255, 255, 0), (0, 255, 255)


def put_face(img: np.ndarray, x: int, y: int, s: int = 16) -> None:
    """Marker face at (x, y) in UPRIGHT image coordinates: yellow strip on top of a magenta square."""
    img[y - max(4, s // 3) : y, x : x + s] = YELLOW
    img[y : y + s, x : x + s] = MAGENTA
    e = max(2, s // 6)  # dark 'eyes': texture that the blur must destroy
    for ex in (x + s // 4, x + 3 * s // 4 - e):
        img[y + s // 3 : y + s // 3 + e, ex : ex + e] = (0, 0, 0)


def put_plate(img: np.ndarray, x: int, y: int, w: int = 22, h: int = 9) -> None:
    img[y : y + h, x : x + w] = CYAN


def upright_frame(w: int, h: int, i: int, n: int, markers: bool = True) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    img = np.dstack([(xx * 200 // max(1, w - 1)) + 20, (yy * 200 // max(1, h - 1)) + 20, np.full((h, w), 60 + (i * 7) % 60)]).astype(np.uint8)
    img[4:14, 4:20] = (250, 250, 250)  # asymmetric block, top-left
    if markers:
        put_face(img, w // 2 - 8 + int(6 * math.sin(i / 3)), h // 3)
        put_plate(img, w // 4, int(h * 0.7))
    return img


def _write_rotation(ff: list[str], base: Path, out: Path, rotation: int, meta: list[str]) -> None:
    """Stream-copy ``base`` into ``out`` with display rotation ``rotation`` (ffprobe sign: -90 = shown turned 90 deg clockwise).
    ffmpeg >= 6.0: input option ``-display_rotation`` (counter-clockwise degrees, same sign as ffprobe).
    ffmpeg 4.4 .. 5.x: output metadata ``-metadata:s:v:0 rotate=<clockwise deg>`` (= -rotation mod 360).
    The result is read back with ffprobe; if the preferred method did not take, the other one is tried; a mismatch is an error."""
    from recon.io import video_loader as vl
    from recon.io.common import ffmpeg_at_least

    def via_option() -> list[str]:
        return ff + ["-display_rotation:v:0", str(rotation), "-i", str(base), "-c", "copy"] + meta + [str(out)]

    def via_metadata(sign: int):
        # ffmpeg 4.4 maps a written ``rotate=R`` to display-matrix rotation +R (read back as tag 360-R);
        # other 5.x builds use the clockwise convention. Both signs are tried and the result is verified below.
        return lambda: ff + ["-i", str(base), "-c", "copy", "-metadata:s:v:0", f"rotate={(sign * rotation) % 360}"] + meta + [str(out)]

    meta_tries = [via_metadata(+1), via_metadata(-1)]
    order = [via_option] + meta_tries if ffmpeg_at_least(6, 0) else meta_tries + [via_option]
    for build in order:
        if subprocess.run(build(), capture_output=True).returncode != 0:
            continue
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-select_streams", "v:0", str(out)],
                                         capture_output=True, check=True).stdout)
        if (vl.parse_rotation(info["streams"][0]) - rotation) % 360 == 0:  # 180 and -180 are the same turn
            return
    raise RuntimeError(f"could not write display rotation {rotation} with this ffmpeg ({shutil.which('ffmpeg')}); see recon/README.md (ffmpeg >= 4.4)")


def make_video(path: Path, *, creation_utc: datetime, duration: float = 6.0, fps: int = 30, size=(160, 90), rotation: int = -90,
               apple_offset_h: float | None = 1.0, markers: bool = True, mvhd: bool = True) -> Path:
    """size = stored (coded) size; rotation = display rotation as ffprobe reports it."""
    tmp = path.parent / (path.stem + "_frames")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    k = (rotation // 90) % 4
    sw, sh = size
    uw, uh = (sh, sw) if k % 2 else (sw, sh)
    n = int(duration * fps)
    for i in range(n):
        up = upright_frame(uw, uh, i, n, markers)
        stored = np.rot90(up, -k) if k else up
        Image.fromarray(np.ascontiguousarray(stored)).save(tmp / f"{i:05d}.png")
    base = path.parent / (path.stem + "_base" + path.suffix)
    ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    subprocess.run(ff + ["-framerate", str(fps), "-i", str(tmp / "%05d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-map_metadata", "-1", str(base)], check=True)
    meta = []
    if mvhd:
        meta += ["-metadata", f"creation_time={creation_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"]
    if apple_offset_h is not None:
        local = creation_utc + timedelta(hours=apple_offset_h)
        sign = "+" if apple_offset_h >= 0 else "-"
        hh = int(abs(apple_offset_h))
        mm = int(round((abs(apple_offset_h) - hh) * 60))
        meta += ["-movflags", "use_metadata_tags", "-metadata", f"com.apple.quicktime.creationdate={local.strftime('%Y-%m-%dT%H:%M:%S')}{sign}{hh:02d}{mm:02d}",
                 "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 13 mini", "-metadata", "com.apple.quicktime.software=18.1"]
    _write_rotation(ff, base, path, rotation, meta)
    base.unlink()
    shutil.rmtree(tmp)
    return path


def make_gpx(path: Path, start_utc: datetime, minutes: int = 40, lat0: float = 55.6050, lon0: float = 13.0040, step_s: int = 5,
             waypoints: list[tuple[datetime, str]] = ()) -> Path:
    pts = []
    for s in range(0, minutes * 60, step_s):
        t = start_utc + timedelta(seconds=s)
        lat = lat0 + (s * 0.8) / 111_320
        lon = lon0 + (s * 0.5) / (111_320 * math.cos(math.radians(lat0)))
        pts.append(f'      <trkpt lat="{lat:.7f}" lon="{lon:.7f}"><ele>{12 + s / 600:.1f}</ele><time>{t.strftime("%Y-%m-%dT%H:%M:%SZ")}</time></trkpt>')
    wpts = "\n".join(f'  <wpt lat="{lat0:.7f}" lon="{lon0:.7f}"><time>{t.strftime("%Y-%m-%dT%H:%M:%SZ")}</time><name>{nm}</name></wpt>' for t, nm in waypoints)
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Open GPX Tracker for iOS (synthetic)" xmlns="http://www.topografix.com/GPX/1/1">\n'
        f"{wpts}\n  <trk><trkseg>\n" + "\n".join(pts) + "\n  </trkseg></trk>\n</gpx>\n",
        encoding="utf-8",
    )
    return path


def make_contributors(path: Path, who=("p-a1b2c3d4",)) -> Path:
    c = {w: {"tier": "team", "consent": {"status": "granted", "basis": "team_internal", "form_version": "team-internal-2026-11",
                                       "recorded_utc": "2026-11-28T09:00:00Z", "research_use": True, "public_release": False}} for w in who}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"contributors": c}, indent=2), encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# NeRFCapture: textured scene renderer (pinhole, canonical GL camera)
# --------------------------------------------------------------------------


def _texture(u: np.ndarray, v: np.ndarray, seed: int) -> np.ndarray:
    """Blocky multi-scale value noise on plane coordinates (metres) -> gray 0..255 (corners for SIFT/ORB)."""
    out = np.zeros(u.shape, float)
    for scale, wgt in ((0.9, 0.5), (0.3, 0.3), (0.1, 0.2)):
        iu, iv = np.floor(u / scale).astype(np.int64), np.floor(v / scale).astype(np.int64)
        hsh = (iu * 73856093) ^ (iv * 19349663) ^ (seed * 83492791)
        out += wgt * ((hsh % 1009) / 1009.0)
    return out * 255


PLANES = [  # point, normal, in-plane axes (u, v), seed, tint
    (np.array([0, 0, -10.0]), np.array([0, 0, 1.0]), np.array([1, 0, 0.0]), np.array([0, 1, 0.0]), 1, (1.0, 0.85, 0.7)),  # facade
    (np.array([-6, 0, 0.0]), np.array([1, 0, 0.0]), np.array([0, 0, 1.0]), np.array([0, 1, 0.0]), 2, (0.7, 0.9, 1.0)),  # side wall
    (np.array([0, -1.5, 0.0]), np.array([0, 1, 0.0]), np.array([1, 0, 0.0]), np.array([0, 0, 1.0]), 3, (0.8, 0.8, 0.8)),  # ground
]


def render(c2w: np.ndarray, w: int, h: int, fx: float, fy: float, cx: float, cy: float) -> np.ndarray:
    u, v = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    d_cam = np.stack([(u - cx) / fx, -(v - cy) / fy, -np.ones_like(u)], -1)
    d = d_cam @ c2w[:3, :3].T
    o = c2w[:3, 3]
    best_t = np.full(u.shape, np.inf)
    img = np.full(u.shape + (3,), 30.0)
    for p0, n, au, av, seed, tint in PLANES:
        den = d @ n
        with np.errstate(divide="ignore", invalid="ignore"):
            t = ((p0 - o) @ n) / den
        hit = (t > 0.05) & (t < best_t) & np.isfinite(t)
        if not hit.any():
            continue
        pts = o + d[hit] * t[hit, None]
        g = _texture((pts - p0) @ au, (pts - p0) @ av, seed)
        img[hit] = g[:, None] * np.array(tint)
        best_t[hit] = t[hit]
    return np.clip(img, 0, 255).astype(np.uint8)


def look_c2w(position, target, up_hint) -> np.ndarray:
    f = np.asarray(target, float) - position
    f /= np.linalg.norm(f)
    z = -f
    x = np.cross(up_hint, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    m = np.eye(4)
    m[:3, :3] = np.column_stack([x, y, z])
    m[:3, 3] = position
    return m


def nerfcapture_poses(n: int = 16, portrait: bool = True) -> list[np.ndarray]:
    """M1 arc in front of the facade. Portrait hold: camera +X (sensor long axis) points down in the world."""
    mats = []
    for i, th in enumerate(np.linspace(-0.5, 0.5, n)):
        pos = np.array([4.0 * math.sin(th), 0.05 * math.sin(2 * i), 4.0 * math.cos(th) - 2.0])
        target = np.array([0.0, 0.0, -10.0])
        fwd = target - pos
        fwd /= np.linalg.norm(fwd)
        if portrait:  # ARKit: camera +X = device long axis towards the home button = world DOWN when held upright;
            # camera +Y (sensor-image up) = world right, so world up lies at the image's LEFT edge (np.rot90 k=3 makes it upright)
            up_hint = np.cross(fwd, [0.0, 1.0, 0.0])
            up_hint = up_hint / np.linalg.norm(up_hint)
        else:
            up_hint = np.array([0.0, 1.0, 0.0])
        mats.append(look_c2w(pos, target, up_hint))
    return mats


def make_nerfcapture_zip(path: Path, *, start_utc: datetime, tz: str = "Europe/Stockholm", n: int = 16, w: int = 240, h: int = 180,
                         shuffle: bool = True, face_frames: tuple = (3,), orphan: bool = True, portrait: bool = True) -> dict:
    """Returns ground truth: {'c2w': [...], 'timestamps': [...], 'intr': (fx, fy, cx, cy), 'offset': utc - t_device}."""
    fx = fy = 0.9 * w
    cx, cy = w / 2 + 1.3, h / 2 - 0.7
    t0 = 5123.25
    ts = t0 + np.cumsum([0.0] + [0.5 + 0.03 * (i % 3) for i in range(n - 1)])
    offset = start_utc.timestamp() - t0
    mats = nerfcapture_poses(n, portrait)
    tzinfo = ZoneInfo(tz)
    frames = []
    project = "261208140912"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, (m, t) in enumerate(zip(mats, ts)):
            img = render(m, w, h, fx, fy, cx, cy)
            if i in face_frames:  # marker face drawn upright: rotate to upright, draw, rotate back
                k = (-1) % 4 if portrait else 0  # portrait hold: up is image-left -> np.rot90(k=3) makes it upright
                up = np.ascontiguousarray(np.rot90(img, k))
                put_face(up, up.shape[1] // 2, up.shape[0] // 2)
                img = np.ascontiguousarray(np.rot90(up, -k))
            png = io.BytesIO()
            Image.fromarray(img).save(png, "PNG")
            local = datetime.fromtimestamp(t + offset + 0.2, tzinfo)
            z.writestr(zipfile.ZipInfo(f"{project}/images/{i}.png", local.timetuple()[:6]), png.getvalue())
            frames.append({"file_path": f"images/{i}", "transform_matrix": [[round(float(v), 9) for v in row] for row in m],
                           "timestamp": round(float(t), 6), "fl_x": fx, "fl_y": fy, "cx": cx, "cy": cy, "w": w, "h": h})
        if orphan:  # End pressed while the next PNG was written: image without manifest entry
            local = datetime.fromtimestamp(ts[-1] + offset + 0.7, tzinfo)
            png = io.BytesIO()
            Image.fromarray(render(mats[-1], w, h, fx, fy, cx, cy)).save(png, "PNG")
            z.writestr(zipfile.ZipInfo(f"{project}/images/{n}.png", local.timetuple()[:6]), png.getvalue())
        man_frames = list(frames)
        if shuffle and n > 6:
            man_frames[2], man_frames[5] = man_frames[5], man_frames[2]
            man_frames[3], man_frames[4] = man_frames[4], man_frames[3]
        man = {"w": w, "h": h, "fl_x": fx, "fl_y": fy, "cx": cx, "cy": cy, "depth_integer_scale": 1.0, "frames": man_frames}
        local = datetime.fromtimestamp(ts[-1] + offset + 1.4, tzinfo)
        z.writestr(zipfile.ZipInfo(f"{project}/transforms.json", local.timetuple()[:6]), json.dumps(man, indent=2))
    path.write_bytes(buf.getvalue())
    return {"c2w": mats, "timestamps": list(ts), "intr": (fx, fy, cx, cy), "offset": offset, "manifest_order": [int(f["file_path"].split("/")[1]) for f in man_frames]}


def make_spike_zip(path: Path, session_dir: Path, *, session_id: str | None = None, face_in_frame: int | None = None) -> Path:
    """Zip a contract session folder in the T-005 export layout {region}/{session_id}/..."""
    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    sid = session_id or meta["session_id"]
    meta["session_id"] = sid
    pre = f"{meta['region_id']}/{sid}/"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(session_dir.rglob("*")):
            if f.is_dir():
                continue
            rel = f.relative_to(session_dir).as_posix()
            if rel == "meta.json":
                z.writestr(pre + rel, json.dumps(meta, indent=2))
            elif rel.startswith("rgb/") and face_in_frame is not None and int(f.stem) == face_in_frame:
                img = np.asarray(Image.open(f).convert("RGB")).copy()
                big = np.ascontiguousarray(np.kron(img, np.ones((1, 1, 1), np.uint8)))
                put_face(big, max(0, big.shape[1] // 2 - 8), big.shape[0] // 2, s=10)
                b = io.BytesIO()
                Image.fromarray(big).save(b, "PNG")  # lossless so the marker survives (ext stays .jpg name? no: png)
                z.writestr(pre + rel, _jpeg(big))
            else:
                z.write(f, pre + rel)
    return path


def _jpeg(img: np.ndarray) -> bytes:
    b = io.BytesIO()
    Image.fromarray(img).save(b, "JPEG", quality=100)
    return b.getvalue()


def utc(y, mo, d, h, mi, s=0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
