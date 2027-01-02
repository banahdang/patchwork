"""L-012: a finer surface than ``live.mesh.surface``: out of the cleaned depth maps of ``live.final`` at their full lattice, on a grid of up to 1.2 x 10^8 cells, large walls and floors made flat, then
thinned to a number of triangles where the surface is flat and not where it is not. numpy and scipy only. Everything works in the frame of the set it is given.

* **fuse**: as ``live.mesh.fuse`` (same signed distance, same rule for two frames), but the cells are worked through in blocks of 8 x 8 x 8 and a frame only touches the blocks in front of it.
* **flatten**: planes that carry at least ``share`` of the surface are found, and vertices that lie on one within ``tol`` and whose triangles face the same way are moved onto it. Things that stand
  out farther, or face another way, stay as they are.
* **simplify**: edges collapse in the order of their quadric error, many at a time (no two next to each other). A flat wall costs nothing, so the triangles that are left go to what has a shape."""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix

from live import clean as cl
from live.mesh import MIN_VIEWS, Clock, MeshError, areas, check, compact, nets, pieces, smooth, tidy  # noqa: F401

QUALITY = {  # cells along the longest edge at most, triangles at most, share of the area below which a separate piece goes
    "standard": {"res": 420, "triangles": 300_000, "piece": 0.004, "voxels": 60_000_000},
    "fine": {"res": 700, "triangles": 800_000, "piece": 0.002, "voxels": 120_000_000}}
BLOCK = 8
DEBUG = False
RAW_MOST = 6_000_000  # triangles before thinning: about 2.5 GB


def fuse(d: dict, T: np.ndarray, lo: np.ndarray, dims: tuple, voxel: float, trunc: float, band: np.ndarray, clock: Clock, tell=lambda x: None) -> np.ndarray:
    """-> signed distance on the dense grid (float32, NaN = not measured by ``MIN_VIEWS`` frames). ``dims`` are multiples of ``BLOCK``."""
    b = BLOCK
    bd = tuple(n // b for n in dims)
    has = band.reshape(bd[0], b, bd[1], b, bd[2], b).any((1, 3, 5))
    blocks = np.stack(np.nonzero(has), 1)
    cell = np.stack(np.meshgrid(*[np.arange(b)] * 3, indexing="ij"), -1).reshape(-1, 3)
    origin = blocks * b
    nb = len(blocks)
    S, W, N = np.zeros((nb, b ** 3), np.float32), np.zeros((nb, b ** 3), np.float32), np.zeros((nb, b ** 3), np.uint8)
    centre = (origin + (b - 1) / 2) * voxel + lo
    rad = voxel * b * 3 ** 0.5 / 2
    off = (cell * voxel).astype(np.float32)
    zmid = float(np.median(d["z"][d["z"] > 0][::101]))
    h, w = d["z"].shape[1:]
    conf = d.get("conf")
    for n, (z, cam, M) in enumerate(zip(d["z"], d["cam"], T)):
        if not (z > 0).any():
            continue
        fx, fy, cx, cy = (float(x) for x in cam)
        X = (centre - M[:3, 3]) @ M[:3, :3]
        q = np.maximum(X[:, 2], 1e-6)
        m = rad / q
        far = float(z.max()) + trunc + rad
        k = np.flatnonzero((X[:, 2] > 0) & (X[:, 2] < far) & (fx * X[:, 0] / q + cx > -1 - fx * m * 1.6) & (fx * X[:, 0] / q + cx < w + fx * m * 1.6)
                           & (fy * X[:, 1] / q + cy > -1 - fy * m * 1.6) & (fy * X[:, 1] / q + cy < h + fy * m * 1.6))
        for part in np.array_split(k, max(1, len(k) // 4000)):
            if not len(part):
                continue
            P = ((origin[part] * voxel + lo).astype(np.float32)[:, None] + off).reshape(-1, 3)
            i, dep, s, r, c = _sdf(P, z, cam, M)
            keep = s > -trunc
            i, s, dep, r, c = i[keep], s[keep], dep[keep], r[keep], c[keep]
            wt = np.clip((zmid / dep) ** 2, 0.1, 4.0)
            if conf is not None:
                wt = wt * (0.3 + conf[n][r, c] / 365.0)
            bi, ci = part[i // b ** 3], i % b ** 3
            S[bi, ci] += wt * np.minimum(s, trunc)
            W[bi, ci] += wt
            N[bi, ci] += s < trunc
        clock.look()
        tell((n + 1) / len(d["z"]))
    ok = (W > 0) & (N >= min(MIN_VIEWS, len(d["z"])))
    f = np.full(dims, np.nan, np.float32)
    at = origin[:, None] + cell
    bi, ci = np.nonzero(ok)
    p = at[bi, ci]
    f[p[:, 0], p[:, 1], p[:, 2]] = S[ok] / W[ok]
    return f


def _sdf(P: np.ndarray, z: np.ndarray, cam, M: np.ndarray) -> tuple:
    """(index, depth there, depth minus own depth, row, column): the depth is interpolated on one surface, and is the nearest cell's between two."""
    X = (P - M[:3, 3].astype(np.float32)) @ M[:3, :3].astype(np.float32)
    fx, fy, cx, cy = (np.float32(x) for x in cam)
    with np.errstate(divide="ignore", invalid="ignore"):
        c, r = fx * X[:, 0] / X[:, 2] + cx, fy * X[:, 1] / X[:, 2] + cy
    h, w = z.shape
    i = np.flatnonzero((X[:, 2] > 1e-6) & (c > -0.5) & (r > -0.5) & (c < w - 0.5) & (r < h - 0.5))
    q, c, r = X[i, 2], c[i], r[i]
    rn, cn = np.rint(r).astype(np.int32), np.rint(c).astype(np.int32)
    near = z[rn, cn]
    k = near > 0
    i, q, c, r, rn, cn, near = (x[k] for x in (i, q, c, r, rn, cn, near))
    r0, c0 = np.clip(r.astype(np.int32), 0, h - 2), np.clip(c.astype(np.int32), 0, w - 2)
    a, b = np.clip(r - r0, 0, 1), np.clip(c - c0, 0, 1)
    z0, z1, z2, z3 = z[r0, c0], z[r0, c0 + 1], z[r0 + 1, c0], z[r0 + 1, c0 + 1]
    lo, hi = np.minimum(np.minimum(z0, z1), np.minimum(z2, z3)), np.maximum(np.maximum(z0, z1), np.maximum(z2, z3))
    dep = np.where((lo > 0) & (hi - lo < 0.05 * hi), (1 - a) * ((1 - b) * z0 + b * z1) + a * ((1 - b) * z2 + b * z3), near)
    return i, dep, dep - q, rn, cn


def surface(d: dict, clock: Clock, quality: str = "standard", flat: bool = True, tell=lambda step, x: None) -> tuple:
    """-> (V, T, info) in the world of ``d``."""
    Q = QUALITY[quality]
    T = cl.cv_poses(d["c2w"])
    sub = max(1, int((d["z"].shape[1] * d["z"].shape[2] / 12_000) ** 0.5))
    P = np.concatenate([cl.world(z[::sub, ::sub], c / sub, M) for z, c, M in zip(d["z"], d["cam"], T)])
    if len(P) < 500:
        raise MeshError("too few depth values")
    lo, hi = np.percentile(P, [0.5, 99.5], axis=0)
    pad = 0.05 * (hi - lo).max()
    lo, hi = np.maximum(P.min(0), lo - pad), np.minimum(P.max(0), hi + pad)
    L = float((hi - lo).max())
    zmid = float(np.median(d["z"][d["z"] > 0][::101]))
    cell = zmid / float(np.median(d["cam"][:, 0]))
    voxel = max(L / Q["res"], cell)
    asked = voxel
    for _ in range(6):
        trunc = max(3.0 * voxel, 0.02 * zmid)
        k = int(np.ceil(trunc / voxel)) + 1
        dims = tuple(int(np.ceil(n / BLOCK)) * BLOCK for n in np.ceil((hi - lo) / voxel).astype(int) + 2 * k + 3)
        if np.prod(dims, dtype=float) <= Q["voxels"]:
            break
        voxel *= 1.03 * (np.prod(dims, dtype=float) / Q["voxels"]) ** (1 / 3)
    for _ in range(4):
        g0 = lo - (k + 1) * voxel
        band = _band(d, T, g0, dims, voxel, k)
        clock.lap("grid")
        f = fuse(d, T, g0, dims, voxel, trunc, band, clock, lambda x: tell("fuse", x))
        del band
        clock.lap("fuse")
        n = _count(f, 0.9 * trunc)
        if n <= RAW_MOST:
            break
        voxel *= 1.05 * (n / RAW_MOST) ** 0.5
        trunc = max(3.0 * voxel, 0.02 * zmid)
        k = int(np.ceil(trunc / voxel)) + 1
        dims = tuple(int(np.ceil(n / BLOCK)) * BLOCK for n in np.ceil((hi - lo) / voxel).astype(int) + 2 * k + 3)
    V, F = nets(f, 0.9 * trunc)
    del f
    if len(F) < 100:
        raise MeshError("no surface that at least two pictures agree on")
    V, F, gone = tidy(V, F, Q["piece"])
    if len(F) < 100:
        raise MeshError("no connected surface")
    V = smooth(V, F, 3) * voxel + g0
    raw = len(F)
    clock.lap("surface")
    planes: list = []
    if flat:
        V, planes = flatten(V, F, 0.012 * zmid, clock)
        clock.lap("flatten")
    if len(F) > Q["triangles"]:
        V, F = simplify(V, F, Q["triangles"], clock, lambda x: tell("simplify", x))
        V, F, more = tidy(V, F, Q["piece"])
        gone += more
        clock.lap("simplify")
    return V, F, {"voxel": voxel, "voxel_asked": asked, "trunc": trunc, "grid": list(dims), "raw_triangles": raw, "removed_pieces": gone, "n_depth_values": int((d["z"] > 0).sum()),
                  "n_frames": len(d["z"]), "flat_planes": planes}


def _band(d, T, g0, dims, voxel, k) -> np.ndarray:
    """Cells within ``k`` cells of a measured point (by blocks, a little more than needed)."""
    near = np.zeros(tuple(n // BLOCK for n in dims), bool)
    s = max(1, int(BLOCK * voxel * float(np.median(d["cam"][:, 0])) / float(np.percentile(d["z"][d["z"] > 0][::101], 90)) / 3))  # at least 3 samples per block
    for z, c, M in zip(d["z"], d["cam"], T):
        P = (cl.world(z[::s, ::s], c / s, M) - g0) / (voxel * BLOCK)
        r = k / BLOCK
        for o in np.stack(np.meshgrid([-r, r], [-r, r], [-r, r]), -1).reshape(-1, 3) if r <= 1 else np.stack(np.meshgrid(*[np.linspace(-r, r, int(np.ceil(r)) * 2 + 1)] * 3), -1).reshape(-1, 3):
            i = np.floor(P + o).astype(int)
            i = i[((i >= 0) & (i < near.shape)).all(1)]
            near[i[:, 0], i[:, 1], i[:, 2]] = True
    return near.repeat(BLOCK, 0).repeat(BLOCK, 1).repeat(BLOCK, 2)


def _count(f: np.ndarray, flat: float) -> int:
    n = 0
    for ax in range(3):
        a = np.moveaxis(f, ax, 0)
        for s in range(0, a.shape[0] - 1, 64):
            p, q = a[s: s + 64], a[s + 1: s + 65]
            p = p[: len(q)]
            with np.errstate(invalid="ignore"):
                n += int(((p < 0) != (q < 0))[np.isfinite(p) & np.isfinite(q) & (np.minimum(np.abs(p), np.abs(q)) < flat)].sum())
    return 2 * n


# ====================================================================== large planes
def face_normals(V: np.ndarray, T: np.ndarray) -> tuple:
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    a = np.linalg.norm(n, axis=1)
    return n / np.maximum(a, 1e-30)[:, None], 0.5 * a


def find_planes(V: np.ndarray, T: np.ndarray, tol: float, share: float = 0.015, most: int = 24, seed: int = 0) -> list:
    """[(normal, offset, area)] of the planes that carry most of the surface, largest first."""
    N, A = face_normals(V, T)
    X = V[T].mean(1)
    s = np.random.default_rng(seed).choice(len(T), min(len(T), 60_000), p=A / A.sum())  # every draw stands for the same area
    N, X = N[s], X[s]
    left, out, total = np.ones(len(s), bool), [], float(A.sum())
    rng = np.random.default_rng(seed + 1)
    for _ in range(most):
        idx = np.flatnonzero(left)
        if len(idx) < share * len(s):
            break
        best = None
        for i in rng.choice(idx, min(60, len(idx)), replace=False):
            n = N[i]
            k = idx[(np.abs((X[idx] - X[i]) @ n) < tol) & (N[idx] @ n > 0.94)]
            if best is None or len(k) > len(best):
                best = k
        k = best
        for _ in range(4):
            if len(k) < 30:
                break
            c = X[k].mean(0)
            n = np.linalg.svd(X[k] - c, full_matrices=False)[2][2]
            n = n * np.sign((N[k] @ n).sum() or 1.0)
            k = idx[(np.abs((X[idx] - c) @ n) < tol) & (N[idx] @ n > 0.94)]
        if len(k) < max(30, share * len(s)):
            left[best] = False  # many small things in one line: not a wall
            if len(best) < 0.5 * share * len(s):
                break
            continue
        c = X[k].mean(0)
        n = np.linalg.svd(X[k] - c, full_matrices=False)[2][2]
        n = n * np.sign((N[k] @ n).sum() or 1.0)
        out.append((n, float(n @ c), total * len(k) / len(s)))
        left[idx[(np.abs(X[idx] @ n - n @ c) < 2.5 * tol) & (N[idx] @ n > 0.8)]] = False
    return out


def flatten(V: np.ndarray, T: np.ndarray, tol: float, clock: Optional[Clock] = None) -> tuple:
    """Vertices of large planes onto them. -> (V, [{normal, area_share, vertices, moved_median}])"""
    planes = find_planes(V, T, tol)
    V, info = V.copy(), []
    N, A = face_normals(V, T)
    X = V[T].mean(1)
    on = []
    for n, o, area in planes:
        f = (np.abs(X @ n - o) < 1.5 * tol) & (N @ n > 0.9)
        good, bad = np.bincount(T[f].ravel(), minlength=len(V)), np.bincount(T[~f].ravel(), minlength=len(V))
        v = np.flatnonzero((good > 0) & (np.abs(V @ n - o) < 1.5 * tol))
        on.append((v, np.clip(3.0 - 2.0 * np.abs(V[v] @ n - o) / tol, 0, 1) * np.where(bad[v] > good[v], 0.5, 1.0)))
        info.append({"normal": [round(float(x), 4) for x in n], "area_share": round(area / float(A.sum()), 4), "vertices": len(v), "moved_median": float(np.median(np.abs(V[v] @ n - o))) if len(v) else 0.0})
    for _ in range(3):  # where two planes meet, a vertex ends on both
        for (n, o, _), (v, w) in zip(planes, on):
            V[v] -= ((V[v] @ n - o) * w)[:, None] * n
        if clock:
            clock.look()
    return V, info


# ====================================================================== fewer triangles
def _quadrics(V: np.ndarray, T: np.ndarray, rim: np.ndarray, h: np.ndarray, own: np.ndarray) -> np.ndarray:
    """(n, 10) per vertex: the planes of its triangles by area; along an open rim also a plane upright on the triangle, so that the rim keeps its shape."""
    N, A = face_normals(V, T)
    out = np.zeros((len(V), 10))

    def add(n, d, w, idx):
        q = np.stack([n[:, 0] ** 2, n[:, 0] * n[:, 1], n[:, 0] * n[:, 2], n[:, 0] * d, n[:, 1] ** 2, n[:, 1] * n[:, 2], n[:, 1] * d, n[:, 2] ** 2, n[:, 2] * d, d ** 2], 1) * w[:, None]
        for k in range(10):
            out[:, k] += np.bincount(idx.ravel(), np.tile(q[:, k], idx.shape[0]), len(V))

    add(N, -(N * V[T[:, 0]]).sum(1), A, T.T)
    if rim.any():
        a, b = h[rim, 0], h[rim, 1]
        e = V[b] - V[a]
        n = np.cross(e, N[own[rim]])
        ln = np.linalg.norm(n, axis=1)
        n /= np.maximum(ln, 1e-30)[:, None]
        add(n, -(n * V[a]).sum(1), 2.0 * (e ** 2).sum(1), np.stack([a, b]))
    return out


def _err(q: np.ndarray, x: np.ndarray) -> np.ndarray:
    a, b, c = x[:, 0], x[:, 1], x[:, 2]
    return (q[:, 0] * a * a + 2 * q[:, 1] * a * b + 2 * q[:, 2] * a * c + 2 * q[:, 3] * a + q[:, 4] * b * b + 2 * q[:, 5] * b * c + 2 * q[:, 6] * b + q[:, 7] * c * c + 2 * q[:, 8] * c + q[:, 9])


def _solve(q: np.ndarray, reg: np.ndarray, mid: np.ndarray) -> np.ndarray:
    """(A + reg) x = reg mid - b for many symmetric 3 x 3 systems at once."""
    a, b, c, d, e, f = q[:, 0] + reg, q[:, 1], q[:, 2], q[:, 4] + reg, q[:, 5], q[:, 7] + reg
    r = reg[:, None] * mid - q[:, [3, 6, 8]]
    A, B, C = d * f - e * e, c * e - b * f, b * e - c * d
    D, E, F = a * f - c * c, b * c - a * e, a * d - b * b
    det = a * A + b * B + c * C
    det = np.where(np.abs(det) > 1e-300, det, 1e-300)
    return np.stack([A * r[:, 0] + B * r[:, 1] + C * r[:, 2], B * r[:, 0] + D * r[:, 1] + E * r[:, 2], C * r[:, 0] + E * r[:, 1] + F * r[:, 2]], 1) / det[:, None]


def simplify(V: np.ndarray, T: np.ndarray, target: int, clock: Optional[Clock] = None, tell=lambda x: None, rounds: int = 200) -> tuple:
    """Edge collapse until at most about ``target`` triangles are left. The surface stays a manifold where it was one."""
    o = V.mean(0)
    L = float(np.ptp(V, axis=0).max())
    V, T = (V - o) / L, T.copy()
    rng = np.random.default_rng(0)
    idle = 0
    n0, Q, blocked = len(T), None, np.zeros(0, np.int64)
    for it in range(rounds):
        if len(T) <= target:
            break
        n = len(V)
        h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
        key = h.min(1) * n + h.max(1)
        ek, first, inv, cnt = np.unique(key, return_index=True, return_inverse=True, return_counts=True)
        own = np.tile(np.arange(len(T)), 3)
        rim_h = cnt[inv] == 1
        if Q is None:
            Q = _quadrics(V, T, rim_h, h, own)
        a, b = ek // n, ek % n
        onrim = np.zeros(n, bool)
        onrim[h[rim_h].ravel()] = True
        ra, rb, re = onrim[a], onrim[b], cnt == 1
        q = Q[a] + Q[b]
        # the best place: where the sum of both quadrics is least; held near the edge, where flat areas leave it open
        mid = 0.5 * (V[a] + V[b])
        reg = 1e-3 * (q[:, 0] + q[:, 4] + q[:, 7]) + 1e-18
        x = _solve(q, reg, mid)
        ln = np.linalg.norm(V[a] - V[b], axis=1)
        away = np.linalg.norm(x - mid, axis=1) > 2 * ln
        x[away] = mid[away]
        x[ra & ~rb], x[rb & ~ra] = V[a][ra & ~rb], V[b][rb & ~ra]
        cost = np.maximum(_err(q, x), 0) + 1e-9 * ln ** 2 * (ln ** 2 + 1e-12)
        cost[(ra & rb & ~re) | (cnt > 2)] = np.inf
        if len(blocked):
            cost[np.isin(ek, blocked)] = np.inf
        good = np.isfinite(cost)
        if not good.any():
            break
        lim = np.partition(cost[good], min(int(0.45 * good.sum()), good.sum() - 1))[min(int(0.45 * good.sum()), good.sum() - 1)]
        rank = np.empty(len(cost), np.int64)
        rank[np.argsort(cost * np.exp(1.5 * rng.random(len(cost))), kind="stable")] = np.arange(len(cost))  # stirred a little: in a smooth field there are few least ones
        # the least of all edges that touch a neighbour: no two collapses share a triangle
        m1 = np.full(n, len(cost), np.int64)
        np.minimum.at(m1, a, rank), np.minimum.at(m1, b, rank)
        m2 = m1.copy()
        np.minimum.at(m2, a, m1[b]), np.minimum.at(m2, b, m1[a])
        s = np.flatnonzero((rank == m2[a]) & (rank == m2[b]) & good & (cost <= lim))
        # common neighbours: exactly the corners opposite the edge, else the collapse would pinch the surface
        adj = coo_matrix((np.ones(2 * len(ek), np.int8), (np.r_[a, b], np.r_[b, a])), shape=(n, n)).tocsr()
        common = np.asarray(adj[a[s]].multiply(adj[b[s]]).sum(1)).ravel()
        ok = common == cnt[s]
        bad = [ek[s[~ok]]]
        s = s[ok]
        to, where = np.arange(n), V.copy()
        who = np.full(n, -1)
        for k in range(2):  # the second time without those that would turn a triangle over
            to[:], where[:], who[:] = np.arange(n), V, -1
            to[b[s]] = a[s]
            where[a[s]] = where[b[s]] = x[s]
            who[a[s]] = who[b[s]] = np.arange(len(s))
            w = who[T].max(1)
            f = np.flatnonzero(w >= 0)
            gone = (to[T[f]][:, [0, 1, 2]] == to[T[f]][:, [1, 2, 0]]).any(1)
            f = f[~gone]
            A, B = V[T[f]], where[T[f]]
            n1, n2 = np.cross(A[:, 1] - A[:, 0], A[:, 2] - A[:, 0]), np.cross(B[:, 1] - B[:, 0], B[:, 2] - B[:, 0])
            l1, l2 = np.linalg.norm(n1, axis=1), np.linalg.norm(n2, axis=1)
            side = np.max([np.linalg.norm(B[:, i] - B[:, j], axis=1) for i, j in ((0, 1), (1, 2), (2, 0))], 0)
            turn = ((n1 * n2).sum(1) < 0.3 * l1 * l2) | (l2 < 0.02 * side ** 2)
            if k or not turn.any():
                break
            out = np.zeros(len(s), bool)
            out[w[f[turn]]] = True
            bad.append(ek[s[out]])
            s = s[~out]
        need = (len(T) - target) // 2 + 1
        if len(s) > need:  # the last round: only the cheapest
            s = s[np.argsort(rank[s])[:need]]
            to, where = np.arange(n), V.copy()
            to[b[s]] = a[s]
            where[a[s]] = where[b[s]] = x[s]
        idle = 0 if len(s) else idle + 1
        Q[a[s]] += Q[b[s]]
        V = where
        T = to[T]
        T = T[(T[:, 0] != T[:, 1]) & (T[:, 1] != T[:, 2]) & (T[:, 2] != T[:, 0])]
        u, j = np.unique(T, return_inverse=True)
        new = np.full(n, -1, np.int64)
        new[u] = np.arange(len(u))
        bk = np.concatenate([*bad, blocked]) if len(s) else np.concatenate(bad)
        p, r = new[to[bk // n]], new[to[bk % n]]
        k = (p >= 0) & (r >= 0) & (p != r)
        blocked = np.unique(np.minimum(p[k], r[k]) * len(u) + np.maximum(p[k], r[k]))
        if it % 12 == 11:
            blocked = blocked[:0]  # their surroundings have changed: another chance
        V, Q, T = V[u], Q[u], j.reshape(-1, 3)
        if clock:
            clock.look()
        if DEBUG:
            print(it, len(T), len(s))
        tell(min(1.0, (n0 - len(T)) / max(1, n0 - target)))
        if idle > 3:
            break
    return V * L + o, T
