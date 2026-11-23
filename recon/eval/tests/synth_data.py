"""Synthetic fixtures of qa/metric_validation_plan.md section 3 (seed 20261121)."""

from __future__ import annotations

import numpy as np
from scipy.spatial.transform import Rotation

SEED = 20261121


def rng(seed: int = SEED) -> np.random.Generator:
    return np.random.default_rng(seed)


def img1() -> np.ndarray:
    return np.full((512, 512, 3), 0.5)


def img2(r=None) -> np.ndarray:
    return (r or rng()).uniform(0.2, 0.8, (512, 512, 3))


def img3(r=None) -> np.ndarray:
    return (r or rng()).uniform(0.25, 0.75, (512, 512))


def figure8(n: int = 900, hz: float = 30.0, tilt: bool = True):
    """TRJ-1 (tilt=True) / TRJ-0 (yaw only). Returns t, (N,4,4) camera-to-world poses (y-up, camera -z forward)."""
    t = np.arange(n) / hz
    w = 2 * np.pi / 30.0
    p = np.stack([2 * np.sin(w * t), 1.4 + 0.05 * np.sin(3 * w * t), 1.5 * np.sin(2 * w * t)], 1)
    v = np.gradient(p, t, axis=0)
    f = v.copy()
    f[:, 1] = 0
    f /= np.linalg.norm(f, axis=1, keepdims=True)
    up = np.array([0, 1, 0.0])
    r = np.cross(f, up)
    r /= np.linalg.norm(r, axis=1, keepdims=True)
    u = np.cross(r, f)
    R = np.stack([r, u, -f], axis=2)
    if tilt:
        pitch = 15 * np.sin(5 * w * t)
        roll = 5 * np.sin(7 * w * t)
        R = np.einsum("nij,njk->nik", R, Rotation.from_euler("xz", np.stack([pitch, roll], 1), degrees=True).as_matrix())
    T = np.tile(np.eye(4), (n, 1, 1))
    T[:, :3, :3] = R
    T[:, :3, 3] = p
    return t, T, v


def grid_plane(h: float, half: float = 10.0, z: float = 0.0) -> np.ndarray:
    g = np.arange(-half, half + 1e-9, h)
    X, Y = np.meshgrid(g, g)
    return np.stack([X.ravel(), Y.ravel(), np.full(X.size, z)], 1)


def rand_plane(n: int, half: float = 9.0, z: float = 0.0, r=None) -> np.ndarray:
    r = r or rng()
    return np.stack([r.uniform(-half, half, n), r.uniform(-half, half, n), np.full(n, z)], 1)


def box_scene(n_per_m2: float = 20.0, r=None, ground_half: float = 15.0) -> np.ndarray:
    """PC-4: ground (z=0) + 10 x 8 x 6 m box (4 walls + roof), uniform surface samples."""
    r = r or rng()

    def rect(o, a, b, la, lb):
        n = int(n_per_m2 * la * lb)
        s = r.uniform(0, 1, (n, 2))
        return o + s[:, :1] * a * la + s[:, 1:] * b * lb

    ex, ey, ez = np.eye(3)
    gx = gy = 2 * ground_half
    pts = [rect(np.array([-ground_half, -ground_half, 0.0]), ex, ey, gx, gy)]
    x0, y0 = 2.0, 1.0
    L, W, H = 10.0, 8.0, 6.0
    pts += [
        rect(np.array([x0, y0, 0]), ex, ez, L, H),
        rect(np.array([x0, y0 + W, 0]), ex, ez, L, H),
        rect(np.array([x0, y0, 0]), ey, ez, W, H),
        rect(np.array([x0 + L, y0, 0]), ey, ez, W, H),
        rect(np.array([x0, y0, H]), ex, ey, L, W),
    ]
    P = np.concatenate(pts)
    # keep ground points outside the box footprint
    inside = (P[:, 2] == 0) & (P[:, 0] > x0) & (P[:, 0] < x0 + L) & (P[:, 1] > y0) & (P[:, 1] < y0 + W)
    return P[~inside]


def walls_scene(kind: str, r=None, n_per_m2: float = 10.0) -> np.ndarray:
    """Observability scenes: 'plane', 'plane+wall', 'plane+2orth', 'plane+2par+cross'."""
    r = r or rng()

    def rect(o, a, b, la, lb):
        n = int(n_per_m2 * la * lb)
        s = r.uniform(0, 1, (n, 2))
        return o + s[:, :1] * a * la + s[:, 1:] * b * lb

    ex, ey, ez = np.eye(3)
    P = [rect(np.array([-15.0, -15.0, 0]), ex, ey, 30, 30)]
    if kind in ("plane+wall", "plane+2orth"):
        P.append(rect(np.array([-15.0, 10.0, 0]), ex, ez, 30, 6))
    if kind == "plane+2orth":
        P.append(rect(np.array([10.0, -15.0, 0]), ey, ez, 25, 6))
    if kind == "plane+2par+cross":
        P.append(rect(np.array([-15.0, 10.0, 0]), ex, ez, 30, 6))
        P.append(rect(np.array([-15.0, -10.0, 0]), ex, ez, 30, 6))
        P.append(rect(np.array([5.0, -10.0, 0]), ey, ez, 20, 6))
    return np.concatenate(P)
