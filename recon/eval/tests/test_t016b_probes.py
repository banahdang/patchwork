"""T-016b: second GPU run still re-rendered the input views at 8-14 dB with clean wrapper numbers (reprojection ~0,
focal ratio 1.00, ATE 0.02-0.17 %) and without a gain from the v2 point -> Gaussian rule.

The probes added here split the remaining candidates in ONE GPU run without going through gsplat:

* own-frame points projected back onto their frame (B: GT != model input, or K/pose mapping),
* all Gaussian means projected as plain points, compared with the splat render on the same pixels (C: render path),
* cross-view depth agreement from the wrapper (E: other frames' points in front = ghost layers) versus a frame mismatch
  between Gaussians and cameras (A),
* predicted vs reference K at the same resolution (D), halved splat scales (footprint), and pictures (<= 2 MB per run).

Each case below builds the fault on CPU and checks that the verdict names it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from scipy.spatial.transform import Rotation

from recon.eval import run_all
from recon.eval.gaussians import backproject_depth
from recon.eval.methods.base import MethodOutput, list_inputs, resize_to_patch_grid
from recon.eval.methods.common import cross_view_consistency, image_preview, output_from_pointmaps
from recon.eval.render import make_renderer, render_cpu, render_points_cpu
from recon.eval.tests.test_t016_render_scale import H, K_FULL, W, _poses, _scene


@pytest.fixture(scope="module")
def frames(tmp_path_factory):
    d = tmp_path_factory.mktemp("t016b_frames")
    g = _scene(density=60.0, radius=0.04)
    poses = _poses(5, 6)
    for i, T in poses.items():
        rgb, _ = render_cpu(g, T, K_FULL, W, H)
        Image.fromarray((np.clip(rgb, 0, 1) * 255).round().astype(np.uint8)).save(d / f"{i:06d}.png")
    return d, g, poses


def fake_points_model(d: Path, g, poses, depth_scale=None):
    """Resize-type wrapper (476 long side). ``depth_scale``: per-frame depth factors = multi-view inconsistent model."""
    prepped, pts, masks, ks = [], [], [], []
    for n, f in enumerate(list_inputs(d)):
        p = resize_to_patch_grid(f, 476)
        h, w = p.array.shape[:2]
        km = {"fx": K_FULL["fx"] * p.sx, "fy": K_FULL["fy"] * p.sy, "cx": K_FULL["cx"] * p.sx, "cy": K_FULL["cy"] * p.sy}
        _, _, owner, depth = render_cpu(g, poses[p.frame_id], km, w, h, return_owner=True)
        if depth_scale is not None:
            depth = depth * depth_scale[n]
        pts.append(backproject_depth(depth, poses[p.frame_id], **km))
        masks.append(owner >= 0)
        ks.append(km)
        prepped.append(p)
    mo = output_from_pointmaps(prepped, np.stack(pts), np.stack([poses[p.frame_id] for p in prepped]), ks, np.stack(masks))
    mo.finalize()
    return mo


def probe(d: Path, mo, run_dir: Path, rgb_dir: Path = None, render_wrap=None, intrinsics=None, rname=None):
    rgb_dir = rgb_dir or d
    sess = SimpleNamespace(rgb={int(p.stem): p for p in list_inputs(rgb_dir)}, intrinsics=intrinsics)
    r = {"flags": [], "spec": {"output": "points"}}
    render, rname0 = make_renderer(mo.gaussians, "cpu")
    rname = rname or rname0
    if render_wrap:
        render = render_wrap(render)
    run_all.sanity_and_diagnostics(sess, mo, mo.frame_ids, dict(zip(mo.frame_ids, mo.c2w)), dict(zip(mo.frame_ids, mo.intrinsics)),
                                   render, rname, r, r["flags"], SimpleNamespace(renderer="cpu"), run_dir)
    return r


def test_point_projection_matches_splat_conventions(frames):
    d, g, poses = frames
    T = poses[0]
    rgb_p, hit = render_points_cpu(g.means, g.rgb, T, K_FULL, W, H)
    rgb_s, alpha = render_cpu(g, T, K_FULL, W, H)
    both = hit & (alpha > 0.5)
    assert both.mean() > 0.1
    assert np.mean(np.abs(rgb_p - rgb_s)[both]) < 0.15  # same view matrix / K / pixel convention as the splat renderer
    shifted = np.roll(rgb_p, 6, axis=1)
    assert np.mean(np.abs(rgb_p - rgb_s)[both]) < np.mean(np.abs(shifted - rgb_s)[both])


def test_clean_model_has_no_harness_fault(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)
    r = probe(d, mo, tmp_path, intrinsics={**K_FULL, "width": W, "height": H})
    s = r["sanity"]
    assert s["cpu_points_own_psnr_covered_db"] > run_all.DIAG_OWN_OK_DB
    assert s["diag_verdict"] == "NO_HARNESS_FAULT", s["diag_verdict_note"]
    assert s["k_ref_fx_ratio"] == pytest.approx(1.0, abs=1e-6) and s["k_ref_fy_ratio"] == pytest.approx(1.0, abs=1e-6)
    assert s["cross_view_abs_rel_median"] < 0.01 and s["gauss_own_nn_rel"] < run_all.DIAG_NN_REL
    assert s["multiview_all_psnr_db"] > run_all.DIAG_MV_OK_DB
    assert s["frames"]["gaussians"] == s["frames"]["cameras"] == "method_world"
    pics = sorted((tmp_path / "diag").glob("diag_input_*.jpg"))
    assert len(pics) == 3 and sum(p.stat().st_size for p in pics) <= run_all.DIAG_DUMP_MAX_BYTES
    assert any(f.startswith("DIAG_VERDICT NO_HARNESS_FAULT") for f in r["flags"])


def test_gt_differs_from_model_input_is_B(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)
    other = tmp_path / "rgb_shifted"  # the evaluation reads a different picture than the model saw (crop / other folder)
    other.mkdir()
    for p in list_inputs(d):
        a = np.asarray(Image.open(p).convert("RGB"))
        Image.fromarray(np.roll(a, (14, 22), axis=(0, 1))).save(other / p.name)
    s = probe(d, mo, tmp_path, rgb_dir=other)["sanity"]
    assert s["diag_verdict"] == "B_INPUT_OR_MAPPING", s["diag_verdict_note"]


def test_gaussians_in_another_frame_than_cameras_is_A(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)
    R = Rotation.from_euler("y", 8, degrees=True).as_matrix()
    mo.gaussians = mo.gaussians.transformed(1.3, R, np.array([0.4, 0.0, -0.3]))  # Sim3 applied to Gaussians, not to cameras
    s = probe(d, mo, tmp_path)["sanity"]
    assert s["gauss_own_nn_rel"] > run_all.DIAG_NN_REL
    assert s["diag_verdict"].startswith("A_FRAME_MISMATCH"), s["diag_verdict_note"]


def test_multiview_inconsistent_depth_is_E(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses, depth_scale=[1.0, 0.85, 1.12, 0.88, 1.15])
    s = probe(d, mo, tmp_path)["sanity"]
    assert s["cross_view_front_5pct"] > run_all.DIAG_XVIEW_FRONT
    assert s["multiview_all_psnr_db"] < run_all.DIAG_MV_OK_DB
    assert s["diag_verdict"].startswith("E_MULTIVIEW"), s["diag_verdict_note"]


def test_broken_render_path_is_C(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)

    def shifted(render):  # a renderer that disagrees with the plain projection (e.g. wrong viewmat / K handling)
        def f(c2w, k, w, h):
            img, alpha = render(c2w, k, w, h)
            return np.roll(img, 9, axis=1), np.roll(alpha, 9, axis=1)
        return f

    s = probe(d, mo, tmp_path, render_wrap=shifted, rname="gsplat (stand-in)")["sanity"]
    assert s["render_vs_cpu_splat_db"] < run_all.DIAG_RENDER_AGREE_DB
    assert s["diag_verdict"] == "C_RENDERER", s["diag_verdict_note"]


def test_reference_k_ratio_reports_focal_disagreement(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)
    ref = {"fx": K_FULL["fx"] * 4 / 1.25, "fy": K_FULL["fy"] * 4 / 1.25, "cx": K_FULL["cx"] * 4, "cy": K_FULL["cy"] * 4,
           "width": W * 4, "height": H * 4}  # reference given at 4x the rgb size, 1.25x shorter focal
    s = probe(d, mo, tmp_path, intrinsics=ref)["sanity"]
    assert s["k_ref_fx_ratio"] == pytest.approx(1.25, rel=1e-6) and s["k_ref_fy_ratio"] == pytest.approx(1.25, rel=1e-6)
    assert s["per_frame"][0]["k_vs_reference"]["cx_diff_px"] == pytest.approx(0.0, abs=1e-9)


def test_cross_view_consistency_numbers():
    rng = np.random.default_rng(0)
    h, w = 20, 30
    k = {"fx": 30.0, "fy": 30.0, "cx": 15.0, "cy": 10.0}
    T = np.eye(4)
    depth = np.full((h, w), 4.0)
    p0 = backproject_depth(depth, T, **k)
    p1 = backproject_depth(depth * 0.9, T, **k)  # same camera, 10 % closer
    mask = np.ones((2, h, w), bool)
    x = cross_view_consistency(np.stack([p0, p1]), np.stack([T, T]), [k, k], mask, 0)
    assert x["abs_rel_median"] == pytest.approx(0.1, rel=1e-6) and x["front_5pct"] == 1.0 and x["n_pairs"] == 1
    assert rng is not None


def test_model_input_preview_and_diag_files_roundtrip(frames, tmp_path):
    d, g, poses = frames
    mo = fake_points_model(d, g, poses)
    norm = (np.transpose(mo_input := np.asarray(Image.open(list_inputs(d)[0]).convert("RGB"), np.float32) / 255.0, (2, 0, 1)) - 0.45) / 0.22
    prev = image_preview(norm[None])  # (1,3,H,W) normalised tensor -> HxWx3 uint8
    assert prev.shape == mo_input.shape and prev.dtype == np.uint8 and prev.max() == 255 and prev.min() == 0
    mo.save(tmp_path / "out")
    assert (tmp_path / "out" / f"diag_model_input_{mo.frame_ids[0]:06d}.jpg").is_file()
    back = MethodOutput.load(tmp_path / "out")
    assert set(back.diag_points) == set(mo.diag_points) and len(back.diag_points) == 3
    f = next(iter(mo.diag_points))
    assert np.allclose(back.diag_points[f][0], mo.diag_points[f][0]) and (back.diag_points[f][1] == mo.diag_points[f][1]).all()
    assert mo.extra["diagnostics"]["model_input"]["source"] == "prepped array"


BASE = {"cpu_points_own_psnr_covered_db": 26.0, "gauss_own_nn_rel": 0.003, "multiview_all_psnr_db": 26.0, "input_view_psnr_covered_db": 22.0,
        "cpu_splat_covered_db": 22.5, "render_vs_cpu_splat_db": 30.0}


@pytest.mark.parametrize("change,code", [
    ({"cpu_points_own_psnr_covered_db": 12.0}, "B_INPUT_OR_MAPPING"),
    ({"input_view_psnr_covered_db": 12.0, "render_vs_cpu_splat_db": 11.0}, "C_RENDERER"),
    ({"input_view_psnr_covered_db": 12.0, "render_vs_cpu_splat_db": 28.0, "cpu_splat_covered_db": 12.2}, "NO_HARNESS_FAULT"),
    ({"multiview_all_psnr_db": 14.0, "cross_view_front_5pct": 0.2, "cross_view_abs_rel_median": 0.04}, "E_MULTIVIEW"),
    ({"gauss_own_nn_rel": 0.3}, "A_FRAME_MISMATCH"),
    ({"gauss_own_nn_rel": 0.3, "multiview_all_psnr_db": 14.0}, "A_FRAME_MISMATCH+E_MULTIVIEW"),
    ({}, "NO_HARNESS_FAULT"),
])
def test_verdict_table(change, code):
    san = {**BASE, **change}
    assert run_all.diag_verdict(san)[0] == code
    assert run_all.diag_verdict(san, points_output=False)[0] == "NOT_APPLICABLE"
