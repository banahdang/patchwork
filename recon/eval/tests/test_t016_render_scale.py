"""T-016: first GPU run (DL3DV, 16:9 3819x2136 shrunk) re-rendered even the INPUT views at 8-14 dB.

CPU stand-ins for the two candidate causes:

1. resize / crop / aspect change inside a wrapper (model works at 518-ish px, other aspect): the
   harness mapping back to full-frame intrinsics is exact -> input views re-render well. A wrapper
   that reports intrinsics inconsistent with its points (1.4x focal) is caught by the new
   diagnostics (WRAPPER_INCONSISTENT) and gives the "zoomed" low-PSNR symptom.
2. frozen point -> Gaussian rule v1 (voxel = 0.5 % of the MEDIAN camera-to-point distance): with
   far points (sky, far buildings) dominating the median, near-field points are merged into
   voxels many pixels wide -> swollen blobs, low input-view PSNR even with perfect geometry.
   The footprint-banded rule v2 (diagnostic) keeps pixel-sized Gaussians.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from scipy.spatial.transform import Rotation

from recon.eval import heldout, run_all
from recon.eval import synth_scene as ss
from recon.eval.gaussians import Gaussians, backproject_depth, from_points, points_to_gaussians, scale_intrinsics
from recon.eval.methods.base import Prepped, center_crop_square, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import output_from_pointmaps, wrapper_diagnostics
from recon.eval.metrics import appearance as ap
from recon.eval.render import make_renderer, render_cpu
from recon.eval.tests.ewa_splat import render_ewa

FULL_W, FULL_H = 3819, 2136  # DL3DV undistorted PINHOLE
W = 480
H = round(FULL_H * W / FULL_W)  # 268: 16:9-ish shrunk copy, as the converter writes it
K_FULL = {"fx": 3100.0 * W / FULL_W, "fy": 3046.0 * H / FULL_H, "cx": 1911.7 * W / FULL_W, "cy": 1066.4 * H / FULL_H}  # fx != fy


def _scene(sky_r: float = 0.0, density: float = 40.0, seed: int = 7, radius: float = 0.07) -> Gaussians:
    P, C, _ = ss.make_scene(seed, density=density)
    g = ss.scene_gaussians(P, C)
    g.log_scales[:] = np.log(radius)
    if not sky_r:
        return g
    r = np.random.default_rng(seed)
    n = 20000
    th, el = r.uniform(0, 2 * np.pi, n), r.uniform(0.0, 1.2, n)
    sky = np.stack([sky_r * np.cos(el) * np.cos(th), sky_r * np.sin(el), sky_r * np.cos(el) * np.sin(th)], 1)
    col = np.stack([0.55 + 0.3 * el / 1.2, 0.7 + 0.2 * el / 1.2, np.full(n, 0.95)], 1)
    gs = from_points(sky, col, np.full(n, sky_r * 0.02), opacity=0.99)
    return Gaussians(*[np.concatenate([a, b]) for a, b in zip((g.means, g.log_scales, g.quats_wxyz, g.opacity_logit, g.sh0),
                                                              (gs.means, gs.log_scales, gs.quats_wxyz, gs.opacity_logit, gs.sh0))])


def _poses(n: int, step: int, tilt_deg: float = 0.0) -> dict:
    _, Ts, _ = ss.trajectory(30, 1.0)
    Ts = Ts.copy()
    Ts[:, :3, :3] = Ts[:, :3, :3] @ Rotation.from_euler("x", tilt_deg, degrees=True).as_matrix()
    return {i: Ts[i] for i in range(0, n * step, step)}


@pytest.fixture(scope="module")
def frames(tmp_path_factory):
    d = tmp_path_factory.mktemp("t016_frames")
    g = _scene()
    poses = _poses(4, 7)
    for i, T in poses.items():
        rgb, _ = render_cpu(g, T, K_FULL, W, H)
        Image.fromarray((np.clip(rgb, 0, 1) * 255).round().astype(np.uint8)).save(d / f"{i:06d}.png")
    return d, g, poses


def squash(path: Path, w: int, h: int) -> Prepped:
    """Aspect-changing resize without crop (sx != sy), e.g. a model that wants a fixed w x h."""
    im = Image.open(path).convert("RGB")
    Wf, Hf = im.size
    arr = np.asarray(im.resize((w, h), Image.BICUBIC), dtype=np.float32) / 255.0
    return Prepped(int(path.stem), arr, w / Wf, h / Hf, 0.0, 0.0, (Wf, Hf))


def fake_model(d: Path, g, poses, mode: str, focal_error: float = 1.0):
    """Mimics a feed-forward wrapper: the model sees a resized/cropped image and returns a point map plus intrinsics
    at ITS resolution. ``focal_error`` != 1 reports intrinsics that do not match the points (a broken conversion)."""
    prepped, pts, masks, ks = [], [], [], []
    for f in list_inputs(d):
        p = {"resize": lambda: resize_to_patch_grid(f, 476), "crop": lambda: center_crop_square(f, 266),
             "squash": lambda: squash(f, 476, 392)}[mode]()
        h, w = p.array.shape[:2]
        km = {"fx": K_FULL["fx"] * p.sx, "fy": K_FULL["fy"] * p.sy, "cx": K_FULL["cx"] * p.sx - p.crop_x0, "cy": K_FULL["cy"] * p.sy - p.crop_y0}
        _, _, owner, depth = render_cpu(g, poses[p.frame_id], km, w, h, return_owner=True)
        pts.append(backproject_depth(depth, poses[p.frame_id], **km))
        masks.append(owner >= 0)
        ks.append({**km, "fx": km["fx"] * focal_error, "fy": km["fy"] * focal_error})
        prepped.append(p)
    mo = output_from_pointmaps(prepped, np.stack(pts), np.stack([poses[p.frame_id] for p in prepped]), ks, np.stack(masks))
    mo.finalize()
    return mo


def sanity(d: Path, mo):
    sess = SimpleNamespace(rgb={int(p.stem): p for p in list_inputs(d)})
    r = {"flags": []}
    render, rname = make_renderer(mo.gaussians, "cpu")
    run_all.sanity_and_diagnostics(sess, mo, mo.frame_ids, dict(zip(mo.frame_ids, mo.c2w)), dict(zip(mo.frame_ids, mo.intrinsics)),
                                   render, rname, r, r["flags"], SimpleNamespace(renderer="cpu"))
    return r


@pytest.mark.parametrize("mode", ["resize", "crop", "squash"])
def test_wrapper_resize_crop_aspect_maps_back_exactly(frames, mode):
    d, g, poses = frames
    mo = fake_model(d, g, poses, mode)
    for k in mo.intrinsics:  # model-resolution intrinsics -> full frame (non-square pixels kept)
        for key in ("fx", "fy", "cx", "cy"):
            assert k[key] == pytest.approx(K_FULL[key], rel=1e-9)
    wr = mo.extra["diagnostics"]["wrapper"]
    assert wr["input_full_wh"] == [W, H]
    assert wr["reproj_px_full_median"] < 0.05
    assert wr["fx_implied_ratio_median"] == pytest.approx(1.0, abs=1e-3)
    assert wr["fy_implied_ratio_median"] == pytest.approx(1.0, abs=1e-3)
    r = sanity(d, mo)
    assert not [f for f in r["flags"] if f.startswith(("SANITY_INPUT_VIEW_PSNR_LOW", "WRAPPER_INCONSISTENT"))]
    assert r["sanity"]["input_view_psnr_covered_db"] > 16.0  # crop: the cut-off margins are holes, covered pixels match
    row = r["sanity"]["per_frame"][0]
    assert row["full_wh"] == [W, H] and row["eval_wh"] == list(heldout.eval_size(W, H)[:2])
    assert row["k_eval"]["fx"] == pytest.approx(K_FULL["fx"] * row["eval_wh"][0] / W)
    assert "input_view_psnr_alt_v2_db" in r["sanity"] and r["diagnostics"]["wrapper"]["model_wh"] == wr["model_wh"]


def test_inconsistent_wrapper_intrinsics_reproduce_zoom_and_are_flagged(frames):
    d, g, poses = frames
    good = sanity(d, fake_model(d, g, poses, "resize"))["sanity"]["input_view_psnr_db"]
    mo = fake_model(d, g, poses, "resize", focal_error=1.4)  # renders 1.4x zoomed
    wr = mo.extra["diagnostics"]["wrapper"]
    assert wr["fx_implied_ratio_median"] == pytest.approx(1 / 1.4, rel=1e-3)
    assert wr["reproj_px_full_median"] > 5.0
    r = sanity(d, mo)
    assert r["sanity"]["input_view_psnr_db"] < good - 3.0
    assert any(f.startswith("WRAPPER_INCONSISTENT") for f in r["flags"])


def _p2g_case(sky_r: float, tilt: float):
    g = _scene(sky_r, density=25.0, radius=0.03)
    w, h = 96, 54
    k = {"fx": 80.0, "fy": 79.0, "cx": 48.2, "cy": 27.1}
    poses = _poses(5, 5, tilt)
    prepped, pts, masks, gts = [], [], [], {}
    for i, T in poses.items():
        gts[i], _ = render_cpu(g, T, k, w, h)
        _, _, owner, depth = render_cpu(g, T, k, w, h, return_owner=True)
        pts.append(backproject_depth(depth, T, **k))  # perfect geometry and intrinsics
        masks.append(owner >= 0)
        prepped.append(Prepped(i, gts[i].astype(np.float32), 1.0, 1.0, 0, 0, (w, h)))
    mo = output_from_pointmaps(prepped, np.stack(pts), np.stack(list(poses.values())), [k] * len(poses), np.stack(masks))
    mo.finalize()
    chk = list(poses)[1:4]
    v1 = np.mean([ap.psnr(render_ewa(mo.gaussians, poses[i], k, w, h)[0], gts[i]) for i in chk])
    v2 = np.mean([ap.psnr(render_ewa(mo.alt_gaussians["v2"], poses[i], k, w, h)[0], gts[i]) for i in chk])
    return mo, v1, v2


def test_p2g_rule_v1_inflates_near_field_when_far_points_dominate():
    mo, v1, v2 = _p2g_case(sky_r=1000.0, tilt=20.0)
    info = mo.extra["point_to_gaussian"]
    assert info["rule"] == "v1" and info["median_cam_dist"] > 500  # the sky sets the median
    assert info["footprint_inflation"]["frac_over_3"] > 0.2  # near-field blobs many pixels wide
    assert v1 < 15.0  # the GPU symptom with perfect geometry and intrinsics
    assert v2 > v1 + run_all.P2G_ALT_GAIN_DB  # footprint-banded voxels fix it (~+5 dB here)


def test_p2g_rule_v2_no_worse_without_far_points():
    mo, v1, v2 = _p2g_case(sky_r=0.0, tilt=0.0)
    assert mo.extra["point_to_gaussian"]["footprint_inflation"]["frac_over_3"] == 0.0
    assert v2 > v1 - 1.0


def test_p2g_rule_v2_banded_voxels_follow_footprint():
    r = np.random.default_rng(3)
    near = r.uniform(-1, 1, (4000, 3)) + [0, 0, 2.0]
    far = r.uniform(-50, 50, (4000, 3)) + [0, 0, 400.0]
    P = np.r_[near, far]
    depth, focal = P[:, 2], np.full(len(P), 500.0)
    g1, i1 = points_to_gaussians(P, np.full((len(P), 3), 0.5), depth, focal, np.linalg.norm(P, axis=1), rule="v1")
    g2, i2 = points_to_gaussians(P, np.full((len(P), 3), 0.5), depth, focal, np.linalg.norm(P, axis=1), rule="v2")
    near1 = np.exp(g1.log_scales[g1.means[:, 2] < 10, 0])
    near2 = np.exp(g2.log_scales[g2.means[:, 2] < 10, 0])
    footprint = 2.0 / 500.0
    assert np.median(near1) > 50 * footprint  # v1: 0.5 x (0.5 % of ~400) = 1 m for a 4 mm footprint
    assert np.median(near2) < 3 * footprint and i2["n_bands"] >= 7
    with pytest.raises(ValueError):
        points_to_gaussians(P, np.full((len(P), 3), 0.5), depth, focal, np.linalg.norm(P, axis=1), rule="v3")


def test_wrapper_diagnostics_fields():
    p = Prepped(0, np.zeros((10, 20, 3), np.float32), 0.5, 0.25, 2.0, 0.0, (40, 40))
    pts = np.zeros((1, 10, 20, 3))
    pts[..., 2] = -1.0  # canonical camera looks down -z: points in front of the identity camera
    d = wrapper_diagnostics([p], pts, np.eye(4)[None], [{"fx": 10.0, "fy": 10.0, "cx": 10.0, "cy": 5.0}], np.ones((1, 10, 20), bool))
    assert d["input_full_wh"] == [40, 40] and d["model_wh"] == [20, 10] and d["resize_sx_sy"] == [0.5, 0.25]
    assert d["k_full_first"] == {"fx": 20.0, "fy": 40.0, "cx": 24.0, "cy": 20.0}


def test_bootstrap_da3_installs_undeclared_imports():
    sh = (Path(run_all.__file__).parent / "server" / "bootstrap.sh").read_text()
    seg = sh[sh.index('env "da3"'):sh.index('env "anysplat"')]
    for mod in ("addict", "matplotlib", "tqdm"):
        assert mod in seg
    assert "import torch, depth_anything_3.api, addict" in seg
