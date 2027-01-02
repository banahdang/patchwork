"""Messages between the phone and the server (``live/net/PROTOCOL.md`` has the tables).

* Text WebSocket messages: one JSON object with ``type``.
* Binary messages (``frame`` phone -> server, ``map`` server -> phone): ``u32 little-endian header length`` + UTF-8 JSON
  header (with ``type``) + payload bytes.

All times are milliseconds. ``t_*`` fields written by the phone are on the PHONE clock (``performance.now()``), fields
written by the server are on the SERVER clock (unix milliseconds, monotonic). ``live.net.timing`` converts.

Poses are canonical ``patchwork-gl-c2w-v1`` (contracts.conventions): position + quaternion xyzw, as WebXR delivers them.
The phone sends the raw WebXR projection matrix; the server turns it into fx, fy, cx, cy with contracts.conventions.
"""

from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import dataclass
from typing import Optional

import numpy as np

from contracts import conventions as cv
from live import remake
from live.mesh import SIZE_RANGE
from live.net import ACCEPTED_VERSIONS, PROTOCOL, PROTOCOL_VERSION

MAX_HEADER = 1 << 20
MAX_SEQ = 999_999  # rgb/{frame_id:06d}.jpg
MAX_PHONE_MS = 1e11  # performance.now(): three years
MAX_SIDE = 4096  # px
PLATFORMS = ("ios", "android", "desktop")
REF_SPACES = ("local", "local-floor")
MODES = ("gum", "webxr", "synthetic", "upload")  # getUserMedia | WebXR camera-access | fake phone | pictures the page took out of a chosen file (L-010)
SOURCES = ("camera", "video", "images")  # L-010
PACES = ("real", "max")  # of a video: as fast as it was filmed | as fast as it goes
MAX_MEDIA_MS = 86_400_000.0  # a day
OPTIONS = ("preset", "refine", "compare", "result", "mesh", "mesh_mm", "final", "material", "mesh_options")  # of hello.options; what a value may be is up to the server (live.net.server.LiveServer.choose)


MESHES = ("off", "surface", "print")  # L-011: options.mesh


class ProtocolError(ValueError):
    pass


class OptionError(ProtocolError):
    """An option of the hello that this server does not do. ``allowed`` goes back to the client, the refused value never does."""

    def __init__(self, field: str, message: str, allowed=()):
        super().__init__(message)
        self.field, self.allowed = field, list(allowed)


def pack(header: dict, payload: bytes = b"") -> bytes:
    h = json.dumps(header, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return struct.pack("<I", len(h)) + h + payload


def unpack(data: bytes) -> tuple:
    if len(data) < 4:
        raise ProtocolError("short binary message")
    n, = struct.unpack_from("<I", data)
    if n > MAX_HEADER or 4 + n > len(data):
        raise ProtocolError(f"bad header length {n}")
    return _obj(data[4: 4 + n]), data[4 + n:]


def _obj(raw) -> dict:
    try:
        h = json.loads(raw)
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError is a ValueError
        raise ProtocolError(f"bad JSON: {type(exc).__name__}: {exc}"[:200]) from None
    if not isinstance(h, dict) or not isinstance(h.get("type"), str):
        raise ProtocolError("message without type")
    return h


def parse_text(raw: str) -> dict:
    return _obj(raw)


def dumps(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def num(d: dict, key: str, lo: float = -math.inf, hi: float = math.inf) -> float:
    v = d.get(key)
    try:
        if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and lo <= v <= hi:
            return float(v)
    except OverflowError:  # an integer too large for a float
        pass
    raise ProtocolError(f"{key}: not a number in [{lo}, {hi}] ({type(v).__name__})")  # never the value: errors are stored with the numbers (L-007 M1)


def plain(v):
    """JSON value with every string writable as UTF-8 (``"\\ud800"`` is valid JSON but not a character)."""
    if isinstance(v, str):
        return v.encode("utf-8", "replace").decode()
    if isinstance(v, dict):
        return {plain(k): plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def _nums(v, n: int, key: str) -> list:
    if not isinstance(v, list) or len(v) != n:
        raise ProtocolError(f"{key}: expected {n} numbers")
    return [num({key: x}, key) for x in v]


def _text(v, n: int) -> str:
    """Short printable ASCII: names of phones and browsers, nothing that could carry a picture."""
    return re.sub(r"[^ -~]", "", v)[:n] if isinstance(v, str) else ""


def _opt_num(d: dict, key: str, lo: float, hi: float) -> Optional[float]:
    try:
        return num(d, key, lo, hi)
    except ProtocolError:
        return None


def check_hello(h: dict) -> dict:
    """-> a NEW hello with the known keys only, each of its type and length: this part of a session's numbers is written by the
    phone, so nothing else of it may reach the files that are uploaded (QA L-007 M1)."""
    h = plain(h)
    if h.get("type") != "hello" or h.get("protocol") != PROTOCOL:
        raise ProtocolError("first message must be hello of " + PROTOCOL)
    v = ".".join(str(h.get("v", "")).split(".")[:2])
    if v not in ACCEPTED_VERSIONS:  # 0.x: a minor bump may break; this one did not
        raise ProtocolError(f"other protocol version, server speaks {', '.join(ACCEPTED_VERSIONS)}")
    out = {"type": "hello", "protocol": PROTOCOL, "v": v}
    if h.get("resume"):
        if not isinstance(h["resume"], str) or not _text(h["resume"], 64):
            raise ProtocolError("resume: not a key")
        return {**out, "resume": _text(h["resume"], 64)}
    cap = h.get("capture")
    if not isinstance(cap, dict) or cap.get("mode") not in MODES:
        raise ProtocolError(f"capture.mode must be one of {MODES}")
    if h.get("pose_convention") != cv.CONVENTION_ID:
        raise ProtocolError(f"pose_convention must be {cv.CONVENTION_ID}")
    clk = h.get("clock")
    if not isinstance(clk, dict):
        raise ProtocolError("clock missing")
    num(clk, "t_ms", 0, MAX_PHONE_MS), num(clk, "utc_ms", 0, 4.1e12)
    dev = h.get("device")
    if not isinstance(dev, dict):
        raise ProtocolError("device missing")
    ref = cap.get("reference_space")
    source, pace = cap.get("source") or ("video" if cap["mode"] == "upload" else "camera"), cap.get("pace") or "real"
    if source not in SOURCES or (source == "camera" and cap["mode"] == "upload"):
        raise OptionError("capture.source", "capture.source: not a known source, or it does not fit capture.mode", SOURCES)
    paces = {"camera": ("real",), "video": PACES, "images": ("max",)}[source]
    if source == "images" and cap.get("pace") is None:
        pace = "max"
    if pace not in paces:
        raise OptionError("capture.pace", f"capture.pace: not possible for source {source}", paces)
    return {**out, "clock": {k: float(clk[k]) for k in ("t_ms", "utc_ms")}, "pose_convention": cv.CONVENTION_ID,
            "device": {"id": _text(dev.get("id"), 20), "model": _text(dev.get("model"), 40),
                       "platform": dev["platform"] if dev.get("platform") in PLATFORMS else None, "ua": _text(dev.get("ua"), 200)},
            "capture": {"mode": cap["mode"], **{k: _opt_num(cap, k, 0, hi) for k, hi in (("fps", 240), ("long_side", MAX_SIDE), ("quality", 1))},
                        "reference_space": ref if ref in REF_SPACES else None, "source": source, "pace": pace},
            **({"options": check_options(h["options"])} if h.get("options") is not None else {})}


def check_options(o) -> dict:
    """The known options with values of the right type. Anything else is refused, not ignored: the client asked for something it would not get."""
    if not isinstance(o, dict):
        raise OptionError("options", "options: not an object", OPTIONS)
    if any(k not in OPTIONS for k in o):
        raise OptionError("options", "options: unknown option", OPTIONS)
    for k, v in o.items():
        if k == "mesh":
            if v not in MESHES:  # also a list: never hashed
                raise OptionError(k, "options.mesh: not a known kind", MESHES)
            continue
        if k == "mesh_mm":
            if _opt_num(o, k, *SIZE_RANGE) is None:
                raise OptionError(k, "options.mesh_mm: longest edge in mm, a number within the limits", SIZE_RANGE)
            continue
        if k == "mesh_options":  # L-012: what live.remake can do, except what has an option of its own here
            if not isinstance(v, dict) or any(x in ("print", "size_mm") for x in v):
                raise OptionError(k, "options.mesh_options: an object; print and size are options.mesh and options.mesh_mm", [x for x in remake.DEFAULTS if x not in ("print", "size_mm")])
            try:
                remake.options(v)
            except remake.OptionsError as exc:
                raise OptionError(f"mesh_options.{exc.field}" if exc.field != "options" else k, f"options.mesh_{exc}", exc.allowed) from None
            continue
        if not isinstance(v, str if k == "preset" else bool):
            raise OptionError(k, f"options.{k}: must be {'a name' if k == 'preset' else 'true or false'}", () if k == "preset" else (True, False))
    return dict(o)


def _fixed(v, digits: int) -> float:
    """The value exactly as it is written to and read back from the session CSV (live run == replay, bit for bit)."""
    return float(f"{float(v):.{digits}f}")


@dataclass
class FrameIn:
    seq: int
    t: float  # capture time, SECONDS on the phone clock, as stored in the session (6 decimals)
    t_capture: float  # ms, phone clock
    t_send: float  # ms, phone clock
    w: int
    h: int
    jpeg: bytes
    capture_time_source: str = ""
    pose: Optional[tuple] = None  # (position[3], quaternion xyzw[4]) as stored
    intrinsics: Optional[dict] = None
    projection: Optional[list] = None
    gps: Optional[dict] = None
    dropped: int = 0  # frames the phone skipped so far
    t_media: Optional[float] = None  # L-010: ms inside the video (source video / images); ``t`` is then this time

    def c2w(self) -> Optional[np.ndarray]:
        return None if self.pose is None else cv.pose_to_matrix(*self.pose)


def parse_frame(h: dict, payload: bytes) -> FrameIn:
    if h.get("type") != "frame":
        raise ProtocolError("unexpected binary message")
    if payload[:3] != b"\xff\xd8\xff":
        raise ProtocolError("frame payload is not a JPEG")
    seq = int(num(h, "seq", 0, MAX_SEQ))
    w, hh = int(num(h, "w", 16, MAX_SIDE)), int(num(h, "h", 16, MAX_SIDE))
    tc, ts = num(h, "t_capture", 0, MAX_PHONE_MS), num(h, "t_send", 0, MAX_PHONE_MS)
    f = FrameIn(seq, _fixed(tc / 1000.0, 6), tc, ts, w, hh, payload, plain(str(h.get("t_capture_src", "")))[:24], dropped=int(num(h, "dropped", 0)) if "dropped" in h else 0,
                t_media=num(h, "t_media", 0, MAX_MEDIA_MS) if h.get("t_media") is not None else None)
    if h.get("pose") is not None:
        p = h["pose"]
        if not isinstance(p, dict):
            raise ProtocolError("pose must be {p, q}")
        pos, q = _nums(p.get("p"), 3, "pose.p"), np.asarray(_nums(p.get("q"), 4, "pose.q"))
        n = float(np.linalg.norm(q))
        if not 0.9 < n < 1.1:
            raise ProtocolError(f"pose.q is not a unit quaternion (norm {n:.3f})")
        q = q / n * (-1.0 if q[3] < 0 else 1.0)
        f.pose = (tuple(_fixed(v, 9) for v in pos), tuple(_fixed(v, 9) for v in q))
    if h.get("projection") is not None:
        f.projection = _nums(h["projection"], 16, "projection")
        try:
            f.intrinsics = cv.webxr_projection_to_intrinsics(f.projection, w, hh)
        except (ValueError, ArithmeticError):
            raise ProtocolError("projection: not a perspective projection matrix") from None
    elif h.get("intrinsics") is not None:
        if not isinstance(h["intrinsics"], dict):
            raise ProtocolError("intrinsics must be an object")
        f.intrinsics = {k: num(h["intrinsics"], k, 0 if k[0] == "c" else 1e-6) for k in ("fx", "fy", "cx", "cy")}
    if h.get("gps") is not None:
        g = h["gps"]
        if not isinstance(g, dict):
            raise ProtocolError("gps must be an object")
        f.gps = {"t_utc": num(g, "t_utc_ms", 0, 4.1e12) / 1000.0, "lat": num(g, "lat", -90, 90), "lon": num(g, "lon", -180, 180),
                 **{k: (num(g, k) if g.get(k) is not None else None) for k in ("alt", "h_acc", "v_acc", "speed", "heading")}}
    return f


# ====================================================================== map updates (server -> phone)
def encode_points(points: np.ndarray, colors: np.ndarray, conf: np.ndarray, ids: np.ndarray, removed: np.ndarray) -> tuple:
    """-> (header fields, payload). 14 bytes per point: id u32, xyz 3 x u16 (box quantised), rgb 3 x u8, confidence u8."""
    n = len(points)
    lo = points.min(0) if n else np.zeros(3)
    step = (points.max(0) - lo) / 65535.0 if n else np.zeros(3)
    q = np.rint((points - lo) / np.where(step > 0, step, 1.0)).astype("<u2") if n else np.zeros((0, 3), "<u2")
    payload = b"".join((np.asarray(removed, "<u4").tobytes(), np.asarray(ids, "<u4").tobytes(), q.tobytes(),
                        np.asarray(colors, np.uint8).tobytes(), np.rint(np.clip(conf, 0, 1) * 255).astype(np.uint8).tobytes()))
    return {"n": n, "n_removed": int(len(removed)), "origin": [float(v) for v in lo], "step": [float(v) for v in step]}, payload


def _quantise(points: np.ndarray) -> tuple:
    n = len(points)
    lo = points.min(0) if n else np.zeros(3)
    step = (points.max(0) - lo) / 65535.0 if n else np.zeros(3)
    q = np.rint((points - lo) / np.where(step > 0, step, 1.0)).astype("<u2") if n else np.zeros((0, 3), "<u2")
    return {"origin": [float(v) for v in lo], "step": [float(v) for v in step]}, q


def _conf8(conf: np.ndarray) -> bytes:
    return np.rint(np.clip(conf, 0, 1) * 255).astype(np.uint8).tobytes()


def encode_compact(points: np.ndarray, colors: np.ndarray, conf: np.ndarray, first_id: int, n_new: int, changed: np.ndarray, removed: np.ndarray) -> tuple:
    """L-008, ``fmt: compact``: 9 bytes per point (xyz 3 x u16, rgb 5-6-5 bits, confidence u8). The first ``n_new`` points are new and
    get the ids ``first_id``, ``first_id + 1``, ...; only the changed ones behind them carry an id (u32)."""
    h, q = _quantise(points)
    c = np.asarray(colors, np.uint16).reshape(-1, 3)
    rgb = ((c[:, 0] >> 3) << 11 | (c[:, 1] >> 2) << 5 | c[:, 2] >> 3).astype("<u2")
    return ({"fmt": "compact", "n": len(points), "n_removed": int(len(removed)), "n_new": int(n_new), "first_id": int(first_id), **h},
            b"".join((np.asarray(removed, "<u4").tobytes(), np.asarray(changed, "<u4").tobytes(), q.tobytes(), rgb.tobytes(), _conf8(conf))))


def _rgb565(v: np.ndarray) -> np.ndarray:
    r, g, b = v >> 11, (v >> 5) & 63, v & 31
    return np.stack([r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2], 1).astype(np.uint8)


def encode_preview(layer: dict, max_points: int = 12_000) -> tuple:
    """L-008: every provisional point there is, replacing the phone's provisional points. ``layer``: frame_id -> {points, colors, conf,
    c2w}. 10 bytes per point: xyz 3 x u16, rgb 3 x u8, confidence u8, in the order of ``frames`` = [[frame_id, points], ...]."""
    ids = sorted(layer)
    k = max(1, math.ceil(sum(len(layer[f]["points"]) for f in ids) / max_points))
    cut = {f: {x: layer[f][x][::k] for x in ("points", "colors", "conf")} for f in ids}
    cat = lambda x, empty: np.concatenate([cut[f][x] for f in ids]) if ids else empty  # noqa: E731
    P = cat("points", np.zeros((0, 3)))
    h, q = _quantise(P)
    cams = []
    for f in ids:
        t, r = cv.matrix_to_pose(layer[f]["c2w"])
        cams.append([int(f)] + [round(float(v), 6) for v in (*t, *r)])
    return ({"type": "preview", "state": "provisional", "frames": [[int(f), len(cut[f]["points"])] for f in ids], "n": len(P), "cams": cams, **h},
            q.tobytes() + np.asarray(cat("colors", np.zeros((0, 3))), np.uint8).tobytes() + _conf8(cat("conf", np.zeros(0))))


def encode_refined(info: dict, points: np.ndarray, colors: np.ndarray) -> tuple:
    """L-009: the refined version of one segment as coloured points (centres of its splats; the page does not draw splats). 9 bytes per point."""
    h, q = _quantise(points)
    return {"type": "refined", "format": "points", "n": len(points), **info, **h}, q.tobytes() + np.asarray(colors, np.uint8).tobytes()


def decode_refined(h: dict, payload: bytes) -> dict:
    n = int(h["n"])
    if len(payload) != 9 * n:
        raise ProtocolError("refined payload does not fit its header")
    return {"points": np.asarray(h["origin"]) + np.frombuffer(payload, "<u2", 3 * n).reshape(-1, 3).astype(float) * np.asarray(h["step"]),
            "colors": np.frombuffer(payload, np.uint8, 3 * n, 6 * n).reshape(-1, 3)}


def decode_preview(h: dict, payload: bytes) -> dict:
    n = int(h["n"])
    if len(payload) != 10 * n or sum(k for _, k in h["frames"]) != n:
        raise ProtocolError("preview payload does not fit its header")
    q = np.frombuffer(payload, "<u2", 3 * n).reshape(-1, 3)
    P = np.asarray(h["origin"]) + q.astype(float) * np.asarray(h["step"])
    c, conf = np.frombuffer(payload, np.uint8, 3 * n, 6 * n).reshape(-1, 3), np.frombuffer(payload, np.uint8, n, 9 * n) / 255.0
    out, o = {}, 0
    for f, k in h["frames"]:
        out[int(f)] = {"points": P[o: o + k], "colors": c[o: o + k], "conf": conf[o: o + k]}
        o += k
    return out


def decode_points(h: dict, payload: bytes) -> dict:
    if h.get("fmt") == "compact":
        n, r, new = int(h["n"]), int(h["n_removed"]), int(h["n_new"])
        if len(payload) != 4 * r + 4 * (n - new) + 9 * n:
            raise ProtocolError("map payload does not fit its header")
        a, b = 4 * r, 4 * r + 4 * (n - new)
        q = np.frombuffer(payload, "<u2", 3 * n, b).reshape(-1, 3)
        return {"removed": np.frombuffer(payload, "<u4", r), "ids": np.concatenate([int(h["first_id"]) + np.arange(new), np.frombuffer(payload, "<u4", n - new, a)]),
                "colors": _rgb565(np.frombuffer(payload, "<u2", n, b + 6 * n)), "conf": np.frombuffer(payload, np.uint8, n, b + 8 * n) / 255.0,
                "points": np.asarray(h["origin"]) + q.astype(float) * np.asarray(h["step"])}
    n, r = int(h["n"]), int(h["n_removed"])
    if len(payload) != 4 * r + 14 * n:
        raise ProtocolError(f"map payload is {len(payload)} bytes, header says {4 * r + 14 * n}")
    o = 0
    out = {}
    for name, dt, cnt in (("removed", "<u4", r), ("ids", "<u4", n), ("q", "<u2", 3 * n), ("colors", np.uint8, 3 * n), ("conf", np.uint8, n)):
        a = np.frombuffer(payload, dt, cnt, o)
        o += a.nbytes
        out[name] = a
    out["points"] = np.asarray(h["origin"]) + out.pop("q").reshape(-1, 3).astype(float) * np.asarray(h["step"])
    out["colors"] = out["colors"].reshape(-1, 3)
    out["conf"] = out["conf"] / 255.0
    return out


@dataclass
class MapSnapshot:
    """What the phone should show after pipeline update ``update`` (copied in the pipeline thread)."""
    update: int
    keys: np.ndarray  # sorted voxel keys of the shown points
    points: np.ndarray
    colors: np.ndarray
    conf: np.ndarray
    voxel: float
    cams: dict  # frame_id -> canonical 4x4 (map world)
    tracking: dict
    t_ready: float  # ms, server clock


class DeltaEncoder:
    """Difference between what the phone has and the newest snapshot. One instance per phone connection state."""

    def __init__(self, max_points: int = 40_000, fmt: str = "full"):
        self.max_points, self.fmt = int(max_points), fmt
        self.reset()

    def reset(self) -> None:
        self.fresh = True
        self.keys = np.zeros(0, np.int64)
        self.ids = np.zeros(0, np.int64)
        self.points, self.colors, self.conf = np.zeros((0, 3)), np.zeros((0, 3), np.uint8), np.zeros(0)
        self.voxel: Optional[float] = None
        self.next_id = 0
        self.cams: set = set()

    def encode(self, s: MapSnapshot) -> tuple:
        """-> (header without times, payload, complete). ``complete`` False: more points of this snapshot remain."""
        if self.voxel is not None and s.voxel != self.voxel:
            self.reset()  # the map was coarsened: every voxel key changed
        reset, self.fresh, self.voxel = self.fresh, False, s.voxel
        pos = np.searchsorted(self.keys, s.keys)
        have = np.zeros(len(s.keys), bool)
        if len(self.keys):
            have = self.keys[np.minimum(pos, len(self.keys) - 1)] == s.keys
        changed = np.zeros(len(s.keys), bool)
        p = pos[have]
        changed[have] = ((np.linalg.norm(s.points[have] - self.points[p], axis=1) > 0.25 * s.voxel)
                         | (np.abs(s.conf[have] - self.conf[p]) >= 0.1)
                         | (np.abs(s.colors[have].astype(int) - self.colors[p].astype(int)).max(1, initial=0) >= 16))
        todo = np.concatenate([np.flatnonzero(~have), np.flatnonzero(changed)])  # new points first
        complete = len(todo) <= self.max_points
        todo = todo[: self.max_points]
        gone = ~np.isin(self.keys, s.keys)
        removed = self.ids[gone]
        is_new = ~have[todo]
        ids = np.empty(len(todo), np.int64)
        ids[~is_new] = self.ids[pos[todo[~is_new]]]
        ids[is_new] = self.next_id + np.arange(int(is_new.sum()))
        self.next_id += int(is_new.sum())
        if self.fmt == "compact":  # todo holds the new points first
            n_new = int(is_new.sum())
            h, payload = encode_compact(s.points[todo], s.colors[todo], s.conf[todo], self.next_id - n_new, n_new, ids[~is_new], removed)
        else:
            h, payload = encode_points(s.points[todo], s.colors[todo], s.conf[todo], ids, removed)
        old, new = todo[~is_new], todo[is_new]
        for name in ("points", "colors", "conf"):
            getattr(self, name)[pos[old]] = getattr(s, name)[old]
        keep = ~gone
        k = np.concatenate([self.keys[keep], s.keys[new]])
        o = np.argsort(k, kind="stable")
        self.ids = np.concatenate([self.ids[keep], ids[is_new]])[o]
        for name in ("points", "colors", "conf"):
            setattr(self, name, np.concatenate([getattr(self, name)[keep], getattr(s, name)[new]])[o])
        self.keys = k[o]
        cams = []
        for f in sorted(set(s.cams) - self.cams):
            t, q = cv.matrix_to_pose(s.cams[f])
            cams.append([int(f)] + [round(float(v), 6) for v in (*t, *q)])
            self.cams.add(f)
        h.update(type="map", update=s.update, reset=reset, more=not complete, voxel=float(s.voxel), n_total=int(len(s.keys)), cams=cams,
                 tracking=s.tracking)
        return h, payload, complete


class MapMirror:
    """The phone's side of the map (used by the fake phone; ``web/app.js`` does the same)."""

    def __init__(self):
        self.pts: dict = {}
        self.cams: dict = {}
        self.provisional: dict = {}  # L-008: frame_id -> points, colours, confidence

    def apply_preview(self, h: dict, payload: bytes) -> None:
        self.provisional = decode_preview(h, payload)

    def apply(self, h: dict, payload: bytes) -> None:
        d = decode_points(h, payload)
        if h["reset"]:
            self.pts, self.cams = {}, {}
        for i in d["removed"]:
            self.pts.pop(int(i), None)
        for i, p, c, f in zip(d["ids"], d["points"], d["colors"], d["conf"]):
            self.pts[int(i)] = (p, c, f)
        for c in h["cams"]:
            self.cams[int(c[0])] = c[1:]
        if not h["more"]:  # confirmed (or passed over): the provisional version goes
            self.provisional = {f: v for f, v in self.provisional.items() if f > h["tracking"]["newest_frame"]}

    def points(self) -> np.ndarray:
        return np.array([v[0] for v in self.pts.values()]).reshape(-1, 3)
