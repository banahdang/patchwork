"""T-018: HELDOUT_POSE in hf_job_entry.sh - diagnostic held-out poses reach the harness, the default adds nothing."""

from __future__ import annotations

from pathlib import Path

from tools.open_data.tests.test_t017_entry import H1, STUBS, _entry

# keep the REAL s_eval; the ff python is a fake that records its arguments
STUBS_REAL_EVAL = STUBS.replace('s_eval() { echo "eval $1 refine=$REFINE_FROM/$REFINE_STEPS/$REFINE_INIT" >> "$LOG"; '
                                'case ",${FAIL_EVAL:-}," in *",$1,"*) return 1 ;; esac; }', "")


def _fake_python(tmp: Path) -> None:
    home = tmp / "home"
    (home / "patchwork").mkdir(parents=True, exist_ok=True)
    py = home / "venvs" / "ff" / "bin" / "python"
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text('#!/usr/bin/env bash\necho "ARGS $*" >> "$PW_HOME/args.txt"\n')
    py.chmod(0o755)


def _args(tmp: Path) -> list[str]:
    return [x for x in (tmp / "home" / "args.txt").read_text().splitlines() if " run " in x]


def test_default_passes_no_heldout_pose(tmp_path):
    _fake_python(tmp_path)
    p = _entry({"STAGE": "compare", "SCENES": H1, "PHASE2": "0", "REFINE_STEPS": "1000", "REFINE_INIT": "lowop"}, tmp_path, STUBS_REAL_EVAL)
    assert p.returncode == 0, (p.stdout, p.stderr)
    runs = _args(tmp_path)
    # T-019: "--heldout-pose-primary ref_sim3" is always passed now; the T-018 diagnostics option itself stays off
    assert len(runs) == 2 and all("--heldout-pose " not in r and "--heldout-pose-primary ref_sim3" in r for r in runs)
    assert "heldout_pose=interp" in (tmp_path / "home" / "run" / "plan.txt").read_text()


def test_heldout_pose_reaches_every_harness_call(tmp_path):
    _fake_python(tmp_path)
    p = _entry({"STAGE": "compare", "SCENES": H1, "PHASE2": "0", "REFINE_STEPS": "1000", "REFINE_INIT": "lowop",
                "HELDOUT_POSE": "interp,ref_sim3,ttpo"}, tmp_path, STUBS_REAL_EVAL)
    assert p.returncode == 0, (p.stdout, p.stderr)
    runs = _args(tmp_path)
    assert len(runs) == 2 and all("--heldout-pose interp,ref_sim3,ttpo" in r for r in runs)
    assert "--methods FF-MA " in runs[0] and "--methods X-REF " in runs[1] and "--refine-init lowop" in runs[1]


def test_bad_heldout_pose_is_refused(tmp_path):
    p = _entry({"STAGE": "dry", "HELDOUT_POSE": "gt"}, tmp_path)
    assert p.returncode == 2 and "HELDOUT_POSE must be" in p.stderr
