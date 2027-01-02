"""L-012: what a mesh is made of, in one file, so that it can be made again later with other settings (``live.remake``): depth maps, confidence, both sets of poses, cameras, and small photos for
the texture. ``material.pwm`` is an ordinary zip (entries not compressed a second time):

* ``manifest.json``: ``schema`` ("live-material/1.0"), ``map`` (unit, ``metres_per_unit`` or null, whether it is an estimate), ``depth`` (``z0``, ``step``: z = z0 exp((v - 1) step), v = 0 is none),
  ``frames`` (columns and rows: id, camera of the raster, camera of the photo, final pose, live pose; poses are canonical ``patchwork-gl-c2w-v1``, position + quaternion xyzw), ``photo`` size,
  ``final`` (what ``live.final`` said), ``stand_in``.
* ``d/<k>.png``: 16-bit depth, ``c/<k>.png``: 8-bit confidence at half the size (16 steps), ``p/<k>.jpg``: the photo, written anew (no EXIF, so no place and no time in it). k = row in ``frames``.

**It shows the place**: it holds photos. The server keeps it in memory for the client only and never uploads it (``tools/open_data`` refuses it by name and by content).
A newer 1.x may add entries and keys; 2.x may not be read."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Optional

import numpy as np

from contracts import conventions as cv
from live import clean as cl

SCHEMA = "live-material/1.0"
NAME = "material.pwm"
MAX_BYTES = 48 * 2 ** 20
MAX_FRAMES = 200
PHOTO_SIDE, PHOTO_QUALITY = 1280, 88
STEP = 5e-4  # of the logarithm of the depth: 0.05 %, a tenth of the model's own noise
COLUMNS = ["frame_id", "rfx", "rfy", "rcx", "rcy", "fx", "fy", "cx", "cy", *(f"{k}{a}" for k in ("", "live_") for a in ("x", "y", "z", "qx", "qy", "qz", "qw"))]


class MaterialError(ValueError):
    """Not a material file this code can read; the text goes to the client."""


def _png(a: np.ndarray) -> bytes:
    from PIL import Image

    b = io.BytesIO()
    Image.fromarray(a).save(b, "PNG", compress_level=6)
    return b.getvalue()


def _pose(T: np.ndarray) -> list:
    p, q = cv.matrix_to_pose(T)
    return [round(float(v), 7) for v in (*p, *q)]


def pick(d: dict, most: int = MAX_FRAMES) -> dict:
    """At most ``most`` frames, evenly over the session."""
    n = len(d["ids"])
    if n <= most:
        return d
    k = np.unique(np.linspace(0, n - 1, most).round().astype(int))
    return {a: (v[k] if isinstance(v, np.ndarray) and v.ndim and len(v) == n else v) for a, v in d.items()}


def write(d: dict, photos: dict, intrinsics: dict, final: Optional[dict] = None, stand_in: bool = False, max_bytes: int = MAX_BYTES, side: int = PHOTO_SIDE, quality: int = PHOTO_QUALITY) -> tuple:
    """``d``: a set (``live.clean``) before cleaning. ``photos``: {frame: path or PIL picture}, ``intrinsics``: {frame: fx, fy, cx, cy in pixels of that picture} -> (bytes, info).
    Over ``max_bytes`` the photos get smaller first, then there are fewer frames."""
    from PIL import Image

    d = pick(d)
    while True:
        n = len(d["ids"])
        z0 = float(d["z"][d["z"] > 0].min())
        files, rows, size = {}, [], None
        for i in range(n):
            z = d["z"][i]
            q = np.zeros(z.shape, np.uint16)
            k = z > 0
            q[k] = np.minimum(np.rint(np.log(z[k] / z0) / STEP) + 1, 65535)
            files[f"d/{i:04d}.png"] = _png(q)
            files[f"c/{i:04d}.png"] = _png((d["conf"][i][::2, ::2] // 16 * 17).astype(np.uint8))
        depth_bytes = sum(len(b) for a, b in files.items() if a[0] == "d")
        conf_bytes = sum(len(b) for a, b in files.items() if a[0] == "c")
        for i, f in enumerate(d["ids"]):
            src = photos[int(f)]
            im = src if hasattr(src, "convert") else Image.open(src)
            W, H = im.size
            s = min(1.0, side / max(W, H))
            size = max(1, round(W * s)), max(1, round(H * s))
            b = io.BytesIO()
            im = im.convert("RGB")
            (im if s == 1.0 else im.resize(size, Image.LANCZOS)).save(b, "JPEG", quality=quality, subsampling=1)
            files[f"p/{i:04d}.jpg"] = b.getvalue()
            k = intrinsics[int(f)]
            live = d["c2w_live"][i] if d.get("c2w_live") is not None else d["c2w"][i]
            rows.append([int(f), *(round(float(v), 5) for v in d["cam"][i]), *(round(float(v), 4) for v in (k["fx"] * size[0] / W, k["fy"] * size[1] / H, k["cx"] * size[0] / W, k["cy"] * size[1] / H)),
                         *_pose(d["c2w"][i]), *_pose(live)])
        photo_bytes = sum(len(b) for a, b in files.items() if a[0] == "p")
        m = d.get("metres_per_unit")
        man = {"schema": SCHEMA, "map": {"unit": "the live map's own world", "metres_per_unit": m, "metres": "estimated by the model, not measured" if m else "not known"},
               "raster": list(d["z"].shape[1:]), "depth": {"z0": z0, "step": STEP, "none": 0, "formula": "z = z0 * exp((v - 1) * step)"}, "confidence": {"every": 2, "meaning": "share of the frame's pixels that are less sure, x 255"},
               "photo": {"size": list(size), "exif": "none", "long_side": side, "quality": quality}, "convention": cv.CONVENTION_ID, "frames": {"columns": COLUMNS, "rows": rows}, "final": final, "stand_in": bool(stand_in),
               "contains": "photos of the place: treat this file like photos"}
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_STORED) as z:
            for name, data in {"manifest.json": json.dumps(man, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), **files}.items():
                z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
        out = b.getvalue()
        info = {"bytes": len(out), "n_frames": n, "raster": man["raster"], "photo": man["photo"], "parts": {"depth": depth_bytes, "confidence": conf_bytes, "photos": photo_bytes}}
        if len(out) <= max_bytes:
            return out, info
        if quality > 75:
            quality = 75
        elif side > 640:
            side = 640
        elif n > 40:
            d = pick(d, max(40, int(0.9 * n * max_bytes / len(out))))
        else:
            raise MaterialError(f"larger than {max_bytes / 2 ** 20:.0f} MiB")


def read(data, max_bytes: int = 2 * MAX_BYTES) -> dict:
    """``data``: bytes or a path -> {"set": as ``live.clean`` with ``c2w_live`` and ``metres_per_unit``, "photos": [PIL picture], "K": (n, 4) for them, "manifest"}. The file may come from anywhere: every size is checked
    before anything is unpacked."""
    from PIL import Image

    try:
        z = zipfile.ZipFile(io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data)
        infos = {i.filename: i for i in z.infolist()}
        if len(infos) > 3 * MAX_FRAMES + 16 or sum(i.file_size for i in infos.values()) > max_bytes or any(i.flag_bits & 1 for i in infos.values()):
            raise MaterialError("too large, or not written by this program")
        if "manifest.json" not in infos or infos["manifest.json"].file_size > 4 * 2 ** 20:
            raise MaterialError("not a material file")
        man = json.loads(z.read("manifest.json"))
        if not isinstance(man, dict) or not str(man.get("schema", "")).startswith("live-material/1."):
            raise MaterialError("not a material file, or from a newer version")
        rows, cols = man["frames"]["rows"], man["frames"]["columns"]
        n = len(rows)
        h, w = (int(x) for x in man["raster"])
        pw, ph = (int(x) for x in man["photo"]["size"])
        if not (2 <= n <= MAX_FRAMES and 8 <= h <= 1100 and 8 <= w <= 1100 and h * w <= 420_000 and 16 <= pw <= 4096 and 16 <= ph <= 4096):
            raise MaterialError("sizes outside the limits")
        R = np.array([[float(r[cols.index(c)]) for c in COLUMNS] for r in rows])
        if not np.isfinite(R).all() or (R[:, [1, 2, 5, 6]] <= 0).any() or np.abs(R).max() > 1e7 or len(np.unique(R[:, 0])) != n:
            raise MaterialError("numbers that no camera has")
        z0, step = float(man["depth"]["z0"]), float(man["depth"]["step"])
        if not (0 < z0 < 1e6 and 0 < step < 0.01):
            raise MaterialError("numbers that no depth has")

        def picture(name, size, modes):
            with Image.open(io.BytesIO(z.read(name))) as im:
                if im.size != size or im.mode not in modes or im.format not in ("PNG", "JPEG"):
                    raise MaterialError(f"{name}: not as the manifest says")
                im.load()
                return im.convert("RGB") if im.format == "JPEG" else np.asarray(im)

        Z, C, photos = np.zeros((n, h, w), np.float32), np.zeros((n, h, w), np.uint8), []
        for i in range(n):
            v = picture(f"d/{i:04d}.png", (w, h), ("I;16", "I")).astype(np.float64)
            Z[i] = np.where(v > 0, z0 * np.exp((v - 1) * step), 0)
            C[i] = picture(f"c/{i:04d}.png", ((w + 1) // 2, (h + 1) // 2), ("L",)).repeat(2, 0).repeat(2, 1)[:h, :w]
            photos.append(picture(f"p/{i:04d}.jpg", (pw, ph), ("RGB",)))
        mat = lambda r: np.stack([cv.pose_to_matrix(x[:3], x[3:] / np.linalg.norm(x[3:])) for x in r])  # noqa: E731
        m = (man.get("map") or {}).get("metres_per_unit")
        if m is not None and not (isinstance(m, (int, float)) and 1e-4 < m < 1e4):
            raise MaterialError("metres_per_unit: not a scale")
        return {"set": {"ids": R[:, 0].astype(int), "z": Z, "conf": C, "cam": R[:, 1:5], "c2w": mat(R[:, 9:16]), "c2w_live": mat(R[:, 16:23]), "metres_per_unit": m}, "photos": photos, "K": R[:, 5:9], "manifest": man}
    except MaterialError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, OSError, zipfile.BadZipFile, Image.DecompressionBombError, NotImplementedError, RuntimeError, OverflowError) as exc:
        raise MaterialError(f"not a material file ({type(exc).__name__})") from None
