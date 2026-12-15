"""Virtual captures: camera paths M1/M2/M3, phone-like video files, GPX, NeRFCapture and S23 zips.

Video files are written the way the user's iPhone writes them (QuickTime .MOV, display rotation
-90 for a portrait hold, container + Apple creation times) by re-using ``recon/tests/synth.py``
helpers. Defects (motion blur, exposure drift, sensor noise, rotation metadata, stabilisation flag)
are switches on :class:`Defects`.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from recon.tests import synth
from tools.sim import world

TZ_OFFSET_H = 1.0  # Europe/Stockholm in Nov/Dec (CET)


@dataclass
class Defects:
    motion_blur: int = 1  # sub-frames averaged per frame (1 = none)
    exposure_drift: float = 0.0  # relative gain swing over the clip
    noise_sigma: float = 2.0  # sensor noise (8-bit units)
    gain: float = 1.0  # night: ~0.18
    rotation: int = -90  # display rotation written into the file (portrait hold)
    content_k: int | None = None  # if set, the pixels are stored for this turn instead of the metadata's (E10)
    stab: str = "off"  # memo flag (Blackmagic: off; Camera app: on)
    shake_deg: float = 1.0


@dataclass
class Intr:
    w: int = 180  # upright width (portrait)
    h: int = 320
    fx: float = 230.0
    fy: float = 230.0
    cx: float = 90.0
    cy: float = 160.0

    def scaled(self, f: float) -> "Intr":
        return Intr(int(self.w * f), int(self.h * f), self.fx * f, self.fy * f, self.cx * f, self.cy * f)


@dataclass
class Shot:
    """One capture as the converter will see it, plus its truth."""
    file: str
    kind: str  # video | nerfcapture | spike
    place: world.Place
    method: str
    start_utc: datetime
    duration_s: float
    memo: dict = field(default_factory=dict)
    defects: Defects = field(default_factory=Defects)
    intr: Intr = field(default_factory=Intr)
    block: str = ""  # sample-plan block (pilot, P1, 1G, 1N, P2, P3, err)
    tags: list = field(default_factory=list)
    truth: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- camera paths (local ENU)


def trajectory(place: world.Place, method: str, t: np.ndarray, rng) -> np.ndarray:
    """(n, 4, 4) GL c2w in ENU at times t (s)."""
    T = t[-1] if len(t) > 1 else 1.0
    s = t / max(T, 1e-6)
    out = []
    p0, p1 = place.path
    subj = place.subject
    mid = 0.5 * (p0 + p1)
    span = np.linalg.norm(p1[:2] - p0[:2])
    phase = rng.uniform(0, 2 * np.pi)
    for si, ti in zip(s, t):
        if method == "M1":  # intentional scan: slow arc facing the subject
            dirv = subj[:2] - mid[:2]
            dist = np.linalg.norm(dirv)
            dirv = dirv / max(dist, 1e-6)
            perp = np.array([-dirv[1], dirv[0]])
            half = min(0.35 * span, 0.6 * dist + 1.0)
            pos2 = mid[:2] + perp * half * (2 * si - 1) + dirv * 0.3 * math.sin(math.pi * si)
            pos = np.array([pos2[0], pos2[1], world.CAM_H + 0.05 * math.sin(2 * ti)])
            tgt = subj + np.array([0.6 * math.sin(0.8 * ti + phase), 0.0, 0.4 * math.sin(0.5 * ti)])
            roll = 1.0 * math.sin(1.3 * ti)
        elif method == "M2":  # exploration: meander, look around (yaw sweeps)
            pos2 = p0[:2] + (p1[:2] - p0[:2]) * (0.15 + 0.5 * si) + np.array([0.0, 0.8 * math.sin(2 * math.pi * si + phase)])
            pos = np.array([pos2[0], pos2[1], world.CAM_H])
            yaw = math.atan2(subj[1] - pos[1], subj[0] - pos[0]) + 0.9 * math.sin(2 * math.pi * 0.12 * ti + phase)
            tgt = pos + np.array([math.cos(yaw), math.sin(yaw), 0.05 * math.sin(0.7 * ti)])
            roll = 2.0 * math.sin(0.9 * ti)
        else:  # M3 walking past: forward-looking with sway and bob, slight turn towards the subject
            pos2 = p0[:2] + (p1[:2] - p0[:2]) * si
            pos = np.array([pos2[0], pos2[1], world.CAM_H + 0.03 * math.sin(2 * math.pi * 1.8 * ti)])
            fwd = (p1 - p0) / max(np.linalg.norm(p1 - p0), 1e-6)
            to_s = subj - pos
            to_s /= np.linalg.norm(to_s)
            look = 0.55 * fwd + 0.45 * to_s + np.array([0, 0, 0.0]) + 0.12 * math.sin(2 * math.pi * 0.25 * ti) * np.cross(fwd, world.U)
            tgt = pos + look
            roll = 2.5 * math.sin(2 * math.pi * 0.9 * ti)
        out.append(world.look_at(pos, tgt, roll))
    return np.stack(out)


def marker_boxes(place: world.Place, c2w, k: Intr) -> list[tuple[str, int, int, int, int]]:
    """Stand-in faces / plates fully inside the upright frame: (kind, x0, y0, x1, y1). Same rule as the drawing."""
    out = []
    for X in place.people:
        pr = world.project(c2w, X, k.fx, k.fy, k.cx, k.cy)
        if pr is None:
            continue
        u, v, z = pr
        size = int(np.clip(0.25 * k.fx / z, 12, 40))
        x0, y0 = int(u - size / 2), int(v - size / 2)
        if 2 <= x0 and x0 + size < k.w - 2 and size // 3 + 2 <= y0 and y0 + size < k.h - 2:
            out.append(("face", x0, y0, x0 + size, y0 + size))
    for X in place.plates:
        pr = world.project(c2w, X, k.fx, k.fy, k.cx, k.cy)
        if pr is None:
            continue
        u, v, z = pr
        w_ = int(np.clip(0.52 * k.fx / z, 10, 40))
        h_ = max(5, w_ * 2 // 5)
        x0, y0 = int(u - w_ / 2), int(v - h_ / 2)
        if 0 <= x0 and x0 + w_ < k.w and 0 <= y0 and y0 + h_ < k.h:
            out.append(("license_plate", x0, y0, x0 + w_, y0 + h_))
    return out


def _draw_markers(img: np.ndarray, place: world.Place, c2w, k: Intr, defects: Defects) -> int:
    boxes = marker_boxes(place, c2w, k)
    for kind, x0, y0, x1, y1 in boxes:
        if kind == "face":
            synth.put_face(img, x0, y0, x1 - x0)
        else:
            synth.put_plate(img, x0, y0, x1 - x0, y1 - y0)
            for cx_ in range(x0 + 3, x1 - 3, 4):  # dark 'characters' inside a cyan rim: texture the blur must destroy
                img[y0 + 2 : y1 - 2, cx_ : cx_ + 2] = (0, 0, 0)
    return len(boxes)


def render_frames(shot: Shot, fps: float, rng):
    """Upright uint8 frames, their times and true c2w (ENU) at the frame centre times."""
    n = int(round(shot.duration_s * fps))
    t = np.arange(n) / fps
    d = shot.defects
    sub = max(1, d.motion_blur)
    dt_sub = 0.5 / fps  # shutter-ish window
    tt = (t[:, None] + np.linspace(-dt_sub / 2, dt_sub / 2, sub)[None, :]).ravel() if sub > 1 else t
    Ts_all = trajectory(shot.place, shot.method, np.clip(tt, 0, None), rng)
    if d.shake_deg:
        from scipy.spatial.transform import Rotation

        sh = Rotation.from_euler("xy", np.stack([d.shake_deg * np.sin(2 * np.pi * 1.7 * tt), d.shake_deg * np.sin(2 * np.pi * 1.3 * tt + 1)], 1),
                                 degrees=True).as_matrix()
        Ts_all[:, :3, :3] = np.einsum("nij,njk->nik", Ts_all[:, :3, :3], sh)
    k = shot.intr
    frames, faces, per_frame = [], 0, []
    for i in range(n):
        acc = np.zeros((k.h, k.w, 3))
        for j in range(sub):
            idx = i * sub + j if sub > 1 else i
            acc += world.render(shot.place, Ts_all[idx], k.w, k.h, k.fx, k.fy, k.cx, k.cy, t_s=float(tt[idx]))
        img = acc / sub
        gain = d.gain * (1.0 + d.exposure_drift * math.sin(2 * math.pi * t[i] / max(shot.duration_s, 1)))
        img = img * gain + rng.normal(0, d.noise_sigma, img.shape)
        img = np.clip(img, 0, 255).astype(np.uint8)
        Tc = Ts_all[i * sub + sub // 2] if sub > 1 else Ts_all[i]
        nm = _draw_markers(img, shot.place, Tc, k, d)
        faces += nm
        per_frame.append(nm)
        frames.append(img)
    Tcent = Ts_all[np.arange(n) * sub + sub // 2] if sub > 1 else Ts_all
    render_frames.last_per_frame = per_frame
    return frames, t, Tcent, faces


def write_video(path: Path, shot: Shot, fps: float, rng) -> dict:
    """QuickTime .MOV, H.264, display rotation, creation times. Returns truth (ENU c2w per video frame)."""
    frames, t, Ts, n_markers = render_frames(shot, fps, rng)
    d = shot.defects
    k_store = d.content_k if d.content_k is not None else (d.rotation // 90) % 4
    stored = [np.ascontiguousarray(np.rot90(f, -k_store)) if k_store else f for f in frames]
    sh, sw = stored[0].shape[:2]
    base = path.parent / (path.stem + "_base.mov")
    ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    p = subprocess.Popen(ff + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{sw}x{sh}", "-r", str(fps), "-i", "-",
                               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-g", "4", "-map_metadata", "-1", str(base)],
                         stdin=subprocess.PIPE)
    for f in stored:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg encode failed")
    cu = shot.start_utc
    local = cu + timedelta(hours=TZ_OFFSET_H)
    meta = ["-metadata", f"creation_time={cu.strftime('%Y-%m-%dT%H:%M:%SZ')}", "-movflags", "use_metadata_tags",
            "-metadata", f"com.apple.quicktime.creationdate={local.strftime('%Y-%m-%dT%H:%M:%S')}+0100",
            "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 13 mini",
            "-metadata", "com.apple.quicktime.software=18.1"]
    synth._write_rotation(ff, base, path, d.rotation, meta)
    base.unlink()
    return {"t_video": t.tolist(), "c2w_enu": Ts.tolist(), "markers_drawn": n_markers, "markers_per_frame": list(render_frames.last_per_frame), "fps": fps,
            "upright_size": [shot.intr.w, shot.intr.h], "intr": shot.intr.__dict__, "first_frame": frames[0], "mid_frame": frames[len(frames) // 2]}


# --------------------------------------------------------------------------- geodesy (T-004 ENU frame, no second implementation)


def enu_to_latlon(lat0: float, lon0: float, enu: np.ndarray, h0: float = 45.7):
    from recon.eval.synth_scene import gtlidar_crs

    EnuFrame, ecef_to_geog3d = gtlidar_crs()
    fr = EnuFrame(lat0, lon0, h0)
    X, Y, Z = fr.to_ecef(enu[:, 0], enu[:, 1], enu[:, 2])
    lon, lat, h = ecef_to_geog3d(X, Y, Z)
    return np.asarray(lat), np.asarray(lon), np.asarray(h)


# --------------------------------------------------------------------------- GPX


@dataclass
class GpxOpts:
    noise_m: float = 2.5
    dropout: tuple | None = None  # (t_start_utc, t_end_utc) epoch seconds without points
    clock_offset_s: float = 0.0
    swap_latlon: bool = False


def gpx_points_for(shots: list[Shot], rng, pad_s: int = 420) -> list[tuple[float, float, float]]:
    """1 Hz track: standing near the place before/after, camera path during the capture."""
    pts = {}
    for sh in shots:
        if sh.place.indoor and sh.kind != "video":
            pass
        t0 = sh.start_utc.timestamp()
        enu = np.asarray(sh.truth.get("cam_enu_1hz") or [[0, 0, 0]])
        lat, lon, _ = enu_to_latlon(sh.place.lat, sh.place.lon, np.c_[enu[:, 0], enu[:, 1], np.zeros(len(enu))])
        for k in range(-pad_s, int(sh.duration_s) + pad_s):
            j = int(np.clip(k, 0, len(lat) - 1))
            pts[int(t0) + k] = (float(lat[j]), float(lon[j]))
    return [(t, *pts[t]) for t in sorted(pts)]


def write_gpx(path: Path, points, opts: GpxOpts, rng) -> Path:
    rows = []
    m_per_deg = 111_320.0
    for t, lat, lon in points:
        if opts.dropout and opts.dropout[0] <= t <= opts.dropout[1]:
            continue
        lat_n = lat + rng.normal(0, opts.noise_m) / m_per_deg
        lon_n = lon + rng.normal(0, opts.noise_m) / (m_per_deg * math.cos(math.radians(lat)))
        if opts.swap_latlon:
            lat_n, lon_n = lon_n, lat_n
        ts = datetime.fromtimestamp(t + opts.clock_offset_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append(f'      <trkpt lat="{lat_n:.7f}" lon="{lon_n:.7f}"><ele>{12.0 + rng.normal(0, 1.5):.1f}</ele><time>{ts}</time></trkpt>')
    path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Open GPX Tracker for iOS (SIMULATED T-011)" '
                    'xmlns="http://www.topografix.com/GPX/1/1">\n  <trk><trkseg>\n' + "\n".join(rows) + "\n  </trkseg></trk>\n</gpx>\n",
                    encoding="utf-8")
    return path


# --------------------------------------------------------------------------- memo


MEMO_ORDER = ["file", "scene", "method", "len", "env", "region", "area", "tz", "stab", "app", "who", "start"]


def memo_line(fields: dict) -> str:
    parts = [f"{k}={fields[k]}" for k in MEMO_ORDER if k in fields and fields[k] is not None]
    parts += [f"{k}={v}" for k, v in fields.items() if k not in MEMO_ORDER and k != "note" and v is not None]
    if fields.get("note"):
        parts.append(f"note={fields['note']}")
    return " ".join(parts)


# --------------------------------------------------------------------------- NeRFCapture (D1-N) and S23 spike (D2)


def write_nerfcapture(path: Path, shot: Shot, n: int = 32) -> dict:
    """recon/tests/synth.make_nerfcapture_zip (facade scene, ARKit poses, shuffled manifest, per-frame zip times)."""
    face = (3, 17) if shot.place.people else ()
    tr = synth.make_nerfcapture_zip(path, start_utc=shot.start_utc, tz="Europe/Stockholm", n=n, w=240, h=180,
                                    shuffle=True, face_frames=face, orphan=True, portrait=True)
    return {"c2w_gl": [m.tolist() for m in tr["c2w"]], "timestamps": list(tr["timestamps"]), "intr": list(tr["intr"]),
            "manifest_order": tr["manifest_order"]}


def write_spike(path: Path, example: Path, work: Path, session_id: str, note: str, face_in_frame: int | None = 2) -> dict:
    """recon/tests/synth.make_spike_zip on a copy of the contract example S23 session (content varied by ``note``)."""
    tmp = work / f"_spike_{path.stem}"
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(example, tmp)
    m = json.loads((tmp / "meta.json").read_text(encoding="utf-8"))
    m["notes"] = note
    (tmp / "meta.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
    synth.make_spike_zip(path, tmp, session_id=session_id, face_in_frame=face_in_frame)
    shutil.rmtree(tmp)
    return {"session_id_in_zip": session_id}
