"""Render Gaussians from a canonical camera: gsplat on the GPU server, a z-buffer splatter on CPU.

Both take a camera-to-world pose in the session convention (OpenGL camera axes) and
pinhole intrinsics in continuous pixel coordinates (corner origin, as in COLMAP and
contracts/intrinsics.schema.json). The OpenCV view matrix is built only through
``contracts.conventions``.

* ``gsplat`` backend: ``gsplat.rasterization`` (3DGS, SH as stored, black background),
  returns RGB and accumulated alpha. Used for every real metric.
* ``cpu`` backend: nearest-depth disk splatting (painter's algorithm per pixel). It is
  only a stand-in for tests, the synthetic demo and machines without CUDA; results
  carry ``renderer="cpu-zbuffer"`` and must not be compared with gsplat numbers.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from contracts import conventions as cv
from recon.eval.gaussians import Gaussians, K_matrix

CPU_MAX_RADIUS_PX = 12


def viewmat_cv(c2w_gl: np.ndarray) -> np.ndarray:
    """World-to-camera matrix with OpenCV camera axes (what gsplat expects)."""
    return np.linalg.inv(cv.gl_c2w_to_cv_c2w(np.asarray(c2w_gl, float)))


def gsplat_available() -> bool:
    try:
        import gsplat  # noqa: F401
        import torch

        return torch.cuda.is_available()
    except Exception:
        return False


def render_cpu(g: Gaussians, c2w_gl: np.ndarray, k: dict, width: int, height: int, near: float = 0.01,
               radius_sigma: float = 2.0, return_owner: bool = False):
    """Nearest-depth disk splatting. Returns (rgb HxWx3 float [0,1], alpha HxW) [, owner HxW, depth HxW]."""
    V = viewmat_cv(c2w_gl)
    pc = (V[:3, :3] @ g.means.T).T + V[:3, 3]
    z = pc[:, 2]
    ok = z > near
    u = k["fx"] * pc[ok, 0] / z[ok] + k["cx"]
    v = k["fy"] * pc[ok, 1] / z[ok] + k["cy"]
    s = np.exp(g.log_scales[ok]).mean(1)
    r = np.clip(np.round(radius_sigma * 0.5 * (k["fx"] + k["fy"]) * s / z[ok]), 0, CPU_MAX_RADIUS_PX).astype(int)
    zz = z[ok]
    idx = np.nonzero(ok)[0]
    ui, vi = np.floor(u).astype(int), np.floor(v).astype(int)
    inside = (ui >= -CPU_MAX_RADIUS_PX) & (ui < width + CPU_MAX_RADIUS_PX) & (vi >= -CPU_MAX_RADIUS_PX) & (vi < height + CPU_MAX_RADIUS_PX)
    ui, vi, r, zz, idx = ui[inside], vi[inside], r[inside], zz[inside], idx[inside]
    zbuf = np.full(width * height, np.inf)
    owner = np.full(width * height, -1, np.int64)
    for rad in np.unique(r):
        sel = r == rad
        offs = [(dx, dy) for dx in range(-rad, rad + 1) for dy in range(-rad, rad + 1) if dx * dx + dy * dy <= rad * rad + rad]
        for dx, dy in offs:
            x, y = ui[sel] + dx, vi[sel] + dy
            m = (x >= 0) & (x < width) & (y >= 0) & (y < height)
            flat = y[m] * width + x[m]
            np.minimum.at(zbuf, flat, zz[sel][m])
    for rad in np.unique(r):
        sel = r == rad
        offs = [(dx, dy) for dx in range(-rad, rad + 1) for dy in range(-rad, rad + 1) if dx * dx + dy * dy <= rad * rad + rad]
        for dx, dy in offs:
            x, y = ui[sel] + dx, vi[sel] + dy
            m = (x >= 0) & (x < width) & (y >= 0) & (y < height)
            flat = y[m] * width + x[m]
            hit = zbuf[flat] == zz[sel][m]
            owner[flat[hit]] = idx[sel][m][hit]
    rgb = np.zeros((width * height, 3))
    alpha = np.zeros(width * height)
    has = owner >= 0
    rgb[has] = g.rgb[owner[has]]
    alpha[has] = g.opacity[owner[has]]
    rgb = rgb * alpha[:, None]  # black background, like gsplat
    if return_owner:
        depth = np.where(has, zbuf, 0.0)
        return rgb.reshape(height, width, 3), alpha.reshape(height, width), owner.reshape(height, width), depth.reshape(height, width)
    return rgb.reshape(height, width, 3), alpha.reshape(height, width)


def render_points_cpu(points: np.ndarray, colors: np.ndarray, c2w_gl: np.ndarray, k: dict, width: int, height: int,
                      near: float = 1e-6) -> tuple[np.ndarray, np.ndarray]:
    """T-016b: plain point projection (one pixel per point, nearest depth wins), no splat size, no opacity, no gsplat.
    Same view matrix and K as the renderers above. Returns (rgb HxWx3 in [0,1], hit HxW bool)."""
    V = viewmat_cv(c2w_gl)
    pc = (V[:3, :3] @ np.asarray(points, float).T).T + V[:3, 3]
    z = pc[:, 2]
    ok = z > near
    u = np.floor(k["fx"] * pc[ok, 0] / z[ok] + k["cx"]).astype(np.int64)
    v = np.floor(k["fy"] * pc[ok, 1] / z[ok] + k["cy"]).astype(np.int64)
    col = np.asarray(colors, float)[ok]
    zz = z[ok]
    ins = (u >= 0) & (u < width) & (v >= 0) & (v < height)
    flat, zz, col = v[ins] * width + u[ins], zz[ins], col[ins]
    order = np.lexsort((zz, flat))  # by pixel, then depth: the first of each pixel is the nearest
    flat, col = flat[order], col[order]
    first = np.r_[True, flat[1:] != flat[:-1]]
    rgb = np.zeros((width * height, 3))
    hit = np.zeros(width * height, bool)
    rgb[flat[first]] = col[first]
    hit[flat[first]] = True
    return rgb.reshape(height, width, 3), hit.reshape(height, width)


class GsplatRenderer:
    """Thin wrapper keeping the Gaussians on the GPU between views."""

    def __init__(self, g: Gaussians, device: str = "cuda"):
        import torch

        self.torch = torch
        self.device = device
        t = lambda a: torch.as_tensor(np.asarray(a), dtype=torch.float32, device=device)  # noqa: E731
        self.means = t(g.means)
        self.quats = t(g.quats_wxyz)
        self.scales = torch.exp(t(g.log_scales))
        self.opacities = torch.sigmoid(t(g.opacity_logit))
        sh = [g.sh0[:, None, :]]
        if g.shN is not None and g.shN.shape[1] > 0:
            sh.append(g.shN)
        coeffs = np.concatenate(sh, axis=1)
        self.sh_degree = int(round(np.sqrt(coeffs.shape[1]))) - 1
        self.colors = t(coeffs)

    def render(self, c2w_gl: np.ndarray, k: dict, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
        from gsplat import rasterization

        torch = self.torch
        V = torch.as_tensor(viewmat_cv(c2w_gl), dtype=torch.float32, device=self.device)[None]
        K = torch.as_tensor(K_matrix(k), dtype=torch.float32, device=self.device)[None]
        with torch.no_grad():
            rgb, alpha, _ = rasterization(
                self.means, self.quats, self.scales, self.opacities, self.colors,
                V, K, width, height, sh_degree=self.sh_degree, packed=False, render_mode="RGB",
            )
        return rgb[0].clamp(0, 1).cpu().numpy().astype(np.float64), alpha[0, ..., 0].cpu().numpy().astype(np.float64)


def make_renderer(g: Gaussians, backend: Optional[str] = None):
    """Returns (render_fn(c2w, k, w, h), name)."""
    backend = backend or ("gsplat" if gsplat_available() else "cpu")
    if backend == "gsplat":
        r = GsplatRenderer(g)
        import gsplat

        return r.render, f"gsplat {getattr(gsplat, '__version__', '?')}"
    return (lambda c2w, k, w, h: render_cpu(g, c2w, k, w, h)), "cpu-zbuffer"
