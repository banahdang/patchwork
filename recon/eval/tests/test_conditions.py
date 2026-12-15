"""QA round-1 conditions: M3 (pose given as input), R1 (SfM leak), R2 (relative-only GEO), R3 (costlog), R5 (split gap)."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from recon.eval import heldout, run_all, splits, synth_scene
from recon.eval.methods.base import MethodOutput
from recon.eval.report import build as rb
from recon.eval.results import CSV_COLUMNS, get, new_result
from recon.eval.session import SfmRef, load_session

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("cond")
    info = synth_scene.build(root, duration_s=15.0)
    argv = ["--sessions", str(root / "export"), "--out", str(root / "results"), "--methods", "SYN-GOOD", "--durations", "15",
            "--gt-root", str(root / "gt_lidar"), "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips"]
    assert run_all.main(argv) == 0
    return root, info, argv


# ------------------------------------------------------------------ M3
def _evaluate(run, config):
    root, info, argv = run
    a = run_all.parse_args(argv)
    sess = load_session(info["session"])
    sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, 15)
    rdir = root / "results" / "zz-misc" / synth_scene.SESSION_ID / "SYN-GOOD_C-img_15s"
    mo = MethodOutput.load(rdir / "method_out")
    name, poses, pts, metric = run_all.pose_reference(sess)
    r = new_result(sess.info(), "SYN-GOOD", config, 15)
    r.update({"status": "OK"})
    run_all.evaluate(sess, sp, mo, name, poses, pts, metric, r, root / f"tmp_{config}", a, None, None)
    return r


def test_pose_given_as_input_is_marked_not_comparable(run):
    r = _evaluate(run, "C-pose")
    p = r["pose"]
    assert r["pose_given_as_input"] is True and p["pose_given_as_input"] is True and p["comparable"] is False
    assert p["display"] == "입력 자세 — 비교 불가"
    for k in ("ate_pct", "ate_sim3", "are_deg", "rpe_1s", "rpe_1f"):
        assert k not in p
    assert "values_not_comparable" in p and "alignment" in p
    assert any(f.startswith("POSE_GIVEN_AS_INPUT") for f in r["flags"])
    # CSV columns for pose are empty, the marker is present
    assert get(r, "pose.ate_pct") is None and get(r, "pose_given_as_input") is True
    assert "pose_given_as_input" in [c for c, _ in CSV_COLUMNS]


def test_image_only_run_keeps_pose_metrics(run):
    r = _evaluate(run, "C-img")
    assert r["pose_given_as_input"] is False and r["pose"]["ate_pct"] is not None and "pose_given_as_input" not in r["pose"]


def test_best_and_cells_skip_pose_given_rows():
    good = {"method": "A", "config": "C-img", "status": "OK", "pose": {"ate_pct": 0.5, "reference": "x"}}
    given = {"method": "A", "config": "C-pose", "status": "OK", "pose_given_as_input": True,
             "pose": {"pose_given_as_input": True, "reference": "x"}}
    assert rb.excluded_from_best(given, "pose.ate_pct") and not rb.excluded_from_best(good, "pose.ate_pct")
    assert not rb.excluded_from_best(given, "appearance.psnr_db")  # appearance of that run still counts
    cell = rb.table_cell(given, "pose.ate_pct", ".2f", "low", {"pose.ate_pct": 0.0}, 2)
    assert "입력 자세" in cell and "best" not in cell
    assert "best" in rb.table_cell(good, "pose.ate_pct", ".2f", "low", {"pose.ate_pct": 0.5}, 2)


# ------------------------------------------------------------------ R2
def test_relative_only_and_null_reasons():
    rel = {"status": "OK", "geometry": {"aligned": True, "judgeable": "relative_only", "ground_med_m": 0.2}}
    assert rb.excluded_from_best(rel, "geometry.ground_med_m")
    c = rb.table_cell(rel, "geometry.ground_med_m", ".3f", "low", {"geometry.ground_med_m": 0.2}, 2)
    assert "0.200*" in c and "best" not in c and "상대 비교만" in c
    nul = {"status": "OK", "geometry": {"aligned": False, "reason": "NOT_IMPLEMENTED"}}
    assert "미구현" in rb.table_cell(nul, "geometry.ground_med_m", ".3f", "low", {}, 2)
    assert "–" not in rb.table_cell(nul, "geometry.ground_med_m", ".3f", "low", {}, 2)
    oom = {"status": "OOM"}
    assert ">OOM<" in rb.table_cell(oom, "appearance.psnr_db", ".2f", "high", {}, 2)
    assert "미측정" in rb.table_cell({"status": "OK"}, "size.spz_mib", ".2f", "low", {}, 2)


def test_synthetic_geometry_has_judgeable_field(run):
    root, info, _ = run
    r = json.loads((root / "results" / "zz-misc" / synth_scene.SESSION_ID / "SYN-GOOD_C-img_15s.json").read_text())
    g = r["geometry"]
    assert g["judgeable"] in ("absolute", "relative_only")
    assert (g["judgeable"] == "relative_only") == (g["scale_observable"] is False)
    assert (any(f.startswith("GEO_RELATIVE_ONLY") for f in r["flags"])) == (g["judgeable"] == "relative_only")


def test_report_builds_with_new_cells(run, tmp_path):
    root, _, _ = run
    out = rb.build(root / "results", tmp_path / "r.html", None, 5.0, 20000, False)
    assert "legend" in Path(out).read_text(encoding="utf-8")


# ------------------------------------------------------------------ R1
def test_sfm_with_heldout_frame_is_refused(run):
    root, info, _ = run
    sess = load_session(info["session"])
    sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, 15)
    ids = list(sp.input_ids)
    T = np.tile(np.eye(4), (len(ids), 1, 1))
    ok = SfmRef(Path("derived/sfm_x"), "x", "1", ids, np.arange(len(ids), dtype=float), T, {}, None)
    run_all.assert_sfm_clean(ok, sp)
    bad = SfmRef(Path("derived/sfm_x"), "x", "1", ids + [sp.heldout_ids[0]], np.arange(len(ids) + 1, dtype=float),
                 np.tile(np.eye(4), (len(ids) + 1, 1, 1)), {}, None)
    with pytest.raises(splits.LeakError, match="LEAK_SFM_INCLUDES_HELDOUT"):
        run_all.assert_sfm_clean(bad, sp)


# ------------------------------------------------------------------ R3
def _costlog(tmp_path, *args, **env):
    import os

    e = dict(os.environ, PATH="/nonexistent", **env)  # no nvidia-smi on PATH: GPU unknown (also on a GPU host)
    e.pop("VERDA_PRICE_PER_H", None)
    e.update(env)
    return subprocess.run([sys.executable, str(REPO / "recon/eval/server/costlog.py"), *args, "--dir", str(tmp_path)],
                          env=e, capture_output=True, text=True)


def test_costlog_unknown_gpu_warns_and_fails(tmp_path):
    p = _costlog(tmp_path, "now")
    assert p.returncode == 3 and "WARNING" in p.stderr and "VERDA_PRICE_PER_H" in p.stderr
    assert "UNKNOWN_GPU_PRICE" in next(tmp_path.glob("costlog_*.csv")).read_text()
    t = subprocess.run([sys.executable, str(REPO / "recon/eval/server/costlog.py"), "total", "--dir", str(tmp_path)], capture_output=True, text=True)
    assert t.returncode == 3 and "lower bound" in t.stderr


def test_costlog_price_from_env_is_ok(tmp_path):
    p = _costlog(tmp_path, "now", VERDA_PRICE_PER_H="3.5")
    assert p.returncode == 0 and p.stderr == ""


# ------------------------------------------------------------------ R5
def test_split_score_masks_keep_ssim_window_off_the_fit_half():
    h, w = 40, 64
    L, R = heldout.half_masks(h, w)
    sR, sL = heldout.score_masks(h, w)
    assert not (sR & L).any() and not (sL & R).any()
    assert sR[:, 32 + heldout.SPLIT_GAP_PX:].all() and not sR[:, :32 + heldout.SPLIT_GAP_PX].any()
    assert sL.sum() == h * (32 - heldout.SPLIT_GAP_PX)
    assert heldout.TTPO_PARAMS["split_gap_px"] == heldout.SPLIT_GAP_PX
