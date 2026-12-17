"""T-017: A path = X-REF (feed-forward output + short gsplat optimisation, exploratory) next to direct fusion and FF-AS.

No GPU / gsplat here, so the optimisation loop itself is not run. Checked on CPU:

* config names <FROM>-R<steps>-<init>, their expansion REFINE_FROM x REFINE_STEPS x REFINE_INIT, the scaled schedule,
  the pose-change numbers;
* the lowop init source (per-frame points before the voxel merge) is written only when asked and leaves the scored
  Gaussians (frozen v1 rule) unchanged;
* the orchestrator: X-REF gets the source run as --init-dir (input frames only), a missing source / missing per-frame
  points gives a recorded CRASH for that config only, results carry ``refine.*`` (JSON and results.csv), the method code
  is never B1 (research/analysis selects B1 without looking at the config);
* the compare page.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from recon.eval import run_all, synth_scene
from recon.eval.methods import all_specs
from recon.eval.methods import gsplat_train as gt
from recon.eval.methods.base import MethodOutput
from recon.eval.tests.test_t016b_probes import fake_points_model, frames  # noqa: F401 - fixture


# ------------------------------------------------------------------ config names
def test_config_names_round_trip_and_expand():
    assert gt.refine_config("FF-MA", 300) == "MA-R300-fused"
    assert gt.parse_refine_config("PI3-R1000-lowop") == ("FF-PI3", 1000, "lowop")
    assert gt.parse_refine_config("DA3-R3000-fused") == ("FF-DA3", 3000, "fused")
    for bad in ("C-img", "MA-300-fused", "MA-R300-dense", "MA-R0-fused", "MA-R030-fused", "-R300-fused", "MA-R300"):
        with pytest.raises(ValueError):
            gt.parse_refine_config(bad)
    with pytest.raises(ValueError):
        gt.refine_config("B1", 300)
    cfg = gt.expand_refine_configs(["FF-MA", "FF-PI3", "FF-MA"], [300, 1000, 300], ["fused", "lowop"])
    assert cfg == ["MA-R300-fused", "MA-R1000-fused", "MA-R300-lowop", "MA-R1000-lowop",
                   "PI3-R300-fused", "PI3-R1000-fused", "PI3-R300-lowop", "PI3-R1000-lowop"]


def test_spec_is_exploratory_not_b1():
    s = all_specs()["X-REF"]
    assert s.kind == "explore" and s.env == "ff" and s.output == "gaussians"
    assert json.loads(s.notes)["exploratory"] is True
    assert gt.B_PARAMS["B1"]["steps"] == 3000  # protocol B1 unchanged
    assert run_all.TIMEOUTS_S["explore"] >= 600


def test_schedule_scales_with_steps():
    s300, s1k, s3k = (gt.refine_schedule(n) for n in (300, 1000, 3000))
    assert (s300["refine_start_iter"], s300["refine_every"], s300["refine_stop_iter"]) == (50, 25, 270)
    assert (s1k["refine_start_iter"], s1k["refine_every"], s1k["refine_stop_iter"]) == (166, 83, 900)
    assert (s3k["refine_start_iter"], s3k["refine_every"], s3k["refine_stop_iter"]) == (500, 100, 2700)
    for s, n in ((s300, 300), (s1k, 1000), (s3k, 3000)):
        assert s["reset_every"] > n and s["prune_opa"] == 0.005  # no opacity reset inside the run
        assert s["refine_start_iter"] < s["refine_stop_iter"]   # at least one refine (prune) step happens
    assert gt.refine_schedule(300, "lowop")["prune_opa"] == 0.02
    # the keys are DefaultStrategy fields (gsplat 1.4 / 1.5)
    assert set(s300) == {"refine_start_iter", "refine_every", "refine_stop_iter", "reset_every", "prune_opa"}


def test_pose_delta_numbers():
    c0 = np.tile(np.eye(4), (4, 1, 1))
    c1 = c0.copy()
    c1[1, :3, :3] = Rotation.from_euler("y", 2.0, degrees=True).as_matrix()
    c1[2, :3, 3] = [0.0, 0.1, 0.0]
    d = gt.pose_delta(c0, c1, scene=10.0)
    assert d["rot_max_deg"] == pytest.approx(2.0, abs=1e-6) and d["rot_rms_deg"] == pytest.approx(1.0, abs=1e-6)
    assert d["trans_rms"] == pytest.approx(0.05, abs=1e-9) and d["trans_rms_rel_scene"] == pytest.approx(0.005, abs=1e-9)


# ------------------------------------------------------------------ lowop init source
def test_frame_points_only_when_asked_and_scored_rule_unchanged(frames, monkeypatch, tmp_path):  # noqa: F811
    d, g, poses = frames
    monkeypatch.delenv("PW_FRAME_POINTS_MAX", raising=False)
    off = fake_points_model(d, g, poses)
    assert off.frame_points == {}
    off.save(tmp_path / "off")
    assert not (tmp_path / "off" / "frame_points.npz").exists()
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "20000")
    on = fake_points_model(d, g, poses)
    np.testing.assert_array_equal(on.gaussians.means, off.gaussians.means)  # frozen v1 Gaussians untouched
    fp = on.frame_points
    n_in = on.extra["point_to_gaussian"]["n_points"]
    assert 0 < len(fp["points"]) <= 20000 < n_in and len(np.unique(fp["frame"])) == len(on.frame_ids)
    assert set(np.unique(fp["frame"])) <= set(on.frame_ids) and np.all(fp["radius"] > 0)
    on.save(tmp_path / "on")
    lg, info = gt.lowop_gaussians(tmp_path / "on")
    assert len(lg) == len(fp["points"]) and np.allclose(lg.opacity, gt.REFINE_LOWOP_OPACITY)
    assert info["n_frames"] == len(on.frame_ids)
    with pytest.raises(FileNotFoundError, match="PW_FRAME_POINTS_MAX"):
        gt.lowop_gaussians(tmp_path / "off")
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "lots")
    with pytest.raises(ValueError):
        fake_points_model(d, g, poses)


# ------------------------------------------------------------------ orchestrator
def test_parse_args_refine(tmp_path):
    a = run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "FF-MA,FF-PI3,X-REF", "--refine-from", "FF-MA,FF-PI3",
                            "--refine-steps", "300,1000", "--refine-init", "fused,lowop"])
    assert len(a.refine_configs) == 8 and a.refine_configs[0] == "MA-R300-fused"
    d = run_all.parse_args(["--sessions", "x", "--out", "y", "--methods", "FF-MA,X-REF"])
    assert d.refine_configs == ["MA-R300-fused", "MA-R1000-fused", "MA-R3000-fused"]  # defaults: FF-MA, 300/1000/3000, fused
    for bad in (["--methods", "X-REF,FF-MA"], ["--methods", "FF-MA,X-REF", "--refine-init", "dense"],
                ["--methods", "B2,X-REF", "--refine-from", "B2"], ["--methods", "FF-MA,X-REF", "--refine-steps", "0"]):
        with pytest.raises(SystemExit):
            run_all.parse_args(["--sessions", "x", "--out", "y", *bad])


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("t017")
    info = synth_scene.build(root, duration_s=15.0)
    return root, info


def fake_workers(monkeypatch, calls):
    """FF-MA -> the SYN-PTS worker (CPU point-map wrapper); X-REF -> a stand-in that copies its source's Gaussians,
    nudges the poses and writes the refine record the real trainer writes (gsplat is not available on CPU)."""
    real = run_all.run_worker

    def fake(code, spec, inp, out, a, config, repeats, extra, truth=None):
        calls.append((code, config, list(extra), sorted(p.name for p in Path(inp).iterdir())))
        if code == "FF-MA":
            return real("SYN-PTS", all_specs()["SYN-PTS"], inp, out, a, "C-img", repeats, extra, truth)
        assert code == "X-REF"
        init = Path(extra[extra.index("--init-dir") + 1])
        src, steps, ini = gt.parse_refine_config(config)
        mo = MethodOutput.load(init)
        g = mo.gaussians if ini == "fused" else gt.lowop_gaussians(init)[0]
        if ini == "lowop":  # stands in for the optimisation, which raises the opacity of what the views confirm
            assert np.allclose(g.opacity, gt.REFINE_LOWOP_OPACITY)
            g.opacity_logit = np.full(len(g), 2.2)
        c2w = mo.c2w.copy()
        c2w[:, :3, 3] += 1e-3
        scene = float(np.median(np.linalg.norm(g.means - c2w[:, :3, 3].mean(0), axis=1)))
        ref = {"exploratory": True, "from": src, "steps": steps, "init": ini, "config": config, "schedule": gt.refine_schedule(steps, ini),
               "n_gaussians_init": len(g), "n_gaussians_final": len(g), "init_info": {}, "loop_s": steps * 0.01,
               "loop_s_at_step": {str(steps): steps * 0.01}, "ms_per_step": 10.0, "train_hw": [1, 1],
               "pose_delta": gt.pose_delta(mo.c2w, c2w, scene), "params": gt.REFINE_PARAMS}
        MethodOutput(mo.frame_ids, c2w, mo.intrinsics, g, {"refine": ref}).save(out)
        st = {"status": "OK", "timing_s": {"preprocess": 0.1, "infer": ref["loop_s"], "postprocess": 0.1, "total_warm": ref["loop_s"] + 0.2}}
        (out / "status.json").write_text(json.dumps(st))
        return st

    monkeypatch.setattr(run_all, "run_worker", fake)


def test_xref_runs_after_its_source_and_records_refine(synth, monkeypatch):
    root, info = synth
    calls = []
    fake_workers(monkeypatch, calls)
    monkeypatch.setenv("PW_FRAME_POINTS_MAX", "50000")
    out = root / "results"
    args = ["--sessions", str(root / "export"), "--out", str(out), "--methods", "FF-MA,X-REF", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--no-lpips", "--truth", str(info["truth"]),
            "--refine-from", "FF-MA,FF-PI3", "--refine-steps", "300,1000", "--refine-init", "fused,lowop"]
    assert run_all.main(args) == 0
    sdir = out / "zz-misc" / synth_scene.SESSION_ID
    held = json.loads((sdir / "session.json").read_text())["splits"]["15"]["heldout_ids"]
    xref = [c for c in calls if c[0] == "X-REF"]
    # FF-MA x 4 configs ran (PI3 was never run -> its 4 configs are recorded, not run)
    assert [c[1] for c in xref] == ["MA-R300-fused", "MA-R1000-fused", "MA-R300-lowop", "MA-R1000-lowop"]
    for code, config, extra, staged in calls:
        assert not {int(s.split(".")[0]) for s in staged} & set(held)  # input frames only
        if code == "X-REF":
            assert extra[extra.index("--init-dir") + 1].endswith("FF-MA_C-img_15s/method_out")
    r = json.loads((sdir / "X-REF_MA-R300-lowop_15s.json").read_text())
    assert r["status"] == "OK" and r["method"] == "X-REF" and r["config"] == "MA-R300-lowop"
    assert r["refine"]["from"] == "FF-MA" and r["refine"]["steps"] == 300 and r["refine"]["init"] == "lowop"
    assert r["refine"]["loop_s"] == pytest.approx(3.0) and r["refine"]["pose_delta_rot_rms_deg"] == pytest.approx(0.0, abs=1e-6)
    assert r["appearance"]["psnr_db"] is not None and r["sanity"]["input_view_psnr_db"] is not None
    assert any(f.startswith("EXPLORATORY") for f in r["flags"])
    miss = json.loads((sdir / "X-REF_PI3-R300-fused_15s.json").read_text())
    assert miss["status"] == "CRASH" and "FF-PI3_C-img_15s.json not found" in miss["error"]
    assert miss["refine"]["from"] == "FF-PI3" and any(f.startswith("XREF_SOURCE_MISSING") for f in miss["flags"])
    rows = list(csv.DictReader(open(out / "results.csv")))
    x = {row["config"]: row for row in rows if row["method"] == "X-REF"}
    assert len(x) == 8 and not [row for row in rows if row["method"] == "B1"]
    assert x["MA-R1000-fused"]["refine_steps"] == "1000" and x["MA-R1000-fused"]["refine_from"] == "FF-MA"
    assert float(x["MA-R1000-fused"]["refine_loop_s"]) == pytest.approx(10.0)
    assert x["MA-R300-fused"]["refine_exploratory"] == "True" and x["MA-R300-fused"]["psnr_db"] != ""
    assert x["PI3-R300-fused"]["status"] == "CRASH" and x["PI3-R300-fused"]["refine_init"] == "fused"
    assert [row for row in rows if row["method"] == "FF-MA"][0]["refine_from"] == ""


def test_lowop_without_frame_points_is_recorded_not_run(synth, monkeypatch, tmp_path):
    root, info = synth
    calls = []
    fake_workers(monkeypatch, calls)
    monkeypatch.delenv("PW_FRAME_POINTS_MAX", raising=False)
    out = tmp_path / "res"
    args = ["--sessions", str(root / "export"), "--out", str(out), "--methods", "FF-MA,X-REF", "--durations", "15",
            "--device", "cpu", "--renderer", "cpu", "--no-lpips", "--truth", str(info["truth"]),
            "--refine-steps", "300", "--refine-init", "fused,lowop"]
    assert run_all.main(args) == 0
    sdir = out / "zz-misc" / synth_scene.SESSION_ID
    assert [c[1] for c in calls if c[0] == "X-REF"] == ["MA-R300-fused"]
    r = json.loads((sdir / "X-REF_MA-R300-lowop_15s.json").read_text())
    assert r["status"] == "CRASH" and "frame_points.npz" in r["error"]
    # the compare page reads the same folder
    from tools.open_data import compare_page

    p = compare_page.build(out, tmp_path / "compare.html", 15)
    h = p.read_text()
    assert "탐색용 구성" in h and "A · X-REF MA-R300-fused" in h and "직접 융합 · FF-MA" in h and "frame_points.npz" in h
    assert "data:image/jpeg;base64" in h
    q = compare_page.build_3d(out, tmp_path / "r3d.html", 15)
    assert "PatchworkViewer" in q.read_text()
    picked = compare_page.pick_3d(__import__("recon.eval.results", fromlist=["collect"]).collect(out), 15)
    assert sorted((r["method"], r["config"]) for r in picked) == [("FF-MA", "C-img"), ("X-REF", "MA-R300-fused")]
