"""T-019: the primary held-out appearance values use the ref_sim3 placement (user decision 2026-12-17).

* ref_sim3 = reference pose of held-out frame k moved into the method world by the inverse of a Sim3 fitted on INPUT
  frames only; interp (neighbour midpoint, the old primary) is always reported beside it as appearance.interp_*.
* Held-out information never enters the Sim3 (checked by perturbing every held-out pose).
* No held-out reference pose (S path: the reference SfM leaves them out) -> HELDOUT_REF_MISSING, primary empty, interp kept;
  the evaluation-only registration (recon.eval.sfm.register_heldout_for_eval, pycolmap, model fixed) fills them and lives
  in derived/sfm_eval_*, which can never become a method input.
* Degenerate / failed Sim3 -> status flag only, primary empty (the protocol's failure rule decides).
* Result schema 1.1; 1.0 results are read as "interp was primary".
"""

from __future__ import annotations

import csv
import json
import shutil

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from recon.eval import RESULT_SCHEMA, heldout_diag, run_all, sfm, splits, synth_scene
from recon.eval.methods.base import MethodOutput
from recon.eval.metrics import pose as pm
from recon.eval.results import collect, get, new_result, upgrade_view, write_csv
from recon.eval.session import load_session


def _sim(T, s, R, t):
    out = np.array(T, float, copy=True)
    out[..., :3, :3] = np.einsum("ij,...jk->...ik", R, out[..., :3, :3])
    out[..., :3, 3] = s * np.einsum("ij,...j->...i", R, out[..., :3, 3]) + t
    return out


SIM = (2.5, Rotation.from_euler("xyz", [5, -30, 12], degrees=True).as_matrix(), np.array([0.3, 1.0, -2.0]))


def test_schema_is_bumped():
    assert RESULT_SCHEMA == "p0-eval-result/1.1-draft"
    a = run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "SYN-GOOD"])
    assert a.heldout_pose_primary == "ref_sim3" and a.eval_register == "auto"  # new default
    assert run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "SYN-GOOD", "--heldout-pose-primary", "interp"]).heldout_pose_primary == "interp"
    with pytest.raises(SystemExit):
        run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "SYN-GOOD", "--heldout-pose-primary", "ttpo"])


# ------------------------------------------------------------------ the Sim3 never sees a held-out frame
def test_placement_sim3_uses_input_frames_only():
    _, Ts, _ = synth_scene.trajectory(15.0, 2.0)
    ids = list(range(len(Ts)))
    sp = splits.make_split(ids, np.arange(len(Ts)) / 2.0, False, 15)
    ref = {i: Ts[i] for i in ids}
    est = _sim(Ts, *SIM)  # a method that also returns poses for the held-out frames (it should not; the fit must ignore them)
    a0, st0, info0 = run_all.placement_sim3(ids, est, ref, sp)
    assert st0 == "OK" and not set(info0["frame_ids"]) & set(sp.heldout_ids)
    rng = np.random.default_rng(0)
    est2, ref2 = est.copy(), dict(ref)
    for h in sp.heldout_ids:  # wreck every held-out pose, in the method output AND in the reference
        est2[h, :3, 3] += rng.normal(0, 50, 3)
        ref2[h] = ref2[h].copy()
        ref2[h][:3, :3] = Rotation.random(random_state=h).as_matrix()
        ref2[h][:3, 3] += rng.normal(0, 50, 3)
    a1, st1, _ = run_all.placement_sim3(ids, est2, ref2, sp)
    assert st1 == "OK"
    for k in ("scale", "R", "t"):
        assert np.allclose(a0[k], a1[k], atol=1e-12)
    # the reference pose of k then lands on the method's (true) pose of k
    h = sp.heldout_ids[0]
    assert np.allclose(heldout_diag.ref_pose_in_model(ref[h], a0), est[h], atol=1e-6)


def test_placement_sim3_failures_are_flags():
    _, Ts, _ = synth_scene.trajectory(15.0, 2.0)
    ids = list(range(len(Ts)))
    sp = splits.make_split(ids, np.arange(len(Ts)) / 2.0, False, 15)
    still = Ts.copy()
    still[:, :3, 3] = 0.0  # no baseline at all
    assert run_all.placement_sim3(ids, still, {i: still[i] for i in ids}, sp, min_spread=0.5)[1] == "SIM3_DEGENERATE"
    assert run_all.placement_sim3(ids, Ts, {}, sp)[1] == "NO_REFERENCE"
    assert run_all.placement_sim3(ids, Ts, {ids[0]: Ts[0], ids[1]: Ts[1]}, sp)[1] == "SIM3_FAILED"
    summ = {"psnr_db": 14.0, "ssim": 0.4, "lpips_alex": 0.5, "hole_pct": 1.0, "psnr_cc_db": 15.0, "n_frames": 4}
    app = run_all.appearance_record("ref_sim3", "SIM3_DEGENERATE", summ, None, "reference:x", {}, [], "cpu")
    assert app["psnr_db"] is None and app["lpips_alex"] is None and app["heldout_pose_status"] == "SIM3_DEGENERATE"
    assert app["interp_psnr_db"] == 14.0 and app["interp_lpips_alex"] == 0.5 and app["n_frames"] == 0
    app_i = run_all.appearance_record("interp", "SIM3_DEGENERATE", summ, None, None, {}, [], "cpu")
    assert app_i["psnr_db"] == 14.0 and app_i["heldout_pose_status"] == "OK" and app_i["ref_sim3_status"] == "SIM3_DEGENERATE"


# ------------------------------------------------------------------ harness on the synthetic scene
@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("t019")
    info = synth_scene.build(root, duration_s=15.0)
    argv = ["--sessions", str(root / "export"), "--out", str(root / "results"), "--methods", "SYN-GOOD,SYN-NOISY", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips"]
    assert run_all.main(argv) == 0
    return root, info, argv


def _res(root, method="SYN-GOOD"):
    return json.loads((root / "results" / "zz-misc" / synth_scene.SESSION_ID / f"{method}_C-img_15s.json").read_text())


def test_primary_is_ref_sim3_with_interp_beside_it(run):
    root, info, _ = run
    for m in ("SYN-GOOD", "SYN-NOISY"):
        r = _res(root, m)
        a = r["appearance"]
        assert r["schema"] == RESULT_SCHEMA and a["heldout_pose_primary"] == "ref_sim3" and a["heldout_pose_status"] == "OK"
        assert a["heldout_ref_source"] == "reference:sfm_synthetic_1.0.0+sfm_eval_synthetic-1.0.0"
        assert a["psnr_db"] == a["ref_sim3_psnr_db"] and a["interp_psnr_db"] is not None and a["interp_hole_pct"] is not None
        assert a["n_frames"] == a["interp_n_frames"] == r["n_heldout"]
        assert not set(a["heldout_sim3"]["frame_ids"]) & set(json.loads((root / "results" / "zz-misc" / synth_scene.SESSION_ID / "session.json").read_text())["splits"]["15"]["heldout_ids"])
    good = _res(root)
    assert good["appearance"]["psnr_db"] > good["appearance"]["interp_psnr_db"]  # placement error removed
    rd = root / "results" / "zz-misc" / synth_scene.SESSION_ID / "SYN-GOOD_C-img_15s"
    rows = list(csv.DictReader(open(rd / "per_frame.csv")))
    assert rows and all(x["heldout_pose"] == "ref_sim3" and x["psnr_db"] == x["ref_sim3_psnr_db"] for x in rows)
    assert list((rd / "renders").glob("*_render_interp.png")) and list((rd / "renders").glob("*_render.png"))
    csv_rows = list(csv.DictReader(open(root / "results" / "results.csv")))
    assert {x["heldout_pose_primary"] for x in csv_rows} == {"ref_sim3"} and all(x["interp_psnr_db"] for x in csv_rows)


def test_option_interp_restores_the_old_primary(run, tmp_path):
    root, info, argv = run
    a = run_all.parse_args(argv + ["--heldout-pose-primary", "interp"])
    sess = load_session(info["session"])
    sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, 15)
    mo = MethodOutput.load(root / "results" / "zz-misc" / synth_scene.SESSION_ID / "SYN-GOOD_C-img_15s" / "method_out")
    name, ref_poses, pts, metric = run_all.pose_reference(sess)
    href = run_all.heldout_reference(sess, name, ref_poses, metric, sp, a)
    r = new_result(sess.info(), "SYN-GOOD", "C-img", 15)
    r["status"] = "OK"
    run_all.evaluate(sess, sp, mo, name, ref_poses, pts, metric, r, tmp_path, a, None, None, heldout_ref=href)
    new = _res(root)["appearance"]
    ap_ = r["appearance"]
    assert ap_["heldout_pose_primary"] == "interp" and ap_["heldout_init"] == "neighbor_interp_mid"
    assert ap_["psnr_db"] == pytest.approx(new["interp_psnr_db"]) and ap_["ref_sim3_psnr_db"] == pytest.approx(new["psnr_db"])


def test_missing_heldout_reference_leaves_primary_empty(tmp_path):
    info = synth_scene.build(tmp_path, duration_s=15.0, eval_reference=False)  # reference without held-out frames, no sparse/
    argv = ["--sessions", str(tmp_path / "export"), "--out", str(tmp_path / "results"), "--methods", "SYN-GOOD", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips"]
    assert run_all.main(argv) == 0
    r = _res(tmp_path)
    a = r["appearance"]
    assert a["heldout_pose_status"] == "HELDOUT_REF_MISSING" and a["psnr_db"] is None and a["lpips_alex"] is None
    assert a["interp_psnr_db"] is not None and len(a["heldout_ref_missing"]) == r["n_heldout"]
    assert any(f.startswith("HELDOUT_REF_MISSING") for f in r["flags"]) and r["status"] == "OK"
    sj = json.loads((tmp_path / "results" / "zz-misc" / synth_scene.SESSION_ID / "session.json").read_text())
    assert "no sparse/" in sj["splits"]["15"]["heldout_reference"]["eval_register_error"]


# ------------------------------------------------------------------ evaluation-only registration (pycolmap, CPU)
pycolmap = pytest.importorskip("pycolmap")


@pytest.fixture(scope="module")
def sfm_session(tmp_path_factory):
    root = tmp_path_factory.mktemp("t019sfm")
    info = synth_scene.build(root, duration_s=15.0, eval_reference=False)
    sess = load_session(info["session"])
    out = sfm.run_reference(sess, None, cross="none")
    assert "glomap" in out
    return root, info


def test_eval_registration_fixed_model_and_separate_folder(sfm_session):
    root, info = sfm_session
    sess = load_session(info["session"])
    base = sess.sfm["glomap"]
    sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, 15)
    assert not set(sp.heldout_ids) & set(base.ids)  # the reference SfM leaves the held-out frames out (p0_eval 4.2-5)
    reg = sfm.register_heldout_for_eval(sess, base, sp)
    assert sorted(reg["poses"]) == sorted(sp.heldout_ids) and not reg["failed"]
    assert all(x["n_inliers"] >= sfm.EVAL_MIN_INLIERS for x in reg["per_frame"])
    s2 = load_session(info["session"])  # contract-valid with the new folder
    name = sfm.eval_folder_name(base.tool, base.tool_version)
    assert name.startswith("sfm_eval_") and name in s2.sfm_eval and all(not k.startswith("sfm_eval") for k in s2.sfm)
    assert all(v.meta.get("purpose") != sfm.EVAL_PURPOSE for v in s2.sfm.values())
    ev = s2.sfm_eval[name]
    assert ev.meta["base_ref"] == base.folder.name and ev.meta["fixed_input_model"] is True
    bp, ep = base.pose_of(), ev.pose_of()
    assert all(np.allclose(ep[i], bp[i], atol=1e-6) for i in bp)  # input poses unchanged
    # accuracy: after the input-frame Sim3 to the truth, a registered held-out pose is as good as its input neighbours
    tr = np.load(info["truth"])
    true = {i: T for i, T in zip(sess.frame_ids, tr["c2w"])}
    inp = [i for i in sp.input_ids if i in bp]
    al = pm.align(np.stack([bp[i] for i in inp]), np.stack([true[i] for i in inp]), "sim3")
    for h in sp.heldout_ids:
        fa, fb = sp.neighbours[h]
        e_h = heldout_diag.pose_delta(al.apply_poses(ep[h][None])[0], true[h])[0]
        e_n = max(heldout_diag.pose_delta(al.apply_poses(bp[f][None])[0], true[f])[0] for f in (fa, fb))
        assert e_h <= e_n + 1.0, (h, e_h, e_n)
    # the leak guards: the eval folder is refused as an input; the method-input SfM stays clean of held-out frames
    with pytest.raises(splits.LeakError, match="LEAK_EVAL_SFM_AS_INPUT"):
        run_all.assert_not_eval_sfm(ev)
    run_all.assert_not_eval_sfm(base)
    run_all.assert_sfm_clean(base, sp)
    with pytest.raises(splits.LeakError, match="LEAK_SFM_INCLUDES_HELDOUT"):
        run_all.assert_sfm_clean(ev, sp)  # it WOULD leak if it were ever handed over
    name_ref, *_ = run_all.pose_reference(s2)
    assert "eval" not in name_ref  # never the pose reference either
    shutil.rmtree(ev.folder)


def test_harness_registers_held_out_frames_when_the_reference_lacks_them(sfm_session):
    root, info = sfm_session
    out = root / "results"
    argv = ["--sessions", str(root / "export"), "--out", str(out), "--methods", "SYN-GOOD", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips"]
    assert run_all.main(argv) == 0
    r = _res(root)
    a = r["appearance"]
    assert a["heldout_pose_status"] == "OK" and "sfm_eval_glomap-" in a["heldout_ref_source"] and a["psnr_db"] is not None
    assert r["pose"]["reference"].startswith("sfm_glomap_")  # the pose reference stays the method-input-clean SfM
    s = load_session(info["session"])
    assert len(s.sfm_eval) == 1 and not any(k.startswith("sfm_eval") for k in s.sfm)
    # the next run reuses the folder: with --eval-register off it still finds the held-out poses there
    off = root / "results_off"
    assert run_all.main(argv[:3] + [str(off)] + argv[4:] + ["--eval-register", "off"]) == 0
    r2 = json.loads(next(off.rglob("SYN-GOOD_C-img_15s.json")).read_text())
    assert r2["appearance"]["heldout_pose_status"] == "OK" and r2["appearance"]["psnr_db"] == pytest.approx(a["psnr_db"])


# ------------------------------------------------------------------ old results
def test_legacy_results_read_as_interp_primary(tmp_path):
    from research.analysis import loader

    d = tmp_path / "zz-misc" / "20240101_open_001"
    d.mkdir(parents=True)
    old = {"schema": "p0-eval-result/1.0-draft", "session_id": "20240101_open_001", "region": "zz-misc", "method": "FF-MA",
           "config": "C-img", "duration_s": 30, "status": "OK", "flags": [],
           "appearance": {"psnr_db": 12.9, "ssim": 0.23, "lpips_alex": 0.51, "hole_pct": 2.0, "psnr_cc_db": 13.5,
                          "heldout_init": "neighbor_interp_mid", "ttpo": "off"}}
    new = json.loads(json.dumps(old))
    new.update({"schema": RESULT_SCHEMA, "method": "X-REF", "config": "FF-MA-R1000-lowop"})
    new["appearance"] = {"psnr_db": 16.8, "lpips_alex": 0.34, "ssim": 0.43, "hole_pct": 1.0, "psnr_cc_db": 17.0,
                         "heldout_pose_primary": "ref_sim3", "heldout_pose_status": "OK",
                         "interp_psnr_db": 12.9, "interp_lpips_alex": 0.51, "interp_ssim": 0.23, "interp_psnr_cc_db": 13.5}
    (d / "FF-MA_C-img_30s.json").write_text(json.dumps(old))
    (d / "X-REF_FF-MA-R1000-lowop_30s.json").write_text(json.dumps(new))
    rows = {r["method"]: r for r in collect(tmp_path)}
    assert rows["FF-MA"]["appearance"]["heldout_pose_primary"] == "interp" and rows["FF-MA"]["appearance"]["interp_psnr_db"] == 12.9
    assert rows["FF-MA"]["appearance"]["legacy_schema"] == "p0-eval-result/1.0-draft"
    assert get(rows["X-REF"], "appearance.heldout_pose_primary") == "ref_sim3"
    assert upgrade_view(rows["X-REF"]) is rows["X-REF"]
    c = {r["method"]: r for r in csv.DictReader(open(write_csv(tmp_path)))}
    assert c["FF-MA"]["heldout_pose_primary"] == "interp" and c["FF-MA"]["psnr_db"] == "12.9" and c["FF-MA"]["interp_psnr_db"] == "12.9"
    assert c["X-REF"]["heldout_pose_primary"] == "ref_sim3" and c["X-REF"]["interp_psnr_db"] == "12.9"
    # research/analysis loader: new columns, old results marked
    runs = {r["method"]: r for r in loader.load_results(tmp_path)}
    assert runs["FF-MA"]["heldout_pose_primary"] == "interp" and runs["FF-MA"]["heldout_pose_legacy"] is True
    assert runs["FF-MA"]["lpips"] == runs["FF-MA"]["lpips_interp"] == 0.51
    assert runs["X-REF"]["heldout_pose_primary"] == "ref_sim3" and runs["X-REF"]["heldout_pose_legacy"] is False
    assert runs["X-REF"]["lpips"] == 0.34 and runs["X-REF"]["lpips_interp"] == 0.51
    assert loader.primary_mix(list(runs.values())) == {"interp": 1, "ref_sim3": 1}
