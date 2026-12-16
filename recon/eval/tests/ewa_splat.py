"""Test-only gsplat stand-in: isotropic EWA splatting with front-to-back alpha blending (numpy, slow).

Unlike ``render.render_cpu`` (hard disks capped at 12 px) it keeps the full 3-sigma extent of large
Gaussians, which is what gsplat does on the server. Used by the T-016 tests to show the point ->
Gaussian rule effect that the capped CPU renderer hides. Not a metric renderer.
"""

from __future__ import annotations

import numpy as np

from recon.eval.render import viewmat_cv


def render_ewa(g, c2w, k: dict, width: int, height: int, near: float = 0.01, eps2d: float = 0.3):
    V = viewmat_cv(c2w)
    pc = (V[:3, :3] @ g.means.T).T + V[:3, 3]
    z = pc[:, 2]
    ok = z > near
    zs = np.where(ok, z, 1.0)
    u = k["fx"] * pc[:, 0] / zs + k["cx"]
    v = k["fy"] * pc[:, 1] / zs + k["cy"]
    sp = np.sqrt((0.5 * (k["fx"] + k["fy"]) * np.exp(g.log_scales).mean(1) / zs) ** 2 + eps2d)
    r = np.ceil(3 * sp)
    ok &= (u + r > 0) & (u - r < width) & (v + r > 0) & (v - r < height)
    idx = np.nonzero(ok)[0]
    idx = idx[np.argsort(z[idx], kind="stable")]
    col, op = g.rgb, g.opacity
    C = np.zeros((height, width, 3))
    T = np.ones((height, width))
    for i in idx:
        x0, x1 = int(max(0, np.floor(u[i] - r[i]))), int(min(width, np.ceil(u[i] + r[i]) + 1))
        y0, y1 = int(max(0, np.floor(v[i] - r[i]))), int(min(height, np.ceil(v[i] + r[i]) + 1))
        if x1 <= x0 or y1 <= y0:
            continue
        xs = np.arange(x0, x1) + 0.5 - u[i]
        ys = np.arange(y0, y1) + 0.5 - v[i]
        a = np.minimum(0.99, op[i] * np.exp(-0.5 * (ys[:, None] ** 2 + xs[None, :] ** 2) / sp[i] ** 2))
        a[a < 1 / 255] = 0
        t = T[y0:y1, x0:x1]
        C[y0:y1, x0:x1] += (t * a)[..., None] * col[i]
        T[y0:y1, x0:x1] = t * (1 - a)
    return C, 1 - T
