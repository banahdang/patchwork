"""End-to-end on CPU: synthetic session -> worker subprocess -> metrics -> JSON/CSV -> HTML."""

import csv
import gzip
import json
import shutil

import numpy as np
import pytest

from recon.eval import gaussians as gs
from recon.eval import run_all, splits, synth_scene
from recon.eval.session import SessionError, load_session
from recon.eval.worker import classify


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("synth")
    info = synth_scene.build(root, duration_s=15.0)
    return root, info


def _run(root, info, methods, extra=()):
    args = ["--sessions", str(root / "export"), "--out", str(root / "results"), "--methods", methods, "--durations", "15",
            "--gt-root", str(root / "gt_lidar"), "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips", *extra]
    return run_all.main(args)


def test_synthetic_session_is_contract_valid(synth):
    root, info = synth
    s = load_session(info["session"])
    assert s.validation["ok"] and s.path_kind == "S" and len(s.frame_ids) == 60


def test_end_to_end(synth):
    root, info = synth
    assert _run(root, info, "SYN-GOOD,SYN-PTS") == 0
    sdir = root / "results" / "zz-misc" / synth_scene.SESSION_ID
    r = json.loads((sdir / "SYN-GOOD_C-img_15s.json").read_text())
    assert r["schema"].startswith("p0-eval-result/") and r["status"] == "OK"
    assert (r["n_input"], r["n_heldout"]) == (26, 4)
    app = r["appearance"]
    # T-019: primary = ref_sim3 placement (synthetic evaluation-only reference holds the held-out poses), interp_* beside it
    assert app["ttpo"] == "off" and app["heldout_leak"] is False and app["heldout_init"] == "ref_sim3_input_sim3"
    assert app["heldout_pose_primary"] == "ref_sim3" and app["heldout_pose_status"] == "OK"
    assert app["psnr_db"] > 15 and 0 < app["ssim"] <= 1
    assert app["interp_psnr_db"] is not None and app["psnr_db"] >= app["interp_psnr_db"] - 0.5
    assert r["pose"]["are_deg"] < 1.0 and r["pose"]["ate_pct"] < 1.0
    assert r["geometry"]["aligned"] and r["geometry"]["ground_med_m"] < 0.05
    assert r["sanity"]["input_view_psnr_db"] > run_all.INPUT_VIEW_SANITY_DB
    for k in ("appearance", "pose", "geometry", "split", "points_to_gaussians"):
        assert k in r["params"]
    assert r["size"]["n_gaussians"] > 1000 and r["size"]["spz_mib"] > 0
    # held-out renders exist and are the held-out ids
    sj = json.loads((sdir / "session.json").read_text())
    held = sj["splits"]["15"]["heldout_ids"]
    assert sorted(int(p.name[:6]) for p in (sdir / "SYN-GOOD_C-img_15s" / "renders").glob("*_gt.png")) == held
    # point path went through the frozen point -> Gaussian rule
    rp = json.loads((sdir / "SYN-PTS_C-img_15s.json").read_text())
    assert rp["status"] == "OK"
    # T-016 diagnostics: wrapper consistency, covered-pixel PSNR, diagnostic v2 rule rendered next to the scored v1
    assert rp["diagnostics"]["wrapper"]["reproj_px_full_median"] < 0.5
    assert rp["diagnostics"]["point_to_gaussian"]["rule"] == "v1" and rp["diagnostics"]["point_to_gaussian_alt"]["rule"] == "v2"
    assert rp["sanity"]["input_view_psnr_alt_v2_db"] is not None and len(rp["sanity"]["per_frame"]) == 3
    assert (sdir / "SYN-PTS_C-img_15s" / "method_out" / "gaussians_alt_v2.ply").is_file()
    assert not [f for f in rp["flags"] if f.startswith("WRAPPER_INCONSISTENT")]
    rows = list(csv.DictReader(open(root / "results" / "results.csv")))
    assert {x["method"] for x in rows} == {"SYN-GOOD", "SYN-PTS"} and all(x["ttpo"] == "off" for x in rows)


def test_report_html(synth, tmp_path):
    root, info = synth
    if not (root / "results" / "results.csv").is_file():
        _run(root, info, "SYN-GOOD")
    from recon.eval.report.build import build

    out = build(root / "results", tmp_path / "r.html", 15, 20.0, 200_000, True)
    h = out.read_text()
    assert "PatchworkViewer" in h and "splat-data" in h and "TTPO 끔" in h and "합성 장면 예시" in h
    assert "http://" not in h.split("<script id=\"splat-data\"")[0].split("<footer>")[0]  # no network fetches in the page body
    data = json.loads(h.split('<script id="splat-data" type="application/json">')[1].split("</script>")[0])
    assert len(data) >= 1


def test_leak_canary_in_staging(synth, tmp_path, monkeypatch):
    root, info = synth
    s = load_session(info["session"])
    sp = splits.make_split(s.frame_ids, s.t, False, 15)
    sp.input_ids = sp.input_ids + [sp.heldout_ids[0]]  # inject a held-out frame
    with pytest.raises(splits.LeakError):
        run_all.stage_inputs(s, sp, tmp_path / "stage")


def test_timeout_status(synth, tmp_path):
    root, info = synth
    out = tmp_path / "res"
    rc = run_all.main(["--sessions", str(info["session"]), "--out", str(out), "--methods", "SYN-GOOD", "--durations", "15",
                       "--device", "cpu", "--renderer", "cpu", "--truth", str(info["truth"]), "--no-lpips", "--timeout", "0"])
    assert rc == 0
    r = json.loads(next(out.glob("*/*/SYN-GOOD_C-img_15s.json")).read_text())
    assert r["status"] == "TIMEOUT"


def test_invalid_session_refused(synth, tmp_path):
    root, info = synth
    bad = tmp_path / "zz-misc" / synth_scene.SESSION_ID
    shutil.copytree(info["session"], bad)
    (bad / "rgb" / "000003.jpg").unlink()
    with pytest.raises(SessionError):
        load_session(bad)


def test_worker_failure_classes():
    assert classify(RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")) == "OOM"
    assert classify(ValueError("boom")) == "CRASH"


def test_points_to_gaussians_rule():
    r = np.random.default_rng(0)
    P = r.uniform(-1, 1, (5000, 3)) + [0, 0, 10]
    g, info = gs.points_to_gaussians(P, np.full((5000, 3), 0.5), depth=np.full(5000, 10.0), focal=np.full(5000, 500.0),
                                     cam_dist=np.linalg.norm(P, axis=1))
    assert abs(info["voxel"] - 0.005 * np.median(np.linalg.norm(P, axis=1))) < 1e-12
    assert np.allclose(g.opacity, 0.9)
    assert np.allclose(np.exp(g.log_scales), np.maximum(10.0 / 500.0, 0.5 * info["voxel"]))
    assert np.allclose(g.rgb, 0.5)


def test_ply_and_spz_roundtrip(tmp_path):
    r = np.random.default_rng(1)
    q = r.normal(size=(100, 4))
    g = gs.Gaussians(r.normal(size=(100, 3)), r.normal(-3, 0.1, (100, 3)), q / np.linalg.norm(q, axis=1, keepdims=True),
                     r.normal(size=100), r.normal(size=(100, 3)), r.normal(size=(100, 3, 3)))
    gs.write_ply(tmp_path / "a.ply", g)
    h = gs.read_ply(tmp_path / "a.ply")
    for k in ("means", "log_scales", "quats_wxyz", "opacity_logit", "sh0", "shN"):
        assert np.allclose(getattr(g, k), getattr(h, k), atol=1e-5), k
    info = gs.write_spz_v2_fallback(tmp_path / "a.spz", g)
    raw = gzip.decompress((tmp_path / "a.spz").read_bytes())
    magic, ver, n = np.frombuffer(raw[:12], "<u4")
    assert (magic, ver, n) == (0x5053474E, 2, 100) and info["mib"] > 0
    assert len(raw) == 16 + 100 * (9 + 1 + 3 + 3 + 3)
