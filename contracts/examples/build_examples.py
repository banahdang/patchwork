#!/usr/bin/env python3
"""Regenerate the valid example sessions and _inbox examples of contract v1.2 (deterministic text files).

    python contracts/examples/build_examples.py [OUT_EXAMPLES_DIR]

Writes OUT/valid/sessions/... and OUT/inbox/... (default: this folder).

* valid/sessions/es-sapobla/20261205_iph13mini_001/   D1-N
    iPhone 13 mini + NeRFCapture (offline). raw/ keeps the original zip in
    NeRFCapture's real layout (transforms.json + images/N.png, see ADR 0001
    section 2) and the day GPX. poses.csv is derived from transforms.json with
    contracts.conventions; the clock comes from the per-frame zip entry times
    (file_mtime), never from the zip's file name.
* valid/sessions/se-malmo/20261206_s23_001/            D2
    Galaxy S23 + WebXR spike (T-005) export in contract format.
* valid/sessions/zz-misc/20261207_iph13mini_001/       D1-V
    iPhone stock camera video + GPX, no device poses (pose_source sfm).
    raw/ keeps the video and the day GPX; rgb/ holds upright frames extracted
    at 2 fps (frames.csv); derived/sfm_glomap_0.0.0-example/ shows where SfM
    reference poses go.
* inbox/20261205_iph13mini/, inbox/20261207_iph13mini/
    What the phone owner drops into _inbox/ for the two iPhone sessions
    (contracts/inbox.md).

Contract 1.2 (HD-12): every session has privacy/blur_report.json and
meta.privacy (the stand-in frames contain no faces or plates, so the report
lists zero detections), and every session with originals has
raw/raw_manifest.json (size, SHA-256, metadata of each file in raw/).
Exported / purged variants of the D1-V session are built from it by
contracts/examples/valid_variants.json.

Images and the video are tiny synthetic stand-ins; sizes in meta/intrinsics
match the stand-ins. Needs numpy and Pillow; ffmpeg is used for the stand-in
video if available (otherwise a minimal QuickTime stub is written).
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import shutil
import subprocess
import sys
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from contracts import conventions as cv  # noqa: E402

EXAMPLES = Path(__file__).resolve().parent
SCHEMA_VERSION = "1.2.0"
POSES_HEADER = "frame_id,t_device,tx,ty,tz,qx,qy,qz,qw"
CONSENT = {
    "status": "granted",
    "basis": "team_internal",
    "form_version": "team-internal-2026-11",
    "recorded_utc": "2026-11-28T09:00:00Z",
    "research_use": True,
    "public_release": False,
}


def utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def from_epoch(u: float) -> datetime:
    return datetime.fromtimestamp(u, tz=timezone.utc)


def look_c2w(position, forward, cam_up_hint) -> np.ndarray:
    """Canonical camera-to-world matrix: camera -Z along `forward`, +Y close to `cam_up_hint`."""
    f = np.asarray(forward, float)
    f /= np.linalg.norm(f)
    z = -f
    x = np.cross(cam_up_hint, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    m = np.eye(4)
    m[:3, :3] = np.column_stack([x, y, z])
    m[:3, 3] = position
    return m


def enu_offset_to_latlon(lat0, lon0, east_m, north_m):
    return lat0 + north_m / 111_320.0, lon0 + east_m / (111_320.0 * math.cos(math.radians(lat0)))


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fmt(v: float, nd: int = 9) -> str:
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def write_poses(path: Path, rows) -> None:
    lines = [POSES_HEADER]
    for fid, t, pos, q in rows:
        lines.append(",".join([str(fid), fmt(t, 6)] + [fmt(v) for v in pos] + [fmt(v) for v in q]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def synth_image(w: int, h: int, seed: int) -> Image.Image:
    yy, xx = np.mgrid[0:h, 0:w]
    r = (xx * 255 // max(1, w - 1)).astype(np.uint8)
    g = (yy * 255 // max(1, h - 1)).astype(np.uint8)
    b = np.full((h, w), (seed * 37) % 256, np.uint8)
    return Image.fromarray(np.dstack([r, g, b]), "RGB")


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def gpx_track(name: str, creator: str, points) -> str:
    """points: (datetime_utc, lat, lon, ele)."""
    pts = "\n".join(
        f'      <trkpt lat="{lat:.7f}" lon="{lon:.7f}"><ele>{ele:.1f}</ele><time>{t.strftime("%Y-%m-%dT%H:%M:%SZ")}</time></trkpt>'
        for t, lat, lon, ele in points
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<gpx version="1.1" creator="{creator}" xmlns="http://www.topografix.com/GPX/1/1">\n'
        f"  <trk><name>{name}</name><trkseg>\n{pts}\n  </trkseg></trk>\n</gpx>\n"
    )


def gps_csv_from_points(points, start_u: float, end_u: float, margin_s: float = 300) -> str:
    """gps.csv = the GPX fixes within the session window +/- margin (no interpolation)."""
    lines = ["t_utc,lat,lon,alt,h_acc,v_acc,speed,heading"]
    for t, lat, lon, ele in points:
        u = t.timestamp()
        if start_u - margin_s <= u <= end_u + margin_s:
            lines.append(f"{u:.3f},{lat:.7f},{lon:.7f},{ele:.1f},,,,")
    return "\n".join(lines) + "\n"


def sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def write_raw_manifest(d: Path, sid: str, roles: dict, metadata: dict, created_utc: str) -> None:
    """raw/raw_manifest.json as the converter writes it (contracts/raw_manifest.schema.json)."""
    files = []
    for f in sorted((d / "raw").iterdir()):
        if f.name == "raw_manifest.json":
            continue
        data = f.read_bytes()
        files.append({"name": f.name, "role": roles[f.name], "bytes": len(data), "sha256": sha256_bytes(data),
                      "present": True, "metadata": metadata.get(f.name, {})})
    write_json(d / "raw" / "raw_manifest.json", {
        "manifest_version": "1.0.0", "session_id": sid, "created_utc": created_utc,
        "converter": {"name": "recon.io.ingest", "version": "0.0.0-example"}, "files": files,
    })


def write_blur(d: Path, meta: dict, frame_ids: list[int]) -> None:
    """privacy/blur_report.json + meta.privacy (contracts/blur_report.schema.json). No detections in stand-ins."""
    write_json(d / "privacy" / "blur_report.json", {
        "report_version": "1.0.0",
        "backend": {"name": "example-none", "models": [{"name": "example-none-stub.bin", "sha256": hashlib.sha256(b"patchwork example-none stub").hexdigest()}],
                    "note": "Contract example: synthetic stand-in frames have no faces or plates. Real reports come from recon (T-002)."},
        "frames_total": len(frame_ids), "frames_processed": len(frame_ids), "frames_with_detections": 0,
        "per_frame": [{"frame_id": i, "face": 0, "license_plate": 0, "boxes": []} for i in frame_ids],
    })
    meta["privacy"] = {"faces_blurred": True, "plates_blurred": True,
                       "method": "blur before write (HD-12); example: no detections; privacy/blur_report.json"}


def gpx_metadata(points, creator: str) -> dict:
    return {"creator": creator, "trkpt": len(points), "first_utc": points[0][0].timestamp(), "last_utc": points[-1][0].timestamp()}


def fresh(d: Path) -> Path:
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    return d


# --------------------------------------------------------------------------
# D1-N: iPhone 13 mini + NeRFCapture offline (converted)
# --------------------------------------------------------------------------


def build_iphone(sessions: Path, inbox: Path) -> Path:
    sid = "20261205_iph13mini_001"
    d = fresh(sessions / "es-sapobla" / sid)
    (d / "rgb").mkdir()
    (d / "raw").mkdir()
    tz = ZoneInfo("Europe/Madrid")

    scale = 1 / 40  # 1920x1440 sensor-orientation image -> 48x36 stand-in
    w, h = 48, 36
    fx0, cx0, cy0 = 1446.0 * scale, 958.6 * scale, 721.4 * scale
    gaps = [0.0, 3.1, 2.6, 2.9, 3.4, 2.7, 3.0, 3.3]  # manual "Save Frame" taps
    t0 = 18234.512  # ARFrame.timestamp (s)
    ts = t0 + np.cumsum(gaps)
    true_offset = datetime(2026, 12, 5, 10, 15, 7, 400000, tzinfo=timezone.utc).timestamp() - t0  # ground truth of the example

    # ARKit .gravity world; M1 arc around a facade; phone held in PORTRAIT
    centre = np.array([0.0, 2.0, -10.0])
    thetas = np.linspace(-0.45, 0.45, len(ts))
    frames_raw, pngs = [], {}
    for i, (t, th) in enumerate(zip(ts, thetas)):
        pos = np.array([10 * math.sin(th), 0.03 * math.sin(3 * i), -10.0 + 10 * math.cos(th)])
        fwd = centre - pos
        m = look_c2w(pos, fwd, np.cross(fwd / np.linalg.norm(fwd), [0.0, 1.0, 0.0]))
        fl = fx0 * (1 + 0.0007 * math.sin(i))
        frames_raw.append(
            {
                "file_path": f"images/{i}",  # no extension in NeRFCapture
                "transform_matrix": [[round(float(v), 6) for v in row] for row in m],
                "timestamp": round(float(t), 6),
                "fl_x": round(fl, 4),
                "fl_y": round(fl, 4),
                "cx": round(cx0, 4),
                "cy": round(cy0, 4),
                "w": w,
                "h": h,
            }
        )
        pngs[i] = png_bytes(synth_image(w, h, i))
    # async append: two frames swapped, as NeRFCapture can do under fast taps
    frames_raw[3], frames_raw[4] = frames_raw[4], frames_raw[3]
    manifest = {
        "w": w, "h": h, "fl_x": frames_raw[0]["fl_x"], "fl_y": frames_raw[0]["fl_y"],
        "cx": frames_raw[0]["cx"], "cy": frames_raw[0]["cy"], "depth_integer_scale": 1.0, "frames": frames_raw,
    }

    # ---- original zip as NeRFCapture writes it (entry times = local file mtimes, DOS 2 s) ----
    project = "261205111503"  # YYMMddHHmmss local at Start: NOT used as time evidence
    write_delay = [0.21, 0.18, 0.33, 0.12, 0.27, 0.19, 0.24, 0.30]
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(len(ts)):
            local = from_epoch(ts[i] + true_offset + write_delay[i]).astimezone(tz)
            zi = zipfile.ZipInfo(f"{project}/images/{i}.png", local.timetuple()[:6])
            z.writestr(zi, pngs[i])
        end_local = from_epoch(ts[-1] + true_offset + 1.4).astimezone(tz)
        z.writestr(zipfile.ZipInfo(f"{project}/transforms.json", end_local.timetuple()[:6]), json.dumps(manifest, indent=2))
    zip_bytes = zbuf.getvalue()
    (d / "raw" / f"{project}.zip").write_bytes(zip_bytes)

    # ---- conversion (what recon/io/to_session.py must do) ----
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        names = z.namelist()
        man = json.loads(z.read(next(n for n in names if n.endswith("transforms.json"))))
        entry_times = {}
        for zi in z.infolist():
            if zi.filename.endswith(".png"):
                fid = int(zi.filename.rsplit("/", 1)[1].split(".")[0])
                entry_times[fid] = datetime(*zi.date_time, tzinfo=tz).timestamp()
                (d / "rgb" / f"{fid:06d}.png").write_bytes(z.read(zi))
    frames = sorted(man["frames"], key=lambda f: f["timestamp"])
    rows, intr_rows = [], ["frame_id,fx,fy,cx,cy"]
    for fr in frames:
        fid = int(fr["file_path"].split("/")[-1])
        pos, q = cv.matrix_to_pose(cv.nerfcapture_matrix_to_c2w(fr["transform_matrix"]))
        rows.append((fid, fr["timestamp"], pos, q))
        intr_rows.append(f"{fid},{fmt(fr['fl_x'])},{fmt(fr['fl_y'])},{fmt(fr['cx'])},{fmt(fr['cy'])}")
    write_poses(d / "poses.csv", rows)
    (d / "intrinsics_frames.csv").write_text("\n".join(intr_rows) + "\n", encoding="utf-8")
    f0 = frames[0]
    write_json(d / "intrinsics.json", {
        "model": "pinhole", "width": w, "height": h,
        "fx": f0["fl_x"], "fy": f0["fl_y"], "cx": f0["cx"], "cy": f0["cy"], "varies_per_frame": True,
        "source": {"type": "arkit_camera_intrinsics", "original_width": 1920, "original_height": 1440,
                   "note": "NeRFCapture fl_x/fl_y/cx/cy (ARCamera.intrinsics). Example scaled 1/40 to the stand-in images."},
    })

    # ---- clock: fit per-frame zip entry times (file_mtime) ----
    t_list = [r[1] for r in rows]
    offset, rms = cv.fit_file_mtime_offset(t_list, [entry_times[r[0]] for r in rows])
    start_u, end_u = t_list[0] + offset, t_list[-1] + offset

    # ---- GPS: day track of a separate GPX logger, merged by UTC ----
    lat0, lon0 = 39.76985, 3.02405
    pts = []
    for k in range(0, 1800, 5):  # 10:00 .. 10:30 UTC, 0.2 Hz
        tt = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=k)
        frac = min(1.0, max(0.0, (tt.timestamp() - (t0 + true_offset)) / float(ts[-1] - t0)))
        th = -0.45 + 0.9 * frac
        lat, lon = enu_offset_to_latlon(lat0, lon0, 10 * math.sin(th), 10 * math.cos(th) - 10)
        pts.append((tt, lat, lon, 14.2 + 0.3 * math.sin(k / 50)))
    gpx = gpx_track("20261205", "Open GPX Tracker (example)", pts)
    (d / "raw" / "20261205_iph13mini_track.gpx").write_text(gpx, encoding="utf-8")
    (d / "gps.csv").write_text(gps_csv_from_points(pts, start_u, end_u), encoding="utf-8")

    meta = {
        "schema_version": SCHEMA_VERSION,
        "session_id": sid,
        "session_uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, "patchwork-example/" + sid)),
        "region_id": "es-sapobla",
        "device": {"id": "iph13mini", "model": "iPhone 13 mini", "platform": "ios", "os_version": "18.1", "has_lidar": False},
        "app": {"name": "NeRFCapture", "version": "unrecorded", "mode": "offline",
                "converter": {"name": "recon.io.to_session", "version": "0.0.0-example"}},
        "time": {"start_utc": utc_str(from_epoch(start_u)), "end_utc": utc_str(from_epoch(end_u)), "timezone": "Europe/Madrid"},
        "clock_sync": {
            "device_clock": "arkit_frame_timestamp",
            "method": "file_mtime",
            "pairs": [
                {"t_device": t_list[0], "utc": utc_str(from_epoch(start_u)), "note": f"fit of {len(t_list)} zip entry times, rms {rms:.2f} s"},
                {"t_device": t_list[-1], "utc": utc_str(from_epoch(end_u))},
            ],
            "uncertainty_s": 1.0,
        },
        "contributor": {"pseudonym_id": "p-3k9x2m7q", "tier": "team"},
        "consent": dict(CONSENT, home_zone=False),
        "environment": "outdoor",
        "scene_code": "S3",
        "method_code": "M1",
        "capture": {
            "pose_source": "arkit",
            "frame_selection": "manual",
            "target_duration_s": 30,
            "rgb": {"format": "png", "count": len(rows)},
            "has_depth": False,
            "has_imu": False,
        },
        "gps": {"source": "gpx_logger", "app": {"name": "Open GPX Tracker"}, "altitude_reference": "msl_device_unknown"},
        "world_frame": {"type": "arkit_gravity", "heading": "arbitrary"},
        "pose_convention": dict(cv.POSE_CONVENTION),
        "notes": "Synthetic contract example (D1-N). Images are 48x36 stand-ins (1/40 of 1920x1440); intrinsics scaled to match.",
    }
    write_blur(d, meta, [r[0] for r in rows])
    write_json(d / "meta.json", meta)
    write_raw_manifest(d, sid, {f"{project}.zip": "capture_nerfcapture_zip", "20261205_iph13mini_track.gpx": "gpx_day_track"}, {
        f"{project}.zip": {"entries": len(names), "images": len(entry_times), "transforms_json": True},
        "20261205_iph13mini_track.gpx": gpx_metadata(pts, "Open GPX Tracker (example)"),
    }, "2026-12-05T18:00:00Z")

    # ---- what the owner dropped into _inbox ----
    ib = fresh(inbox / "20261205_iph13mini")
    (ib / f"{project}.zip").write_bytes(zip_bytes)
    (ib / "20261205_iph13mini_track.gpx").write_text(gpx, encoding="utf-8")
    (ib / "memo.txt").write_text(
        "# one line per capture (contracts/inbox.md)\n"
        f"file={project}.zip scene=S3 method=M1 len=30 env=outdoor region=es-sapobla who=p-3k9x2m7q start=11:15 note=D1-N 파사드, 사람 적음\n",
        encoding="utf-8",
    )
    return d


# --------------------------------------------------------------------------
# D2: Galaxy S23 + WebXR spike export (native contract format)
# --------------------------------------------------------------------------


def build_s23(sessions: Path) -> Path:
    sid = "20261206_s23_001"
    d = fresh(sessions / "se-malmo" / sid)
    (d / "rgb").mkdir()

    w, h = 36, 64  # 1080x1920 portrait camera image / 30
    fx, fy, cx, cy = 50.0, 50.0, 18.4, 31.5
    proj = cv.intrinsics_to_webxr_projection(fx, fy, cx, cy, w, h)
    k = cv.webxr_projection_to_intrinsics(proj, w, h)

    t0 = 412.337
    rel = [0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13]  # 1 Hz; shutter closed 5.4..7.6 s
    ts = [t0 + r for r in rel]
    shutter = [round(t0 + 5.4, 3), round(t0 + 7.6, 3)]
    rows = []
    pos = np.array([0.0, 1.45, 0.0])
    pitch = math.radians(-8)
    for i, (r, t) in enumerate(zip(rel, ts)):
        yaw = math.radians(min(r, 5) * 36 + max(0, r - 8) * 4)
        fwd = np.array([-math.sin(yaw) * math.cos(pitch), math.sin(pitch), -math.cos(yaw) * math.cos(pitch)])
        if r >= 8:
            flat = np.array([fwd[0], 0.0, fwd[2]])
            pos = pos + 0.25 * flat / np.linalg.norm(flat)
        p, q = cv.matrix_to_pose(look_c2w(pos, fwd, [0.0, 1.0, 0.0]))
        rows.append((i, round(t, 6), p, q))
        synth_image(w, h, i).save(d / "rgb" / f"{i:06d}.jpg", quality=75)
    write_poses(d / "poses.csv", rows)
    write_json(d / "intrinsics.json", {
        "model": "pinhole", "width": w, "height": h,
        "fx": round(k["fx"], 6), "fy": round(k["fy"], 6), "cx": round(k["cx"], 6), "cy": round(k["cy"], 6),
        "source": {"type": "webxr_projection_matrix", "projection_matrix": [round(v, 9) for v in proj],
                   "original_width": 1080, "original_height": 1920,
                   "note": "views[0].projectionMatrix + XRCamera width/height. Example scaled 1/30."},
    })

    start = datetime(2026, 12, 6, 13, 2, 10, 250000, tzinfo=timezone.utc)
    t_start, t_end = 411.900, 426.100
    end = start + timedelta(seconds=(t_end - t_start) * 1.000014)

    rng = np.random.default_rng(23)
    imu = ["t_device,ax,ay,az,gx,gy,gz"]
    g = 9.80665
    for n in range(int((t_end - t_start) * 10) + 1):
        t = t_start + n / 10
        r = t - t0
        gy = math.radians(36) if 0 <= r <= 5 else (math.radians(4) if r >= 8 else 0.0)
        ax, ay, az = rng.normal(0, 0.05), g * math.cos(pitch) + rng.normal(0, 0.05), -g * math.sin(pitch) + rng.normal(0, 0.05)
        imu.append(",".join(fmt(v, 4) for v in (t, ax, ay, az, rng.normal(0, 0.01), gy + rng.normal(0, 0.01), rng.normal(0, 0.01))))
    (d / "imu.csv").write_text("\n".join(imu) + "\n", encoding="utf-8")

    lat0, lon0 = 55.60590, 13.00070
    gps = ["t_utc,lat,lon,alt,h_acc,v_acc,speed,heading"]
    for s_ in range(15):
        tt = datetime(2026, 12, 6, 13, 2, 10, tzinfo=timezone.utc) + timedelta(seconds=s_)
        lat, lon = enu_offset_to_latlon(lat0, lon0, 0.1 * math.sin(s_), 0.08 * s_ if s_ > 9 else 0.0)
        gps.append(f"{tt.timestamp():.3f},{lat:.7f},{lon:.7f},41.3,{4.6 + 0.1 * (s_ % 3):.1f},3.0,{'0.3' if s_ > 9 else '0'},")
    (d / "gps.csv").write_text("\n".join(gps) + "\n", encoding="utf-8")

    meta = {
        "schema_version": SCHEMA_VERSION,
        "session_id": sid,
        "session_uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, "patchwork-example/" + sid)),
        "region_id": "se-malmo",
        "device": {"id": "s23", "model": "Samsung Galaxy S23", "platform": "android", "os_version": "15", "has_lidar": False},
        "app": {"name": "patchwork-webxr-spike", "version": "0.1.0", "mode": "immersive-ar",
                "runtime": "Chrome/131 + Google Play Services for AR (example value; spike records navigator.userAgent)"},
        "time": {"start_utc": utc_str(start), "end_utc": utc_str(end)},
        "clock_sync": {
            "device_clock": "webxr_performance_now",
            "method": "native_pair",
            "pairs": [
                {"t_device": t_start, "utc": utc_str(start), "note": "session start"},
                {"t_device": t_end, "utc": utc_str(end), "note": "export"},
            ],
            "uncertainty_s": 0.01,
        },
        "contributor": {"pseudonym_id": "p-8h2c5v1n", "tier": "team"},
        "consent": dict(CONSENT),
        "environment": "outdoor",
        "scene_code": "S2",
        "method_code": "M2",
        "capture": {
            "pose_source": "arcore",
            "frame_selection": "interval",
            "target_duration_s": 15,
            "rgb": {"format": "jpg", "count": len(rows)},
            "has_depth": False,
            "has_imu": True,
            "shutter_closed_intervals": [shutter],
        },
        "gps": {"source": "browser_geolocation", "altitude_reference": "wgs84_ellipsoid"},
        "world_frame": {"type": "webxr_local_floor", "heading": "arbitrary"},
        "pose_convention": dict(cv.POSE_CONVENTION),
        "notes": "Synthetic contract example of the T-005 spike export (D2). Images are 36x64 stand-ins (1/30 of 1080x1920).",
    }
    write_blur(d, meta, [r[0] for r in rows])
    write_json(d / "meta.json", meta)
    return d


# --------------------------------------------------------------------------
# D1-V: iPhone stock camera video + GPX, pose-less (reference poses by SfM)
# --------------------------------------------------------------------------


def stand_in_video(path: Path, w: int, h: int, fps: int, dur: float, rotation: int, creation_utc: str) -> None:
    """Tiny real QuickTime file via ffmpeg (display rotation + creation time), or a minimal stub."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        base = path.with_suffix(".tmp.mov")
        common = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        try:
            subprocess.run(common + ["-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}", "-t", str(dur),
                                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "40", "-bitexact", "-map_metadata", "-1",
                                     "-f", "mov", str(base)], check=True)
            subprocess.run(common + ["-display_rotation:v:0", str(rotation), "-i", str(base), "-c", "copy",
                                     "-metadata", f"creation_time={creation_utc}", "-f", "mov", str(path)], check=True)
            base.unlink()
            return
        except (subprocess.CalledProcessError, OSError):
            if base.exists():
                base.unlink()
    # stub: an 'ftyp' box + an empty 'moov' box (structure only)
    path.write_bytes(b"\x00\x00\x00\x14ftypqt  \x00\x00\x02\x00qt  " + b"\x00\x00\x00\x08moov")


def build_video(sessions: Path, inbox: Path) -> Path:
    sid = "20261207_iph13mini_001"
    d = fresh(sessions / "zz-misc" / sid)
    (d / "rgb").mkdir()
    (d / "raw").mkdir()

    vw, vh, vfps, dur, rot = 32, 18, 30, 15.0, -90  # 1920x1080 portrait clip / 60; display upright 18x32
    creation = datetime(2026, 12, 7, 13, 3, 21, tzinfo=timezone.utc)  # QuickTime creation time (UTC)
    video_name = "IMG_0412.MOV"
    stand_in_video(d / "raw" / video_name, vw, vh, vfps, dur, rot, creation.strftime("%Y-%m-%dT%H:%M:%SZ"))

    extract_fps = 2.0
    n = int(dur * extract_fps)
    fw, fh = vh, vw  # upright
    lines = ["frame_id,t_device"]
    for i in range(n):
        lines.append(f"{i},{fmt(i / extract_fps, 6)}")
        synth_image(fw, fh, i).save(d / "rgb" / f"{i:06d}.jpg", quality=75)
    (d / "frames.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # SfM reference poses live in derived/ (example: arbitrary scale, not gravity-aligned)
    sfm = d / "derived" / "sfm_glomap_0.0.0-example"
    rows = []
    for i in range(n):
        t = i / extract_fps
        pos = np.array([0.02 * math.sin(i), 0.01 * i, -0.37 * t])
        fwd = np.array([0.05 * math.sin(i / 3), 0.1, -1.0])
        p, q = cv.matrix_to_pose(look_c2w(pos, fwd, [0.0, 1.0, 0.2]))
        rows.append((i, t, p, q))
    write_poses(sfm / "poses.csv", rows)
    write_json(sfm / "sfm_meta.json", {
        "tool": "glomap", "tool_version": "0.0.0-example", "created_utc": "2026-12-08T09:00:00Z",
        "frames_input": n, "frames_registered": n,
        "world_frame": {"gravity_aligned": False, "scale": "arbitrary"},
        "pose_convention_id": cv.CONVENTION_ID,
        "notes": "Synthetic. Camera axes, c2w and quaternion order follow the session convention; world axes/scale are SfM's.",
    })

    start_u, end_u = creation.timestamp(), creation.timestamp() + dur
    lat0, lon0 = 55.70466, 13.19104  # an alley near the centre of Lund
    pts = []
    for k in range(0, 1200, 5):  # 12:55 .. 13:15 UTC
        tt = datetime(2026, 12, 7, 12, 55, 0, tzinfo=timezone.utc) + timedelta(seconds=k)
        walk = min(max(tt.timestamp() - start_u, 0.0), dur) * 1.3
        lat, lon = enu_offset_to_latlon(lat0, lon0, 0.0, walk)
        pts.append((tt, lat, lon, 52.0))
    gpx = gpx_track("20261207", "Open GPX Tracker (example)", pts)
    (d / "raw" / "20261207_iph13mini_track.gpx").write_text(gpx, encoding="utf-8")
    (d / "gps.csv").write_text(gps_csv_from_points(pts, start_u, end_u), encoding="utf-8")

    meta = {
        "schema_version": SCHEMA_VERSION,
        "session_id": sid,
        "session_uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, "patchwork-example/" + sid)),
        "region_id": "zz-misc",
        "area_id": "zz-misc-lund",
        "device": {"id": "iph13mini", "model": "iPhone 13 mini", "platform": "ios", "os_version": "18.1", "has_lidar": False},
        "app": {"name": "Camera", "version": "iOS 18.1", "mode": "video 1080p 30 fps",
                "converter": {"name": "recon.io.to_session", "version": "0.0.0-example"}},
        "time": {"start_utc": utc_str(creation), "end_utc": utc_str(from_epoch(end_u)), "timezone": "Europe/Stockholm"},
        "clock_sync": {
            "device_clock": "video_pts",
            "method": "container_metadata",
            "pairs": [{"t_device": 0.0, "utc": utc_str(creation), "note": "QuickTime creation time; cross-checked with the GPX track"}],
            "uncertainty_s": 1.0,
        },
        "contributor": {"pseudonym_id": "p-3k9x2m7q", "tier": "team"},
        "consent": dict(CONSENT),
        "environment": "outdoor",
        "scene_code": "S1",
        "method_code": "M3",
        "capture": {
            "pose_source": "sfm",
            "frame_selection": "interval",
            "target_duration_s": 15,
            "rgb": {"format": "jpg", "count": n},
            "stabilization": "unknown",
            "video": {
                "file": f"raw/{video_name}", "container": "mov", "width": vw, "height": vh, "fps": vfps,
                "duration_s": dur, "rotation_deg": rot, "codec": "h264",
                "extraction": {"fps": extract_fps, "rotation_applied": True, "scale": 1.0, "tool": "ffmpeg 6.1.1"},
            },
        },
        "gps": {"source": "gpx_logger", "app": {"name": "Open GPX Tracker"}, "altitude_reference": "msl_device_unknown"},
        "notes": "Synthetic contract example (D1-V). Video is a 32x18 stand-in (1/60 of 1920x1080) with portrait rotation metadata; frames 18x32 upright.",
    }
    write_blur(d, meta, list(range(n)))
    write_json(d / "meta.json", meta)
    write_raw_manifest(d, sid, {video_name: "capture_video", "20261207_iph13mini_track.gpx": "gpx_day_track"}, {
        video_name: {k: meta["capture"]["video"][k] for k in ("container", "codec", "width", "height", "fps", "duration_s", "rotation_deg")}
        | {"creation_times": [{"source": "quicktime_creation_time", "raw": creation.strftime("%Y-%m-%dT%H:%M:%S.000000Z")}]},
        "20261207_iph13mini_track.gpx": gpx_metadata(pts, "Open GPX Tracker (example)"),
    }, "2026-12-07T15:00:00Z")

    ib = fresh(inbox / "20261207_iph13mini")
    shutil.copy2(d / "raw" / video_name, ib / video_name)
    (ib / "20261207_iph13mini_track.gpx").write_text(gpx, encoding="utf-8")
    (ib / "memo.txt").write_text(
        "# one line per capture (contracts/inbox.md)\n"
        f"file={video_name} scene=S1 method=M3 len=15 env=outdoor region=zz-misc area=lund tz=Europe/Stockholm stab=unknown who=p-3k9x2m7q start=14:03 note=D1-V 골목 시험\n",
        encoding="utf-8",
    )
    return d


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else EXAMPLES
    sessions, inbox = root / "valid" / "sessions", root / "inbox"
    for p in (build_iphone(sessions, inbox), build_s23(sessions), build_video(sessions, inbox)):
        print("wrote", p)
    print("wrote", inbox)


if __name__ == "__main__":
    main()
