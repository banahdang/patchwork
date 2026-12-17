"""T-017: hf_job_entry.sh STAGE=compare (A = X-REF sweep, B = FF-AS) and the REFINE_* / PHASE2 settings.

The step functions are replaced by stubs (PW_TEST_STUBS, honoured only with NO_UPLOAD=1), so the real step order,
the soft (independent) A / B paths and the method lists handed to the harness are checked without a GPU.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
ENTRY = REPO / "tools" / "open_data" / "hf_job_entry.sh"
H1 = "a" * 64


def _entry(env: dict, tmp: Path, stubs: str | None = None) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items()
         if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN", "DATASET", "REFINE_", "PHASE2", "METHODS", "DRY_COMPARE"))}
    e.update({"PW_HOME": str(tmp / "home"), **env})
    if stubs is not None:
        tmp.mkdir(parents=True, exist_ok=True)
        f = tmp / "stubs.sh"
        f.write_text(stubs)
        e.update({"PW_TEST_STUBS": str(f), "NO_UPLOAD": "1"})
    return subprocess.run(["bash", str(ENTRY)], env=e, capture_output=True, text=True, timeout=60)


def _steps(tmp: Path) -> dict:
    return {r["step"]: r["status"] for r in csv.DictReader(open(tmp / "home" / "run" / "timings.csv"))}


def _state(tmp: Path) -> dict:
    return json.loads((tmp / "home" / "run" / "status.json").read_text())


def test_compare_dry_plan(tmp_path):
    p = _entry({"STAGE": "dry", "DRY_COMPARE": "1", "SCENES": f"{H1},{'b' * 64}", "FRAMES": "60,120",
                "REFINE_FROM": "FF-MA,FF-PI3,FF-DA3", "REFINE_INIT": "fused,lowop"}, tmp_path)
    assert p.returncode == 0, p.stderr
    steps = list(_steps(tmp_path))
    assert steps == ["env", "unpack", "base", "torch_smoke", "fetch_aaaaaaaa", "convert_aaaaaaaa", "guard_aaaaaaaa", "bootstrap",
                     "eval_ff_aaaaaaaa", "eval_refine_aaaaaaaa", "report_a_aaaaaaaa", "bootstrap_as", "eval_as_aaaaaaaa", "report_aaaaaaaa"]
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert "frames=60 durations=30 methods=FF-MA,FF-PI3,FF-DA3,X-REF,FF-AS " in plan and "selftest=none" in plan
    assert "boot_envs=ff da3 boot_args=--no-selftest --no-weights" in plan and "phase2=1" in plan
    assert "refine_init=fused,lowop" in plan and "exploratory" in plan
    assert "s_eval FF-MA,FF-PI3,FF-DA3 " in p.stdout and "s_eval X-REF " in p.stdout and "s_eval FF-AS " in p.stdout
    assert "20240101_open_001" in p.stdout and "20240101_open_002" not in p.stdout  # one scene, one session
    no_b = _entry({"STAGE": "dry", "DRY_COMPARE": "1", "SCENES": H1, "PHASE2": "0"}, tmp_path / "nob")
    assert no_b.returncode == 0 and "bootstrap_as" not in _steps(tmp_path / "nob")
    assert "boot_envs=ff boot_args" in no_b.stdout  # no da3 env unless FF-DA3 is a source


@pytest.mark.parametrize("env,msg", [
    ({"REFINE_FROM": "MA"}, "REFINE_FROM must be"),
    ({"REFINE_FROM": "FF-MA,FF-AS"}, "FF-AS is not supported"),
    ({"REFINE_STEPS": "300,abc"}, "REFINE_STEPS must look like"),
    ({"REFINE_STEPS": "0,300"}, "REFINE_STEPS values must be 1..30000"),
    ({"REFINE_STEPS": "40000"}, "REFINE_STEPS values must be 1..30000"),
    ({"REFINE_INIT": "dense"}, "REFINE_INIT must be"),
    ({"PHASE2": "yes"}, "PHASE2 must be 0 or 1"),
    ({"FRAME_POINTS_MAX": "1e6"}, "FRAME_POINTS_MAX must be"),
    ({"METHODS": "FF-MA,FF-AS"}, "set PHASE2=1"),
    ({"METHODS": "X-REF,FF-MA"}, "X-REF needs its source FF-MA listed before it"),
    ({"METHODS": "FF-MA,X-REF", "REFINE_FROM": "FF-MA,FF-PI3"}, "X-REF needs its source FF-PI3"),
    ({"STAGE": "compare"}, "STAGE=compare needs SCENES"),
])
def test_refine_settings_are_checked(tmp_path, env, msg):
    p = _entry({"STAGE": "dry", "OUT_REPO": "x/y", "HF_TOKEN": "t", **env}, tmp_path)
    assert p.returncode == 2 and msg in p.stderr, (p.stdout, p.stderr)


STUBS = """
LOG="$PW_HOME/calls.txt"
s_env() { :; }; s_unpack() { :; }; s_base() { :; }; s_fetch() { :; }; s_convert() { :; }; s_guard() { :; }
s_bootstrap() { echo "bootstrap ${BOOT_ARGS[*]} envs=$PW_BOOT_ENVS" >> "$LOG"; }
s_bootstrap_as() { echo "bootstrap_as" >> "$LOG"; [ "${FAIL_AS:-0}" = 0 ]; }
s_eval() { echo "eval $1 refine=$REFINE_FROM/$REFINE_STEPS/$REFINE_INIT" >> "$LOG"; case ",${FAIL_EVAL:-}," in *",$1,"*) return 1 ;; esac; }
s_compare_report() { echo "compare_report" >> "$LOG"; }
s_selftest() { :; }
s_report() { echo "report" >> "$LOG"; }
"""


def _calls(tmp: Path) -> list[str]:
    return (tmp / "home" / "calls.txt").read_text().splitlines()


def test_compare_runs_a_then_b(tmp_path):
    p = _entry({"STAGE": "compare", "SCENES": H1, "REFINE_FROM": "FF-MA,FF-PI3"}, tmp_path, STUBS)
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert _calls(tmp_path) == ["bootstrap --no-selftest --no-weights envs=ff", "eval FF-MA,FF-PI3 refine=FF-MA,FF-PI3/300,1000,3000/fused",
                                "eval X-REF refine=FF-MA,FF-PI3/300,1000,3000/fused", "compare_report", "bootstrap_as",
                                "eval FF-AS refine=FF-MA,FF-PI3/300,1000,3000/fused", "compare_report"]
    assert _state(tmp_path)["state"] == "ok"


def test_compare_b_failure_keeps_a(tmp_path):
    p = _entry({"STAGE": "compare", "SCENES": H1, "FAIL_AS": "1"}, tmp_path, STUBS)
    assert p.returncode == 4, (p.stdout, p.stderr)
    st = _steps(tmp_path)
    assert st["eval_ff_aaaaaaaa"] == "ok" and st["eval_refine_aaaaaaaa"] == "ok" and st["report_a_aaaaaaaa"] == "ok"
    assert st["bootstrap_as"].startswith("FAIL") and st["eval_as_aaaaaaaa"] == "skipped" and st["report_aaaaaaaa"] == "ok"
    s = _state(tmp_path)
    assert s["state"] == "partial:bootstrap_as" and s["soft_failed"] == "bootstrap_as" and s["failed_step"] == ""


def test_compare_a_failure_still_runs_b(tmp_path):
    p = _entry({"STAGE": "compare", "SCENES": H1, "FAIL_EVAL": "FF-MA"}, tmp_path, STUBS)
    assert p.returncode == 4
    st = _steps(tmp_path)
    assert st["eval_ff_aaaaaaaa"].startswith("FAIL") and st["eval_refine_aaaaaaaa"] == "skipped"
    assert st["bootstrap_as"] == "ok" and st["eval_as_aaaaaaaa"] == "ok"
    assert _state(tmp_path)["state"] == "partial:eval_ff_aaaaaaaa"
    p2 = _entry({"STAGE": "compare", "SCENES": H1, "FAIL_EVAL": "X-REF"}, tmp_path / "r", STUBS)
    st2 = _steps(tmp_path / "r")
    assert p2.returncode == 4 and st2["eval_refine_aaaaaaaa"].startswith("FAIL") and st2["eval_as_aaaaaaaa"] == "ok"


def test_compare_hard_failure_stops_everything(tmp_path):
    stubs = STUBS + 's_bootstrap() { return 1; }\n'
    p = _entry({"STAGE": "compare", "SCENES": H1}, tmp_path, stubs)
    assert p.returncode == 1
    st = _steps(tmp_path)
    assert st["bootstrap"].startswith("FAIL") and st["eval_ff_aaaaaaaa"] == "skipped" and st["bootstrap_as"] == "skipped"
    assert _state(tmp_path)["state"] == "failed:bootstrap"


def test_one_with_phase2_drops_ff_as_when_its_install_fails(tmp_path):
    env = {"STAGE": "one", "SCENES": H1, "PHASE2": "1", "METHODS": "FF-MA,X-REF,FF-AS", "FRAMES": "60", "DURATIONS": "30"}
    p = _entry({**env, "FAIL_AS": "1"}, tmp_path, STUBS)
    assert p.returncode == 4, (p.stdout, p.stderr)
    calls = _calls(tmp_path)
    assert "bootstrap_as" in calls and "eval FF-MA,X-REF refine=FF-MA/300,1000,3000/fused" in calls
    ok = _entry(env, tmp_path / "ok", STUBS)
    assert ok.returncode == 0 and "eval FF-MA,X-REF,FF-AS refine=FF-MA/300,1000,3000/fused" in _calls(tmp_path / "ok")


def test_stub_seam_needs_no_upload(tmp_path):
    f = tmp_path / "evil.sh"
    f.write_text("echo STUBS-LOADED\n")
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN"))}
    e.update({"PW_HOME": str(tmp_path / "home"), "STAGE": "dry", "PW_TEST_STUBS": str(f)})
    p = subprocess.run(["bash", str(ENTRY)], env=e, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "STUBS-LOADED" not in p.stdout
