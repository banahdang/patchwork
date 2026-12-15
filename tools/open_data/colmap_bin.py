"""Minimal COLMAP binary model reader / writer (cameras.bin, images.bin, points3D.bin).

Standard library + numpy only, so the converter runs without pycolmap. Format: COLMAP
``src/colmap/scene/reconstruction_io.cc`` (little endian). The writer exists for the tests
(synthetic DL3DV-shaped scenes); it writes the same layout COLMAP does.

Poses stay in COLMAP form here (world-to-camera, quaternion w x y z). The conversion to the
project convention is done by the caller with ``contracts.conventions.colmap_to_gl_c2w`` only.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# id: (name, number of params)
CAMERA_MODELS = {
    0: ("SIMPLE_PINHOLE", 3),
    1: ("PINHOLE", 4),
    2: ("SIMPLE_RADIAL", 4),
    3: ("RADIAL", 5),
    4: ("OPENCV", 8),
    5: ("OPENCV_FISHEYE", 8),
    6: ("FULL_OPENCV", 12),
    7: ("FOV", 5),
    8: ("SIMPLE_RADIAL_FISHEYE", 4),
    9: ("RADIAL_FISHEYE", 5),
    10: ("THIN_PRISM_FISHEYE", 12),
}
MODEL_IDS = {v[0]: k for k, v in CAMERA_MODELS.items()}


@dataclass
class Camera:
    id: int
    model: str
    width: int
    height: int
    params: np.ndarray

    def pinhole(self) -> dict:
        """fx, fy, cx, cy (COLMAP pixel-corner origin) and the distortion coefficients, if any."""
        p = [float(x) for x in self.params]
        if self.model in ("SIMPLE_PINHOLE", "SIMPLE_RADIAL", "RADIAL", "SIMPLE_RADIAL_FISHEYE", "RADIAL_FISHEYE", "FOV"):
            k = {"fx": p[0], "fy": p[0], "cx": p[1], "cy": p[2]}
            dist = p[3:]
        else:
            k = {"fx": p[0], "fy": p[1], "cx": p[2], "cy": p[3]}
            dist = p[4:]
        k["distortion"] = dist
        return k

    @property
    def has_distortion(self) -> bool:
        return any(abs(d) > 0 for d in self.pinhole()["distortion"])


@dataclass
class Image:
    id: int
    qvec_wxyz: np.ndarray
    tvec: np.ndarray
    camera_id: int
    name: str


def _read(f, fmt: str):
    n = struct.calcsize("<" + fmt)
    return struct.unpack("<" + fmt, f.read(n))


def _read_name(f) -> str:
    out = bytearray()
    while True:
        c = f.read(1)
        if not c:
            raise ValueError("unexpected end of file in image name")
        if c == b"\x00":
            return out.decode("utf-8")
        out += c


def read_cameras_bin(path: Path) -> dict[int, Camera]:
    cams = {}
    with open(path, "rb") as f:
        (n,) = _read(f, "Q")
        for _ in range(n):
            cid, mid, w, h = _read(f, "iiQQ")
            name, npar = CAMERA_MODELS[mid]
            params = np.array(_read(f, "d" * npar))
            cams[cid] = Camera(cid, name, int(w), int(h), params)
    return cams


def read_images_bin(path: Path) -> dict[int, Image]:
    """Poses and names only; the 2D observations are skipped (they are most of the file)."""
    ims = {}
    with open(path, "rb") as f:
        (n,) = _read(f, "Q")
        for _ in range(n):
            iid, qw, qx, qy, qz, tx, ty, tz, cid = _read(f, "idddddddi")
            name = _read_name(f)
            (npts,) = _read(f, "Q")
            f.seek(npts * 24, 1)  # x, y (double), point3D_id (int64)
            ims[iid] = Image(iid, np.array([qw, qx, qy, qz]), np.array([tx, ty, tz]), cid, name)
    return ims


def read_points3d_bin(path: Path, max_points: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(N,3) xyz and (N,3) uint8 rgb. Tracks are skipped."""
    xyz, rgb = [], []
    with open(path, "rb") as f:
        (n,) = _read(f, "Q")
        rec = struct.Struct("<QdddBBBd")
        for _ in range(n):
            _pid, x, y, z, r, g, b, _err = rec.unpack(f.read(rec.size))
            (tl,) = _read(f, "Q")
            f.seek(tl * 8, 1)  # image_id (int32), point2D_idx (int32)
            xyz.append((x, y, z))
            rgb.append((r, g, b))
    xyz = np.asarray(xyz, float).reshape(-1, 3)
    rgb = np.asarray(rgb, np.uint8).reshape(-1, 3)
    if max_points and len(xyz) > max_points:
        keep = np.random.default_rng(0).choice(len(xyz), max_points, replace=False)
        keep.sort()
        xyz, rgb = xyz[keep], rgb[keep]
    return xyz, rgb


# ------------------------------------------------------------------ writer (tests / synthetic scenes)


def write_model(folder: Path, cameras: list[Camera], images: list[Image], xyz: np.ndarray, rgb: np.ndarray) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "cameras.bin", "wb") as f:
        f.write(struct.pack("<Q", len(cameras)))
        for c in cameras:
            f.write(struct.pack("<iiQQ", c.id, MODEL_IDS[c.model], c.width, c.height))
            f.write(struct.pack("<" + "d" * len(c.params), *[float(x) for x in c.params]))
    with open(folder / "images.bin", "wb") as f:
        f.write(struct.pack("<Q", len(images)))
        for im in images:
            f.write(struct.pack("<idddddddi", im.id, *[float(x) for x in im.qvec_wxyz], *[float(x) for x in im.tvec], im.camera_id))
            f.write(im.name.encode("utf-8") + b"\x00")
            f.write(struct.pack("<Q", 1))  # one dummy observation, as real files have some
            f.write(struct.pack("<ddq", 1.0, 1.0, -1))
    with open(folder / "points3D.bin", "wb") as f:
        f.write(struct.pack("<Q", len(xyz)))
        for i, (p, c) in enumerate(zip(xyz, rgb)):
            f.write(struct.pack("<QdddBBBd", i + 1, *[float(v) for v in p], *[int(v) for v in c], 0.5))
            f.write(struct.pack("<Q", 1))
            f.write(struct.pack("<ii", 1, 0))
