"""T-013 open-data tools: converter, harness end to end (SYN-*), job entry (dry / argument / failure paths), bundle."""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from contracts import conventions as cv  # noqa: E402
from contracts.validate import validate_session  # noqa: E402
from tools.open_data import colmap_bin as cb  # noqa: E402
from tools.open_data import dl3dv_to_session as dc  # noqa: E402
from tools.open_data import hf_upload, pick_scenes  # noqa: E402
from tools.open_data import synth_dl3dv as sd  # noqa: E402

ENTRY = REPO / "tools" / "open_data" / "hf_job_entry.sh"
H1 = "a" * 64
H2 = "b" * 64


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("dl3dv")
    info = sd.build(root)
    yield info
    sd.cleanup(info)


def test_colmap_roundtrip(tmp_path):
    rng = np.random.default_rng(3)
    cams = [cb.Camera(1, "OPENCV", 640, 480, np.array([500.0, 501.0, 320.5, 240.5, 0.01, -0.02, 0.001, 0.0]))]
    Ts = []
    ims = []
    for i in range(5):
        T = np.eye(4)
        from scipy.spatial.transform import Rotation

        T[:3, :3] = Rotation.from_rotvec(rng.normal(0, 0.5, 3)).as_matrix()
        T[:3, 3] = rng.normal(0, 2, 3)
        Ts.append(T)
        q, t = cv.gl_c2w_to_colmap(T)
        ims.append(cb.Image(i + 1, q, t, 1, f"frame_{i + 1:05d}.png"))
    xyz = rng.normal(size=(50, 3))
    cb.write_model(tmp_path, cams, ims, xyz, np.full((50, 3), 7, np.uint8))
    c = cb.read_cameras_bin(tmp_path / "cameras.bin")[1]
    assert c.model == "OPENCV" and (c.width, c.height) == (640, 480) and c.has_distortion
    assert c.pinhole()["fy"] == 501.0
    r = cb.read_images_bin(tmp_path / "images.bin")
    for i, T in enumerate(Ts):
        back = cv.colmap_to_gl_c2w(r[i + 1].qvec_wxyz, r[i + 1].tvec)
        assert np.allclose(back, T, atol=1e-9)
    p, col = cb.read_points3d_bin(tmp_path / "points3D.bin")
    assert np.allclose(p, xyz) and col.shape == (50, 3)


def test_select_uniform():
    assert dc.select_uniform(10, 20) == list(range(10))
    s = dc.select_uniform(300, 60)
    assert len(s) == 60 and s[0] == 0 and s[-1] == 299
    assert set(dc.select_uniform(300, 60)) <= set(dc.selection_union(300, [60, 120]))


def test_convert_validates_and_refuses_mismatched_images(synth, tmp_path):
    out = tmp_path / "export"
    s = dc.convert(synth["scene"], out, 60, 1)
    rep = validate_session(s)
    assert rep.ok, [str(i) for i in rep.errors]
    assert not rep.warnings, [str(i) for i in rep.warnings]
    meta = json.loads((s / "meta.json").read_text())
    od = meta["extensions"]["open_data"]
    # images_4 has the wrong size for the undistorted camera -> refused; images_2 fits camera / 2
    assert od["image_dir"] == "gaussian_splat/images_2"
    assert meta["region_id"] == "zz-misc" and meta["device"]["id"] == "open" and meta["capture"]["pose_source"] == "sfm"
    assert meta["gps"]["source"] == "manual_start_point" and not (s / "gps.csv").exists()
    assert not (s / "poses.csv").exists() and (s / "frames.csv").is_file()
    assert "NOT BLURRED" in meta["privacy"]["method"]
    blur = json.loads((s / "privacy" / "blur_report.json").read_text())
    assert blur["status"].startswith("not_required") and not any(r["blurred"] for r in blur["per_frame"])
    # poses: derived reference equals the true poses of the picked frames (conversion through conventions only)
    from recon.eval.session import read_poses_csv

    d = s / "derived" / "sfm_dl3dv_colmap-undist"
    ids, t, T = read_poses_csv(d / "poses.csv")
    z = np.load(synth["truth"])
    src = [int(n.split("_")[1].split(".")[0]) - 1 for n in od["source_frames"]]
    assert ids == list(range(60)) and np.allclose(T, z["c2w"][src], atol=1e-6)
    assert np.isclose(t[-1], 29.5)
    intr = json.loads((s / "intrinsics.json").read_text())
    assert intr["width"] == 120 and np.isclose(intr["fx"], float(z["K"][0]) / 2)


def test_nerfstudio_layout(tmp_path):
    info = sd.build(tmp_path, duration_s=15.0, layout="nerfstudio")
    s = dc.convert(info["scene"], tmp_path / "export", 30, 7)
    meta = json.loads((s / "meta.json").read_text())
    assert meta["extensions"]["open_data"]["layout"] == "nerfstudio"
    assert (s / "derived" / "sfm_dl3dv_colmap-opencv" / "poses.csv").is_file()
    assert validate_session(s).ok
    sd.cleanup(info)


def test_labels_fill_device_and_environment(synth, tmp_path):
    lab = {synth["scene"].name: {"bounded": "bd", "device": "pixel6a", "reflection": "abs reflection"}}
    s = dc.convert(synth["scene"], tmp_path / "e", 60, 3, labels=lab)
    m = json.loads((s / "meta.json").read_text())
    assert m["environment"] == "indoor" and m["scene_code"] == "S10" and m["device"]["platform"] == "android"
    assert validate_session(s).ok


def test_harness_end_to_end_with_synthetic_methods(synth, tmp_path):
    exp, truth, out = tmp_path / "export", tmp_path / "truth", tmp_path / "reports"
    s = dc.convert(synth["scene"], exp, 60, 1, image_dir="gaussian_splat/images")  # full size = truth intrinsics
    sd.truth_for_session(synth["truth"], s, truth)
    assert dc.guard_public_only(exp) == []
    from recon.eval.run_all import main as run

    rc = run(["--sessions", str(exp), "--out", str(out), "--methods", "SYN-GOOD,SYN-PTS", "--durations", "30", "--truth", str(truth),
              "--renderer", "cpu", "--device", "cpu", "--no-lpips", "--ref", "dl3dv"])
    assert rc == 0
    rows = list(csv.DictReader(open(out / "results.csv")))
    assert {r["method"] for r in rows} == {"SYN-GOOD", "SYN-PTS"}
    for r in rows:
        assert r["status"] == "OK" and r["pose_reference"] == "sfm_dl3dv_colmap-undist"
        assert float(r["are_deg"]) < 1.0
    res = json.loads(next(out.glob("zz-misc/*/SYN-GOOD_C-img_30s.json")).read_text())
    assert res["geometry"]["reason"] in ("NO_GT", "NO_GPS")  # public data: geometry not judgeable is the normal result
    from recon.eval.report.build import main as report

    assert report(["--results", str(out), "--out", str(out / "report.html"), "--duration", "30"]) in (0, None)
    assert (out / "report.html").stat().st_size > 10_000
    # upload staging: results and small files only, never frames or PLY
    run_dir = tmp_path / "run"
    (run_dir / "logs").mkdir(parents=True)
    (run_dir / "logs" / "x.log").write_text("log")
    shutil.copytree(out, run_dir / "reports")
    shutil.copytree(exp, run_dir / "sessions")
    info = hf_upload.stage(run_dir, tmp_path / "staged")
    files = [p.relative_to(tmp_path / "staged").as_posix() for p in (tmp_path / "staged").rglob("*") if p.is_file()]
    assert "reports/results.csv" in files and "reports/report.html" in files and "logs/x.log" in files
    assert not any(f.endswith(".ply") or "/rgb/" in f or "_stage_" in f or f.endswith(".npy") for f in files)
    assert any(f.startswith("sessions/") and f.endswith("meta.json") for f in files)
    assert info["files"] == len(files) - 1  # + upload_manifest.json


def test_guard_rejects_non_public_sessions(synth, tmp_path):
    exp = tmp_path / "export"
    dc.convert(synth["scene"], exp, 60, 1)
    assert dc.guard_public_only(exp) == []
    user = REPO / "contracts" / "examples" / "valid" / "sessions" / "se-malmo" / "20261206_s23_001"
    shutil.copytree(user, exp / "se-malmo" / user.name)
    bad = dc.guard_public_only(exp)
    assert any("se-malmo" in b for b in bad)
    shutil.rmtree(exp / "se-malmo")
    zz = REPO / "contracts" / "examples" / "valid" / "sessions" / "zz-misc" / "20261207_iph13mini_001"
    shutil.copytree(zz, exp / "zz-misc" / zz.name)  # right region, but a capture session, not open data
    assert any("not produced by" in b for b in dc.guard_public_only(exp))


def test_open_data_session_is_refused_by_export_check_and_does_not_use_it(synth, tmp_path):
    """T-015 (QA T-013 d): a DL3DV session (status not_required, blurred:false) fails recon.io.export.check_blurred - so export, push_guard
    and purge_raw refuse it with no override - while tools/open_data itself never calls export/push_guard (HF Jobs path is unaffected)."""
    import re

    from recon.io import export as exp

    s = dc.convert(synth["scene"], tmp_path / "export", 60, 1)
    with pytest.raises(exp.ExportError, match="NOT blurred"):
        exp.check_blurred(s)
    for f in list((REPO / "tools" / "open_data").glob("*.py")) + list((REPO / "tools" / "open_data").glob("*.sh")):
        assert not re.search(r"push_guard|export_session|check_blurred", f.read_text()), f.name


def _entry(env: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN", "DATASET"))}
    e.update({"PW_HOME": str(tmp_path / "home"), **env})
    return subprocess.run(["bash", str(ENTRY)], env=e, capture_output=True, text=True, timeout=60)


def test_entry_dry_plan(tmp_path):
    p = _entry({"STAGE": "dry", "SCENES": f"{H1},{H2}", "FRAMES": "60,120"}, tmp_path)
    assert p.returncode == 0, p.stderr
    rows = list(csv.DictReader(open(tmp_path / "home" / "run" / "timings.csv")))
    steps = [r["step"] for r in rows]
    # T-016b: the first scene is fetched / converted / guarded BEFORE the GPU install (a failed download costs no bootstrap)
    assert steps[:4] == ["env", "unpack", "base", "torch_smoke"]
    assert steps[4:7] == [f"{x}_aaaaaaaa" for x in ("fetch", "convert", "guard")]
    assert steps[7:9] == ["bootstrap", "selftest"]
    assert steps[9:11] == ["eval_aaaaaaaa", "report_aaaaaaaa"]
    assert steps[11:16] == [f"{x}_bbbbbbbb" for x in ("fetch", "convert", "guard", "eval", "report")]
    assert all(r["status"] == "dry" for r in rows) and len(steps) == 16
    assert "20240101_open_003" in p.stdout and "20240101_open_004" in p.stdout  # second scene gets seq 3, 4
    st = json.loads((tmp_path / "home" / "run" / "status.json").read_text())
    assert st["state"] == "ok"


def test_entry_diag_only_is_one_method_one_session_30s(tmp_path):
    p = _entry({"STAGE": "dry", "SCENES": f"{H1},{H2}", "FRAMES": "60,120", "DIAG_ONLY": "1"}, tmp_path)
    assert p.returncode == 0, p.stderr
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert "frames=60 durations=30 methods=FF-MA " in plan and "selftest=none" in plan
    assert "boot_envs=ff boot_args=--no-selftest --no-weights" in plan
    steps = [r["step"] for r in csv.DictReader(open(tmp_path / "home" / "run" / "timings.csv"))]
    assert steps == ["env", "unpack", "base", "torch_smoke", "fetch_aaaaaaaa", "convert_aaaaaaaa", "guard_aaaaaaaa", "bootstrap",
                     "eval_aaaaaaaa", "report_aaaaaaaa"]
    assert "20240101_open_001" in p.stdout and "20240101_open_002" not in p.stdout  # one session only
    da3 = _entry({"STAGE": "dry", "SCENES": H1, "DIAG_ONLY": "1", "DIAG_METHOD": "FF-DA3"}, tmp_path / "da3")
    assert da3.returncode == 0 and "methods=FF-DA3 " in da3.stdout and "boot_envs=ff da3 " in da3.stdout


def test_entry_fetch_failure_skips_the_gpu_install(tmp_path):
    """T-016b: env/unpack/base pass (fakes), the dataset is missing -> fetch fails -> bootstrap and eval are skipped."""
    fake = tmp_path / "fakebin"
    fake.mkdir()
    for name, body in (("nvidia-smi", "echo fake-gpu"), ("uv", "exit 0"), ("nvcc", "echo fake")):
        (fake / name).write_text(f"#!/bin/sh\n{body}\n")
        (fake / name).chmod(0o755)
    home = tmp_path / "home"
    hub = home / "venvs" / "hub" / "bin"
    hub.mkdir(parents=True)
    (hub / "python").symlink_to(sys.executable)
    (tmp_path / "mount").mkdir()
    p = _entry({"STAGE": "one", "SCENES": H1, "NO_UPLOAD": "1", "PW_REPO": str(REPO), "DATA_MOUNT": str(tmp_path / "mount"),
                "PW_EXTRA_PATH": str(fake), "PATH": "/usr/bin:/bin"}, tmp_path)
    assert p.returncode == 1, (p.stdout, p.stderr)
    rows = {r["step"]: r["status"] for r in csv.DictReader(open(home / "run" / "timings.csv"))}
    assert rows["env"] == "ok" and rows["base"] == "ok" and rows["fetch_aaaaaaaa"].startswith("FAIL")
    assert rows["bootstrap"] == "skipped" and rows["eval_aaaaaaaa"] == "skipped"
    assert json.loads((home / "run" / "status.json").read_text())["state"] == "failed:fetch_aaaaaaaa"


@pytest.mark.parametrize("env,msg", [
    ({"STAGE": "bogus"}, "STAGE must be"),
    ({"STAGE": "dry", "DATASET": "someone/private-captures"}, "not an allowed public dataset"),
    ({"STAGE": "batch", "OUT_REPO": "x/y", "HF_TOKEN": "t"}, "needs SCENES"),
    ({"STAGE": "one", "SCENES": "abc"}, "64-hex"),
    ({"STAGE": "smoke"}, "OUT_REPO"),
    ({"STAGE": "smoke", "OUT_REPO": "x/y"}, "HF_TOKEN"),
    ({"STAGE": "dry", "DURATIONS": "45"}, "DURATIONS"),
    ({"STAGE": "dry", "SPENT_USD": "abc"}, "SPENT_USD must be a non-negative number"),
    ({"STAGE": "dry", "SPENT_USD": ""}, "SPENT_USD must be"),
    ({"STAGE": "dry", "SPENT_USD": "-1"}, "SPENT_USD must be"),
    ({"STAGE": "dry", "BUDGET_CAP_USD": "1e3"}, "BUDGET_CAP_USD must be"),
    ({"STAGE": "dry", "PRICE_PER_H": "x"}, "PRICE_PER_H must be"),
    ({"STAGE": "dry", "DEADLINE_MIN": "soon"}, "DEADLINE_MIN must be"),
    ({"STAGE": "dry", "SPENT_USD": "30"}, "already reaches BUDGET_CAP_USD"),
    ({"STAGE": "dry", "SPENT_USD": "31.5"}, "already reaches BUDGET_CAP_USD"),
    ({"STAGE": "dry", "DIAG_ONLY": "yes"}, "DIAG_ONLY must be 0 or 1"),
    ({"STAGE": "dry", "DIAG_ONLY": "1", "DIAG_METHOD": "FF-MA,FF-VG"}, "DIAG_METHOD must be one method code"),
])
def test_entry_rejects_bad_settings(tmp_path, env, msg):
    p = _entry(env, tmp_path)
    assert p.returncode == 2 and msg in p.stderr


def test_entry_cap_applies_before_the_first_scene(tmp_path):
    """T-015 (QA T-013 b): SPENT 29.5 + ~1 USD for the first scene would pass the 30 USD cap -> no scene step runs, exit 3, state stopped."""
    p = _entry({"STAGE": "dry", "SCENES": H1, "SPENT_USD": "29.5"}, tmp_path)
    assert p.returncode == 3, (p.stdout, p.stderr)
    assert "STOP: estimated total" in p.stdout
    run = tmp_path / "home" / "run"
    steps = [r["step"] for r in csv.DictReader(open(run / "timings.csv"))]
    assert not any(x.startswith(("fetch_", "convert_", "eval_")) for x in steps)
    assert json.loads((run / "status.json").read_text())["state"].startswith("stopped:budget_or_deadline_before_aaaaaaaa")
    ok = _entry({"STAGE": "dry", "SCENES": H1, "SPENT_USD": "28.9"}, tmp_path / "ok")  # 28.9 + 1.0 <= 30: first scene allowed
    assert ok.returncode == 0 and "fetch_aaaaaaaa" in ok.stdout


def test_entry_path_survives_login_shell_reset(tmp_path):
    """T-015 (QA T-013 e): called as `bash -lc`, the entry re-adds nvcc/conda directories itself (here via PW_EXTRA_PATH + a fake nvcc)."""
    fake = tmp_path / "cuda" / "bin"
    fake.mkdir(parents=True)
    (fake / "nvcc").write_text("#!/bin/sh\necho nvcc fake\n")
    (fake / "nvcc").chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN", "DATASET"))}
    e.update({"PW_HOME": str(tmp_path / "home"), "STAGE": "dry", "PW_EXTRA_PATH": str(fake), "PATH": "/usr/bin:/bin"})
    p = subprocess.run(["bash", "-lc", f"bash {ENTRY}"], env=e, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert f"nvcc={fake}/nvcc" in plan and str(fake) in plan
    assert "/usr/local/cuda/bin" in ENTRY.read_text()  # the real default locations are listed in the script


def test_entry_failure_skips_rest_and_reports(tmp_path):
    # no GPU here: the first step (nvidia-smi) fails -> everything else skipped, status written, exit 1
    p = _entry({"STAGE": "smoke", "NO_UPLOAD": "1", "PATH": "/usr/bin:/bin"}, tmp_path)
    assert p.returncode == 1
    run = tmp_path / "home" / "run"
    rows = {r["step"]: r["status"] for r in csv.DictReader(open(run / "timings.csv"))}
    assert rows["env"].startswith("FAIL") and rows["base"] == "skipped" and rows["torch_smoke"] == "skipped"
    st = json.loads((run / "status.json").read_text())
    assert st["state"] == "failed:env"
    assert (run / "logs" / "env.log").is_file() and json.loads((run / "cost.json").read_text())["price_per_h"] == 1.8


def test_pick_scenes_from_public_labels():
    rows = pick_scenes.load(Path(pick_scenes.__file__).with_name("dl3dv_labels_public.csv"))
    within = set(Path(pick_scenes.__file__).with_name("dl3dv_benchmark_hashes.txt").read_text().split())
    picks = pick_scenes.pick(rows, 5, 3, within)
    assert len(picks) == 8
    assert sum(p["env"] == "outdoor" for p in picks) == 5 and sum(p["role"].endswith("stress") for p in picks) == 2
    assert len({p["category"] for p in picks if p["env"] == "outdoor"}) == 5
    assert all(any(k in p["device"].lower() for k in ("iphone", "pixel", "samsung")) for p in picks)
    assert picks == pick_scenes.pick(rows, 5, 3, within)  # deterministic


def test_bundle_is_small_and_clean(tmp_path):
    out = tmp_path / "b.tar.gz"
    p = subprocess.run(["bash", str(REPO / "tools" / "open_data" / "make_bundle.sh"), str(out)], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert out.stat().st_size < 25 * 2**20
    import tarfile

    names = tarfile.open(out).getnames()
    assert "patchwork/BUNDLE_INFO.txt" in names and "patchwork/tools/open_data/hf_job_entry.sh" in names
    assert "patchwork/recon/eval/server/bootstrap.sh" in names and "patchwork/contracts/validate.py" in names
    assert not any("__pycache__" in n or n.startswith("patchwork/research") or n.startswith("patchwork/tools/sim") for n in names)
    media = [n for n in names if n.lower().endswith((".jpg", ".png", ".mov", ".mp4", ".gpx"))]
    assert all(n.startswith("patchwork/contracts/examples/") for n in media)
