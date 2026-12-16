"""Gaussian splat container, 3DGS PLY / SPZ I/O and the point -> Gaussian rule (p0_eval 4.4).

Representation (all in the method's world frame, which is y-up only after alignment):

* ``means`` (N,3); ``log_scales`` (N,3); ``quats_wxyz`` (N,4) - **scalar first**, as in
  the 3DGS PLY (rot_0..3) and gsplat. Poses elsewhere use xyzw (contracts); this field
  name keeps the two from being mixed.
* ``opacity_logit`` (N,); ``sh0`` (N,3) DC coefficients; ``shN`` (N,K,3) optional.

Point -> Gaussian rule (frozen here, T-003; p0_eval 4.4):
  per valid pixel point an isotropic Gaussian, radius = depth / focal (pixel footprint),
  opacity 0.9, colour = pixel colour (SH degree 0); then voxel merge with voxel size
  = 0.5 % of the median camera-to-point distance of that output; merged radius =
  max(mean footprint, 0.5 x voxel).

T-016: in unbounded outdoor scenes (sky / far buildings predicted at large depth) the median
camera-to-point distance is set by the far points, so the single voxel becomes many pixel
footprints wide for the near field: near content is averaged into large blobs (blurred,
swollen, "zoomed-in" looking renders; CPU reproduction in recon/eval/tests/test_t016_render_scale.py).
The frozen rule stays the default ("v1"). ``P2G_RULE_V2`` ("v2-footprint") picks the voxel
per depth band from the pixel footprint instead; it is built next to v1 as a diagnostic
(``gaussians_alt_v2.ply``) so one GPU run shows whether the rule causes low input-view PSNR.
Switching the scored rule needs a protocol change (p0_eval 4.4 says the rule is frozen).
"""

from __future__ import annotations

import gzip
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from contracts import conventions as cv

SH_C0 = 0.28209479177387814
POINT_OPACITY = 0.9
VOXEL_FRACTION = 0.005

POINTS_TO_GAUSSIANS_RULE = {
    "radius": "depth / focal (pixel footprint), isotropic",
    "opacity": POINT_OPACITY,
    "color": "pixel colour, SH degree 0",
    "voxel_size": f"{VOXEL_FRACTION} x median camera-to-point distance of the output",
    "merged_radius": "max(mean footprint, 0.5 x voxel)",
    "confidence": "each model's default confidence threshold / mask",
    "version": "v1 (T-003 frozen)",
}
VOXEL_FOOTPRINTS_V2 = 2.5  # v2 voxel side in pixel footprints (= v1 at the median depth for f ~ 500 px)
POINTS_TO_GAUSSIANS_RULE_V2 = {
    **{k: v for k, v in POINTS_TO_GAUSSIANS_RULE.items() if k not in ("voxel_size", "version")},
    "voxel_size": f"per depth band (footprint octave): {VOXEL_FOOTPRINTS_V2} x the band's geometric-mean footprint",
    "version": "v2-footprint (T-016 diagnostic, not scored)",
}
P2G_RULES = ("v1", "v2")


def logit(p):
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.asarray(x, float)))


@dataclass
class Gaussians:
    means: np.ndarray
    log_scales: np.ndarray
    quats_wxyz: np.ndarray
    opacity_logit: np.ndarray
    sh0: np.ndarray
    shN: Optional[np.ndarray] = None

    def __len__(self) -> int:
        return int(self.means.shape[0])

    @property
    def rgb(self) -> np.ndarray:
        return np.clip(0.5 + SH_C0 * self.sh0, 0.0, 1.0)

    @property
    def opacity(self) -> np.ndarray:
        return sigmoid(self.opacity_logit)

    def subset(self, m) -> "Gaussians":
        return Gaussians(self.means[m], self.log_scales[m], self.quats_wxyz[m], self.opacity_logit[m], self.sh0[m],
                         None if self.shN is None else self.shN[m])

    def transformed(self, s: float, R: np.ndarray, t: np.ndarray) -> "Gaussians":
        """Apply x -> s R x + t (means, scales, rotations; SH rest is dropped if R is not identity)."""
        from scipy.spatial.transform import Rotation

        q = self.quats_wxyz
        rot = Rotation.from_quat(np.c_[q[:, 1:], q[:, :1]])  # scipy wants xyzw
        new = (Rotation.from_matrix(R) * rot).as_quat()
        shN = self.shN if np.allclose(R, np.eye(3)) else None
        return Gaussians((s * (R @ self.means.T)).T + t, self.log_scales + np.log(s), np.c_[new[:, 3:], new[:, :3]],
                         self.opacity_logit.copy(), self.sh0.copy(), shN)


def from_points(points: np.ndarray, colors: np.ndarray, radius: np.ndarray, opacity: float = POINT_OPACITY) -> Gaussians:
    n = len(points)
    return Gaussians(
        means=np.asarray(points, np.float64),
        log_scales=np.repeat(np.log(np.maximum(np.asarray(radius, float), 1e-8))[:, None], 3, axis=1),
        quats_wxyz=np.tile([1.0, 0, 0, 0], (n, 1)),
        opacity_logit=np.full(n, float(logit(opacity))),
        sh0=(np.clip(np.asarray(colors, float), 0, 1) - 0.5) / SH_C0,
    )


def voxel_merge(points, colors, radius, voxel: float):
    """Average points / colours / footprints per voxel (deterministic order)."""
    key = np.floor(np.asarray(points) / voxel).astype(np.int64)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    m = len(cnt)

    def avg(a):
        a = np.asarray(a, float)
        out = np.zeros((m,) + a.shape[1:])
        np.add.at(out, inv, a)
        return out / cnt.reshape((-1,) + (1,) * (a.ndim - 1))

    return avg(points), avg(colors), np.maximum(avg(radius), 0.5 * voxel)


def voxel_merge_banded(points, colors, radius, voxel_footprints: Optional[float] = None):
    """v2: points are grouped by footprint octave (band l: radius in [r0 2^l, r0 2^(l+1))), each band merged on its own
    grid with voxel = voxel_footprints x r0 2^(l+0.5). Returns points, colours, radii (max(mean footprint, 0.5 voxel)), info."""
    voxel_footprints = VOXEL_FOOTPRINTS_V2 if voxel_footprints is None else voxel_footprints
    points = np.asarray(points, float)
    radius = np.maximum(np.asarray(radius, float), 1e-12)
    r0 = float(radius.min())
    band = np.floor(np.log2(radius / r0)).astype(np.int64)
    vox = voxel_footprints * r0 * 2.0 ** (band + 0.5)
    key = np.c_[band, np.floor(points / vox[:, None]).astype(np.int64)]
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    m = len(cnt)

    def avg(a):
        a = np.asarray(a, float)
        out = np.zeros((m,) + a.shape[1:])
        np.add.at(out, inv, a)
        return out / cnt.reshape((-1,) + (1,) * (a.ndim - 1))

    vg = np.zeros(m)
    vg[inv] = vox
    info = {"voxel_footprints": float(voxel_footprints), "voxel_min": float(vox.min()), "voxel_max": float(vox.max()), "n_bands": int(band.max() - band.min() + 1)}
    return avg(points), avg(colors), np.maximum(avg(radius), 0.5 * vg), info


def footprint_inflation(radius: np.ndarray, voxel: float) -> dict:
    """How many pixel footprints the v1 merged radius (0.5 x voxel) spans: >> 1 means blobs much larger than a pixel."""
    ratio = 0.5 * voxel / np.maximum(np.asarray(radius, float), 1e-12)
    q = np.percentile(ratio, [10, 50, 90])
    return {"p10": float(q[0]), "p50": float(q[1]), "p90": float(q[2]), "frac_over_3": float(np.mean(ratio > 3.0)),
            "note": "0.5 x voxel / pixel footprint per input point (v1 rule); 1 = one pixel"}


def points_to_gaussians(points: np.ndarray, colors: np.ndarray, depth: np.ndarray, focal: np.ndarray,
                        cam_dist: np.ndarray, voxel_fraction: float = VOXEL_FRACTION, rule: str = "v1") -> tuple[Gaussians, dict]:
    """Apply the frozen rule (``rule="v1"``) or the T-016 diagnostic rule (``"v2"``) to already confidence-filtered
    points (N,3) with colours (N,3) in [0,1]."""
    if rule not in P2G_RULES:
        raise ValueError(f"unknown point -> Gaussian rule {rule!r} (one of {P2G_RULES})")
    points = np.asarray(points, float)
    if len(points) == 0:
        return from_points(np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0)), {"voxel": None, "n_points": 0, "rule": rule}
    radius = np.asarray(depth, float) / np.asarray(focal, float)
    med = float(np.median(cam_dist))
    if rule == "v2":
        p, c, r, vinfo = voxel_merge_banded(points, colors, radius)
        return from_points(p, c, r), {"rule": "v2", **vinfo, "median_cam_dist": med, "n_points": int(len(points)), "n_gaussians": int(len(p))}
    voxel = voxel_fraction * med
    p, c, r = voxel_merge(points, colors, radius, voxel)
    return from_points(p, c, r), {"rule": "v1", "voxel": voxel, "median_cam_dist": med, "n_points": int(len(points)),
                                  "n_gaussians": int(len(p)), "footprint_inflation": footprint_inflation(radius, voxel)}


# --------------------------------------------------------------------------- camera helpers


def scale_intrinsics(k: dict, sx: float, sy: float) -> dict:
    """Intrinsics for an image resized by (sx, sy), continuous pixel coordinates (corner origin)."""
    return {"fx": k["fx"] * sx, "fy": k["fy"] * sy, "cx": k["cx"] * sx, "cy": k["cy"] * sy}


def crop_intrinsics(k: dict, x0: float, y0: float) -> dict:
    return {"fx": k["fx"], "fy": k["fy"], "cx": k["cx"] - x0, "cy": k["cy"] - y0}


def rotate_intrinsics_90(k: dict, width: int, height: int) -> dict:
    """Intrinsics after rotating the image 90 deg clockwise (new size height x width)."""
    return {"fx": k["fy"], "fy": k["fx"], "cx": height - k["cy"], "cy": k["cx"]}


def K_matrix(k: dict) -> np.ndarray:
    return cv.cv_intrinsics_matrix(k["fx"], k["fy"], k["cx"], k["cy"])


def backproject_depth(depth: np.ndarray, c2w: np.ndarray, fx: float, fy: float, cx: float, cy: float) -> np.ndarray:
    """z-depth map (H,W) -> world points (H,W,3) using a canonical (GL) camera-to-world pose.

    Pixel centres at (u + 0.5, v + 0.5) in continuous coordinates. The OpenCV camera ray is
    built here and moved to the canonical camera with contracts.conventions.
    """
    H, W = depth.shape
    u, v = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    x = (u - cx) / fx * depth
    y = (v - cy) / fy * depth
    p_cv = np.stack([x, y, depth], -1).reshape(-1, 3)
    T_cv = cv.gl_c2w_to_cv_c2w(np.asarray(c2w, float))  # same camera, OpenCV axes
    pw = (T_cv[:3, :3] @ p_cv.T).T + T_cv[:3, 3]
    return pw.reshape(H, W, 3)


def world_to_camera_cv(c2w_gl: np.ndarray, points: np.ndarray) -> np.ndarray:
    """World points -> OpenCV camera coordinates (x right, y down, z forward)."""
    T = np.linalg.inv(cv.gl_c2w_to_cv_c2w(np.asarray(c2w_gl, float)))
    return (T[:3, :3] @ np.asarray(points, float).T).T + T[:3, 3]


# --------------------------------------------------------------------------- PLY (3DGS layout)


def write_ply(path, g: Gaussians) -> Path:
    path = Path(path)
    n = len(g)
    k = 0 if g.shN is None else g.shN.shape[1]
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2"]
    names += [f"f_rest_{i}" for i in range(3 * k)]
    names += ["opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    cols = [g.means, np.zeros((n, 3)), g.sh0]
    if k:
        cols.append(np.transpose(g.shN, (0, 2, 1)).reshape(n, 3 * k))  # 3DGS stores channel-major rest
    cols += [g.opacity_logit[:, None], g.log_scales, g.quats_wxyz]
    data = np.hstack(cols).astype("<f4")
    header = "ply\nformat binary_little_endian 1.0\n" + f"element vertex {n}\n" + "".join(f"property float {nm}\n" for nm in names) + "end_header\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(header.encode("ascii"))
        f.write(data.tobytes())
    return path


def read_ply(path) -> Gaussians:
    """Read a binary little-endian 3DGS PLY with float properties (as written by 3DGS, gsplat, AnySplat, DA3)."""
    raw = Path(path).read_bytes()
    end = raw.index(b"end_header\n") + len(b"end_header\n")
    header = raw[:end].decode("ascii").splitlines()
    if "format binary_little_endian 1.0" not in header:
        raise ValueError(f"{path}: only binary_little_endian PLY is supported")
    n, props, types = 0, [], []
    tmap = {"float": "<f4", "float32": "<f4", "double": "<f8", "uchar": "u1", "uint8": "u1", "int": "<i4", "uint": "<u4", "short": "<i2", "ushort": "<u2"}
    in_vertex = False
    for line in header:
        p = line.split()
        if p[:2] == ["element", "vertex"]:
            n, in_vertex = int(p[2]), True
        elif p and p[0] == "element":
            in_vertex = False
        elif p and p[0] == "property" and in_vertex:
            types.append(tmap[p[1]])
            props.append(p[2])
    arr = np.frombuffer(raw, dtype=np.dtype(list(zip(props, types))), count=n, offset=end)

    def get(*names):
        return np.stack([arr[nm].astype(np.float64) for nm in names], 1)

    if "f_dc_0" in props:
        sh0 = get("f_dc_0", "f_dc_1", "f_dc_2")
    elif "red" in props:
        sh0 = (get("red", "green", "blue") / 255.0 - 0.5) / SH_C0
    else:
        sh0 = np.zeros((n, 3))
    rest = sorted([p for p in props if p.startswith("f_rest_")], key=lambda s: int(s.split("_")[-1]))
    shN = None
    if rest:
        k = len(rest) // 3
        shN = np.transpose(get(*rest).reshape(n, 3, k), (0, 2, 1))
    op = arr["opacity"].astype(np.float64) if "opacity" in props else np.full(n, logit(POINT_OPACITY))
    ls = get("scale_0", "scale_1", "scale_2") if "scale_0" in props else np.full((n, 3), np.log(0.01))
    q = get("rot_0", "rot_1", "rot_2", "rot_3") if "rot_0" in props else np.tile([1.0, 0, 0, 0], (n, 1))
    q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
    return Gaussians(get("x", "y", "z"), ls, q, op, sh0, shN)


# --------------------------------------------------------------------------- SPZ


def spz_available() -> bool:
    try:
        import spz  # noqa: F401
    except Exception:
        return False
    return True


def write_spz(path, g: Gaussians) -> dict:
    """Write SPZ with the official ``spz`` bindings (nianticlabs/spz, MIT, version pinned on the server).

    Coordinates are passed through unchanged (``from_coord`` = RUB, the session y-up camera-style
    frame), so a viewer that expects RUB (three.js / Spark) shows the scene upright once the
    Gaussians are in the y-up session frame. Returns {"writer", "version", "mib"}.
    """
    import spz

    cloud = spz.GaussianCloud()
    cloud.sh_degree = 0
    cloud.positions = g.means.astype(np.float32).reshape(-1)
    cloud.scales = g.log_scales.astype(np.float32).reshape(-1)
    q = g.quats_wxyz
    cloud.rotations = np.c_[q[:, 1:], q[:, :1]].astype(np.float32).reshape(-1)  # spz wants x, y, z, w
    cloud.alphas = g.opacity_logit.astype(np.float32)
    cloud.colors = g.sh0.astype(np.float32).reshape(-1)
    opts = spz.PackOptions()
    opts.from_coord = spz.CoordinateSystem.RUB
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    spz.save_spz(cloud, opts, str(path))
    return {"writer": "spz (nianticlabs)", "version": getattr(spz, "__version__", "unknown"), "mib": Path(path).stat().st_size / (1 << 20)}


def write_spz_v2_fallback(path, g: Gaussians, fractional_bits: int = 12) -> dict:
    """Minimal SPZ v2 writer (gzip; header + 24-bit positions, alpha, colour, scale, xyz rotation).

    Used only where the official bindings are not installed (CPU workspace, report demo).
    Result JSON records ``writer`` so sizes from this path are never mixed with the
    official writer's sizes in an analysis.
    """
    n = len(g)
    buf = io.BytesIO()
    buf.write(np.array([0x5053474E, 2, n], "<u4").tobytes())
    buf.write(np.array([0, fractional_bits, 0, 0], "u1").tobytes())  # sh degree, fractional bits, flags, reserved
    pos = np.round(g.means * (1 << fractional_bits)).astype(np.int64)
    if np.abs(pos).max(initial=0) >= (1 << 23):
        raise ValueError("positions exceed the 24-bit SPZ range for this fractional_bits")
    pos &= 0xFFFFFF
    b = np.stack([pos & 0xFF, (pos >> 8) & 0xFF, (pos >> 16) & 0xFF], -1).astype("u1")
    buf.write(b.reshape(-1).tobytes())
    buf.write(np.clip(np.round(sigmoid(g.opacity_logit) * 255), 0, 255).astype("u1").tobytes())
    buf.write(np.clip(np.round((g.sh0 * 0.15 + 0.5) * 255), 0, 255).astype("u1").reshape(-1).tobytes())
    buf.write(np.clip(np.round((g.log_scales + 10.0) * 16.0), 0, 255).astype("u1").reshape(-1).tobytes())
    q = g.quats_wxyz / np.linalg.norm(g.quats_wxyz, axis=1, keepdims=True)
    q = np.where(q[:, :1] < 0, -q, q)
    buf.write(np.clip(np.round(q[:, 1:] * 127.5 + 127.5), 0, 255).astype("u1").reshape(-1).tobytes())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
        f.write(buf.getvalue())
    return {"writer": "recon.eval fallback SPZ v2 (not for size statistics)", "version": "2", "mib": Path(path).stat().st_size / (1 << 20)}


def save_spz(path, g: Gaussians) -> dict:
    if spz_available():
        return write_spz(path, g)
    return write_spz_v2_fallback(path, g)
