"""L-012: pictures of a mesh without a graphics card (reports, GPU jobs, tests): a z-buffer in numpy. Slow (seconds), exact enough to look at."""

from __future__ import annotations

from typing import Optional

import numpy as np

from recon.eval.synth_scene import look_at_c2w


def raster(P: np.ndarray, T: np.ndarray, w: int, h: int) -> tuple:
    """``P``: (n, 3) x, y in pixels, depth (larger = farther; not finite = not visible) -> (triangle per pixel or -1, barycentric (h, w, 3))."""
    X = P[T]
    ok = np.isfinite(X).all((1, 2))
    lo, hi = np.floor(np.where(ok[:, None], X[..., :2].min(1), 0)).astype(int), np.ceil(np.where(ok[:, None], X[..., :2].max(1), 0)).astype(int)
    ok &= (hi[:, 0] >= 0) & (hi[:, 1] >= 0) & (lo[:, 0] < w) & (lo[:, 1] < h)
    lo, hi = np.maximum(lo, 0), np.minimum(hi, [w - 1, h - 1])
    ext = (hi - lo + 1).max(1)
    d1, d2 = X[:, 1, :2] - X[:, 0, :2], X[:, 2, :2] - X[:, 0, :2]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    ok &= np.abs(det) > 1e-9
    best, tri, bary = np.full(w * h, np.inf), np.full(w * h, -1, np.int64), np.zeros((w * h, 3), np.float32)
    s0 = 0
    for s in (2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 4096):
        q = np.flatnonzero(ok & (ext > s0) & (ext <= s))
        s0 = s
        g = np.arange(s)
        for part in np.array_split(q, max(1, len(q) * s * s // 3_000_000)) if len(q) else []:
            y, x = lo[part, 1][:, None, None] + g[:, None], lo[part, 0][:, None, None] + g
            a, b = x + 0.5 - X[part, 0, 0][:, None, None], y + 0.5 - X[part, 0, 1][:, None, None]
            e = det[part][:, None, None]
            b1, b2 = (a * d2[part, 1][:, None, None] - b * d2[part, 0][:, None, None]) / e, (b * d1[part, 0][:, None, None] - a * d1[part, 1][:, None, None]) / e
            b0 = 1 - b1 - b2
            k = (b0 >= -1e-6) & (b1 >= -1e-6) & (b2 >= -1e-6) & (x < w) & (y < h)
            i, r, c = np.nonzero(k)
            if not len(i):
                continue
            B = np.stack([b0[k], b1[k], b2[k]], 1)
            z = 1.0 / (B / X[part][i, :, 2]).sum(1)
            at = y[i, r, 0] * w + x[i, 0, c]
            o = np.lexsort((z, at))
            o = o[np.r_[True, at[o][1:] != at[o][:-1]]]
            o = o[z[o] < best[at[o]]]
            best[at[o]], tri[at[o]], bary[at[o]] = z[o], part[i[o]], B[o]
    return tri.reshape(h, w), bary.reshape(h, w, 3), best.reshape(h, w)


def shade(V, T, tri, bary, z, uv=None, image=None, colors=None, light=True) -> np.ndarray:
    """(h, w, 3) uint8: texture, vertex colours or plain grey, with a soft light from the normals. Background white."""
    out = np.full((*tri.shape, 3), 255.0)
    k = tri >= 0
    t, b = tri[k], bary[k]
    if uv is not None and image is not None:
        H, W = image.shape[:2]
        q = (uv.reshape(-1, 3, 2)[t] * b[..., None]).sum(1)
        x, y = np.clip(q[:, 0] * W - 0.5, 0, W - 1.001), np.clip((1 - q[:, 1]) * H - 0.5, 0, H - 1.001)
        x0, y0 = x.astype(int), y.astype(int)
        a, c = (x - x0)[:, None], (y - y0)[:, None]
        im = image.astype(np.float32)
        col = (1 - c) * ((1 - a) * im[y0, x0] + a * im[y0, np.minimum(x0 + 1, W - 1)]) + c * ((1 - a) * im[np.minimum(y0 + 1, H - 1), x0] + a * im[np.minimum(y0 + 1, H - 1), np.minimum(x0 + 1, W - 1)])
    elif colors is not None:
        col = (colors[T[t]].astype(float) * b[..., None]).sum(1)
    else:
        col = np.full((len(t), 3), 205.0)
        light = True
    if light:
        n = np.cross(V[T[t, 1]] - V[T[t, 0]], V[T[t, 2]] - V[T[t, 0]])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        L = np.array([0.35, 0.2, 0.9]) / np.linalg.norm([0.35, 0.2, 0.9])
        g = np.abs(n @ L)
        col = col * ((0.45 + 0.55 * g) if image is None and colors is None else (0.85 + 0.15 * g))[:, None]
    out[k] = col
    return out.round().clip(0, 255).astype(np.uint8)


def ortho(V: np.ndarray, T: np.ndarray, axis: int, size: int = 900, above: Optional[float] = None, **how) -> np.ndarray:
    """From above (axis 2) or from a side (0, 1), without perspective. ``above``: cut off everything beyond this height (looking in without a ceiling)."""
    if above is not None:
        k = (V[T][:, :, axis] < above).all(1)
        T = T[k]
        if how.get("uv") is not None:
            how["uv"] = how["uv"].reshape(-1, 3, 2)[k].reshape(-1, 2)
    i, j = [(1, 2), (0, 2), (0, 1)][axis]
    lo, hi = V[:, [i, j]].min(0), V[:, [i, j]].max(0)
    s = (size - 20) / (hi - lo).max()
    w, h = (np.ceil((hi - lo) * s) + 20).astype(int)
    P = np.stack([(V[:, i] - lo[0]) * s + 10, h - 10 - (V[:, j] - lo[1]) * s, V[:, axis].max() - V[:, axis] + 1e3 * np.ptp(V)], 1)
    return shade(V, T, *raster(P, T, w, h), **how)


def view(V: np.ndarray, T: np.ndarray, eye, to, w: int = 900, h: int = 600, f: float = 0.7, cull: bool = False, **how) -> np.ndarray:
    """From ``eye`` towards ``to`` (z up). ``cull``: leave out what is seen from behind (a look into the room through its walls)."""
    from contracts import conventions as cv

    turn = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])  # look_at_c2w has y up
    M = cv.gl_c2w_to_cv_c2w(look_at_c2w(turn @ np.asarray(eye, float), turn @ np.asarray(to, float)))
    M[:3] = turn.T @ M[:3]
    X = (V - M[:3, 3]) @ M[:3, :3]
    near = 1e-3 * np.linalg.norm(np.asarray(eye, float) - np.asarray(to, float))
    z = np.where(X[:, 2] > near, X[:, 2], np.nan)
    P = np.stack([f * w * X[:, 0] / z + w / 2, f * w * X[:, 1] / z + h / 2, z], 1)
    if cull:
        n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
        k = ((M[:3, 3] - V[T[:, 0]]) * n).sum(1) > 0
        T = T[k]
        if how.get("uv") is not None:
            how["uv"] = how["uv"].reshape(-1, 3, 2)[k].reshape(-1, 2)
    return shade(V, T, *raster(P, T, w, h), **how)


def cut(V: np.ndarray, T: np.ndarray, axis: int, at: float) -> np.ndarray:
    """Line pieces (k, 2, 2) of the mesh in the plane ``axis`` = ``at``."""
    o = [i for i in range(3) if i != axis]
    z = V[T][:, :, axis] - at
    k = (z.min(1) < 0) & (z.max(1) >= 0)
    X, z = V[T[k]], z[k]
    pts, has = np.zeros((len(X), 3, 3)), np.zeros((len(X), 3), bool)
    for n, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
        has[:, n] = (z[:, i] < 0) != (z[:, j] < 0)
        w = np.where(has[:, n], z[:, i] / np.where(has[:, n], z[:, i] - z[:, j], 1), 0)[:, None]
        pts[:, n] = X[:, i] + w * (X[:, j] - X[:, i])
    k = has.sum(1) == 2
    return pts[k][has[k]].reshape(-1, 2, 3)[:, :, o]


def draw_cut(seg: np.ndarray, size: int = 900, color=(0, 0, 0), box=None, base: Optional[np.ndarray] = None) -> np.ndarray:
    """The pieces of ``cut`` as a picture; ``box`` = (lower, upper corner) to compare several."""
    from PIL import Image, ImageDraw

    lo, hi = box if box is not None else (seg.reshape(-1, 2).min(0), seg.reshape(-1, 2).max(0))
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    s = (size - 20) / (hi - lo).max()
    w, h = (np.ceil((hi - lo) * s) + 20).astype(int)
    im = Image.new("RGB", (int(w), int(h)), "white") if base is None else Image.fromarray(base)
    dr = ImageDraw.Draw(im)
    q = (seg - lo) * s + 10
    for a, b in q:
        dr.line([a[0], h - a[1], b[0], h - b[1]], fill=tuple(color), width=2)
    return np.asarray(im)
