"""T-019: contiguous-segment extraction at the P0 capture rate (SAMPLING=contig) and the T-019 compare settings.

DL3DV registered frames are already thinned (benchmark scene 2991a75d: 367 frames over 97.8 s = 3.75 fps). contig takes
consecutive samples every round(rate / 2) frames, so neighbours are ~0.5 s apart like a real 2 fps extraction, instead of
~3.3 s with the uniform pick over the whole video. The fetcher downloads only those frames, by name.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from contracts.validate import validate_session
from recon.eval import splits
from recon.eval.session import load_session
from tools.open_data import dl3dv_to_session as dc
from tools.open_data import fetch_dl3dv as fd
from tools.open_data import synth_dl3dv as sd
from tools.open_data.tests.test_t017_entry import H1, STUBS, _entry
from tools.open_data.tests.test_t018_entry import STUBS_REAL_EVAL, _args, _fake_python

NAMES_367 = [f"frame_{i:05d}.png" for i in range(1, 368)]


# ------------------------------------------------------------------ frame rate and segment
def test_rate_from_frame_numbers_and_label_length():
    e = dc.estimate_source_fps(NAMES_367, 97.8)
    assert e["basis"] == "frame_number_span/duration_s" and e["fps"] == pytest.approx(367 / 97.8)
    assert e["range"][0] <= e["fps"] <= e["range"][1] and e["notes"]
    # unregistered frames: the span (not the count) gives the extraction rate
    gappy = [n for i, n in enumerate(NAMES_367) if i % 10 != 3]
    e2 = dc.estimate_source_fps(gappy, 97.8)
    assert e2["fps"] == pytest.approx(367 / 97.8) and e2["frame_number_gaps"] == 37
    # an fps key in transforms.json wins; none known in DL3DV, so the absence is only noted
    e3 = dc.estimate_source_fps(NAMES_367, 97.8, {"path": "nerfstudio/transforms.json", "fps": 30.0 / 8, "frames": []})
    assert e3["basis"] == "transforms.json:fps" and e3["fps"] == 3.75
    e4 = dc.estimate_source_fps(NAMES_367, 97.8, {"path": "nerfstudio/transforms.json", "frames": [{}] * 367})
    assert e4["basis"] == "frame_number_span/duration_s" and any("no fps key" in n for n in e4["notes"])
    e5 = dc.estimate_source_fps(NAMES_367, None)
    assert e5["fps"] is None and "rate unknown" in e5["notes"][-1]


def test_contig_segment_matches_the_capture_rate():
    fps = 367 / 97.8
    idx, info = dc.select_contig(NAMES_367, fps, 60)
    assert len(idx) == 60 and info["step"] == 2 and info["step_exact"] == pytest.approx(1.876, abs=1e-3)
    assert info["fps_actual"] == pytest.approx(fps / 2) and info["spacing_s"] == pytest.approx(2 / fps)
    nums = [dc.frame_number(NAMES_367[i]) for i in idx]
    assert np.all(np.diff(nums) == 2)  # contiguous, every second frame
    assert nums[0] == 1 + round(0.25 * 366) and not info["clamped_to_end"]
    assert info["segment_s"] == pytest.approx(59 * 2 / fps)  # ~31.4 s of video for 60 samples
    assert dc.select_contig(NAMES_367, fps, 60)[0] == idx  # deterministic
    idx120, _ = dc.select_contig(NAMES_367, fps, 120)
    assert set(idx) <= set(idx120) and len(idx120) == 120
    # near the end: the start moves earlier so the segment fits
    late, li = dc.select_contig(NAMES_367, fps, 120, segment_start=0.9)
    assert li["clamped_to_end"] and dc.frame_number(NAMES_367[late[-1]]) <= 367 and len(late) == 120
    # 4 fps source -> step 2, exactly 2 fps; 30 fps -> step 15
    assert dc.select_contig(NAMES_367, 4.0, 20)[1]["fps_actual"] == 2.0
    assert dc.select_contig(NAMES_367, 30.0, 20)[1]["step"] == 15
    with pytest.raises(dc.ConvertError):
        dc.select_contig(NAMES_367, None, 60)
    with pytest.raises(dc.ConvertError):
        dc.select_contig(NAMES_367, fps, 60, segment_start=1.5)


def test_contig_skips_unregistered_frames_by_time():
    names = [n for n in NAMES_367 if dc.frame_number(n) not in (95, 97)]
    idx, info = dc.select_contig(names, 367 / 97.8, 60)
    nums = [dc.frame_number(names[i]) for i in idx]
    assert len(set(nums)) == 60 and info["substituted"] and all(abs(a - b) <= 1 for a, b in info["substituted"])
    assert max(np.diff(nums)) <= 3  # never a jump over a missing frame


# ------------------------------------------------------------------ converter
@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("dl3dv19")
    info = sd.build(root)  # 30 s at 4 fps = 120 frames frame_00001..00120
    yield info
    sd.cleanup(info)


def test_convert_contig_session(synth, tmp_path):
    labels = {sd.HASH: {"duration_s": "32.0"}}  # 120 frames over 32 s = 3.75 fps -> step 2, 1.875 fps (not exactly 2)
    out = tmp_path / "export"
    p = dc.convert(synth["scene"], out, 40, 1, labels=labels, image_dir="gaussian_splat/images", sampling="contig")
    u = dc.convert(synth["scene"], out, 40, 1, labels=labels, image_dir="gaussian_splat/images")  # same seq, uniform
    assert p.name == "20240102_open_001" and u.name == "20240101_open_001" and p != u  # ids never collide
    assert validate_session(p, check_parent=True).ok
    m, mu = (json.loads((x / "meta.json").read_text()) for x in (p, u))
    assert m["session_uuid"] != mu["session_uuid"]
    ex = m["extensions"]["open_data"]
    assert ex["sampling"] == "contig" and ex["contig"]["step"] == 2 and ex["contig"]["n_selected"] == 40
    assert m["capture"]["video"]["extraction"]["fps"] == pytest.approx(1.875)  # the ACTUAL rate, not the nominal 2
    assert m["capture"]["video"]["fps"] == pytest.approx(3.75)
    assert ex["source_fps_estimate"]["basis"] == "frame_number_span/duration_s" and "estimated" in m["notes"]
    nums = ex["source_frame_numbers"]
    assert np.all(np.diff(nums) == 2) and nums[0] == 1 + round(0.25 * 119)
    assert mu["extensions"]["open_data"]["sampling"] == "uniform" and mu["capture"]["video"]["extraction"]["fps"] == 2.0
    # the harness split sees one frame per 0.5 s candidate: no gaps, the usual held-out rule
    s = load_session(p)
    sp = splits.make_split(s.frame_ids, s.t, s.manual, 15)
    assert not sp.gaps and len(sp.input_ids) + len(sp.heldout_ids) == 30 and sp.heldout_ids == [4, 12, 20, 28]
    # DL3DV's own model covers every frame: the held-out reference poses exist (ref_sim3 placement needs them)
    ref = next(iter(s.sfm.values()))
    assert set(sp.heldout_ids) <= set(ref.ids) and not s.sfm_eval


def test_cli_contig_and_guard(synth, tmp_path):
    lab = tmp_path / "labels.csv"
    lab.write_text("hash,duration_s\n" + f"{sd.HASH},30.0\n")
    out = tmp_path / "export"
    assert dc.main(["--scene", str(synth["scene"]), "--out", str(out), "--frames", "40", "--labels", str(lab),
                    "--image-dir", "gaussian_splat/images", "--sampling", "contig", "--segment-start", "0"]) == 0
    p = out / "zz-misc" / "20240102_open_001"
    m = json.loads((p / "meta.json").read_text())
    assert m["capture"]["video"]["extraction"]["fps"] == 2.0 and m["extensions"]["open_data"]["source_frame_numbers"][0] == 1
    assert dc.guard_public_only(out) == []


# ------------------------------------------------------------------ fetch: only the selected frames, by name
class _FakeHub:
    """hf_hub_download stand-in over a local copy of a scene; records every requested path (no listing exists)."""

    def __init__(self, src_root: Path):
        self.src, self.asked = Path(src_root), []

    def __call__(self, repo, path, repo_type=None, local_dir=None, token=None):
        self.asked.append(path)
        src = self.src / path
        if not src.is_file():
            raise FileNotFoundError(f"404 Client Error: Entry Not Found for {path}")
        dst = Path(local_dir) / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
        return str(dst)


def test_fetch_contig_downloads_only_the_segment(synth, tmp_path):
    hub = _FakeHub(synth["scene"].parent)
    labels = {sd.HASH: {"duration_s": "32.0"}}
    info = fd.fetch("DL3DV/DL3DV-Benchmark", sd.HASH, tmp_path / "data", [40], ["gaussian_splat/images"], sampling="contig",
                    labels=labels, dl=hub)
    imgs = [a for a in hub.asked if "/images/" in a]
    assert len(imgs) == 40 + 1  # size probe of the first frame + the 40 frames (the probe is one of them)
    assert len(set(imgs)) == 40 and f"{sd.HASH}/nerfstudio/transforms.json" in hub.asked
    fj = json.loads((tmp_path / "data" / sd.HASH / "fetch.json").read_text())
    assert fj["sampling"] == "contig" and fj["n_frames"] == 40 and fj["source_fps_estimate"]["fps"] == pytest.approx(3.75)
    assert fj["contig"]["40"]["fps_actual"] == pytest.approx(1.875) and fj["contig"]["40"]["step"] == 2
    # the converter makes the same pick from the downloaded files
    p = dc.convert(tmp_path / "data" / sd.HASH, tmp_path / "export", 40, 1, labels=labels, image_dir=fj["image_dir"], sampling="contig")
    m = json.loads((p / "meta.json").read_text())
    assert m["extensions"]["open_data"]["source_frames"] == fj["frame_names"]
    with pytest.raises(SystemExit):
        fd.fetch("someone/else", sd.HASH, tmp_path / "x", [40], ["gaussian_splat/images"], sampling="contig", dl=hub)


# ------------------------------------------------------------------ job entry
def test_entry_contig_compare_plan(tmp_path):
    _fake_python(tmp_path)
    env = {"STAGE": "compare", "SCENES": H1, "FRAMES": "60", "SAMPLING": "contig", "COMPARE_FF": "FF-MA,FF-PI3,FF-DA3,FF-VG",
           "REFINE_FROM": "FF-MA,FF-PI3,FF-DA3", "REFINE_STEPS": "300,1000", "REFINE_INIT": "lowop", "PHASE2": "1"}
    p = _entry(env, tmp_path, STUBS_REAL_EVAL)
    assert p.returncode == 0, (p.stdout, p.stderr)
    runs = _args(tmp_path)
    assert len(runs) == 3 and "--methods FF-MA,FF-PI3,FF-DA3,FF-VG " in runs[0] and "--methods X-REF " in runs[1]
    assert "--methods FF-AS " in runs[2]  # B after A, independent
    assert all("20240102_open_001" in r and "--heldout-pose-primary ref_sim3" in r for r in runs)
    assert "--refine-from FF-MA,FF-PI3,FF-DA3 --refine-steps 300,1000 --refine-init lowop" in runs[1]
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert "sampling=contig segment_start=0.25 session_date=20240102" in plan and "heldout_primary=ref_sim3" in plan
    assert "methods=FF-MA,FF-PI3,FF-DA3,FF-VG,X-REF,FF-AS " in plan and "boot_envs=ff da3" in plan
    calls = (tmp_path / "home" / "calls.txt").read_text().splitlines()
    assert calls.index("bootstrap_as") > calls.index("compare_report")  # AnySplat install last (cost order)


def test_entry_fetch_and_convert_get_the_sampling(tmp_path):
    home = tmp_path / "home"
    (home / "patchwork").mkdir(parents=True)
    py = home / "venvs" / "hub" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text('#!/usr/bin/env bash\necho "HUB $*" >> "$PW_HOME/hub.txt"\n')
    py.chmod(0o755)
    stubs = STUBS.replace("s_fetch() { :; }; s_convert() { :; }; ", "")
    p = _entry({"STAGE": "compare", "SCENES": H1, "FRAMES": "60", "SAMPLING": "contig", "SEGMENT_START": "0.4", "PHASE2": "0"},
               tmp_path, stubs)
    assert p.returncode == 0, (p.stdout, p.stderr)
    hub = (home / "hub.txt").read_text()
    assert "fetch_dl3dv" in hub and "--sampling contig --segment-start 0.4" in hub
    assert "dl3dv_to_session" in hub and "--sampling contig --segment-start 0.4 --date 20240102" in hub
    _entry({"STAGE": "dry", "SCENES": H1, "FRAMES": "60"}, tmp_path / "u")  # defaults: uniform, 20240101, ref_sim3
    plan = (tmp_path / "u" / "home" / "run" / "plan.txt").read_text()
    assert "sampling=uniform" in plan and "session_date=20240101" in plan and "heldout_primary=ref_sim3" in plan


@pytest.mark.parametrize("env,msg", [
    ({"SAMPLING": "random"}, "SAMPLING must be uniform or contig"),
    ({"SEGMENT_START": "1.5"}, "SEGMENT_START must be a number in 0..1"),
    ({"SEGMENT_START": "-0.1"}, "SEGMENT_START must be a number in 0..1"),
    ({"HELDOUT_PRIMARY": "ttpo"}, "HELDOUT_PRIMARY must be ref_sim3 or interp"),
    ({"COMPARE_FF": "FF-MA,FF-AS"}, "FF-AS is the B path"),
    ({"COMPARE_FF": "MA"}, "COMPARE_FF must be"),
])
def test_entry_rejects_bad_t019_settings(tmp_path, env, msg):
    p = _entry({"STAGE": "dry", **env}, tmp_path)
    assert p.returncode == 2 and msg in p.stderr, (p.stdout, p.stderr)
