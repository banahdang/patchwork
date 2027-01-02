"""L-012: what of the depth maps (and of a bare point map) is not there in the world: smeared edges, points in space that other pictures looked through, loose clumps.

A *set* is a dict of plain arrays, as ``live.final`` and ``live.material`` hand it round:
``ids`` (n,), ``z`` (n, h, w) depth in map units with 0 = none, ``conf`` (n, h, w) uint8 (share of this frame's pixels that are less sure, x 255), ``cam`` (n, 4) fx, fy, cx, cy in raster
cells (centres at whole numbers), ``c2w`` (n, 4, 4) canonical poses.

* **edges**: along a plane the inverse depth is a linear function of the pixel. Where it bends by more than ``bend``, or changes by more than ``slope`` from one cell to the next (a surface seen
  from the side), the pixel belongs to no surface for sure.
* **seen through**: a point is taken away when other pictures, at the place where they should see it, measured something clearly farther away, and more of them than agree with it.
  This takes away shifted pictures and things that moved, whether they lie outside or in the middle of the room. It cannot judge what only one direction ever saw: the view out of a window, the
  room behind a mirror.
* **clumps**: groups of points without a connection to the main body, smaller than a share of it. Also works on a point map without depth maps (``clump_mask``).

``STRENGTH`` has one set of limits per setting; they are chosen on the synthetic room and looked at on two real point maps, not tuned on ground truth."""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from contracts import conventions as cv

LEVELS = ("off", "light", "medium", "strong")
STRENGTH = {"light": {"bend": 0.10, "slope": 0.12, "grow": 0, "through": 3, "ratio": 2.0, "tol": 0.06, "lonely": 0, "clump": 0.005, "cell": 0.035, "conf": 0.05},
            "medium": {"bend": 0.05, "slope": 0.07, "grow": 1, "through": 2, "ratio": 1.0, "tol": 0.045, "lonely": 4, "clump": 0.03, "cell": 0.025, "conf": 0.10},
            "strong": {"bend": 0.035, "slope": 0.05, "grow": 1, "through": 2, "ratio": 0.5, "tol": 0.035, "lonely": 2, "clump": 0.10, "cell": 0.02, "conf": 0.20}}


def quantile_rank(c: np.ndarray, ok: np.ndarray) -> np.ndarray:
    """Confidence of one frame as the share of its pixels that are less sure: 0 (least) .. 255. Means the same for every model."""
    out = np.zeros(c.shape, np.uint8)
    v = c[ok]
    if len(v):
        out[ok] = 128 if v.max() <= v.min() else (255.0 * np.searchsorted(np.sort(v), v, "left") / max(1, len(v) - 1)).round().clip(0, 255).astype(np.uint8)
    return out


def edges(z: np.ndarray, bend: float, slope: float, grow: int = 0) -> np.ndarray:
    """True = on or next to a depth step, or seen almost from the side."""
    q = np.where(z > 0, 1.0 / np.maximum(z, 1e-9), np.nan).astype(np.float32)
    p = np.pad(q, 1, mode="constant", constant_values=np.nan)
    m = np.zeros(z.shape, bool)
    h, w = z.shape
    with np.errstate(invalid="ignore"):
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            a, b = p[1 + dy: 1 + dy + h, 1 + dx: 1 + dx + w], p[1 - dy: 1 - dy + h, 1 - dx: 1 - dx + w]
            k = 1.0 if dy * dx == 0 else 2 ** 0.5
            m |= np.abs(a + b - 2 * q) > k * bend * q
            m |= (np.abs(a - q) > k * slope * np.minimum(a, q)) | (np.abs(b - q) > k * slope * np.minimum(b, q))
    if grow:
        m = ndimage.binary_dilation(m, np.ones((3, 3), bool), iterations=grow)
    return m & (z > 0)


def rays(cam, h: int, w: int) -> np.ndarray:
    """(h, w, 3) camera-frame (CV) direction with z = 1 of every raster cell."""
    fx, fy, cx, cy = (float(x) for x in cam)
    c, r = np.meshgrid(np.arange(w), np.arange(h))
    return np.stack([(c - cx) / fx, (r - cy) / fy, np.ones((h, w))], -1)


def cv_poses(c2w: np.ndarray) -> np.ndarray:
    return np.stack([cv.gl_c2w_to_cv_c2w(T) for T in np.asarray(c2w, float)])


def world(z: np.ndarray, cam, T: np.ndarray, k: Optional[np.ndarray] = None) -> np.ndarray:
    """World points of the cells ``k`` (default: all with a depth). ``T``: CV camera to world."""
    k = z > 0 if k is None else k
    return (rays(cam, *z.shape)[k] * z[k][:, None]) @ T[:3, :3].T + T[:3, 3]


def look(P: np.ndarray, z: np.ndarray, cam, T: np.ndarray) -> tuple:
    """Points in one depth raster -> (index of those inside the picture and in front, their own depth, row, column of the nearest cell)."""
    R, t = T[:3, :3].astype(np.float32), T[:3, 3].astype(np.float32)
    X = (P - t) @ R
    fx, fy, cx, cy = (float(x) for x in cam)
    with np.errstate(divide="ignore", invalid="ignore"):
        c, r = fx * X[:, 0] / X[:, 2] + cx, fy * X[:, 1] / X[:, 2] + cy
    h, w = z.shape
    i = np.flatnonzero((X[:, 2] > 1e-6) & (c > -0.5) & (r > -0.5) & (c < w - 0.5) & (r < h - 0.5))
    return i, X[i, 2], np.rint(r[i]).astype(np.int32), np.rint(c[i]).astype(np.int32)


def overlap(d: dict, n_pts: int = 250, tol: float = 0.12) -> np.ndarray:
    """(n, n) share of frame i's points that frame j sees too, at about the same depth."""
    T, n = cv_poses(d["c2w"]), len(d["ids"])
    P, own = [], []
    for i in range(n):
        r, c = np.nonzero(d["z"][i])
        s = np.linspace(0, len(r) - 1, min(n_pts, len(r))).astype(int) if len(r) else np.zeros(0, int)
        k = np.zeros(d["z"][i].shape, bool)
        k[r[s], c[s]] = True
        P.append(world(d["z"][i], d["cam"][i], T[i], k))
        own.append(np.full(len(P[-1]), i))
    P, own = np.concatenate(P).astype(np.float32), np.concatenate(own)
    cnt, O = np.maximum(np.bincount(own, minlength=n), 1), np.zeros((n, n), np.float32)
    for j in range(n):
        i, q, r, c = look(P, d["z"][j], d["cam"][j], T[j])
        dep = d["z"][j][r, c]
        k = (dep > 0) & (np.abs(dep - q) < tol * q)
        O[:, j] = np.bincount(own[i[k]], minlength=n) / cnt
    np.fill_diagonal(O, 0)
    return O


def partners(d: dict, most: int = 24) -> list:
    """For every frame, the frames that look at the same place: half of them those with the most in common, half spread over the rest of the session (the camera may have
    been there before)."""
    O = overlap(d)
    out = []
    for i in range(len(O)):
        s = np.maximum(O[i], O[:, i])
        cand = np.flatnonzero(s > 0.08)
        cand = cand[np.argsort(-s[cand], kind="stable")]
        near, rest = cand[: most // 2], np.sort(cand[most // 2:])
        if len(rest) > most - len(near):
            rest = rest[np.linspace(0, len(rest) - 1, most - len(near)).round().astype(int)]
        out.append(np.unique(np.concatenate([near, rest])).astype(int))
    return out


def near_far(z: np.ndarray) -> tuple:
    """Smallest and largest depth in the 3 x 3 cells round every cell (0 = none there at all)."""
    lo = ndimage.minimum_filter(np.where(z > 0, z, np.inf), 3)
    hi = ndimage.maximum_filter(z, 3)
    full = ndimage.minimum_filter(z, 3) > 0
    return np.where(np.isfinite(lo), lo, 0).astype(np.float32), hi, full


def votes(d: dict, tol: float, step: int = 2, most: int = 24, look_ok=None) -> tuple:
    """-> (agree, through) uint8 (n, ceil(h / step), ceil(w / step)): how many other frames measured this point's surface, and how many looked through it. For ``through`` the whole
    neighbourhood of the cell must lie behind the point: an edge or a small error of the pose is not a vote."""
    T, n = cv_poses(d["c2w"]), len(d["ids"])
    sub = d["z"][:, ::step, ::step]
    A, B = np.zeros(sub.shape, np.uint8), np.zeros(sub.shape, np.uint8)
    who = partners(d, most)
    nf = [near_far(z) for z in d["z"]]
    for i in range(n):
        k = sub[i] > 0
        if not k.any():
            continue
        cam = np.array(d["cam"][i], float)
        cam[:2] /= step
        cam[2:] /= step
        P = world(sub[i], cam, T[i], k).astype(np.float32)
        a, b = np.zeros(len(P), np.int32), np.zeros(len(P), np.int32)
        for j in who[i]:
            e, q, r, c = look(P, d["z"][j], d["cam"][j], T[j])
            lo, hi, full = (x[r, c] for x in nf[j])
            a[e] += (lo > 0) & (lo <= q * (1 + tol)) & (hi >= q * (1 - tol))
            b[e] += full & (lo > q * (1 + tol))
        A[i][k], B[i][k] = np.minimum(a, 255), np.minimum(b, 255)
        if look_ok:
            look_ok((i + 1) / n)
    return A, B


def clump_mask(P: np.ndarray, share: float, cell: float = 0.035) -> tuple:
    """-> (True = belongs to the main body or to a group of at least ``share`` of it, info). Groups = occupied cubes that touch; their edge is ``cell`` of the scene's 90 % extent."""
    if len(P) < 50 or share <= 0:
        return np.ones(len(P), bool), {"groups": 1, "removed_groups": 0}
    lo, hi = np.percentile(P, [5, 95], axis=0)
    v = cell * float((hi - lo).max())
    g = np.floor((P - P.min(0)) / max(v, 1e-9)).astype(np.int64)
    u, inv, cnt = np.unique(g, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    dense = cnt >= max(2, 0.05 * np.median(cnt))  # a thread of single points does not hold two bodies together
    idx = np.flatnonzero(dense)
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    pairs = cKDTree(u[idx]).query_pairs(1.01, output_type="ndarray")  # faces touch
    k, lab = connected_components(coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(idx),) * 2), directed=False)
    size = np.bincount(lab, minlength=k)  # in cubes: area, not how often it was filmed
    ok = size >= share * size.max()
    cube = np.zeros(len(u), bool)
    cube[idx] = ok[lab]
    return cube[inv], {"groups": int(k), "removed_groups": int((~ok).sum()), "cell": float(v)}


def clean(d: dict, level: str = "medium", tell=None, step: int = 2) -> tuple:
    """-> (the set with what is not there set to 0, info: how many depth values each step took)."""
    if level not in LEVELS:
        raise ValueError(f"clean: one of {LEVELS}")
    z = d["z"].copy()
    n0 = int((z > 0).sum())
    info: dict = {"level": level, "depth_values": n0, "removed": {}}
    if level == "off" or not n0:
        return d, info
    s = STRENGTH[level]
    if "conf" in d:
        low = (z > 0) & (d["conf"] < 255 * s["conf"]) & (d["conf"].reshape(len(z), -1).max(1) > 128)[:, None, None]
        z[low] = 0
        info["removed"]["low_confidence"] = int(low.sum())
    n = 0
    for i in range(len(z)):
        m = edges(z[i], s["bend"], s["slope"], s["grow"])
        n += int(m.sum())
        z[i][m] = 0
    info["removed"]["edges"] = n
    out = {**d, "z": z}
    A, B = votes(out, s["tol"], step, look_ok=tell)
    bad = (B >= s["through"]) & (B > s["ratio"] * A)
    if s["lonely"]:  # several pictures look there, none agrees and some look through
        bad |= (A == 0) & (B >= 1) & (A + B >= s["lonely"] // 2)
    bad = np.repeat(np.repeat(bad, step, 1), step, 2)[:, : z.shape[1], : z.shape[2]]
    bad &= z > 0
    info["removed"]["seen_through"] = int(bad.sum())
    z[bad] = 0
    T = cv_poses(d["c2w"])
    sub = max(1, int(round((z.shape[1] * z.shape[2] / 4000) ** 0.5)))
    P, at = [], []
    for i in range(len(z)):
        k = np.zeros(z[i].shape, bool)
        k[::sub, ::sub] = True
        k &= z[i] > 0
        P.append(world(z[i], d["cam"][i], T[i], k))
        at.append(np.stack([np.full(int(k.sum()), i), *np.nonzero(k)], 1))
    P, at = np.concatenate(P), np.concatenate(at)
    ok, g = clump_mask(P, s["clump"], s["cell"])
    small = np.zeros((len(z), *z[0][::sub, ::sub].shape), bool)
    small[at[~ok, 0], at[~ok, 1] // sub, at[~ok, 2] // sub] = True
    bad = np.repeat(np.repeat(small, sub, 1), sub, 2)[:, : z.shape[1], : z.shape[2]] & (z > 0)
    info["removed"]["clumps"] = int(bad.sum())
    info["clumps"] = g
    z[bad] = 0
    out["agree"], out["vote_step"] = A, step
    info["left"] = int((z > 0).sum())
    return out, info


def clean_points(P: np.ndarray, level: str = "medium") -> tuple:
    """A bare point map: loose single points and small clumps only (who saw a point is not in it, so nothing can be said about seen through, and a wall that is there twice stays twice).
    -> (keep, info)"""
    keep = np.ones(len(P), bool)
    if level == "off" or len(P) < 50:
        return keep, {"level": level, "removed": {}}
    s = STRENGTH[level]
    v = cKDTree(P[:: max(1, len(P) // 200_000)])
    dist = v.query(P, k=min(9, v.n), workers=-1)[0][:, -1]
    lone = dist > {"light": 8, "medium": 5, "strong": 3.5}[level] * np.median(dist)
    keep &= ~lone
    ok, g = clump_mask(P[keep], min(s["clump"], 0.02), s["cell"])
    i = np.flatnonzero(keep)
    keep[i[~ok]] = False
    return keep, {"level": level, "removed": {"loose_points": int(lone.sum()), "clumps": int((~ok).sum())}, "clumps": g, "points": len(P), "left": int(keep.sum())}
