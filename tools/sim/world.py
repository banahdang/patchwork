"""Procedural places for the P0 rehearsal (T-011): scene types S1-S11 as textured rectangles.

Everything is synthetic. Coordinates are local ENU metres (x east, y north, z up) around a
place origin; the origin carries a real-looking WGS84 position near Malmo / Lund.
The renderer is a vectorised ray-rectangle tracer (canonical GL camera: -Z forward, +Y up),
re-using the value-noise texture of ``recon/tests/synth.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from recon.tests.synth import _texture  # same blocky multi-scale value noise as the converter tests

OUTDOOR = {f"S{i}" for i in range(1, 9)}
SCENE_NAMES = {
    "S1": "좁은 골목", "S2": "광장", "S3": "건물 정면", "S4": "차량 있는 큰길", "S5": "질감 없는 공터",
    "S6": "식생", "S7": "야간(저조도)", "S8": "유리·반사", "S9": "작은 방", "S10": "넓은 실내", "S11": "복도·계단",
}


@dataclass
class Rect:
    o: np.ndarray  # corner
    a: np.ndarray  # unit axis 1
    b: np.ndarray  # unit axis 2
    la: float
    lb: float
    seed: int
    tint: tuple = (1.0, 1.0, 1.0)
    amp: float = 1.0  # texture contrast (S5: ~0.03)
    kind: str = "tex"  # tex | glass | foliage
    cls: int = 6  # LAS class: 2 ground, 6 building, 5 vegetation, 0 = not in airborne LiDAR (indoor, cars)
    lidar_density: float = 0.0  # points / m2 in the synthetic airborne LiDAR

    @property
    def n(self) -> np.ndarray:
        v = np.cross(self.a, self.b)
        return v / np.linalg.norm(v)


@dataclass
class Place:
    key: str  # slug used as memo area=
    scene: str
    lat: float
    lon: float
    rects: list
    subject: np.ndarray  # what an intentional scan (M1) looks at
    path: np.ndarray  # (2, 3) walking line for M3 (start, end), z = camera height
    people: list = field(default_factory=list)  # world anchor points of 'faces'
    plates: list = field(default_factory=list)  # world anchor points of 'licence plates'
    indoor: bool = False
    night: bool = False
    area_note: str = ""

    @property
    def outdoor(self) -> bool:
        return not self.indoor


E, N, U = np.eye(3)


def _box(rects, x0, y0, lx, ly, hz, seed, tint=(0.95, 0.8, 0.7), fac_dens=0.3, roof=True):
    """Building block: four walls + roof (outward walls textured)."""
    rects.append(Rect(np.array([x0, y0, 0.0]), E, U, lx, hz, seed, tint, cls=6, lidar_density=fac_dens))
    rects.append(Rect(np.array([x0, y0 + ly, 0.0]), E, U, lx, hz, seed + 1, tint, cls=6, lidar_density=fac_dens))
    rects.append(Rect(np.array([x0, y0, 0.0]), N, U, ly, hz, seed + 2, tint, cls=6, lidar_density=fac_dens))
    rects.append(Rect(np.array([x0 + lx, y0, 0.0]), N, U, ly, hz, seed + 3, tint, cls=6, lidar_density=fac_dens))
    if roof:
        rects.append(Rect(np.array([x0, y0, hz]), E, N, lx, ly, seed + 4, (0.6, 0.5, 0.5), cls=6, lidar_density=2.0))


def _ground(rects, half=40.0, seed=3, amp=1.0, tint=(0.8, 0.8, 0.78)):
    rects.append(Rect(np.array([-half, -half, 0.0]), E, N, 2 * half, 2 * half, seed, tint, amp=amp, cls=2, lidar_density=2.0))


def _room(rects, lx, ly, hz, seed, amp=1.0):
    """Indoor box seen from inside (not in airborne LiDAR)."""
    rects.append(Rect(np.array([0.0, 0.0, 0.0]), E, N, lx, ly, seed, (0.75, 0.7, 0.6), amp=amp, cls=0))  # floor
    rects.append(Rect(np.array([0.0, 0.0, hz]), E, N, lx, ly, seed + 1, (0.95, 0.95, 0.95), amp=0.3 * amp, cls=0))  # ceiling
    rects.append(Rect(np.array([0.0, 0.0, 0.0]), E, U, lx, hz, seed + 2, (0.9, 0.85, 0.75), amp=amp, cls=0))
    rects.append(Rect(np.array([0.0, ly, 0.0]), E, U, lx, hz, seed + 3, (0.8, 0.85, 0.9), amp=amp, cls=0))
    rects.append(Rect(np.array([0.0, 0.0, 0.0]), N, U, ly, hz, seed + 4, (0.85, 0.9, 0.8), amp=amp, cls=0))
    rects.append(Rect(np.array([lx, 0.0, 0.0]), N, U, ly, hz, seed + 5, (0.9, 0.8, 0.85), amp=amp, cls=0))


CAM_H = 1.45


def build_place(key: str, scene: str, lat: float, lon: float, seed: int) -> Place:
    """Scene recipes S1-S11 (sizes in metres)."""
    R: list[Rect] = []
    people, plates = [], []
    indoor = scene in ("S9", "S10", "S11")
    s = seed * 37
    if scene == "S1":  # narrow alley: two long walls 3.5 m apart
        _ground(R, 40, s)
        _box(R, -15, 1.75, 30, 6, 8, s + 10)
        _box(R, -15, -7.75, 30, 6, 7, s + 20, tint=(0.8, 0.85, 0.95))
        subject, path = np.array([0, 1.75, 2.0]), np.array([[-10, 0, CAM_H], [10, 0, CAM_H]])
        people = [np.array([4.0, 0.8, 1.6])]
    elif scene == "S2":  # plaza: buildings around a 30 m square, fountain block in the middle
        _ground(R, 45, s)
        for i, (x0, y0, lx, ly) in enumerate([(-18, 15, 36, 8), (-18, -23, 36, 8), (-26, -15, 8, 30), (18, -15, 8, 30)]):
            _box(R, x0, y0, lx, ly, 10 + 2 * (i % 2), s + 10 * (i + 1))
        _box(R, -1.5, -1.5, 3, 3, 1.2, s + 70, tint=(0.7, 0.7, 0.75))
        subject, path = np.array([0, 15, 4.0]), np.array([[-12, -8, CAM_H], [12, 6, CAM_H]])
        people = [np.array([3.0, 6.0, 1.6]), np.array([-6.0, 2.0, 1.6])]
    elif scene == "S3":  # facade: one long building front, little ground in view (scale weakly observable)
        _ground(R, 40, s, amp=0.5)
        _box(R, -15, 6, 30, 10, 14, s + 10)
        subject, path = np.array([0, 6, 5.0]), np.array([[-10, 0, CAM_H], [10, 0, CAM_H]])
        people = [np.array([-3.0, 4.0, 1.6])]
    elif scene == "S4":  # big street with parked cars (cars not in the LiDAR: they move)
        _ground(R, 50, s)
        _box(R, -25, 9, 50, 8, 15, s + 10)
        _box(R, -25, -17, 50, 8, 12, s + 20, tint=(0.75, 0.8, 0.9))
        for j, x in enumerate((-12, -4, 5, 13)):
            _box(R, x, 4.5, 4.2, 1.8, 1.4, s + 40 + 5 * j, tint=(0.3 + 0.15 * j, 0.3, 0.6 - 0.1 * j), fac_dens=0.0, roof=True)
            R[-1].cls = 0
            R[-1].lidar_density = 0.0
            for r in R[-5:]:
                r.cls, r.lidar_density = 0, 0.0
            plates.append(np.array([x + 4.2, 5.4, 0.5]))
        subject, path = np.array([0, 9, 4.0]), np.array([[-15, 0, CAM_H], [15, 0, CAM_H]])
        people = [np.array([8.0, 2.0, 1.6])]
    elif scene == "S5":  # texture-less empty lot: near-uniform gravel, one far low wall
        _ground(R, 60, s, amp=0.02, tint=(0.62, 0.6, 0.57))
        _box(R, -30, 30, 60, 1, 2.0, s + 10, tint=(0.66, 0.65, 0.63), fac_dens=0.3)
        for r in R[-5:]:
            r.amp = 0.03
        subject, path = np.array([0, 20, 1.0]), np.array([[-10, 0, CAM_H], [10, 5, CAM_H]])
    elif scene == "S6":  # vegetation: hedges / tree crowns (foliage moves between frames)
        _ground(R, 40, s, tint=(0.5, 0.6, 0.4))
        for j, (x0, y0) in enumerate([(-12, 4), (-4, 5), (4, 4), (12, 6)]):
            R.append(Rect(np.array([x0, y0, 0.0]), E, U, 6, 3.5, s + 10 + j, (0.35, 0.7, 0.3), kind="foliage", cls=5, lidar_density=1.5))
        _box(R, -15, 12, 30, 6, 9, s + 30)
        subject, path = np.array([0, 5, 1.8]), np.array([[-10, 0, CAM_H], [10, 0, CAM_H]])
        people = [np.array([2.0, 2.5, 1.6])]
    elif scene == "S7":  # night street: same geometry as S1/S3 mix, rendered dark with noise (capture side)
        _ground(R, 40, s)
        _box(R, -15, 5, 30, 8, 10, s + 10)
        _box(R, -15, -12, 30, 6, 8, s + 20)
        subject, path = np.array([0, 5, 3.0]), np.array([[-10, 0, CAM_H], [10, 0, CAM_H]])
        people = [np.array([1.0, 3.0, 1.6])]
    elif scene == "S8":  # glass facade: view-dependent reflections on a big pane, normal walls at the sides
        _ground(R, 40, s)
        _box(R, -20, 7, 6, 10, 18, s + 10)
        _box(R, 14, 7, 6, 10, 18, s + 20)
        R.append(Rect(np.array([-14, 7, 0.0]), E, U, 28, 18, s + 30, (0.6, 0.7, 0.8), kind="glass", cls=6, lidar_density=0.3))
        R.append(Rect(np.array([-14, 7, 18.0]), E, N, 28, 10, s + 31, (0.5, 0.5, 0.55), cls=6, lidar_density=2.0))
        subject, path = np.array([0, 7, 5.0]), np.array([[-10, 0, CAM_H], [10, 0, CAM_H]])
        people = [np.array([-2.0, 4.0, 1.6])]
    elif scene == "S9":  # small room 4 x 3.5 x 2.6
        _room(R, 4.0, 3.5, 2.6, s)
        _box(R, 0.3, 2.6, 1.6, 0.7, 0.8, s + 20, tint=(0.5, 0.35, 0.25), fac_dens=0.0)  # sideboard
        for r in R[-5:]:
            r.cls, r.lidar_density = 0, 0.0
        subject, path = np.array([2.0, 3.5, 1.2]), np.array([[0.8, 0.8, CAM_H], [3.2, 1.6, CAM_H]])
        people = [np.array([3.0, 2.8, 1.5])]
    elif scene == "S10":  # large indoor hall 24 x 18 x 6 with pillars
        _room(R, 24.0, 18.0, 6.0, s)
        for j, (x, y) in enumerate([(6, 6), (12, 6), (18, 6), (6, 12), (12, 12), (18, 12)]):
            _box(R, x, y, 0.6, 0.6, 6.0, s + 20 + 5 * j, tint=(0.8, 0.8, 0.8), fac_dens=0.0, roof=False)
            for r in R[-4:]:
                r.cls, r.lidar_density = 0, 0.0
        subject, path = np.array([12, 18, 2.5]), np.array([[3, 3, CAM_H], [20, 9, CAM_H]])
        people = [np.array([10.0, 9.0, 1.6]), np.array([15.0, 14.0, 1.6])]
    elif scene == "S11":  # corridor 2 m wide, 25 m long, stairs block at the end
        _room(R, 25.0, 2.0, 2.7, s)
        for k in range(6):  # stair steps as small boxes
            _box(R, 21.0 + 0.4 * k, 0.1, 0.4, 1.8, 0.18 * (k + 1), s + 40 + 5 * k, tint=(0.6, 0.6, 0.65), fac_dens=0.0, roof=True)
            for r in R[-5:]:
                r.cls, r.lidar_density = 0, 0.0
        subject, path = np.array([24.0, 1.0, 1.3]), np.array([[1.0, 1.0, CAM_H], [19.0, 1.0, CAM_H]])
        people = [np.array([12.0, 1.4, 1.5])]
    else:
        raise ValueError(scene)
    return Place(key, scene, lat, lon, R, subject, path, people, plates, indoor=indoor, night=(scene == "S7"))


# --------------------------------------------------------------------------- rendering


def _shade(rect: Rect, pts: np.ndarray, d: np.ndarray, t_s: float) -> np.ndarray:
    rel = pts - rect.o
    u, v = rel @ rect.a, rel @ rect.b
    if rect.kind == "foliage":  # leaves shift a little between frames (wind): weak, inconsistent features
        u = u + 0.06 * np.sin(3.1 * t_s + 7.0 * v)
        g = 0.5 * _texture(u * 3.0, v * 3.0, rect.seed) + 0.5 * _texture(u, v, rect.seed + 9)
    elif rect.kind == "glass":  # reflection: texture of the mirrored direction (moves with the viewer)
        n = rect.n
        r = d - 2 * (d @ n)[:, None] * n
        az, el = np.arctan2(r[:, 0], r[:, 1]), np.arcsin(np.clip(r[:, 2], -1, 1))
        g = 0.6 * _texture(az * 8.0, el * 8.0, rect.seed) + 0.4 * 200 * (0.5 + 0.5 * np.clip(r[:, 2], 0, 1))
    else:
        g = _texture(u, v, rect.seed)
    g = 128.0 + rect.amp * (g - 128.0)
    return g[:, None] * np.asarray(rect.tint)[None, :]


def render(place: Place, c2w: np.ndarray, w: int, h: int, fx: float, fy: float, cx: float, cy: float, t_s: float = 0.0) -> np.ndarray:
    """Upright RGB uint8 (h, w, 3). c2w in local ENU, GL camera (-Z forward, +Y up)."""
    uu, vv = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    d_cam = np.stack([(uu - cx) / fx, -(vv - cy) / fy, -np.ones_like(uu)], -1).reshape(-1, 3)
    d = d_cam @ c2w[:3, :3].T
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    o = c2w[:3, 3]
    best = np.full(len(d), np.inf)
    # sky / ceiling fallback
    img = np.empty((len(d), 3))
    sky = np.clip(d[:, 2], 0, 1)[:, None]
    img[:] = (1 - sky) * np.array([170.0, 180.0, 190.0]) + sky * np.array([110.0, 150.0, 215.0])
    for rect in place.rects:
        n = rect.n
        den = d @ n
        with np.errstate(divide="ignore", invalid="ignore"):
            t = ((rect.o - o) @ n) / den
        ok = np.isfinite(t) & (t > 0.05) & (t < best)
        if not ok.any():
            continue
        idx = np.nonzero(ok)[0]
        p = o + d[idx] * t[idx, None]
        rel = p - rect.o
        ua, vb = rel @ rect.a, rel @ rect.b
        inside = (ua >= 0) & (ua <= rect.la) & (vb >= 0) & (vb <= rect.lb)
        idx = idx[inside]
        if not len(idx):
            continue
        best[idx] = t[idx]
        img[idx] = _shade(rect, p[inside], d[idx], t_s)
    return np.clip(img, 0, 255).reshape(h, w, 3).astype(np.uint8)


def project(c2w: np.ndarray, X: np.ndarray, fx, fy, cx, cy):
    """World point -> (u, v, depth) in the upright image (None if behind)."""
    w2c = np.linalg.inv(c2w)
    pc = w2c[:3, :3] @ X + w2c[:3, 3]
    if pc[2] > -0.3:
        return None
    z = -pc[2]
    return cx + fx * pc[0] / z, cy - fy * pc[1] / z, z


# --------------------------------------------------------------------------- points (truth Gaussians, LiDAR)


def sample_surface(place: Place, density: float, rng, lidar: bool = False):
    """Points on the rectangles. lidar=True: per-rect airborne density, class codes, only rects seen from the air."""
    P, C, L = [], [], []
    for r in place.rects:
        dens = r.lidar_density if lidar else density
        if dens <= 0:
            continue
        area = r.la * r.lb
        if not lidar and r.cls == 2:  # truth cloud: ground only near the place
            area = min(area, 50 * 50)
        n = int(dens * area)
        if n == 0:
            continue
        uv = rng.uniform(0, 1, (n, 2)) * [r.la, r.lb]
        p = r.o + uv[:, :1] * r.a + uv[:, 1:] * r.b
        if not lidar and r.cls == 2:
            keep = (np.abs(p[:, 0]) < 25) & (np.abs(p[:, 1]) < 25)
            p, uv = p[keep], uv[keep]
        g = 128.0 + r.amp * (_texture(uv[:, 0], uv[:, 1], r.seed) - 128.0)
        P.append(p)
        C.append(np.clip(g[:, None] * np.asarray(r.tint)[None, :] / 255.0, 0, 1))
        L.append(np.full(len(p), r.cls if r.cls else 1))
    return np.concatenate(P), np.concatenate(C), np.concatenate(L)


def look_at(pos, target, roll_deg: float = 0.0) -> np.ndarray:
    """GL camera-to-world in ENU (z up)."""
    f = np.asarray(target, float) - pos
    f /= np.linalg.norm(f)
    r = np.cross(f, U)
    if np.linalg.norm(r) < 1e-6:
        r = E.copy()
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    if roll_deg:
        c, s_ = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
        r, u = c * r + s_ * u, -s_ * r + c * u
    T = np.eye(4)
    T[:3, :3] = np.stack([r, u, -f], 1)
    T[:3, 3] = pos
    return T
