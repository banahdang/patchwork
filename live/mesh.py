"""L-011: a surface mesh from the keyframes' depth maps, as it is ("surface") and as a closed solid that can be printed ("print"). numpy and scipy only.

* **Input**: per keyframe the model's depth on a fixed pixel lattice (``PW_FRAME_GRID_MAX``, L-003) with the live pose; ``take`` keeps it while the session runs
  (the least confident ``CONF_DROP_PCT`` % of every frame are left out). The live map never reads it: same digest with and without.
* **Surface**: TSDF fusion on the voxels near the measured points, then naive surface nets (one vertex per cell, one quad per crossed edge: about 2 triangles per
  cell of surface). A point cloud alone (Poisson) needs normals and closes the scene with invented surface; a TSDF only gives surface where at least ``MIN_VIEWS``
  frames measured something, averages the disagreement of the frames and takes single wrong points away. Marching cubes would need its case table or
  scikit-image, and its ambiguous cases can give edges with four faces.
* **Print**: small holes are closed (their rim is at most ``HOLE_FRAC`` of the scene wide), everything within half a wall thickness of the surface becomes solid, a base plate goes under
  it, the largest piece stays. The solid is made *well-composed* (no two voxels that touch only along an edge or at a corner), and the surface net of such a
  set is a closed 2-manifold by construction. ``check`` tests that on the result all the same; if it fails there is no print file.
* **Size**: the unit of the live map is not metres: the model's guess of the scale differs from call to call (by 37 % on one session, L-012; ``live.final`` has a better guess). Both are scaled so that the longest edge of the bounding box is ``size_mm`` (default 100 mm).
* **Up** is estimated (``up_vector``): people hold a phone level, so the cameras' right axes are horizontal; then the closest dominant plane. Not measured.
"""

from __future__ import annotations

import time
from typing import Optional

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix, diags
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from contracts import conventions as cv

GRID_PER_FRAME = 10_000  # lattice points asked for per frame (518 px: every 5th pixel)
CONF_DROP_PCT = 15.0
MIN_VIEWS = 2
MAX_FRAMES = 150  # more keyframes: an even sample
MAX_VOXELS = 16_000_000
SURFACE_TRIANGLES, PRINT_TRIANGLES = 80_000, 120_000
RES = 160  # voxels along the longest edge, at first
PIECE_FRAC = 0.02  # a separate piece smaller than this share of the area is taken away
HOLE_FRAC = 0.15
SIZE_MM, WALL_MM = 100.0, 2.0
SIZE_RANGE = (20.0, 500.0)
PLATE_GREY = (200, 200, 200)


class MeshError(RuntimeError):
    """No mesh; the text says why and goes to the client."""


class Clock:
    def __init__(self, limit_s: float):
        self.t0, self.limit, self.parts = time.perf_counter(), limit_s, {}
        self._last = self.t0

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.parts[name] = round(self.parts.get(name, 0.0) + now - self._last, 3)
        self._last = now
        self.look()

    def look(self) -> None:
        if self.limit and time.perf_counter() - self.t0 > self.limit:
            raise MeshError(f"longer than {self.limit:.0f} s")


# ====================================================================== while the session runs
def take(grid: Optional[dict], frames, c2w: dict, a) -> dict:
    """Lattice points of one window call -> {frame: {"z": depth raster (map units, 0 = none), "cam": fx, fy, cx, cy in raster cells}} for ``frames``. ``c2w``: the
    call's own poses, ``a``: its Sim3 into the map. The camera is fitted to the points, so no intrinsics convention comes in."""
    out: dict = {}
    if grid is None or grid.get("hw") is None or not len(grid["pix"]):
        return out
    w = int(grid["hw"][1])
    v, u = np.divmod(grid["pix"], w)
    lat = [(int(x.min()), max(1, int(np.gcd.reduce(np.diff(np.unique(x)))) if len(np.unique(x)) > 1 else 1)) for x in (v, u)]
    r, c = (v - lat[0][0]) // lat[0][1], (u - lat[1][0]) // lat[1][1]
    shape = int(r.max()) + 1, int(c.max()) + 1
    for f in frames:
        m = grid["frame"] == f
        if m.sum() < 50:
            continue
        T = np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w[f]))
        P = grid["points"][m] @ T[:3, :3].T + T[:3, 3]
        q = grid["conf"][m]
        ok = P[:, 2] > 0
        if q.max() > q.min():
            ok &= q > np.percentile(q, CONF_DROP_PCT)
        if ok.sum() < 50:
            continue
        P, rr, cc = P[ok], r[m][ok], c[m][ok]
        x, y = P[:, 0] / P[:, 2], P[:, 1] / P[:, 2]
        if np.ptp(x) < 1e-6 or np.ptp(y) < 1e-6:
            continue
        (fx, cx), (fy, cy) = np.polyfit(x, cc, 1), np.polyfit(y, rr, 1)
        if fx <= 0 or fy <= 0:
            continue
        z = np.zeros(shape, np.float32)
        z[rr, cc] = a.s * P[:, 2]
        out[int(f)] = {"z": z, "cam": np.array([fx, fy, cx, cy], np.float32)}
    return out


def collect(st, size=(256, 256)) -> dict:
    """At the end of the session, while the photos are still there -> plain arrays for ``build``: depth, cameras, poses and one colour per depth value."""
    from PIL import Image

    ids = [f for f in sorted(st.depth) if f in st.glob_c2w]
    if len(ids) > MAX_FRAMES:
        ids = [ids[i] for i in np.unique(np.linspace(0, len(ids) - 1, MAX_FRAMES).round().astype(int))]
    if not ids:
        raise MeshError("no depth maps: this method gives none, or no window succeeded")
    image = {p.frame_id: p.image for p in st.keyframes}
    h, w = (max(st.depth[f]["z"].shape[i] for f in ids) for i in (0, 1))
    Z, C = np.zeros((len(ids), h, w), np.float32), np.zeros((len(ids), h, w, 3), np.uint8)
    for i, f in enumerate(ids):
        d = st.depth[f]
        z = d["z"]
        Z[i, : z.shape[0], : z.shape[1]] = z
        fx, fy, cx, cy = d["cam"]
        k = st.intrinsics[f]  # pixels of the whole picture
        r, c = np.nonzero(z)
        with Image.open(image[f]) as im:
            W, H = im.size
            s = min(1.0, 1.5 * max(z.shape) / max(W, H))  # a picture about as fine as the lattice: no single noisy pixels
            pic = np.asarray(im.convert("RGB").resize((max(1, round(W * s)), max(1, round(H * s))), Image.BOX))
        uu, vv = (c - cx) / fx * k["fx"] + k["cx"], (r - cy) / fy * k["fy"] + k["cy"]
        C[i, r, c] = pic[np.clip((vv / H * pic.shape[0]).astype(int), 0, pic.shape[0] - 1), np.clip((uu / W * pic.shape[1]).astype(int), 0, pic.shape[1] - 1)]
    return {"ids": np.array(ids), "z": Z, "rgb": C, "cam": np.stack([st.depth[f]["cam"] for f in ids]), "c2w": np.stack([st.glob_c2w[f] for f in ids])}


# ====================================================================== fusion
def _points(d: dict) -> np.ndarray:
    out = []
    for z, (fx, fy, cx, cy), T in zip(d["z"], d["cam"], d["c2w_cv"]):
        r, c = np.nonzero(z)
        q = z[r, c].astype(float)
        out.append(np.stack([(c - cx) / fx * q, (r - cy) / fy * q, q], 1) @ T[:3, :3].T + T[:3, 3])
    return np.concatenate(out)


def _look(P: np.ndarray, z: np.ndarray, cam, T: np.ndarray):
    """Points (n, 3) in one depth raster -> (index of the points that hit a depth, that depth, their own depth, row, column)."""
    R, t = T[:3, :3].astype(np.float32), T[:3, 3].astype(np.float32)
    X = (P - t) @ R
    fx, fy, cx, cy = cam
    i = np.flatnonzero(X[:, 2] > 1e-6)
    q = X[i, 2]
    c, r = fx * X[i, 0] / q + cx, fy * X[i, 1] / q + cy
    h, w = z.shape
    k = (c > -0.5) & (r > -0.5) & (c < w - 0.5) & (r < h - 0.5)
    i, q, c, r = i[k], q[k], c[k], r[k]
    r0, c0 = np.clip(np.floor(r).astype(np.int32), 0, h - 2), np.clip(np.floor(c).astype(np.int32), 0, w - 2)
    a, b = np.clip(r - r0, 0, 1), np.clip(c - c0, 0, 1)
    q4 = np.stack([z[r0, c0], z[r0, c0 + 1], z[r0 + 1, c0], z[r0 + 1, c0 + 1]])
    lo, hi = q4.min(0), q4.max(0)
    rn, cn = np.rint(r).astype(np.int32), np.rint(c).astype(np.int32)
    near = z[rn, cn]
    blend = (1 - a) * ((1 - b) * q4[0] + b * q4[1]) + a * ((1 - b) * q4[2] + b * q4[3])
    d = np.where((lo > 0) & (hi - lo < 0.05 * hi), blend, near)  # between two surfaces: the nearer pixel, never a mean of both
    k = d > 0
    return i[k], d[k], q[k], rn[k], cn[k]


def fuse(d: dict, lo: np.ndarray, dims, voxel: float, trunc: float, band: np.ndarray, clock: Clock) -> tuple:
    """-> (signed distance on the dense grid, positive on the cameras' side, NaN = not measured, frames near the surface)."""
    idx = np.flatnonzero(band)
    P = (np.stack(np.unravel_index(idx, dims), 1).astype(np.float32) * np.float32(voxel) + lo.astype(np.float32))
    S, W, N = np.zeros(len(idx), np.float32), np.zeros(len(idx), np.float32), np.zeros(len(idx), np.uint16)
    zmid = float(np.median(d["z"][d["z"] > 0]))
    for z, cam, T in zip(d["z"], d["cam"], d["c2w_cv"]):
        i, dep, q, _, _ = _look(P, z, cam, T)
        s = dep - q
        k = s > -trunc
        i, s, dep = i[k], s[k], dep[k]
        w = np.clip((zmid / dep) ** 2, 0.1, 4.0)
        S[i] += w * np.minimum(s, trunc)
        W[i] += w
        N[i] += s < trunc
        clock.look()
    ok = (W > 0) & (N >= min(MIN_VIEWS, len(d["z"])))
    f = np.full(int(np.prod(dims)), np.nan, np.float32)
    f[idx[ok]] = S[ok] / W[ok]
    return f.reshape(dims)


# ====================================================================== surface nets
def nets(f: np.ndarray, flat: float = np.inf) -> tuple:
    """Surface nets of ``f`` = 0 (inside: f < 0; NaN = unknown, no surface there) -> (vertices in voxels, triangles, normals outwards). ``flat``: crossings whose two
    values are both at least this far from 0 are not a surface but the edge of what was seen. The surface must not reach the border of the grid."""
    dims = np.array(f.shape)
    cells, where, quads = [], [], []
    ins = f < 0
    known = np.isfinite(f)
    for ax in range(3):
        a, b = [slice(None)] * 3, [slice(None)] * 3
        a[ax], b[ax] = slice(None, -1), slice(1, None)
        a, b = tuple(a), tuple(b)
        i = np.stack(np.nonzero((ins[a] != ins[b]) & known[a] & known[b]), 1)
        o1, o2 = (ax + 1) % 3, (ax + 2) % 3
        i = i[(i[:, o1] > 0) & (i[:, o2] > 0) & (i[:, o1] < dims[o1] - 1) & (i[:, o2] < dims[o2] - 1)]
        j = i.copy()
        j[:, ax] += 1
        f0, f1 = f[tuple(i.T)].astype(float), f[tuple(j.T)].astype(float)
        if np.isfinite(flat):
            k = np.minimum(np.abs(f0), np.abs(f1)) < flat
            i, f0, f1 = i[k], f0[k], f1[k]
        x = i.astype(float)
        x[:, ax] += np.clip(f0 / (f0 - f1), 0.05, 0.95)
        q = np.zeros((len(i), 4), np.int64)
        for n, (p1, p2) in enumerate(((-1, -1), (0, -1), (0, 0), (-1, 0))):
            c = i.copy()
            c[:, o1] += p1
            c[:, o2] += p2
            q[:, n] = np.ravel_multi_index(tuple(c.T), f.shape)
        q[f0 >= 0] = q[f0 >= 0][:, ::-1]
        quads.append(q)
        cells.append(q.reshape(-1))
        where.append(np.repeat(x, 4, 0))
    Q = np.concatenate(quads)
    if not len(Q):
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
    X = np.concatenate(where)
    uniq, inv = np.unique(np.concatenate(cells), return_inverse=True)
    n = np.bincount(inv, minlength=len(uniq))
    V = np.stack([np.bincount(inv, X[:, k], len(uniq)) / n for k in range(3)], 1)
    Q = np.searchsorted(uniq, Q)
    d02, d13 = (np.linalg.norm(V[Q[:, i]] - V[Q[:, j]], axis=1) for i, j in ((0, 2), (1, 3)))
    T = np.where((d02 <= d13)[:, None], Q[:, [0, 1, 2, 0, 2, 3]], Q[:, [0, 1, 3, 1, 2, 3]])
    return V, T.reshape(-1, 3)


def well_composed(s: np.ndarray, rounds: int = 60) -> np.ndarray:
    """Adds voxels until no two of the set (or of its complement) touch only along an edge or at a corner."""
    s = s.copy()
    for _ in range(rounds):
        n = 0
        for ax in range(3):
            o1, o2 = (ax + 1) % 3, (ax + 2) % 3

            def at(p, q):
                k = [slice(None)] * 3
                k[o1], k[o2] = slice(p, p - 1 or None), slice(q, q - 1 or None)
                return s[tuple(k)]

            a, b, c, d = at(0, 0), at(1, 0), at(0, 1), at(1, 1)
            x, y = a & d & ~b & ~c, b & c & ~a & ~d
            n += int(x.sum() + y.sum())
            b |= x
            a |= y
        at = lambda i, j, k: s[i: i - 1 or None, j: j - 1 or None, k: k - 1 or None]  # noqa: E731
        total = sum(at(i, j, k).astype(np.uint8) for i in (0, 1) for j in (0, 1) for k in (0, 1))
        for j, k in ((0, 0), (0, 1), (1, 0), (1, 1)):
            p, q = at(0, j, k), at(1, 1 - j, 1 - k)
            two, six = (total == 2) & p & q, (total == 6) & ~p & ~q
            n += int(two.sum() + six.sum())
            at(1, j, k)[two] = True
            at(1, 1 - j, k)[two] = True
            p |= six
            q |= six
        if not n:
            return s
    raise MeshError("the solid could not be made a clean volume")


# ====================================================================== looking at a mesh
def _edges(T: np.ndarray) -> tuple:
    """-> (undirected edge id per half edge in the order ab, bc, ca of all triangles; number of edges; direction)."""
    h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    n = int(T.max()) + 1
    _, inv = np.unique(h.min(1) * n + h.max(1), return_inverse=True)
    return inv, int(inv.max()) + 1, h[:, 0] < h[:, 1]


def pieces(T: np.ndarray, n: int) -> tuple:
    """-> (number of pieces, piece of every triangle)."""
    g = coo_matrix((np.ones(2 * len(T), np.int8), (np.r_[T[:, 0], T[:, 1]], np.r_[T[:, 1], T[:, 2]])), shape=(n, n))
    _, lab = connected_components(g, directed=False)
    u, inv = np.unique(lab[T[:, 0]], return_inverse=True)
    return len(u), inv


def areas(V: np.ndarray, T: np.ndarray) -> np.ndarray:
    return 0.5 * np.linalg.norm(np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]]), axis=1)


def check(V: np.ndarray, T: np.ndarray) -> dict:
    """Closed 2-manifold? Every edge in exactly two triangles that run it in opposite directions, and the triangles around every vertex form one fan."""
    if not len(T):
        return {"triangles": 0, "vertices": 0, "watertight": False}
    e, n, way = _edges(T)
    cnt = np.bincount(e, minlength=n)
    fwd = np.bincount(e, way, n)
    m = len(T)
    face = np.tile(np.arange(m), 3)
    corner = np.concatenate([np.stack([np.arange(m) + k * m, np.arange(m) + (k + 1) % 3 * m], 1) for k in range(3)])  # corner id = triangle + place * m
    h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    lo = np.where(way, corner[:, 0], corner[:, 1])
    hi = np.where(way, corner[:, 1], corner[:, 0])
    order = np.argsort(e, kind="stable")
    same = np.flatnonzero(e[order][1:] == e[order][:-1])
    p, q = order[same], order[same + 1]
    g = coo_matrix((np.ones(2 * len(p), np.int8), (np.r_[lo[p], hi[p]], np.r_[lo[q], hi[q]])), shape=(3 * m, 3 * m))
    fans = connected_components(g, directed=False)[0]
    used = len(np.unique(T))
    ar = areas(V, T)
    a, b, c = (V[T[:, k]] - V.mean(0) for k in range(3))
    out = {"triangles": m, "vertices": used, "boundary_edges": int((cnt == 1).sum()), "nonmanifold_edges": int((cnt > 2).sum()),
           "flipped_edges": int(((cnt == 2) & (fwd != 1)).sum()), "nonmanifold_vertices": int(fans - used), "degenerate_triangles": int((ar <= 1e-12 * max(ar.max(), 1e-30)).sum()),
           "pieces": pieces(T, len(V))[0], "area_mm2": float(ar.sum()), "box_mm": [[round(float(x), 3) for x in V[np.unique(T)].min(0)], [round(float(x), 3) for x in V[np.unique(T)].max(0)]]}
    out["manifold"] = not (out["nonmanifold_edges"] or out["nonmanifold_vertices"] or out["flipped_edges"])
    out["watertight"] = out["manifold"] and not out["boundary_edges"] and not out["degenerate_triangles"]
    del face, h
    out["volume_mm3"] = float((a * np.cross(b, c)).sum() / 6.0) if out["watertight"] else None
    return out


def compact(V: np.ndarray, T: np.ndarray) -> tuple:
    u, inv = np.unique(T, return_inverse=True)
    return V[u], inv.reshape(-1, 3), u


def tidy(V: np.ndarray, T: np.ndarray, least: float = PIECE_FRAC) -> tuple:
    """Without triangles at edges of more than two, and without small separate pieces. -> (V, T, number of pieces taken away)."""
    for _ in range(5):
        e, n, _ = _edges(T)
        bad = (np.bincount(e, minlength=n) > 2)[e].reshape(3, -1).any(0)
        if not bad.any():
            break
        T = T[~bad]
        if not len(T):
            return V, T, 0
    n, lab = pieces(T, len(V))
    size = np.bincount(lab, areas(V, T), n)
    keep = size >= max(least * size.sum(), 0)
    keep[size.argmax()] = True
    V, T, _ = compact(V, T[keep[lab]])
    return V, T, int((~keep).sum())


def smooth(V: np.ndarray, T: np.ndarray, rounds: int = 4) -> np.ndarray:
    """Taubin: takes the steps of the voxels away without shrinking. The rim of an open surface moves along itself only."""
    e, n, _ = _edges(T)
    h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    rim = (np.bincount(e, minlength=n) == 1)[e]
    on = np.zeros(len(V), bool)
    on[h[rim]] = True
    k = rim | ~on[h[:, 0]]  # who pulls on whom: a rim vertex only listens to the rim
    k2 = rim | ~on[h[:, 1]]
    A = coo_matrix((np.ones(k.sum() + k2.sum()), (np.r_[h[k, 0], h[k2, 1]], np.r_[h[k, 1], h[k2, 0]])), shape=(len(V),) * 2).tocsr()
    A.data[:] = 1.0
    L = diags(1.0 / np.maximum(np.asarray(A.sum(1)).ravel(), 1.0)) @ A
    has = np.asarray(A.sum(1)).ravel() > 0
    for _ in range(rounds):
        for w in (0.5, -0.53):
            V = V + w * np.where(has[:, None], L @ V - V, 0.0)
    return V


def normals(V: np.ndarray, T: np.ndarray) -> np.ndarray:
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    out = np.stack([np.bincount(T.T.ravel(), np.tile(n[:, k], 3), len(V)) for k in range(3)], 1)
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


# ====================================================================== up
def up_vector(c2w: np.ndarray) -> tuple:
    """(unit vector up in the map's world, how it was found): the direction to which the cameras' right axes are most nearly perpendicular; the mean of the cameras' up
    axes when they all look the same way."""
    mean = c2w[:, :3, 1].mean(0)
    mean = mean / max(np.linalg.norm(mean), 1e-9)
    X = c2w[:, :3, 0]
    w, E = np.linalg.eigh(X.T @ X / len(X))
    if w[1] > 0.05 and w[0] < 0.25 * w[1]:
        u = E[:, 0] * (np.sign(E[:, 0] @ mean) or 1.0)
        if u @ mean > 0.7:
            return u, "camera right axes"
    return mean, "mean of the camera up axes"


def snap_up(u: np.ndarray, N: np.ndarray, A: np.ndarray) -> tuple:
    """Turns ``u`` onto the horizontal planes of the mesh (floor, table, roof) if there are enough of them within 15 degrees. -> (u, degrees turned or None)."""
    v = u
    for lim in (15.0, 10.0, 6.0, 4.0):
        c = N @ v
        k = np.abs(c) > np.cos(np.radians(lim))
        if A[k].sum() < 0.05 * A.sum():
            return u, None
        v = (N[k] * np.sign(c[k])[:, None] * A[k][:, None]).sum(0)
        v = v / np.linalg.norm(v)
    return v, float(np.degrees(np.arccos(np.clip(u @ v, -1, 1))))


def to_z(u: np.ndarray) -> np.ndarray:
    """The smallest rotation that takes ``u`` to +z."""
    z = np.array([0.0, 0.0, 1.0])
    v, c = np.cross(u, z), float(u @ z)
    if c < -0.999999:
        return np.diag([1.0, -1.0, -1.0])
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K / (1.0 + c)


def straight(V: np.ndarray) -> np.ndarray:
    """The turn about z that gives the smallest box from above, longer side along x."""
    X, best = V[:: max(1, len(V) // 20_000), :2], None
    for a in np.radians(np.arange(0, 90, 1.0)):
        c, s = np.cos(a), np.sin(a)
        q = np.array([[c, -s], [s, c]])
        e = np.ptp(X @ q.T, axis=0)
        if best is None or e[0] * e[1] < best[0]:
            best = e[0] * e[1], e, q
    M = np.eye(3)
    M[:2, :2] = best[2] if best[1][0] >= best[1][1] else np.array([[0.0, -1.0], [1.0, 0.0]]) @ best[2]
    return M


# ====================================================================== the two meshes
def surface(d: dict, clock: Clock, most: int = SURFACE_TRIANGLES) -> tuple:
    """-> (V, T, info) in the frame of ``d``. Coarser until there are at most ``most`` triangles."""
    P = _points(d)
    if len(P) < 500:
        raise MeshError("too few depth values")
    lo, hi = np.percentile(P, [0.5, 99.5], axis=0)
    pad = 0.05 * (hi - lo).max()
    P = P[((P > lo - pad) & (P < hi + pad)).all(1)]
    lo, hi = P.min(0), P.max(0)
    L = float((hi - lo).max())
    cell = float(np.median(np.concatenate([z[z > 0] / c[0] for z, c in zip(d["z"], d["cam"])])))  # size of one lattice cell on the surface
    zmid = float(np.median(d["z"][d["z"] > 0]))
    voxel = max(L / RES, 0.8 * cell)
    for _ in range(6):
        trunc = max(3.0 * voxel, 0.03 * zmid)
        k = int(np.ceil(trunc / voxel)) + 1
        dims = tuple(int(n) for n in np.ceil((hi - lo) / voxel).astype(int) + 2 * k + 3)
        if np.prod(dims, dtype=float) > MAX_VOXELS:
            voxel *= 1.05 * (np.prod(dims, dtype=float) / MAX_VOXELS) ** (1 / 3)
            continue
        g0 = lo - (k + 1) * voxel
        band = np.zeros(dims, bool)
        band[tuple(np.rint((P - g0) / voxel).astype(int).T)] = True
        band = ndimage.uniform_filter(band.astype(np.float32), 2 * k + 1, mode="constant") > 0.5 / (2 * k + 1) ** 3
        clock.lap("grid")
        f = fuse(d, g0, dims, voxel, trunc, band, clock)
        clock.lap("fuse")
        V, T = nets(f, 0.9 * trunc)
        del f, band
        if len(T) <= most:
            break
        voxel *= 1.03 * np.sqrt(len(T) / most)
    else:
        raise MeshError(f"more than {most} triangles")
    if len(T) < 100:
        raise MeshError("no surface that at least two pictures agree on")
    V, T, gone = tidy(V, T)
    if len(T) < 100:
        raise MeshError("no connected surface")
    V = smooth(V, T) * voxel + g0
    clock.lap("surface")
    return V, T, {"voxel": voxel, "trunc": trunc, "removed_pieces": gone, "n_depth_values": int(len(P)), "n_frames": int(len(d["z"]))}


def colour(V: np.ndarray, N: np.ndarray, d: dict, tol: float, clock: Clock) -> np.ndarray:
    """Vertex colours: the pictures that see the vertex, those from near and from the front count most."""
    S, W = np.zeros((len(V), 3)), np.zeros(len(V))
    P = V.astype(np.float32)
    for z, rgb, cam, T in zip(d["z"], d["rgb"], d["cam"], d["c2w_cv"]):
        i, dep, q, r, c = _look(P, z, cam, T)
        k = np.abs(dep - q) < tol
        i, q, r, c = i[k], q[k], r[k], c[k]
        r, c = np.clip(r, 0, z.shape[0] - 1), np.clip(c, 0, z.shape[1] - 1)
        e = T[:3, 3] - V[i]
        cos = np.clip((e * N[i]).sum(1) / np.maximum(np.linalg.norm(e, axis=1), 1e-9), 0.05, 1.0)
        w = (cos / q) ** 3 * (z[r, c] > 0)
        S[i] += w[:, None] * rgb[r, c]
        W[i] += w
        clock.look()
    out = np.full((len(V), 3), 128.0)
    k = W > 0
    out[k] = S[k] / W[k, None]
    if k.any() and not k.all():
        out[~k] = out[k][cKDTree(V[k]).query(V[~k])[1]]
    return out.round().clip(0, 255).astype(np.uint8)


def rims(T: np.ndarray) -> list:
    """The closed rims of an open surface, each a list of vertices."""
    e, n, _ = _edges(T)
    h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])[(np.bincount(e, minlength=n) == 1)[e]]
    nxt: dict = {}
    for a, b in h.tolist():
        nxt.setdefault(b, []).append(a)  # against the triangles: the way round the hole
    out = []
    while nxt:
        a = next(iter(nxt))
        walk, at = [a], {a: 0}
        while nxt.get(walk[-1]):
            b = nxt[walk[-1]].pop()
            if not nxt[walk[-1]]:
                del nxt[walk[-1]]
            if b in at:  # a loop is closed; what led to it goes on
                out.append(walk[at[b]:])
                for x in walk[at[b] + 1:]:
                    del at[x]
                walk = walk[: at[b] + 1]
            else:
                at[b] = len(walk)
                walk.append(b)
        nxt.pop(walk[-1], None)
    return [r for r in out if len(r) > 2]


def close_holes(V: np.ndarray, T: np.ndarray, wide: float, step: float) -> tuple:
    """Points on a cone over every rim at most ``wide`` across -> (points, closed, left open)."""
    new, done, left = [np.zeros((0, 3))], 0, 0
    for r in rims(T):
        X = V[r]
        if np.linalg.norm(np.ptp(X, axis=0)) > wide:
            left += 1
            continue
        done += 1
        c = X.mean(0)
        X = np.concatenate([X, 0.5 * (X + np.roll(X, 1, 0))])
        for s in np.linspace(0, 1, 2 + int(np.linalg.norm(X - c, axis=1).max() / step)):
            new.append(X + s * (c - X))
    return np.concatenate(new), done, left


def printable(V: np.ndarray, T: np.ndarray, voxel: float, mm: float, wall_mm: float, clock: Clock, most: int = PRINT_TRIANGLES) -> tuple:
    """Open surface (z up) -> closed solid (V, T, info). ``mm`` = millimetres per unit; ``voxel`` = that of the surface."""
    L = float(np.ptp(V, axis=0).max())
    v = max(L / 130, voxel)
    for _ in range(6):
        half = max(0.5 * wall_mm / mm, 1.1 * v)
        extra, closed, left = close_holes(V, T, HOLE_FRAC * L, v)
        mid = [V[T].mean(1)] + [0.5 * (V[T[:, i]] + V[T[:, j]]) for i, j in ((0, 1), (1, 2), (2, 0))]
        S = np.concatenate([V, *mid, extra])
        k = int(np.ceil(half / v)) + 3
        g0 = V.min(0) - k * v
        dims = tuple(int(n) for n in np.ceil(np.ptp(V, axis=0) / v).astype(int) + 2 * k + 1)
        if np.prod(dims, dtype=float) > MAX_VOXELS:
            v *= 1.05 * (np.prod(dims, dtype=float) / MAX_VOXELS) ** (1 / 3)
            continue
        band = np.zeros(dims, bool)
        band[tuple(np.rint((S - g0) / v).astype(int).T)] = True
        band = ndimage.uniform_filter(band.astype(np.float32), 2 * k - 1, mode="constant") > 0.5 / (2 * k - 1) ** 3
        i = np.flatnonzero(band)
        dist, _ = cKDTree(S).query(np.stack(np.unravel_index(i, dims), 1) * v + g0, workers=-1, distance_upper_bound=(k + 1) * v)
        f = np.full(dims, 2.0 * v)
        f.reshape(-1)[i] = np.minimum(dist, half + 2 * v) - half
        clock.lap("wall")
        # flat bottom: cut at the 5th percentile of the surface's height, a plate under everything that stands above
        zs = np.sort(V[T].mean(1)[:, 2])
        k0 = max(1, int(np.rint((zs[int(0.05 * len(zs))] - half - g0[2]) / v)))
        f[:, :, :k0] = 2.0 * v
        foot = (f < 0).any(2)
        foot = ndimage.binary_fill_holes(np.pad(ndimage.binary_closing(np.pad(foot, 4), iterations=3), 1))[5:-5, 5:-5]
        n = max(2, int(np.rint(2 * half / v)))
        plate = np.zeros(dims, bool)
        plate[:, :, k0: k0 + n] = foot[:, :, None]
        f[plate] = np.minimum(f[plate], -0.5 * v)
        s = f < 0
        for a in range(3):  # never at the border
            for e in (0, -1):
                s[tuple(e if x == a else slice(None) for x in range(3))] = False
        lab, m = ndimage.label(s)
        size = np.bincount(lab.ravel())
        size[0] = 0
        lost = 1.0 - size.max() / max(1, size.sum())
        s = lab == size.argmax()
        full = ndimage.binary_fill_holes(s)
        hollow = float((full & ~s).sum() / max(1, full.sum()))
        s = full
        for _ in range(10):
            s2 = ndimage.binary_fill_holes(well_composed(s))
            if (s2 == s).all():
                break
            s = s2
        else:
            raise MeshError("the solid could not be made a clean volume")
        f = np.where(s, np.minimum(f, -0.05 * v), np.maximum(f, 0.05 * v))
        clock.lap("solid")
        X, F = nets(f)
        if len(F) <= most:
            break
        v *= 1.03 * np.sqrt(len(F) / most)
    else:
        raise MeshError(f"more than {most} triangles")
    X, F, _ = compact(X * v + g0, F)
    clock.lap("print_mesh")
    return X, F, {"voxel": v, "wall": 2 * half, "holes_closed": closed, "rims_left_open": left, "pieces_joined_or_dropped": int(m), "dropped_volume_frac": round(lost, 4),
                  "filled_hollow_frac": round(hollow, 4)}


# ====================================================================== everything
def build(data: dict, mode: str = "surface", size_mm: float = SIZE_MM, wall_mm: float = WALL_MM, limit_s: float = 0.0) -> dict:
    """``data`` from ``collect`` -> {"info": the content of mesh.json, "surface": (V mm, T, colours), "print": the same or None}. ``MeshError`` if there is no surface."""
    if mode not in ("surface", "print"):
        raise ValueError(mode)
    clock = Clock(limit_s)
    c2w = np.asarray(data["c2w"], float)
    up, how = up_vector(c2w)
    R = to_z(up)

    def turned(R):
        T = c2w.copy()
        T[:, :3, :3] = R @ T[:, :3, :3]
        T[:, :3, 3] = T[:, :3, 3] @ R.T
        return {**data, "c2w_cv": np.stack([cv.gl_c2w_to_cv_c2w(t) for t in T])}

    d = turned(R)
    V, T, info = surface(d, clock)
    N = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    A = np.linalg.norm(N, axis=1)
    z, turn = snap_up(np.array([0.0, 0, 1]), N / np.maximum(A, 1e-12)[:, None], A)
    if turn is not None:
        Q = to_z(z)
        V, R = V @ Q.T, Q @ R
        how += " + horizontal planes"
    Q = straight(V)
    V, R = V @ Q.T, Q @ R
    d = turned(R)
    C = colour(V, normals(V, T), d, 2 * info["trunc"], clock)
    clock.lap("colour")
    mm = size_mm / float(np.ptp(V, axis=0).max())
    out = {"schema": "live-mesh/0.1", "mode": mode, "unit": "mm", "note": "The real size is not known: model units are not metres. Scaled so that the longest edge of the box is size_mm.",
           "size_mm": size_mm, "up": {"axis": "+z", "estimated": True, "from": how, "turned_to_planes_deg": turn, "warning": "estimated, not measured"},
           "colours": "one colour per vertex, taken from the pictures; the texture is baked from these. No photo is in here, but the texture shows what the scene looks like.",
           "surface": {}, "print": None}

    def place(X, s):
        t = -np.array([*(X.min(0) + X.max(0))[:2] / 2, X[:, 2].min()]) * s
        M = np.eye(4)
        M[:3, :3], M[:3, 3] = s * R, t
        return X * s + t, {"mm_per_model_unit": s, "map_to_file": [[float(x) for x in r] for r in M]}

    Vs, where = place(V, mm)
    out["surface"] = {"status": "OK", "what": "the surface as it was measured: open, for looking at. NOT printable as it is", **check(Vs, T), **where, "voxel_mm": info["voxel"] * mm,
                      **{k: info[k] for k in ("removed_pieces", "n_depth_values", "n_frames")}}
    res = {"info": out, "surface": (Vs, T, C), "print": None}
    clock.lap("check")
    if mode == "print":
        try:
            X, F, pi = printable(V, T, info["voxel"], max(size_mm - wall_mm, 0.5 * size_mm) / float(np.ptp(V, axis=0).max()), wall_mm, clock)  # with the wall it is a little larger
            s = size_mm / float(np.ptp(X, axis=0).max())
            Xs, where = place(X, s)
            c = check(Xs, F)
            what = {"what": "closed solid: wall on both sides of the surface, small holes closed, base plate", **c, **where, "voxel_mm": pi["voxel"] * s, "wall_mm": pi["wall"] * s,
                    "base_plate": True, **{k: pi[k] for k in ("holes_closed", "rims_left_open", "dropped_volume_frac", "filled_hollow_frac")},
                    "not_checked": "self-intersections, overhangs, minimum detail of the printer"}
            if not c["watertight"] or not c["volume_mm3"] or c["volume_mm3"] <= 0:
                out["print"] = {"status": "FAILED", "why": "the solid is not a closed manifold", **what}
            else:
                dist, i = cKDTree(V).query(X)
                col = C[i]
                col[dist > pi["wall"]] = PLATE_GREY
                out["print"] = {"status": "OK", **what}
                res["print"] = (Xs, F, col)
        except MeshError as exc:
            out["print"] = {"status": "FAILED", "why": str(exc)}
        clock.lap("print_check")
    out["seconds"] = clock.parts
    return res
