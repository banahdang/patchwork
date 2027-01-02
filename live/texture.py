"""L-012: the photos themselves on the mesh. numpy, scipy and PIL.

0. **Fine alignment**: poses that are good enough for the surface are still some pixels off for a picture (0.5 degrees = 4 pixels). Every photo is turned and shifted a little until the photos agree
   about the brightness of the surface points they share (after Zhou and Koltun, "Color Map Optimization", 2014, the rigid part). Only the texture uses these poses.
1. **Which photo**: every triangle is looked up in every photo. A photo counts where its own depth map says that it saw this surface there (not something in front of it, not something behind), from
   the front rather than from the side, near rather than far, and where the picture is sharp; photos whose colour there differs from that of the others (somebody walked by) count less. Neighbouring triangles are then
   pulled to the same photo, so that there are few seams.
2. **Patches**: connected triangles with one photo are one patch, and the patch in the atlas is that piece of the photo: nothing is resampled through the triangles.
3. **Seams**: where two patches meet, both should have the same brightness. One smooth correction per patch is solved for all seams at once (after Waechter et al., "Let There Be Color!", 2014, sec. 4).
4. **Atlas**: patches packed in rows; one scale for all of them so that they fit. What no photo saw gets the colours of its surroundings.

The atlas shows pieces of the photos: treat it like a photo."""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix, diags
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import cg
from scipy.spatial import cKDTree

from live import clean as cl
from live.dense import face_normals
from live.mesh import Clock

SIZES = (1024, 2048, 4096, 8192)
KEEP = 6  # photos remembered per triangle
PAD = 2  # texels round a patch
TILE = 6  # texels of a pair of triangles nobody saw
ROUNDS = 12


def project(P: np.ndarray, k, M: np.ndarray) -> tuple:
    """World points -> (x, y in pixels of the photo (0..W), depth). ``k`` = fx, fy, cx, cy in pixels, ``M`` = CV camera to world."""
    X = (P - M[:3, 3]) @ M[:3, :3]
    z = np.where(X[:, 2] > 1e-6, X[:, 2], np.nan)
    return k[0] * X[:, 0] / z + k[2], k[1] * X[:, 1] / z + k[3], z


def sharpness(grey: np.ndarray) -> float:
    """Spread of the Laplacian relative to the contrast of the picture: comparable between photos of one place."""
    g = ndimage.gaussian_filter(grey.astype(np.float32), 0.7)
    return float(np.sqrt(ndimage.laplace(g).var() / max(1e-6, (g - ndimage.gaussian_filter(g, 8)).var())))


def choose(V: np.ndarray, T: np.ndarray, d: dict, photos: list, K: np.ndarray, tol: float, clock: Clock, tell=lambda x: None, M: Optional[np.ndarray] = None) -> tuple:
    """-> (candidates (m, KEEP) photo index or -1, their score, colour of the centre in each)."""
    N, _ = face_normals(V, T)
    X = V[T].mean(1)
    m, n = len(T), len(photos)
    M = cl.cv_poses(d["c2w"]) if M is None else M
    who, val, col = np.full((m, KEEP), -1, np.int16), np.zeros((m, KEEP), np.float32), np.zeros((m, KEEP, 3), np.float32)
    sh = np.array([sharpness(np.asarray(p.convert("L"))) for p in photos])
    sh = np.clip(sh / max(1e-9, np.median(sh)), 0.3, 1.5)
    z0 = float(np.median(d["z"][d["z"] > 0][::101]))
    for j in range(n):
        W, H = photos[j].size
        x, y, q = project(X, K[j], M[j])
        b = 0.015 * W
        with np.errstate(invalid="ignore"):
            i = np.flatnonzero((x > b) & (y > b) & (x < W - b) & (y < H - b))
        cam = d["cam"][j]
        c, r = (x[i] - K[j][2]) / K[j][0] * cam[0] + cam[2], (y[i] - K[j][3]) / K[j][1] * cam[1] + cam[3]
        h, w = d["z"][j].shape
        c, r = np.rint(c).astype(int), np.rint(r).astype(int)
        k = (c >= 0) & (r >= 0) & (c < w) & (r < h)
        i, c, r = i[k], c[k], r[k]
        lo, hi, _ = cl.near_far(d["z"][j])
        lo, hi = lo[r, c], hi[r, c]
        k = (lo > 0) & (lo > q[i] - tol - 0.01 * q[i]) & (hi < q[i] + 2 * tol + 0.02 * q[i])  # nothing in front of it nearby: the edge of a chair must not end up on the wall
        i = i[k]
        e = M[j][:3, 3] - X[i]
        cos = (e * N[i]).sum(1) / np.linalg.norm(e, axis=1)
        k = cos > 0.15
        i, cos = i[k], cos[k]
        edge = np.minimum(np.minimum(x[i], W - x[i]) / W, np.minimum(y[i], H - y[i]) / H)
        s = (cos * (z0 / q[i]) ** 2 * sh[j] ** 2 * np.clip(edge / 0.08, 0.4, 1.0)).astype(np.float32)
        worst = val[i].argmin(1)
        k = s > val[i, worst]
        i, worst, s = i[k], worst[k], s[k]
        who[i, worst], val[i, worst] = j, s
        small = _small(photos[j], 2)
        col[i, worst] = small[np.clip(y[i] / 2, 0, small.shape[0] - 1).astype(int), np.clip(x[i] / 2, 0, small.shape[1] - 1).astype(int)]
        clock.look()
        tell((j + 1) / n)
    # a photo that shows another colour here than the others do: something moved, or it is wrongly placed
    a = np.where(who[..., None] >= 0, col, np.nan)
    many = (who >= 0).sum(1) >= 3
    if many.any():
        med = np.nanmedian(a[many], 1)
        off = np.abs(a[many] - med[:, None]).max(-1)
        val[many] *= np.exp(-np.nan_to_num(np.maximum(0, off - 25) / 20.0) ** 2).clip(0.02)
    return who, val, col


def visible(X: np.ndarray, N: np.ndarray, d: dict, j: int, M: np.ndarray, k, size, tol: float) -> np.ndarray:
    """Surface points (with normals) that photo ``j`` shows, by its own depth map."""
    W, H = size
    x, y, q = project(X, k, M)
    with np.errstate(invalid="ignore"):
        i = np.flatnonzero((x > 4) & (y > 4) & (x < W - 4) & (y < H - 4))
    cam, z = d["cam"][j], d["z"][j]
    c, r = np.rint((x[i] - k[2]) / k[0] * cam[0] + cam[2]).astype(int), np.rint((y[i] - k[3]) / k[1] * cam[1] + cam[3]).astype(int)
    ok = (c >= 0) & (r >= 0) & (c < z.shape[1]) & (r < z.shape[0])
    i, c, r = i[ok], c[ok], r[ok]
    dep = z[r, c]
    e = M[:3, 3] - X[i]
    return i[(dep > 0) & (np.abs(dep - q[i]) < tol + 0.01 * q[i]) & ((e * N[i]).sum(1) > 0.3 * np.linalg.norm(e, axis=1))]


def align(V: np.ndarray, T: np.ndarray, d: dict, photos: list, K: np.ndarray, tol: float, clock: Clock, most: int = 40_000, tell=lambda x: None) -> tuple:
    """Step 0 -> (CV poses for the photos, info)."""
    from scipy.spatial.transform import Rotation

    N, A = face_normals(V, T)
    f = np.random.default_rng(0).choice(len(T), min(most, 4 * len(T)), p=A / A.sum())  # evenly over the surface
    w = np.random.default_rng(1).dirichlet([1, 1, 1], len(f))
    X, N = (V[T[f]] * w[..., None]).sum(1), N[f]
    M0 = cl.cv_poses(d["c2w"])
    M, n = M0.copy(), len(photos)
    see = [visible(X, N, d, j, M[j], K[j], photos[j].size, tol) for j in range(n)]
    cnt = np.bincount(np.concatenate(see), minlength=len(X))
    see = [i[cnt[i] >= 2] for i in see]
    z0 = float(np.median(d["z"][d["z"] > 0][::101]))
    grey = [np.asarray(p.convert("L"), np.float32) for p in photos]
    prior = np.r_[[1 / np.radians(0.5) ** 2] * 3, [1 / (0.01 * z0) ** 2] * 3]
    hist = []
    plan = (6.0, 6.0, 3.0, 3.0, 3.0, 1.5, 1.5, 1.0, 1.0)
    for it, blur in enumerate(plan):
        if it == 0 or blur != plan[it - 1]:
            I = [ndimage.gaussian_filter(g, blur) for g in grey]
            D = [(np.gradient(g, axis=1), np.gradient(g, axis=0)) for g in I]
        val, loc = [], []
        for j in range(n):
            x, y, z = project(X[see[j]], K[j], M[j])
            at = [np.nan_to_num(y) - 0.5, np.nan_to_num(x) - 0.5]
            v = ndimage.map_coordinates(I[j], at, order=1, mode="nearest")
            val.append(v), loc.append((at, x, y, z))
        for _ in range(3):  # the brightness of every photo as a whole, then the mean of each point
            S = np.bincount(np.concatenate(see), np.concatenate(val), len(X)) / np.maximum(cnt, 1)
            val = [v - np.median(v - S[i]) if len(i) else v for v, i in zip(val, see)]
        S = np.bincount(np.concatenate(see), np.concatenate(val), len(X)) / np.maximum(cnt, 1)
        r_all = np.concatenate([v - S[i] for v, i in zip(val, see)])
        hist.append(round(float(np.sqrt(np.mean(np.clip(r_all, -60, 60) ** 2))), 3))
        for j in range(n):
            i = see[j]
            if len(i) < 200:
                continue
            at, x, y, z = loc[j]
            gx, gy = (ndimage.map_coordinates(g, at, order=1, mode="nearest") for g in D[j])
            r = (val[j] - S[i]) * np.clip(cnt[i] / np.maximum(cnt[i] - 1, 1), 1, 2)
            Y = (X[i] - M[j][:3, 3]) @ M[j][:3, :3]
            px, py = gx * K[j][0] / Y[:, 2], gy * K[j][1] / Y[:, 2]
            g3 = np.stack([px, py, -(px * Y[:, 0] + py * Y[:, 1]) / Y[:, 2]], 1)  # of the brightness by the point, camera frame
            J = np.concatenate([np.cross(g3, Y), -g3], 1)  # the camera turns by w and moves by v (both in its own frame)
            s2 = np.maximum(np.median(np.abs(r)) * 1.5, 2.0)
            h = 1.0 / np.maximum(1.0, np.abs(r) / s2) / s2 ** 2 * min(1.0, 2000 / len(i)) * np.isfinite(J).all(1)
            J, r = np.nan_to_num(J), np.nan_to_num(r)
            o = M0[j][:3, :3].T @ M[j][:3, :3]
            off = np.r_[Rotation.from_matrix(o).as_rotvec(), M[j][:3, :3].T @ (M[j][:3, 3] - M0[j][:3, 3])]
            q = np.linalg.solve((J * h[:, None]).T @ J + np.diag(prior), -(J * h[:, None]).T @ r - prior * off)
            M[j][:3, 3] += M[j][:3, :3] @ q[3:]
            M[j][:3, :3] = M[j][:3, :3] @ Rotation.from_rotvec(q[:3]).as_matrix()
        clock.look()
        tell((it + 1) / len(plan))
    turn = np.degrees(np.linalg.norm(Rotation.from_matrix(np.einsum("nji,njk->nik", M0[:, :3, :3], M[:, :3, :3])).as_rotvec(), axis=1))
    far = (turn > 1.5) | (np.linalg.norm(M[:, :3, 3] - M0[:, :3, 3], axis=1) > 0.03 * z0)  # slipped along something that repeats
    M[far], turn[far] = M0[far], 0
    return M, {"photos_put_back": int(far.sum()), "difference_by_round": hist, "turned_deg_median": round(float(np.median(turn)), 3), "turned_deg_max": round(float(turn.max()), 3)}


def _small(im, by: int) -> np.ndarray:
    from PIL import Image

    return np.asarray(im.resize((max(1, im.size[0] // by), max(1, im.size[1] // by)), Image.BOX), np.float32)


def neighbours(T: np.ndarray) -> np.ndarray:
    """(pairs, 2) triangles that share an edge."""
    n = int(T.max()) + 1
    h = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    k = h.min(1) * n + h.max(1)
    o = np.argsort(k, kind="stable")
    s = np.flatnonzero(k[o][1:] == k[o][:-1])
    f = np.tile(np.arange(len(T)), 3)[o]
    return np.stack([f[s], f[s + 1]], 1)


def agree(who: np.ndarray, val: np.ndarray, E: np.ndarray, pull: float = 0.45) -> np.ndarray:
    """Photo per triangle (-1 = none): its own score against the wish to have the same as the neighbours."""
    m = len(who)
    s = np.where(who >= 0, np.log(np.maximum(val, 1e-9) / np.maximum(val.max(1, keepdims=True), 1e-9)), -np.inf)
    lab = np.where((who >= 0).any(1), who[np.arange(m), s.argmax(1)], -1)
    a, b = np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]]
    rng = np.random.default_rng(0)
    for k in range(ROUNDS):
        same = np.zeros(who.shape, np.float32)
        for c in range(who.shape[1]):
            same[:, c] = np.bincount(a, lab[b] == who[a, c], m)
        g = np.where(who >= 0, s + pull * min(4, 1 + k / 2) * same, -np.inf)
        new = np.where((who >= 0).any(1), who[np.arange(m), g.argmax(1)], -1)
        half = rng.random(m) < 0.6  # not all at once: two neighbours would swap for ever
        lab = np.where(half, new, lab)
    return lab


def patches(lab: np.ndarray, E: np.ndarray) -> np.ndarray:
    k = (lab[E[:, 0]] == lab[E[:, 1]])
    _, p = connected_components(coo_matrix((np.ones(k.sum()), (E[k, 0], E[k, 1])), shape=(len(lab),) * 2), directed=False)
    return p


def pack(w: np.ndarray, h: np.ndarray, size: int) -> Optional[tuple]:
    """Rows of falling height -> (x, y) or None if they do not fit. What comes later is lower and goes to the free end of a row it fits into."""
    o = np.argsort(-h, kind="stable")
    X, Y = np.zeros(len(w), np.int64), np.zeros(len(w), np.int64)
    rows = []
    y = 0
    from bisect import bisect_left

    free: list = []  # (width left, row) sorted
    for i in o:
        wi, hi = int(w[i]), int(h[i])
        if wi > size:
            return None
        k = bisect_left(free, (wi, -1))
        if k < len(free):
            left, r = free.pop(k)
            X[i], Y[i] = size - left, rows[r]
            if left - wi > 3:
                j = bisect_left(free, (left - wi, r))
                free.insert(j, (left - wi, r))
            continue
        if y + hi > size:
            return None
        X[i], Y[i] = 0, y
        rows.append(y)
        j = bisect_left(free, (size - wi, len(rows) - 1))
        free.insert(j, (size - wi, len(rows) - 1))
        y += hi
    return X, Y


def bake(V: np.ndarray, T: np.ndarray, d: dict, photos: list, K: np.ndarray, size: int, tol: float, clock: Clock, tell=lambda step, x: None, level: bool = True) -> dict:
    """-> {"image" (S, S, 3) uint8, "uv" (3 m, 2) per triangle corner with v = 0 at the bottom, "colors" per vertex, "info"}. ``photos``: PIL pictures in the order of ``d["ids"]``,
    ``K``: their fx, fy, cx, cy in pixels."""
    from PIL import Image

    m = len(T)
    M, fit = align(V, T, d, photos, K, tol, clock, tell=lambda x: tell("photos", 0.6 * x))
    clock.lap("texture_align")
    who, val, _ = choose(V, T, d, photos, K, tol, clock, lambda x: tell("photos", 0.6 + 0.4 * x), M)
    clock.lap("texture_choose")
    E = neighbours(T)
    lab = agree(who, val, E)
    p = patches(lab, E)
    # small patches go to the photo round them, if that one sees them
    for _ in range(6):
        cnt = np.bincount(p)
        small = cnt[p] < 40
        a, b = np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]]
        k = small[a] & (lab[a] != lab[b]) & (lab[b] >= 0) & (who[a] == lab[b][:, None]).any(1)
        if not k.any():
            break
        lab[a[k]] = lab[b[k]]
        p = patches(lab, E)
    clock.lap("texture_labels")
    seen = lab >= 0
    px = np.zeros((m, 3, 2), np.float64)
    for j in np.unique(lab[seen]):
        f = np.flatnonzero(lab == j)
        x, y, _ = project(V[T[f]].reshape(-1, 3), K[j], M[j])
        W, H = photos[j].size
        px[f] = np.stack([np.nan_to_num(x).clip(0, W), np.nan_to_num(y).clip(0, H)], 1).reshape(-1, 3, 2)
    f = np.flatnonzero(seen)
    u, c = np.unique(p[f], return_inverse=True)
    lo, hi = np.full((len(u), 2), np.inf), np.full((len(u), 2), -np.inf)
    np.minimum.at(lo, c, px[f].min(1)), np.maximum.at(hi, c, px[f].max(1))
    lab_c = np.zeros(len(u), int)
    lab_c[c] = lab[f]
    un = np.flatnonzero(~seen)
    per = size // TILE
    strip = -(-((len(un) + 1) // 2) // per) * TILE if len(un) else 0
    room = size - strip
    a, b, got = 0.02, 1.0, None
    for k in range(12):  # the largest scale at which everything fits
        s = b if k == 0 else 0.5 * (a + b)
        wh = np.ceil((hi - lo) * s).astype(int) + 2 * PAD + 1
        at = _pack_in(wh, size, room) if len(u) else (np.zeros(0, int), np.zeros(0, int))
        if at is not None:
            a, got = s, (s, wh, at)
            if k == 0:
                break
        else:
            b = s
    if got is None:
        raise ValueError("the patches do not fit: a larger texture or fewer triangles")
    s, wh, (X, Y) = got
    clock.lap("texture_pack")
    img = np.zeros((size, size, 3), np.uint8)
    o = np.argsort(lab_c, kind="stable")
    for i in o:
        im = photos[lab_c[i]]
        W, H = im.size
        w, h = int(wh[i, 0]), int(wh[i, 1])
        # texel (PAD + t) has its centre at photo pixel lo + (t + 0.5) / s: the same rule as the uv below
        x0, y0 = lo[i, 0] - PAD / s, lo[i, 1] - PAD / s
        x1, y1 = x0 + w / s, y0 + h / s
        bx = (max(0.0, x0), max(0.0, y0), min(float(W), x1), min(float(H), y1))
        tx0, ty0 = int(round((bx[0] - x0) * s)), int(round((bx[1] - y0) * s))
        tw, th = max(1, min(w - tx0, int(round((bx[2] - bx[0]) * s)))), max(1, min(h - ty0, int(round((bx[3] - bx[1]) * s))))
        tile = np.asarray(im.resize((tw, th), Image.BICUBIC if s > 0.99 else Image.LANCZOS, box=bx))
        if (tw, th) != (w, h):
            tile = np.pad(tile, ((ty0, h - ty0 - th), (tx0, w - tx0 - tw), (0, 0)), mode="edge")
        img[Y[i]: Y[i] + h, X[i]: X[i] + w] = tile
    clock.lap("texture_copy")
    tx = np.zeros((m, 3, 2))  # texel coordinates, 0..size from the top left corner
    tx[f] = (px[f] - lo[c][:, None]) * s + PAD + np.stack([X[c], Y[c]], 1)[:, None]
    # colours at the corners, per patch
    key = (p[f][:, None] * len(V) + T[f]).ravel()
    node, inv = np.unique(key, return_inverse=True)
    nv = node % len(V)
    at = np.zeros((len(node), 2))
    at[inv] = tx[f].reshape(-1, 2)
    raw = img.astype(np.float32)
    smooth = np.stack([ndimage.uniform_filter(raw[..., k], 3) for k in range(3)], -1) if len(node) else raw
    yy, xx = np.clip(at[:, 1].astype(int), 0, size - 1), np.clip(at[:, 0].astype(int), 0, size - 1)
    F = smooth[yy, xx] if len(node) else np.zeros((0, 3))
    del smooth
    before = after = None
    G = np.zeros_like(F)
    if len(node):
        if level:
            G, before, after = _level(F, nv, inv.reshape(-1, 3), clock)
        raw, there = _add(raw, tx[f], G[inv].reshape(-1, 3, 3), clock)
        raw = _blank(raw, there)  # only what lies on the mesh stays of a photo, not the rest of the rectangle it was cut out in
    clock.lap("texture_seams")
    sums, cnt = np.stack([np.bincount(nv, (F + G)[:, k], len(V)) for k in range(3)], 1), np.bincount(nv, minlength=len(V))
    C = np.full((len(V), 3), 128.0)
    k = cnt > 0
    C[k] = sums[k] / cnt[k][:, None]
    if k.any() and not k.all():
        C[~k] = C[k][cKDTree(V[k]).query(V[~k])[1]]
    C = C.round().clip(0, 255).astype(np.uint8)
    if len(un):
        _tiles(raw, tx, un, C[T[un]].astype(np.float32), size, room, per)
    image = raw.round().clip(0, 255).astype(np.uint8)
    uv = np.stack([tx[..., 0] / size, 1 - tx[..., 1] / size], -1).reshape(-1, 2).clip(0, 1)
    p1, p2 = tx[f][:, 1] - tx[f][:, 0], tx[f][:, 2] - tx[f][:, 0]
    used = np.abs(p1[:, 0] * p2[:, 1] - p1[:, 1] * p2[:, 0]).sum() / 2 / size ** 2
    A = face_normals(V, T)[1]
    clock.lap("texture_write")
    return {"image": image, "uv": uv, "colors": C, "poses": M, "info": {"size": size, "patches": int(len(u)), "scale_of_photo": round(float(s), 3), "used_area": round(float(used), 3), "photos_used": int(len(np.unique(lab_c))),
                                                           "seen_area": round(float(A[seen].sum() / A.sum()), 4), "alignment": fit, "seam_step_before": before, "seam_step_after": after}}


def _pack_in(wh, size, room):
    r = pack(wh[:, 0], wh[:, 1], size)
    if r is None or (r[1] + wh[:, 1]).max() > room:
        return None
    return r


def _level(F: np.ndarray, nv: np.ndarray, tri: np.ndarray, clock: Clock, inside: float = 0.3) -> tuple:
    """One additive correction per (patch, vertex): equal colours across the seams, little change inside a patch. -> (G, median step before, after) in 0..255."""
    n = len(F)
    o = np.argsort(nv, kind="stable")
    same = np.flatnonzero(nv[o][1:] == nv[o][:-1])
    a, b = o[same], o[same + 1]
    if not len(a):
        return np.zeros_like(F), 0.0, 0.0
    e = np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]])
    e = e[np.unique(e.min(1) * n + e.max(1), return_index=True)[1]]
    i, j = np.r_[a, e[:, 0]], np.r_[b, e[:, 1]]
    w = np.r_[np.ones(len(a)), np.full(len(e), inside)]
    L = coo_matrix((np.r_[-w, -w], (np.r_[i, j], np.r_[j, i])), shape=(n, n)).tocsr()
    A = L + diags(-np.asarray(L.sum(1)).ravel() + 1e-3)
    D = F[b] - F[a]
    big = np.abs(D).max(1) > 90  # not brightness: two different things
    D = np.where(big[:, None], 0, D)
    G = np.zeros_like(F)
    P = diags(1.0 / A.diagonal())
    for k in range(F.shape[1]):
        rhs = np.bincount(a, D[:, k], n) - np.bincount(b, D[:, k], n)
        G[:, k] = cg(A, rhs, rtol=1e-4, maxiter=400, M=P)[0]
        clock.look()
    step = lambda Q: float(np.median(np.abs(Q[a] - Q[b]).max(1)))  # noqa: E731
    return np.clip(G, -70, 70), round(step(F), 2), round(step(F + G), 2)


def _add(img: np.ndarray, tx: np.ndarray, G: np.ndarray, clock: Clock) -> np.ndarray:
    """Adds the correction, linear in every triangle, to the texels of the triangles and to a margin round them."""
    size = img.shape[0]
    field, there = np.zeros(img.shape, np.float32), np.zeros(img.shape[:2], bool)
    lo = np.floor(tx.min(1)).astype(int) - 1
    ext = (np.ceil(tx.max(1)).astype(int) + 1 - lo).max(1)
    d1, d2 = tx[:, 1] - tx[:, 0], tx[:, 2] - tx[:, 0]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    ok = np.abs(det) > 1e-9
    h = np.abs(det) / np.maximum(np.stack([np.linalg.norm(tx[:, 2] - tx[:, 1], axis=1), np.linalg.norm(d2, axis=1), np.linalg.norm(d1, axis=1)], 1).max(1), 1e-9)  # least height, texels
    for margin in (True, False):
        s0 = 0
        for s in (4, 6, 8, 12, 16, 24, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192):
            q = np.flatnonzero((ext > s0) & (ext <= s) & ok)
            s0 = s
            if not len(q):
                continue
            g = np.arange(s)
            for part in np.array_split(q, max(1, len(q) * s * s // 4_000_000)):
                y, x = lo[part, 1][:, None, None] + g[:, None], lo[part, 0][:, None, None] + g
                X, Y = x + 0.5 - tx[part, 0, 0][:, None, None], y + 0.5 - tx[part, 0, 1][:, None, None]
                e = det[part][:, None, None]
                b1 = (X * d2[part, 1][:, None, None] - Y * d2[part, 0][:, None, None]) / e
                b2 = (Y * d1[part, 0][:, None, None] - X * d1[part, 1][:, None, None]) / e
                b0 = 1 - b1 - b2
                slack = (1.8 / np.maximum(h[part], 0.5))[:, None, None] if margin else 1e-6
                k = (np.minimum(np.minimum(b0, b1), b2) >= -slack) & (x >= 0) & (y >= 0) & (x < size) & (y < size)
                i, r, c = np.nonzero(k)
                w = np.stack([b0[k], b1[k], b2[k]], 1)
                if margin:
                    w = w.clip(0)
                    w /= w.sum(1, keepdims=True)
                field[y[i, r, 0], x[i, 0, c]] = (w[..., None] * G[part][i]).sum(1)
                if margin:
                    there[y[i, r, 0], x[i, 0, c]] = True
            clock.look()
    return img + field, there


def _blank(img: np.ndarray, there: np.ndarray, by: int = 16) -> np.ndarray:
    """Everything outside the triangles becomes a soft mix of the colours near by: nothing bleeds in when a viewer shrinks the texture, and the file gets smaller."""
    size = img.shape[0]
    n = size // by
    w = there.reshape(n, by, n, by).mean((1, 3), dtype=np.float32)
    low = np.stack([np.where(there, img[..., k], 0).reshape(n, by, n, by).mean((1, 3)) for k in range(3)], -1)  # times w
    out = np.full(low.shape, 128.0, np.float32)
    for s in (16, 4, 1, 0):  # from far to near: the nearest colours win
        gw = ndimage.gaussian_filter(w, s) if s else w
        k = gw > 0.02
        g = np.stack([ndimage.gaussian_filter(low[..., c], s) if s else low[..., c] for c in range(3)], -1)
        out[k] = g[k] / gw[k][:, None]
    low = out
    return np.where(there[..., None], img, low.repeat(by, 0).repeat(by, 1))


def _tiles(img: np.ndarray, tx: np.ndarray, un: np.ndarray, C: np.ndarray, size: int, top: int, per: int) -> None:
    """Triangles nobody saw: two to a small square, filled from their three vertex colours (as ``live.mesh_files.atlas``)."""
    s = TILE
    L = s - 3
    k = np.arange(len(un))
    ox, oy, odd = (k // 2 % per) * s, top + (k // 2 // per) * s, (k % 2 == 1)
    y, x = np.mgrid[0:s, 0:s]
    for half in (0, 1):
        q = C[half::2]
        a, b = (x, y) if half == 0 else (s - 1 - x, s - 1 - y)
        pic = q[:, 0][:, None, None] + (a / L)[..., None] * (q[:, 1] - q[:, 0])[:, None, None] + (b / L)[..., None] * (q[:, 2] - q[:, 0])[:, None, None]
        m = (x + y < s) if half == 0 else (x + y >= s)
        yy, xx = oy[half::2][:, None] + y[m], ox[half::2][:, None] + x[m]
        img[yy, xx] = pic[:, m]
    dx, dy = np.array([0, L, 0]), np.array([0, 0, L])
    o = odd[:, None]
    tx[un] = np.stack([ox[:, None] + np.where(o, s - 1 - dx, dx) + 0.5, oy[:, None] + np.where(o, s - 1 - dy, dy) + 0.5], -1)
