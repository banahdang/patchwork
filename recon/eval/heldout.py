"""Held-out frame poses and evaluation images (p0_eval 5.4, rc4 preparation).

Primary score (default, no leakage): the held-out pose is the **midpoint of the
method's own neighbouring input poses** (k-1, k+1): SLERP for rotation, linear for
position. Intrinsics: the mean of the neighbours' intrinsics as the method reported
them (mapped back to full-frame pixels), or the session intrinsics on the A path.

Test-time pose optimisation (TTPO) is **off by default** because it fits the held-out
pixels and then scores the same pixels (HD-23). Options for rc4 sensitivity analyses:

* ``ttpo="full"``  - rc3 behaviour; result is flagged ``heldout_leak=true``.
* ``ttpo="split"`` - optimise on the left half, score the right half, then swap and
  average: the scored pixels never drive the pose (needs gsplat + torch).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation, Slerp

EVAL_LONG_SIDE = 512
TTPO_MODES = ("off", "full", "split")
TTPO_PARAMS = {"iters": 300, "loss": "0.8 L1 + 0.2 (1 - SSIM)", "lr_rot": 1e-3, "lr_trans": "1e-3 x scene size",
               "scene_size": "median camera-to-point distance", "split_gap_px": 5}


def interpolate_pose(Ta: np.ndarray, Tb: np.ndarray, w: float = 0.5) -> np.ndarray:
    rots = Rotation.from_matrix(np.stack([Ta[:3, :3], Tb[:3, :3]]))
    R = Slerp([0.0, 1.0], rots)([w]).as_matrix()[0]
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = (1 - w) * Ta[:3, 3] + w * Tb[:3, 3]
    return T


def mean_intrinsics(ks: list[dict]) -> dict:
    return {key: float(np.mean([k[key] for k in ks])) for key in ("fx", "fy", "cx", "cy")}


def eval_size(width: int, height: int, long_side: int = EVAL_LONG_SIDE) -> tuple[int, int, float, float]:
    """Target size (never upsampled) and the exact per-axis scale factors."""
    s = min(1.0, long_side / max(width, height))
    w, h = max(1, int(round(width * s))), max(1, int(round(height * s)))
    return w, h, w / width, h / height


def load_eval_image(path: Path, long_side: int = EVAL_LONG_SIDE) -> tuple[np.ndarray, tuple[int, int], tuple[float, float]]:
    """Ground-truth frame resized with area averaging (PIL BOX) to the evaluation size."""
    im = Image.open(path).convert("RGB")
    W, H = im.size
    w, h, sx, sy = eval_size(W, H, long_side)
    if (w, h) != (W, H):
        im = im.resize((w, h), Image.BOX)
    return np.asarray(im, dtype=np.float64) / 255.0, (W, H), (sx, sy)


def half_masks(h: int, w: int) -> tuple[np.ndarray, np.ndarray]:
    left = np.zeros((h, w), bool)
    left[:, : w // 2] = True
    return left, ~left


SPLIT_GAP_PX = 5  # = SSIM half window (int(3.5 * 1.5 + 0.5)): score pixels this close to the fit half are dropped (QA R5)


def score_masks(h: int, w: int, gap: int = SPLIT_GAP_PX) -> tuple[np.ndarray, np.ndarray]:
    """Scoring masks for the split TTPO: (right half scored after fitting left, left half scored after fitting right),
    each without the ``gap`` columns next to the middle so the SSIM window never reaches fitted pixels."""
    mid = w // 2
    right = np.zeros((h, w), bool)
    right[:, mid + gap:] = True
    left = np.zeros((h, w), bool)
    left[:, : max(mid - gap, 0)] = True
    return right, left


def ttpo(g, c2w_init: np.ndarray, k: dict, target: np.ndarray, fit_mask: Optional[np.ndarray] = None,
         scene_size: float = 1.0, iters: int = 300, device: str = "cuda") -> np.ndarray:
    """Optimise the 6-DoF held-out pose with the Gaussians fixed (gsplat + torch only)."""
    import torch
    from gsplat import rasterization

    from contracts import conventions as cv
    from recon.eval.gaussians import K_matrix

    H, W = target.shape[:2]
    dev = torch.device(device)
    f32 = lambda a: torch.as_tensor(np.asarray(a), dtype=torch.float32, device=dev)  # noqa: E731
    means, quats = f32(g.means), f32(g.quats_wxyz)
    scales, opac = torch.exp(f32(g.log_scales)), torch.sigmoid(f32(g.opacity_logit))
    colors = f32(g.sh0[:, None, :])
    K = f32(K_matrix(k))[None]
    V0 = f32(np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w_init)))
    tgt = f32(target)
    m = f32(np.ones((H, W)) if fit_mask is None else fit_mask.astype(float))[..., None]
    w = torch.zeros(3, device=dev, requires_grad=True)
    t = torch.zeros(3, device=dev, requires_grad=True)
    opt = torch.optim.Adam([{"params": [w], "lr": 1e-3}, {"params": [t], "lr": 1e-3 * scene_size}])

    def skew(v):
        z = torch.zeros((), device=dev)
        return torch.stack([torch.stack([z, -v[2], v[1]]), torch.stack([v[2], z, -v[0]]), torch.stack([-v[1], v[0], z])])

    def pose():
        dR = torch.linalg.matrix_exp(skew(w))
        D = torch.eye(4, device=dev)
        D = torch.cat([torch.cat([dR, t[:, None]], 1), D[3:]], 0)
        return D @ V0

    def ssim_t(a, b):
        import torch.nn.functional as F

        x = a.permute(2, 0, 1)[None]
        y = b.permute(2, 0, 1)[None]
        g1 = torch.exp(-((torch.arange(11, device=dev) - 5.0) ** 2) / (2 * 1.5 ** 2))
        g1 = g1 / g1.sum()
        win = (g1[:, None] @ g1[None, :])[None, None].repeat(3, 1, 1, 1)
        f = lambda z: F.conv2d(z, win, padding=5, groups=3)  # noqa: E731
        mx, my = f(x), f(y)
        vx, vy, cxy = f(x * x) - mx * mx, f(y * y) - my * my, f(x * y) - mx * my
        c1, c2 = 1e-4, 9e-4
        return (((2 * mx * my + c1) * (2 * cxy + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))).mean()

    for _ in range(iters):
        rgb, _, _ = rasterization(means, quats, scales, opac, colors, pose()[None], K, W, H, sh_degree=0, packed=False)
        img = rgb[0].clamp(0, 1)
        l1 = ((img - tgt).abs() * m).sum() / (m.sum() * 3)
        loss = 0.8 * l1 + 0.2 * (1 - ssim_t(img * m, tgt * m))
        opt.zero_grad()
        loss.backward()
        opt.step()
    with torch.no_grad():
        Vf = pose().cpu().numpy().astype(np.float64)
    return cv.cv_c2w_to_gl_c2w(np.linalg.inv(Vf))
