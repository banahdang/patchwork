"""L-012, test helper: a furnished room by ray casting (known surfaces, known pattern on them) and a stand-in for the model whose errors look like the ones
measured on 2027-01-02: windows of 10 neighbouring frames that bend a little each (so the live path drifts by about 9 degrees), one call on frames spread over the
whole session that is steady (0.7 degrees), a scale of its own per call, depth that is off by a smooth 1 to 2 %, and edges that smear. CPU, numpy only."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy import ndimage
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from live.source import FramePacket
from live.window import WindowResult
from recon.eval.synth_scene import look_at_c2w

ROOM = (np.array([0.0, 0.0, 0.0]), np.array([9.8, 2.9, 5.0]))  # metres, y up
BOXES = [((1.0, 0.0, 0.4), (3.0, 0.75, 1.2)), ((6.5, 0.0, 3.6), (8.7, 0.45, 4.7)), ((4.4, 0.0, 2.0), (5.3, 1.0, 2.9)), ((9.0, 0.0, 0.5), (9.8, 2.1, 1.6)),
         ((1.5, 0.75, 0.6), (1.7, 1.0, 0.8)), ((2.3, 0.75, 0.7), (2.5, 0.87, 0.9)), ((4.7, 1.0, 2.3), (4.95, 1.3, 2.55))]  # the last three: small things of 12 to 30 cm
WINDOW = (0, 1, (1.2, 0.9), (2.6, 2.2))  # in the wall x = 9.8: (axis, side, lower corner (z, y), upper corner); seen through it: a facade 2.5 m behind
PHOTO = (640, 480)
MODEL = (392, 518)  # h, w
F = 0.78 * PHOTO[0]
K = {"fx": F, "fy": F, "cx": PHOTO[0] / 2, "cy": PHOTO[1] / 2}
MIRROR = ((3.6, 0.9), (4.8, 2.1))  # in the wall z = 0: lower and upper corner (x, y)


def pattern(sid: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Colour (0..1) of a surface point; u, v in metres on the surface. Everywhere a base colour with soft stains, on every surface posters with 5 cm squares."""
    base = np.array([[.80, .78, .72], [.74, .80, .78], [.80, .74, .74], [.55, .42, .30], [.90, .90, .88], [.76, .78, .84], [.25, .33, .55], [.62, .25, .22], [.28, .45, .30],
                     [.50, .38, .28], [.85, .75, .20], [.20, .60, .70], [.80, .35, .60], [.6, .6, .6], [.45, .55, .65]])[sid % 15]
    c = base * (1 + 0.06 * np.sin(1.7 * u + sid) * np.cos(2.3 * v))[..., None]
    pu, pv = (u + 0.37 * sid) % 1.6, (v + 0.2) % 1.3
    poster = (pu > 0.3) & (pu < 0.9) & (pv > 0.4) & (pv < 1.0)
    chk = ((np.floor(pu / 0.05) + np.floor(pv / 0.05)) % 2)[..., None]
    return np.where(poster[..., None], chk * 0.85 + 0.08, c).clip(0, 1)


def cast(c2w: np.ndarray, h: int, w: int, window: bool = True, mirror: bool = False, sky: bool = False, colour: bool = True) -> tuple:
    """-> (z depth (h, w), colour (h, w, 3) float or None) of the whole photo's view sampled at h x w (centres at .5)."""
    G = cv.gl_c2w_to_cv_c2w(c2w)
    c, r = np.meshgrid((np.arange(w) + 0.5) * PHOTO[0] / w, (np.arange(h) + 0.5) * PHOTO[1] / h)
    D = np.stack([(c - K["cx"]) / K["fx"], (r - K["cy"]) / K["fy"], np.ones((h, w))], -1) @ G[:3, :3].T
    o = np.broadcast_to(G[:3, 3], D.shape).copy()
    t, sid, P = _hit(o, D)
    if window:
        ax, side, a, b = WINDOW
        k = (sid == 2 * ax + side) & (P[..., 2] > a[0]) & (P[..., 2] < b[0]) & (P[..., 1] > a[1]) & (P[..., 1] < b[1])
        t2 = (ROOM[1][0] + 2.5 - o[..., 0]) / D[..., 0]
        P2 = o + D * t2[..., None]
        t2 = t2 * (1 + 0.15 * np.sin(3 * P2[..., 2]) * np.sin(2.1 * P2[..., 1]))  # not a plane: the model guesses there
        t, sid, P = np.where(k, t2, t), np.where(k, 13, sid), np.where(k[..., None], P2, P)
    if mirror:
        k = (sid == 4) & (P[..., 0] > MIRROR[0][0]) & (P[..., 0] < MIRROR[1][0]) & (P[..., 1] > MIRROR[0][1]) & (P[..., 1] < MIRROR[1][1])
        D2 = D * [1, 1, -1]
        t2, s2, P2 = _hit(P + 1e-6 * D2, D2)
        t, sid, P = np.where(k, t + t2, t), np.where(k, s2, sid), np.where(k[..., None], P2, P)  # the picture behind the glass
    if not colour:
        return t, None
    ax = np.where(sid < 6, sid // 2, _FACE[..., 0] if _FACE is not None else 0)
    u, v = np.where(ax == 0, P[..., 2], P[..., 0]), np.where(ax == 1, P[..., 2], P[..., 1])
    return t, pattern(sid, u, v)


_FACE = None


def _hit(o: np.ndarray, D: np.ndarray) -> tuple:
    """Nearest surface: (t, surface id, point). 0..5 = the room's walls (x lo, x hi, floor, ceiling, z lo, z hi), 6.. = boxes. The axis of the face hit goes to ``_FACE``."""
    global _FACE
    with np.errstate(divide="ignore", invalid="ignore"):
        p, q = (ROOM[0] - o) / D, (ROOM[1] - o) / D
        far = np.maximum(p, q)
        ax = far.argmin(-1)
        best = far.min(-1)
        sid = 2 * ax + (np.take_along_axis(D, ax[..., None], -1)[..., 0] > 0)
        for i, (lo, hi) in enumerate(BOXES):
            p, q = (np.array(lo) - o) / D, (np.array(hi) - o) / D
            n, f = np.minimum(p, q), np.maximum(p, q)
            tn = n.max(-1)
            k = (tn < f.min(-1)) & (tn > 1e-4) & (tn < best)
            best, sid, ax = np.where(k, tn, best), np.where(k, 6 + i, sid), np.where(k, n.argmax(-1), ax)
    _FACE = ax[..., None]
    return best, sid, o + D * best[..., None]


def path(n: int, turns: float = 2.6, seed: int = 0) -> np.ndarray:
    """A person who walks an ellipse through the room, turning round ``turns`` times and looking up and down; ends where it began."""
    rng = np.random.default_rng(seed)
    s = np.arange(n) / max(1, n - 1)
    x = 4.9 + 2.9 * np.cos(2 * np.pi * s) + 0.15 * np.sin(9 * s)
    z = 2.5 + 1.0 * np.sin(2 * np.pi * s)
    bad = (x > 4.0) & (x < 5.7) & (z > 1.6) & (z < 3.3)
    z = np.where(bad, 3.6, z)
    yaw = 2 * np.pi * turns * s + 0.3
    pitch = np.radians(-8 + 24 * np.sin(2 * np.pi * 5.3 * s))
    out = []
    for i in range(n):
        p = np.array([x[i], 1.45 + 0.05 * np.sin(20 * s[i]), z[i]])
        d = np.array([np.cos(pitch[i]) * np.cos(yaw[i]), np.sin(pitch[i]), np.cos(pitch[i]) * np.sin(yaw[i])])
        T = look_at_c2w(p, p + d)
        T[:3, :3] = T[:3, :3] @ Rotation.from_rotvec(np.radians(rng.normal(0, 1.0, 3))).as_matrix()
        out.append(T)
    return np.stack(out)


class Room:
    """``n`` photos on disk (JPEG, only if ``photos``) + the model's stand-in (``call`` as ``live.window.WindowCaller``)."""

    spec = None
    runner, device, resident, accel_off = "inproc", "cpu", None, None
    timeout_s = 100.0

    def __init__(self, folder: Path, n: int = 60, seed: int = 0, photos: bool = True, grid: int = 0, bend=(1.5, 0.02), steady=(0.35, 0.006), depth=(0.012, 0.012, 0.004, 0.01), edge: int = 2,
                 window: bool = True, mirror: bool = False, hw=MODEL, flip=(), exposure: float = 0.0, fine: int = 2, **path_kw):
        self.folder, self.n, self.seed, self.frame_grid_max, self.frame_points_max = Path(folder), n, seed, grid, 40_000
        self.bend, self.steady, self.depth, self.edge, self.hw, self.flip = bend, steady, depth, edge, hw, set(flip)
        self.input_long_side, self.accel, self.n_calls, self.calls = 0, "", 0, []
        self.c2w = path(n, seed=seed, **path_kw)
        self.kw = dict(window=window, mirror=mirror)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.z: dict = {}
        self.rgb: dict = {}
        rng = np.random.default_rng(seed + 9)
        for i in range(n if photos else 0):
            from PIL import Image

            if (self.folder / f"{i:06d}.jpg").is_file():
                rng.normal()
                continue
            _, c = cast(self.c2w[i], fine * PHOTO[1], fine * PHOTO[0], **self.kw)
            c = c.reshape(PHOTO[1], fine, PHOTO[0], fine, 3).mean((1, 3)) * np.exp(rng.normal(0, exposure))
            Image.fromarray((c * 255).round().clip(0, 255).astype(np.uint8)).save(self.folder / f"{i:06d}.jpg", quality=92)

    def use_accel(self, a):
        self.accel = a

    def frames(self) -> list:
        return [FramePacket(i, 0.5 * i, self.folder / f"{i:06d}.jpg", 0.5 * i) for i in range(self.n)]

    def truth_depth(self, f: int) -> np.ndarray:
        if f not in self.z:
            z, c = cast(self.c2w[f], *self.hw, **self.kw)
            self.z[f], self.rgb[f] = z.astype(np.float32), (c * 255).astype(np.uint8)
        return self.z[f]

    def call(self, frames, index):
        ids = [p.frame_id for p in frames]
        self.n_calls += 1
        self.calls.append(ids)
        rng = np.random.default_rng([self.seed, *ids])
        n, gap = len(ids), float(np.mean(np.diff(sorted(ids)))) if len(ids) > 1 else 1.0
        spread = (max(ids) - min(ids)) > 0.5 * self.n and n >= 20
        h, w = self.hw
        sr, sp = self.steady if spread else self.bend
        e = rng.normal(0, 1, (n, 6)) * ([np.radians(sr)] * 3 + [3 * sp] * 3)
        if not spread:  # neighbours err alike: a bend from the first frame to the last, mostly to the same side in every call: it adds up
            e = np.linspace(-1, 1, n)[:, None] * (0.8 * np.array([0.3, 1, -0.3, 0.6, -0.2, 0.6]) + 0.6 * rng.normal(0, 1, 6)) * ([np.radians(sr)] * 3 + [3 * sp] * 3) + 0.25 * e
        T = self.c2w[ids].copy()
        T[:, :3, :3] = T[:, :3, :3] @ Rotation.from_rotvec(e[:, :3]).as_matrix()
        T[:, :3, 3] += e[:, 3:]
        for i, f in enumerate(ids):
            if f in self.flip and spread:
                T[i, :3, :3] = T[i, :3, :3] @ Rotation.from_euler("y", 60, degrees=True).as_matrix()
        sc = float(np.exp(rng.normal(0, 0.05 if spread else 0.25)))
        S, t = Rotation.random(random_state=int(rng.integers(2 ** 31))).as_matrix(), rng.uniform(-3, 3, 3)
        g = max(1, int(np.ceil(np.sqrt(h * w / self.frame_grid_max)))) if self.frame_grid_max else 0
        k = max(1, int(np.ceil(np.sqrt(h * w * n / self.frame_points_max))))
        P, C, Fr, gp, gf, gx, gc = [], [], [], [], [], [], []
        vv, uu = np.mgrid[0:h, 0:w]
        for i, f in enumerate(ids):
            z = self.truth_depth(f)
            a, b, s, field = self.depth
            q = rng.normal(0, 1, 3) * [a, b, b]
            d = z * (1 + q[0] + q[1] * (uu / w - 0.5) + q[2] * (vv / h - 0.5) + rng.normal(0, s, z.shape)
                     + ndimage.zoom(rng.normal(0, field, (5, 6)), (h / 5, w / 6), order=3)[:h, :w])  # the last: a smooth error that no scale or tilt describes
            edge = np.zeros(z.shape, bool)
            if self.edge:  # depth between the two sides of a step, over about ``edge`` pixels each way
                m = ndimage.uniform_filter(d, 2 * self.edge + 1)
                lo, hi = ndimage.minimum_filter(z, 2 * self.edge + 1), ndimage.maximum_filter(z, 2 * self.edge + 1)
                edge = hi - lo > 0.12 * lo
                d = np.where(edge, m, d)
            conf = 1.0 / (0.3 + 0.1 * d) * np.where(edge, 0.6, 1.0) * (1 + rng.normal(0, 0.03, d.shape))
            G = cv.gl_c2w_to_cv_c2w(T[i])
            X = np.stack([((uu + 0.5) * PHOTO[0] / w - K["cx"]) / K["fx"] * d, ((vv + 0.5) * PHOTO[1] / h - K["cy"]) / K["fy"] * d, d], -1) @ G[:3, :3].T + G[:3, 3]
            X = sc * X @ S.T + t
            o = k // 2
            P.append(X[o::k, o::k].reshape(-1, 3)), C.append(self.rgb[f][o::k, o::k].reshape(-1, 3))
            Fr.append(np.full(len(P[-1]), f))
            if g:
                v1, u1 = vv[g // 2::g, g // 2::g].ravel(), uu[g // 2::g, g // 2::g].ravel()
                gp.append(X[v1, u1]), gf.append(np.full(len(v1), f)), gx.append(v1 * w + u1), gc.append(conf[v1, u1])
        out = {}
        for i, f in enumerate(ids):
            M = T[i].copy()
            M[:3, :3], M[:3, 3] = S @ M[:3, :3], sc * S @ M[:3, 3] + t
            out[f] = M
        grid = {"points": np.concatenate(gp), "frame": np.concatenate(gf), "pix": np.concatenate(gx), "conf": np.concatenate(gc), "hw": np.array([h, w])} if g else None
        return WindowResult(index, ids, out, {f: dict(K) for f in ids}, np.concatenate(P), np.concatenate(C), np.concatenate(Fr), "OK", {"wall": 0.1, "infer": 0.1}, "frame_points", grid=grid)

    def live(self, **kw):
        """The live run on these frames -> LiveState with the depth kept."""
        from live import mesh
        from live.controls import from_preset
        from live.pipeline import run_live
        from live.source import StreamSource

        room = self

        class Src(StreamSource):
            def __iter__(self):
                yield from room.frames()

        s = from_preset("preview", warm_start=3, **kw)
        self.frame_points_max, self.frame_grid_max = s.window.frame_points_max, mesh.GRID_PER_FRAME
        return run_live(Src(), s, self, keep_depth=True)


def distance(P: np.ndarray, window: bool = True) -> np.ndarray:
    """Distance (m) of points in the room's own frame to the nearest true surface."""
    d = np.abs(np.stack([P[:, a] - ROOM[s][a] for a in range(3) for s in (0, 1)], 1)).min(1)
    out = np.linalg.norm(np.maximum(0, np.maximum(ROOM[0] - P, P - ROOM[1])), axis=1)
    d = np.maximum(d, out)
    for lo, hi in BOXES:
        lo, hi = np.array(lo), np.array(hi)
        q = np.maximum(lo - P, P - hi)
        o = np.linalg.norm(np.maximum(q, 0), axis=1)
        d = np.minimum(d, np.where((q < 0).all(1), -q.max(1), o))
    return d
