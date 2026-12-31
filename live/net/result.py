"""L-010: what a client can take home at the end of a session: the whole point map, the refined segments, the numbers. No photos.

Built only when the hello asked for it (``options.result``), in memory only, for ``keep_s`` seconds after the end; nothing of it is
uploaded, and on the disk there is at most the work of the mesh process, deleted before the final message. Files: ``map.ply`` (every point), ``map_shown.ply`` (L-011: the points the
screen shows, ``conf_min`` and ``min_views`` of the preset), ``refined.ply`` (centres and colours of the refined splats; only if there are any), ``numbers.json``, and with ``options.mesh`` those of
``live.mesh_files``. The unit of all positions is the first window's model world, NOT metres."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Optional

import numpy as np

from contracts import conventions as cv

SCHEMA = "live-result/0.1"
TYPES = {"json": "application/json", "png": "image/png"}  # everything else: application/octet-stream


def ply(points: np.ndarray, colors: np.ndarray, extra: dict, note: str) -> bytes:
    """Binary PLY: x y z (float), red green blue (uchar), then ``extra`` = {name: array} as float or int columns."""
    kind = {k: ("<i4", "int") if np.issubdtype(np.asarray(v).dtype, np.integer) else ("<f4", "float") for k, v in extra.items()}
    dt = np.dtype([(k, "<f4") for k in "xyz"] + [(k, "u1") for k in ("red", "green", "blue")] + [(k, kind[k][0]) for k in extra])
    a = np.zeros(len(points), dt)
    for i, k in enumerate("xyz"):
        a[k] = points[:, i]
    for i, k in enumerate(("red", "green", "blue")):
        a[k] = colors[:, i]
    for k, v in extra.items():
        a[k] = v
    head = ["ply", "format binary_little_endian 1.0", f"comment {note}", f"element vertex {len(points)}", *(f"property float {k}" for k in "xyz"),
            *(f"property uchar {k}" for k in ("red", "green", "blue")), *(f"property {kind[k][1]} {k}" for k in extra), "end_header"]
    return ("\n".join(head) + "\n").encode("ascii") + a.tobytes()


def _thin(n: int, most: int) -> slice:
    return slice(None, None, max(1, int(np.ceil(n / max(1, most)))))


def build(st, refined: list, numbers: dict, max_bytes: int, stand_in: bool = False) -> dict:
    """-> {name: bytes}, together at most about ``max_bytes`` (then every k-th point only; said in numbers.json). ``refined`` = [(segment, points, colours)].
    ``stand_in``: the 3D is made up (CPU stand-in); every PLY says so in its header."""
    note, out, thinned = ("PATCHWORK-LIVE STAND-IN: MADE-UP SCENE, NOT the filmed place; " if stand_in else "PATCHWORK-LIVE; ") + "unit = model world of the first window, NOT metres", {}, {}
    room = max_bytes - 2 ** 20  # numbers.json: cameras of 1500 frames are about 0.2 MB
    if refined:
        P, C = np.concatenate([p for _, p, _ in refined]), np.concatenate([c for _, _, c in refined])
        S = np.concatenate([np.full(len(p), k, np.int32) for k, p, _ in refined])
        s = _thin(len(P), room // 3 // 19)
        out["refined.ply"], thinned["refined.ply"] = ply(P[s], C[s], {"segment": S[s]}, note), s.step
        room -= len(out["refined.ply"])
    if st is not None and st.gmap is not None and len(st.gmap):
        mp = st.settings.map
        both = {"map.ply": (st.gmap.export(), ""), "map_shown.ply": (st.gmap.export(mp.conf_min, mp.min_views), f"; only points with confidence >= {mp.conf_min:g} and views >= {mp.min_views}, as on the screen")}
        most = room // 23 // 2 if sum(len(ex["points"]) for ex, _ in both.values()) * 23 > room else room // 23
        for name, (ex, what) in both.items():
            s = _thin(len(ex["points"]), most)
            out[name] = ply(ex["points"][s], ex["colors"][s], {"confidence": ex["conf"][s].astype(np.float32), "views": ex["n_views"][s].astype(np.int32)}, note + what)
            thinned[name] = s.step
    t = {p.frame_id: p.t for p in st.keyframes} if st is not None else {}
    cams = []
    for f in sorted(st.glob_c2w) if st is not None else []:
        p, q = cv.matrix_to_pose(st.glob_c2w[f])
        cams.append([int(f), round(float(t.get(f, 0.0)), 3)] + [round(float(v), 6) for v in (*p, *q)])
    doc = {"schema": SCHEMA, "unit": "positions: model world of the first window, NOT metres", "every_kth_point": thinned, **numbers,
           "cameras": {"columns": ["frame_id", "t_s", "x", "y", "z", "qx", "qy", "qz", "qw"], "convention": cv.CONVENTION_ID, "rows": cams}}
    return {"numbers.json": json.dumps(doc, ensure_ascii=False, indent=1, allow_nan=False).encode("utf-8"), **out}


class Results:
    """The files of the last sessions, in memory, for a limited time."""

    def __init__(self, keep_s: float, keep: int, part_bytes: int):
        self.keep_s, self.keep, self.part_bytes, self._d = keep_s, keep, int(part_bytes), {}

    def purge(self) -> None:
        now = time.monotonic()
        for k in [k for k, (end, _) in self._d.items() if end <= now]:
            del self._d[k]

    def put(self, files: dict) -> dict:
        """-> the description that goes to the client (``final.result``)."""
        self.purge()
        while len(self._d) >= self.keep:
            del self._d[next(iter(self._d))]
        k = secrets.token_urlsafe(12)
        self._d[k] = (time.monotonic() + self.keep_s, files)
        return self.describe(k)

    def describe(self, k: str) -> Optional[dict]:
        self.purge()
        if k not in self._d:
            return None
        end, files = self._d[k]
        return {"id": k, "path": f"/api/results/{k}/", "part_bytes": self.part_bytes, "expires_s": round(end - time.monotonic(), 1), "bytes": sum(map(len, files.values())),
                "files": [{"name": n, "bytes": len(b), "parts": max(1, -(-len(b) // self.part_bytes)), "sha256": hashlib.sha256(b).hexdigest()} for n, b in files.items()]}

    def get(self, k: str, name: str, part: Optional[int]) -> Optional[tuple]:
        """-> (bytes, content type) of a file or of its part ``part`` (from 0); None = not there (any more)."""
        self.purge()
        b = (self._d.get(k) or (0, {}))[1].get(name)
        if b is None:
            return None
        if part is not None:
            if not 0 <= part < max(1, -(-len(b) // self.part_bytes)):
                return None
            b = b[part * self.part_bytes: (part + 1) * self.part_bytes]
        return b, TYPES.get(name.rsplit(".", 1)[-1], "application/octet-stream")
