"""T-018: the held-out appearance score can measure camera PLACEMENT instead of quality.

DL3DV compare run (60 of 367 frames, neighbours ~3.3 s apart): input views 12.5 -> 22.5 dB with optimisation, held-out
frames stuck at 12-13 dB, and the held-out renders look clean but from a different viewpoint. The primary held-out pose
is the midpoint of the neighbouring input poses (p0_eval 5.4-1); on a turning, sparse trajectory that midpoint is
several degrees away from the true pose even when every input pose is perfect.

CPU stand-in: PERFECT Gaussians, perfect input poses in a Sim3-moved method world, the true held-out pose off the
midpoint by a few degrees (a turn / hand shake between frames). The interp score is low, the ref_sim3 pose (reference
pose through the inverse of the input-frame Sim3) recovers the image, the verdict says PLACEMENT, and the scored
(primary) values of run_all.evaluate do not change when the diagnostics are switched on.
"""

from __future__ import annotations

import csv

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from recon.eval import heldout, heldout_diag, run_all, splits, synth_scene
from recon.eval.gaussians import Gaussians
from recon.eval.methods.base import MethodOutput
from recon.eval.metrics import pose as pm
from recon.eval.render import render_cpu
from recon.eval.results import CSV_COLUMNS, get, new_result
from recon.eval.session import load_session

W, H = 256, 144
K = {"fx": 190.0, "fy": 190.0, "cx": 128.0, "cy": 72.0}
SIM = (0.5, Rotation.from_euler("xyz", [10, 40, -5], degrees=True).as_matrix(), np.array([1.0, -2.0, 0.5]))


def _sim_poses(T: np.ndarray, s, R, t) -> np.ndarray:
    out = np.array(T, float, copy=True)
    out[..., :3, :3] = np.einsum("ij,...jk->...ik", R, out[..., :3, :3])
    out[..., :3, 3] = s * np.einsum("ij,...j->...i", R, out[..., :3, 3]) + t
    return out


def _sim_gaussians(g: Gaussians, s, R, t) -> Gaussians:
    return Gaussians(s * (R @ g.means.T).T + t, g.log_scales + np.log(s), g.quats_wxyz.copy(), g.opacity_logit.copy(), g.sh0.copy())


@pytest.fixture(scope="module")
def world():
    P, C, _ = synth_scene.make_scene(7, density=40.0)
    g = synth_scene.scene_gaussians(P, C)
    g.log_scales[:] = np.log(0.06)
    _, Ts, _ = synth_scene.trajectory(30, 1.0)
    ids = list(range(0, 14))
    true = {i: Ts[i] for i in ids}
    # held-out k = 4, 12 (k mod 8 == 4): the true pose turns away from the neighbours' midpoint (a look-around between frames)
    for h, (yaw, pitch) in {4: (5.0, 1.5), 12: (-4.0, -2.0)}.items():
        Tm = heldout.interpolate_pose(true[h - 1], true[h + 1], 0.5)
        Tm[:3, :3] = Tm[:3, :3] @ Rotation.from_euler("yx", [yaw, pitch], degrees=True).as_matrix()
        Tm[:3, 3] += np.array([0.10, 0.0, -0.05])
        true[h] = Tm
    gt = {}
    for i in (4, 12):
        rgb, _ = render_cpu(g, true[i], K, W, H)
        gt[i] = np.round(np.clip(rgb, 0, 1) * 255) / 255.0  # 8-bit ground truth like a real frame
    return g, true, gt


def _frames(g_model, T_model: dict, gt: dict):
    out = []
    for h in (4, 12):
        Th = heldout.interpolate_pose(T_model[h - 1], T_model[h + 1], 0.5)
        img, _ = render_cpu(g_model, Th, K, W, H)
        out.append({"h": h, "fa": h - 1, "fb": h + 1, "T_interp": Th, "k_eval": K, "gt": gt[h], "img": img})
    return out


def test_parse_modes():
    assert heldout_diag.parse_modes("interp") == ["interp"]
    assert heldout_diag.parse_modes("ttpo,ref_sim3") == ["interp", "ref_sim3", "ttpo"]
    assert heldout_diag.parse_modes("all") == ["interp", "ref_sim3", "ttpo"]
    assert heldout_diag.parse_modes(None) == ["interp"]
    with pytest.raises(ValueError):
        heldout_diag.parse_modes("gt_pose")
    a = run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "SYN-GOOD"])
    assert a.heldout_pose_modes == ["interp"]  # default: diagnostics off, nothing changes
    with pytest.raises(SystemExit):
        run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "SYN-GOOD", "--heldout-pose", "nope"])


def test_ref_pose_in_model_inverts_the_input_frame_sim3(world):
    _, true, _ = world
    s, R, t = SIM
    inputs = [i for i in true if not splits.is_heldout(i)]
    T_model = _sim_poses(np.stack([true[i] for i in inputs]), s, R, t)
    a = pm.align(T_model, np.stack([true[i] for i in inputs]), "sim3")  # estimate -> reference, input frames only
    Tm = heldout_diag.ref_pose_in_model(true[4], a.as_dict())
    want = _sim_poses(true[4], s, R, t)
    assert np.allclose(Tm, want, atol=1e-6)


def test_perfect_model_scores_low_with_interp_and_high_with_ref_sim3(world, tmp_path):
    g, true, gt = world
    s, R, t = SIM
    g_model = _sim_gaussians(g, s, R, t)
    T_model = {i: _sim_poses(T, s, R, t) for i, T in true.items()}
    inputs = [i for i in true if not splits.is_heldout(i)]
    align = pm.align(np.stack([T_model[i] for i in inputs]), np.stack([true[i] for i in inputs]), "sim3").as_dict()
    render = lambda T, k, w, h: render_cpu(g_model, T, k, w, h)  # noqa: E731
    d = heldout_diag.run(_frames(g_model, T_model, gt), render, g_model, align, true, ["interp", "ref_sim3", "ttpo"], tmp_path)
    assert d["interp"]["psnr_db"] < 20.0  # perfect Gaussians, wrong placement
    assert d["ref_sim3"]["psnr_db"] > 35.0  # same Gaussians, reference placement
    assert d["ref_sim3_gain_db"] > 15.0 and d["verdict"] == "PLACEMENT"
    assert d["pose_rot_deg_median"] > 3.0 and d["pose_shift_px_median"] > 8.0
    assert d["ref_traj_rot_deg_median"] == pytest.approx(d["pose_rot_deg_median"], abs=0.5)  # trajectory itself, no pose error
    assert d["interp_reg2d_psnr_db"] > d["interp_crop_psnr_db"] + 2.0  # a 2D shift already recovers part of it
    assert any("ttpo" in n for n in d["notes"])  # CPU: TTPO needs gsplat, reported not faked
    rows = list(csv.DictReader(open(tmp_path / "heldout_pose_diag.csv")))
    assert [int(r["frame_id"]) for r in rows] == [4, 12] and float(rows[0]["ref_sim3_psnr_db"]) > 35.0
    assert all((tmp_path / p).is_file() for p in d["pictures"]) and len(d["pictures"]) == 2


def test_right_placement_is_not_flagged(world, tmp_path):
    """Control: true held-out pose AT the midpoint -> interp and ref_sim3 agree, verdict is not PLACEMENT."""
    g, true, _ = world
    true = dict(true)
    gt = {}
    for h in (4, 12):
        true[h] = heldout.interpolate_pose(true[h - 1], true[h + 1], 0.5)
        rgb, _ = render_cpu(g, true[h], K, W, H)
        gt[h] = np.round(np.clip(rgb, 0, 1) * 255) / 255.0
    inputs = [i for i in true if not splits.is_heldout(i)]
    align = pm.align(np.stack([true[i] for i in inputs]), np.stack([true[i] for i in inputs]), "sim3").as_dict()
    render = lambda T, k, w, h: render_cpu(g, T, k, w, h)  # noqa: E731
    d = heldout_diag.run(_frames(g, true, gt), render, g, align, true, ["interp", "ref_sim3"], tmp_path)
    assert abs(d["ref_sim3_gain_db"]) < 1.0 and d["verdict"] != "PLACEMENT" and d["pose_shift_px_median"] < 0.5


def test_register_2d_finds_a_pure_shift():
    rng = np.random.default_rng(0)
    from scipy.ndimage import gaussian_filter

    img = np.stack([gaussian_filter(rng.uniform(size=(120, 200)), 2) for _ in range(3)], -1)
    shifted = np.roll(img, (3, -6), axis=(0, 1))
    r = heldout_diag.register_2d(shifted, img)
    assert (r["dx"], r["dy"], r["scale"]) == (6, -3, 1.0) and r["psnr_best_db"] > 60 and r["psnr_crop_db"] < 30


# ------------------------------------------------------------------ harness: the scored values do not move
@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("t018")
    info = synth_scene.build(root, duration_s=15.0)
    argv = ["--sessions", str(root / "export"), "--out", str(root / "results"), "--methods", "SYN-GOOD", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips"]
    assert run_all.main(argv) == 0
    return root, info, argv


def _evaluate(run, extra: list, tag: str):
    root, info, argv = run
    a = run_all.parse_args(argv + extra)
    sess = load_session(info["session"])
    sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, 15)
    mo = MethodOutput.load(root / "results" / "zz-misc" / synth_scene.SESSION_ID / "SYN-GOOD_C-img_15s" / "method_out")
    tr = np.load(info["truth"])
    s, R, t = float(tr["sfm_s"]), tr["sfm_R"], tr["sfm_t"]
    ref = {int(i): T for i, T in zip(sess.frame_ids, _sim_poses(tr["c2w"], s, R, t))}  # reference WITH held-out frames (DL3DV-like)
    r = new_result(sess.info(), "SYN-GOOD", "C-img", 15)
    r["status"] = "OK"
    run_all.evaluate(sess, sp, mo, "sfm_synthetic_1.0.0", ref, None, False, r, root / tag, a, None, None)
    return r


def test_diagnostics_leave_the_primary_score_alone(run):
    base = _evaluate(run, [], "plain")
    diag = _evaluate(run, ["--heldout-pose", "interp,ref_sim3,ttpo"], "diag")
    for key in ("psnr_db", "ssim", "hole_pct", "psnr_cc_db", "ttpo", "heldout_init", "heldout_leak"):
        assert diag["appearance"][key] == base["appearance"][key]
    assert "heldout_pose_diag" not in base["appearance"]
    d = diag["appearance"]["heldout_pose_diag"]
    # T-019: the primary score is now the ref_sim3 placement; the diagnostic interp value equals the secondary interp_psnr_db
    assert d["interp"]["psnr_db"] == pytest.approx(base["appearance"]["interp_psnr_db"])
    assert d["ref_sim3"]["psnr_db"] == pytest.approx(base["appearance"]["psnr_db"], abs=1e-6)
    assert d["ref_sim3"]["n"] == d["interp"]["n"] >= 1
    assert d["primary_unchanged"] is True and "ttpo" in " ".join(d["notes"])
    assert any(f.startswith("HELDOUT_POSE_DIAG ") for f in diag["flags"])
    cols = dict(CSV_COLUMNS)
    assert get(diag, cols["hp_ref_sim3_psnr_db"]) is not None and get(base, cols["hp_ref_sim3_psnr_db"]) is None
    root = run[0]
    assert (root / "diag" / "heldout_pose_diag.csv").is_file()
    assert list((root / "diag" / "diag").glob("heldout_pose_*.jpg"))


# ------------------------------------------------------------------ P0 capture estimate (heldout_sim)
def test_sim_walk_matches_capture_and_midpoint_rule():
    from recon.eval import heldout_sim as hs

    rng = np.random.default_rng(3)
    _, T = hs.walk("typical", rng)
    assert len(T) == 60  # 30 s at 2 fps
    steps = np.linalg.norm(np.diff(T[:, :3, 3], axis=0), axis=1)
    assert 0.45 < np.median(steps) < 0.75  # 0.5-0.7 m between frames
    e = hs.midpoint_errors(T)
    assert [x["k"] for x in e] == [4, 12, 20, 28, 36, 44, 52]
    try:
        hs.SCENARIOS["_still"] = {"turn": 0.0, "look": 0.0, "look_tau": 1.0, "jitter": 0.0, "gait_deg": (0, 0, 0), "bob": 0.0, "sway": 0.0}
        e0 = hs.midpoint_errors(hs.walk("_still", np.random.default_rng(0))[1])
    finally:
        hs.SCENARIOS.pop("_still")
    assert max(x["rot_deg"] for x in e0) < 1e-6 and max(x["trans_cm"] for x in e0) < 0.5  # straight walk: only the gait speed ripple is left
    assert hs.shift_px(e[0]["T_true"], e[0]["T_true"], rng) < 1e-6


def test_sim_cli_small(tmp_path):
    from recon.eval import heldout_sim as hs

    assert hs.main(["--out", str(tmp_path), "--n-traj", "2", "--n-render", "1"]) == 0
    import json

    r = json.loads((tmp_path / "heldout_sim.json").read_text())
    assert set(r["scenarios"]) == {"steady", "typical", "loose"}
    assert r["scenarios"]["loose"]["rot_deg"]["p50"] > r["scenarios"]["steady"]["rot_deg"]["p50"]


def test_harness_cli_and_compare_page(run, tmp_path):
    from tools.open_data import compare_page

    root, info, argv = run
    out = tmp_path / "res"
    i = argv.index("--out")
    argv2 = argv[:i + 1] + [str(out)] + argv[i + 2:] + ["--heldout-pose", "all"]
    assert run_all.main(argv2) == 0
    rows = list(csv.DictReader(open(out / "results.csv"))) if (out / "results.csv").is_file() else []
    js = next(out.rglob("SYN-GOOD_C-img_15s.json"))
    import json

    r = json.loads(js.read_text())
    d = r["appearance"]["heldout_pose_diag"]
    # the synthetic reference SfM leaves the held-out frames out (p0_eval 4.2-5): ref_sim3 is reported missing, not invented
    assert "ref_sim3" not in d and d["interp"]["n"] >= 1 and d["verdict"] in ("UNDECIDED", "PLACEMENT_LIKELY")
    page = compare_page.build(out, tmp_path / "compare.html", duration=15).read_text()
    assert "진단: 기준자세 PSNR" in page and "T-018 보류 자세 진단" in page
    assert rows == [] or "hp_verdict" in rows[0]
