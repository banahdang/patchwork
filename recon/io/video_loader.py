"""Phone video loader (D1-V, ADR 0001 3.8 and 5.3).

* ``probe_video``: ffprobe -> size, nominal fps, duration, display rotation,
  codec and every creation time the container carries
  (QuickTime ``creation_time`` in UTC, Apple ``com.apple.quicktime.creationdate``
  in local time with an offset).
* ``iter_frames``: ffmpeg decodes at the extraction rate (default 2 fps) with
  **auto-rotation on** and pipes PPM frames to Python. Frames exist only in
  memory until the caller has blurred them (HUB HD-12).
* ``check_rotation``: decodes the first frame with and without auto-rotation
  and finds the quarter turn that maps one onto the other. It must equal the
  turn implied by ``rotation_deg`` (display matrix -90 -> 90 deg clockwise,
  ``np.rot90(k=3)``). A mismatch means the sign was read the wrong way round
  (QA T-001 F-4) and stops the conversion.

Frame times (``frames.csv`` ``t_device``, clock ``video_pts``): the real
container pts (seconds, ``-copyts``, so a first frame that does not start at 0
or a variable frame rate such as an iPhone's is respected; QA T-002 F-7). Frames
are chosen by ``select``: the first frame, then every frame at least 1/fps
after the previously chosen one (no duplicated/dropped grid slots as with the
``fps`` filter). A first pass (``frame_times``, decode only) reads the pts, the
second pass delivers the pixels; both use the same filter.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Iterator

import numpy as np

from recon.io.common import ConversionError, check_ffmpeg_supported, ffmpeg_at_least, require_tool, run

VIDEO_SUFFIXES = {".mov", ".mp4", ".m4v"}
ROTATIONS = {-270, -180, -90, 0, 90, 180, 270}


@dataclass
class CreationTime:
    source: str  # "quicktime_creation_time" | "apple_creationdate"
    utc: float
    raw: str
    offset_s: float | None = None  # local UTC offset written by the phone (Apple key only)


@dataclass
class VideoProbe:
    path: Path
    container: str
    width: int
    height: int
    fps: float
    duration_s: float
    rotation_deg: int
    codec: str
    start_time: float
    nb_frames: int | None
    creation: list[CreationTime] = field(default_factory=list)
    tags: dict = field(default_factory=dict)

    @property
    def upright_size(self) -> tuple[int, int]:
        return (self.height, self.width) if abs(self.rotation_deg) in (90, 270) else (self.width, self.height)

    @property
    def expected_k(self) -> int:
        """np.rot90 turns (counter-clockwise) that make a stored frame upright."""
        return (self.rotation_deg // 90) % 4

    def summary(self) -> dict:
        return {
            "container": self.container,
            "codec": self.codec,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "duration_s": self.duration_s,
            "rotation_deg": self.rotation_deg,
            "creation_times": [{"source": c.source, "raw": c.raw} for c in self.creation],
            "make": self.tags.get("com.apple.quicktime.make"),
            "model": self.tags.get("com.apple.quicktime.model"),
            "software": self.tags.get("com.apple.quicktime.software"),
            "encoder": self.tags.get("encoder"),
        }


def _rate(s: str | None) -> float | None:
    try:
        f = Fraction(s) if s else None
    except (ValueError, ZeroDivisionError):
        return None
    return float(f) if f else None


def _parse_creation(raw: str, source: str) -> CreationTime | None:
    s = raw.strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", s)
    if not m:
        return None
    date, hms, frac, off = m.groups()
    if date.startswith(("1904", "1970", "0000")):
        return None  # unset QuickTime time
    offset_s = None
    if off in (None, "Z"):
        tzinfo = timezone.utc
    else:
        sign = 1 if off[0] == "+" else -1
        hh, mm = int(off[1:3]), int(off[-2:])
        offset_s = sign * (hh * 3600 + mm * 60)
        from datetime import timedelta

        tzinfo = timezone(timedelta(seconds=offset_s))
    dt = datetime.fromisoformat(f"{date}T{hms}").replace(tzinfo=tzinfo)
    return CreationTime(source, dt.timestamp() + (float(frac) if frac else 0.0), s, offset_s)


def parse_rotation(stream: dict) -> int:
    """Display rotation in degrees, ffprobe/ffmpeg>=5 sign convention (counter-clockwise positive: -90 = shown turned 90 deg clockwise).

    Sources, in priority order (every ffmpeg >= 4.4 gives at least one):
    1. side_data_list 'Display Matrix' -> ``rotation`` (number; 4.4 and newer).
    2. same entry's ``displaymatrix`` text ('rotation of -90.00 degrees') if the number is missing.
    3. stream tag ``rotate`` (ffmpeg 4.x QuickTime/MP4 demuxer, and what ``-metadata:s:v:0 rotate=`` writes) = **clockwise** degrees, so
       display rotation = -rotate.
    No rotation information = 0."""
    rot = None
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(round(float(sd["rotation"])))
            except (TypeError, ValueError):
                pass
        elif rot is None and "displaymatrix" in sd:
            m = re.search(r"rotation of\s+(-?[0-9.]+)", str(sd["displaymatrix"]))
            if m:
                rot = int(round(float(m.group(1))))
    if rot is None and "rotate" in (stream.get("tags") or {}):
        try:
            rot = -int(round(float(stream["tags"]["rotate"])))
        except (TypeError, ValueError):
            pass
    rot = 0 if rot is None else rot
    return rot - 360 if rot > 270 else rot + 360 if rot < -270 else rot  # fold 360 -> 0, 450 -> 90 (quarter turns of +-270 stay)


def probe_video(path: str | Path) -> VideoProbe:
    path = Path(path)
    exe = require_tool("ffprobe")
    check_ffmpeg_supported("ffprobe")
    cp = run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], timeout=60)
    if cp.returncode != 0:
        raise ConversionError("E_VIDEO_PROBE", f"{path.name}: ffprobe failed: {cp.stderr.decode('utf-8', 'replace').strip()[:300]}")
    info = json.loads(cp.stdout or b"{}")
    vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    if not vstreams:
        raise ConversionError("E_VIDEO_PROBE", f"{path.name}: no video stream")
    s = vstreams[0]
    fmt = info.get("format", {})
    tags = {**(fmt.get("tags") or {}), **{f"stream.{k}": v for k, v in (s.get("tags") or {}).items()}}
    rot = parse_rotation(s)
    if rot not in ROTATIONS:
        raise ConversionError("E_VIDEO_ROTATION", f"{path.name}: display rotation {rot} deg is not a quarter turn")
    fps = _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate"))
    if not fps:
        raise ConversionError("E_VIDEO_PROBE", f"{path.name}: frame rate unknown")
    dur = s.get("duration") or fmt.get("duration")
    if dur is None:
        raise ConversionError("E_VIDEO_PROBE", f"{path.name}: duration unknown")
    suffix = path.suffix.lower()
    container = "mov" if suffix == ".mov" or (fmt.get("tags") or {}).get("major_brand", "").strip() == "qt" else "mp4"
    creation = []
    lowered = {k.lower(): v for k, v in tags.items()}
    for key, src in (("com.apple.quicktime.creationdate", "apple_creationdate"), ("creation_time", "quicktime_creation_time")):
        raw = lowered.get(key) or lowered.get(f"stream.{key}")
        if raw:
            c = _parse_creation(str(raw), src)
            if c:
                creation.append(c)
    return VideoProbe(
        path=path,
        container=container,
        width=int(s["width"]),
        height=int(s["height"]),
        fps=round(float(fps), 3),
        duration_s=round(float(dur), 3),
        rotation_deg=rot,
        codec=str(s.get("codec_name", "unknown"))[:40],
        start_time=float(s.get("start_time") or 0.0),
        nb_frames=int(s["nb_frames"]) if str(s.get("nb_frames", "")).isdigit() else None,
        creation=creation,
        tags={k: v for k, v in (fmt.get("tags") or {}).items()},
    )


# --------------------------------------------------------------------------
# Decoding through a pipe (frames never touch the disk unblurred)
# --------------------------------------------------------------------------


def _read_token(f) -> bytes:
    tok = b""
    while True:
        c = f.read(1)
        if not c:
            return tok
        if c == b"#":
            while c not in (b"\n", b""):
                c = f.read(1)
            continue
        if c.isspace():
            if tok:
                return tok
            continue
        tok += c


def _read_ppm(f) -> np.ndarray | None:
    magic = _read_token(f)
    if not magic:
        return None
    if magic != b"P6":
        raise ConversionError("E_VIDEO_DECODE", f"unexpected frame format {magic!r} from ffmpeg")
    w, h, maxval = int(_read_token(f)), int(_read_token(f)), int(_read_token(f))
    if maxval != 255:
        raise ConversionError("E_VIDEO_DECODE", f"unexpected PPM maxval {maxval}")
    n = w * h * 3
    buf = f.read(n)
    if len(buf) != n:
        raise ConversionError("E_VIDEO_DECODE", "truncated frame from ffmpeg")
    return np.frombuffer(buf, np.uint8).reshape(h, w, 3)


def _select_filter(fps: float) -> str:
    gap = max(1.0 / fps - 1e-3, 0.0)  # tolerance for pts rounding (1 ms)
    return f"select='if(isnan(prev_selected_t),1,gte(t-prev_selected_t,{gap:.6f}))'"  # single quotes protect the commas


def _passthrough_opt(exe: str = "ffmpeg") -> str:
    """``-fps_mode`` (ffmpeg >= 5.1; ``-vsync`` is deprecated there) or ``-vsync`` (4.4 has no -fps_mode)."""
    return "-fps_mode" if ffmpeg_at_least(5, 1) else "-vsync"


_PTS_RE = re.compile(r"pts_time:\s*(-?[0-9.]+(?:e[-+]?[0-9]+)?)")


def frame_times(path: str | Path, fps: float) -> list[float]:
    """Real container pts (s) of the frames ``iter_frames`` will deliver at ``fps`` (decode only, nothing is stored)."""
    exe = require_tool("ffmpeg")
    check_ffmpeg_supported("ffmpeg")
    cmd = [exe, "-hide_banner", "-nostdin", "-loglevel", "info", "-copyts", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
           "-vf", _select_filter(fps) + ",showinfo", _passthrough_opt(exe), "passthrough", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise ConversionError("E_VIDEO_DECODE", f"{Path(path).name}: ffmpeg (frame times) exited with {r.returncode}: {r.stderr[-300:]}")
    return [float(m.group(1)) for line in r.stderr.splitlines() if "Parsed_showinfo" in line and (m := _PTS_RE.search(line))]


def iter_frames(path: str | Path, fps: float, autorotate: bool = True, max_frames: int | None = None) -> Iterator[tuple[int, float, np.ndarray]]:
    """Yield (index, t_device, rgb) for frames sampled at ``fps`` (upright when autorotate).
    t_device = real container pts of the frame (see module doc); fps=0: first frames, t = 0."""
    exe = require_tool("ffmpeg")
    check_ffmpeg_supported("ffmpeg")
    times = frame_times(path, fps) if fps > 0 else []
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if fps > 0:
        cmd += ["-copyts"]
    if not autorotate:
        cmd.append("-noautorotate")
    cmd += ["-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn"]
    if max_frames is not None:
        cmd += ["-frames:v", str(max_frames)]
    if fps > 0:
        cmd += ["-vf", _select_filter(fps), _passthrough_opt(exe), "passthrough"]
    cmd += ["-f", "image2pipe", "-c:v", "ppm", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    i = 0
    try:
        assert proc.stdout is not None
        while True:
            frame = _read_ppm(proc.stdout)
            if frame is None:
                break
            if fps > 0 and i >= len(times):
                raise ConversionError("E_VIDEO_DECODE", f"{Path(path).name}: frame {i} has no pts (the two ffmpeg passes disagree)")
            yield i, (times[i] if fps > 0 else 0.0), frame
            i += 1
    finally:
        if proc.stdout:
            proc.stdout.close()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
    if proc.returncode not in (0, None) and not (max_frames is not None and i >= max_frames):
        raise ConversionError("E_VIDEO_DECODE", f"{Path(path).name}: ffmpeg exited with {proc.returncode}: {err[:300]}")


def first_frame(path: str | Path, autorotate: bool) -> np.ndarray:
    for _, _, fr in iter_frames(path, fps=0, autorotate=autorotate, max_frames=1):
        return fr
    raise ConversionError("E_VIDEO_DECODE", f"{Path(path).name}: no frame could be decoded")


def check_rotation(probe: VideoProbe) -> dict:
    """Compare ffmpeg's auto-rotated first frame with the stored frame turned by ``probe.expected_k``."""
    up = first_frame(probe.path, autorotate=True)
    raw = first_frame(probe.path, autorotate=False)
    diffs = {}
    for k in range(4):
        r = np.rot90(raw, k)
        if r.shape == up.shape:
            diffs[k] = float(np.abs(r.astype(np.int16) - up.astype(np.int16)).mean())
    if (up.shape[1], up.shape[0]) != probe.upright_size:
        raise ConversionError(
            "E_VIDEO_ROTATION",
            f"{probe.path.name}: decoded frame is {up.shape[1]}x{up.shape[0]} but rotation {probe.rotation_deg} deg implies "
            f"{probe.upright_size[0]}x{probe.upright_size[1]}",
        )
    best = min(diffs, key=diffs.get)
    exp = probe.expected_k
    gap = diffs[exp] - diffs[best] if exp in diffs else float("inf")
    others = [v for k, v in diffs.items() if k != best]
    separated = not others or min(others) - diffs[best] >= 2.0  # near-symmetric first frame cannot tell turns apart
    if best == exp:
        status = "ok" if separated else "ambiguous"
    else:
        status = "ambiguous" if gap < 2.0 else "mismatch"
    if status == "mismatch":
        raise ConversionError(
            "E_VIDEO_ROTATION",
            f"{probe.path.name}: rotation sign check failed: display rotation {probe.rotation_deg} deg expects "
            f"np.rot90(k={probe.expected_k}) but ffmpeg's upright frame matches k={best} (diffs {diffs}). "
            f"Frames would be stored upside down / mirrored.",
        )
    return {"expected_k": probe.expected_k, "best_k": best, "mean_abs_diff": diffs, "status": status}


# --------------------------------------------------------------------------
# Content upright check (T-014b, QA E10): the ffmpeg-vs-metadata check above cannot see a file whose pixels and
# rotation metadata contradict each other. This looks at the picture itself: a clear blue sky is smooth and sits
# at the top of an upright frame. Conservative on purpose: grey/overcast/night frames give no vote, and the converter only
# runs it for env=outdoor memo lines. Known false alarm: a smooth blue area at the BOTTOM (shaded snow, a pool, a blue floor).
# --------------------------------------------------------------------------

SKY_MIN_FRACTION = 0.15  # share of a frame band that must look like sky for a vote
SKY_OTHER_RATIO = 0.1  # ... and the opposite band must have at most this share of it (a few blue objects are tolerated)


def sky_fractions(rgb: np.ndarray) -> tuple[float, float]:
    """(share of 'clear sky' pixels in the top 40 % rows, same in the bottom 40 %) of an upright RGB frame.
    Sky pixel: blue clearly above red, bright enough, and locally smooth."""
    h = rgb.shape[0]
    step = max(1, h // 160)
    small = rgb[::step, ::step].astype(np.float32)
    r, g, b = small[..., 0], small[..., 1], small[..., 2]
    gray = 0.299 * r + 0.587 * g + 0.114 * b
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1]))
    smooth = (gx + gy) < 6.0
    sky = (b - r >= 35) & (b >= 120) & smooth
    n = sky.shape[0]
    k = max(1, int(round(0.4 * n)))
    return float(sky[:k].mean()), float(sky[-k:].mean())


def content_orientation(frames: list[np.ndarray]) -> dict:
    """Vote over upright frames. stored_upside_down: True (sky at the bottom), False (sky on top), None (no clear sky: unknown)."""
    up = down = 0
    for fr in frames:
        top, bottom = sky_fractions(fr)
        if top >= SKY_MIN_FRACTION and bottom <= SKY_OTHER_RATIO * top:
            up += 1
        elif bottom >= SKY_MIN_FRACTION and top <= SKY_OTHER_RATIO * bottom:
            down += 1
    verdict = True if down > up and down >= 2 else (False if up > down else None)
    return {"stored_upside_down": verdict, "votes_upright": up, "votes_upside_down": down, "frames_checked": len(frames)}


def sample_frames_small(path: str | Path, duration_s: float, n: int = 5, height: int = 240) -> list[np.ndarray]:
    """n upright frames spread over the clip (ffmpeg seeks; works on ffmpeg 4.4), scaled to ``height`` rows."""
    exe = require_tool("ffmpeg")
    check_ffmpeg_supported("ffmpeg")
    out = []
    for i in range(n):
        t = max(0.0, duration_s * (i + 0.5) / n - 0.05)
        cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
               "-vf", f"scale=-2:{height}", "-f", "image2pipe", "-c:v", "ppm", "-"]
        r = subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode != 0 or not r.stdout:
            continue
        import io as _io

        fr = _read_ppm(_io.BytesIO(r.stdout))
        if fr is not None:
            out.append(np.array(fr))
    return out


def check_content_upright(probe: "VideoProbe") -> dict:
    """Sky-position vote over a few frames of the autorotated clip; see ``content_orientation``."""
    return content_orientation(sample_frames_small(probe.path, probe.duration_s))
