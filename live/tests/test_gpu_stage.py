"""L-002: STAGE=live of tools/open_data/hf_job_entry.sh on the CPU.

The GPU-only steps (env, base, bootstrap) and the download are stubbed (PW_TEST_STUBS, honoured only with NO_UPLOAD=1);
everything else is real: unpack with the code already at $PW_HOME/patchwork (as the HUB's git clone leaves it, no
BUNDLE_INFO.txt), DL3DV -> session conversion of a synthetic DL3DV-shaped scene, the zz-misc guard, live_weights,
live_probe (resident worker started with $FFPY = PATCHWORK_PY_FF), five live.run runs with the resident worker
(SYN-PTS stand-in on cpu), the summary page, and the upload staging (no npz / ply).
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENTRY = REPO / "tools" / "open_data" / "hf_job_entry.sh"
SYN_HASH = "f" * 8 + "0123456789abcdef" * 3 + "e" * 8

STUBS = r'''
LOG="$PW_HOME/calls.txt"
FFPY="$(command -v python3)"; HUBPY="$FFPY"
s_env() { echo "env (stub: no GPU)"; }
s_base() { echo "base (stub: no apt / uv)"; }
s_fetch() {  # a synthetic DL3DV-shaped scene instead of the download (same folder layout) + an fps hint
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" -c "import json, sys; from tools.open_data import synth_dl3dv as sd; i = sd.build(sys.argv[1], duration_s=16.0); (i['scene'] / 'transforms.json').write_text(json.dumps({'fps': 4.0}))" "$RUN/data"
}
eval "real_$(declare -f s_convert)"
s_convert() {  # the real converter, then the SYN-PTS truth of the converted session (CPU stand-in for the model)
  real_s_convert "$@" || return 1
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" -c "import sys; from pathlib import Path; from tools.open_data import synth_dl3dv as sd; print(sd.truth_for_session(Path(sys.argv[1]) / '_synth_src' / 'truth' / '20261207_iph13mini_001.npz', Path(sys.argv[2]), Path(sys.argv[3])))" "$RUN/data" "$PW_SESSIONS/zz-misc/${SESSION_DATE}_open_001" "$PW_HOME/truth"
}
s_bootstrap() { echo "bootstrap ${BOOT_ARGS[*]} envs=$PW_BOOT_ENVS" >> "$LOG"; }
'''


def _entry(tmp: Path, env: dict, stubs: str | None = STUBS, timeout: int = 600) -> subprocess.CompletedProcess:
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    if not (home / "patchwork").exists():
        (home / "patchwork").symlink_to(REPO)  # code already in place, as after `git clone` (no BUNDLE_INFO.txt)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STAGE", "SCENES", "OUT_REPO", "HF_TOKEN", "LIVE_", "FRAMES",
                                                                   "SAMPLING", "PW_REPO", "PATCHWORK_PY", "DRY_"))}
    e.update({"PW_HOME": str(home), "SCENES": SYN_HASH, "FRAMES": "24", "LIVE_METHOD": "SYN-PTS", "LIVE_DEVICE": "cpu",
              "LIVE_TRUTH": str(home / "truth" / "20240102_open_001.npz"), **env})
    if stubs is not None:
        f = tmp / "stubs.sh"
        f.write_text(stubs)
        e.update({"PW_TEST_STUBS": str(f), "NO_UPLOAD": "1"})
    return subprocess.run(["bash", str(ENTRY)], env=e, capture_output=True, text=True, timeout=timeout)


def _steps(tmp: Path) -> dict:
    return {r["step"]: r["status"] for r in csv.DictReader(open(tmp / "home" / "run" / "timings.csv"))}


def _state(tmp: Path) -> dict:
    return json.loads((tmp / "home" / "run" / "status.json").read_text())


def test_live_dry_plan(tmp_path):
    p = _entry(tmp_path, {"STAGE": "dry", "DRY_LIVE": "1", "SCENES": f"{'a' * 64},{'b' * 64}", "FRAMES": "60,120"}, stubs=None)
    assert p.returncode == 0, p.stderr
    assert list(_steps(tmp_path)) == ["env", "unpack", "base", "torch_smoke", "fetch_aaaaaaaa", "convert_aaaaaaaa", "guard_aaaaaaaa",
                                      "bootstrap", "live_weights", "live_probe", "live_main", "live_preview", "live_precise",
                                      "live_nowarm", "live_drop30", "live_summary"]
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert "frames=60 " in plan and "sampling=contig" in plan and "selftest=none" in plan
    assert "boot_envs=ff boot_args=--no-selftest --no-weights" in plan and "live: runs=main,preview,precise,nowarm,drop30" in plan
    q = _entry(tmp_path / "s", {"STAGE": "dry", "DRY_LIVE": "1", "SCENES": "a" * 64, "LIVE_RUNS": "main,drop30", "SAMPLING": "uniform"}, stubs=None)
    assert q.returncode == 0 and "sampling=uniform" in q.stdout
    assert [s for s in _steps(tmp_path / "s") if s.startswith("live_")] == ["live_weights", "live_probe", "live_main", "live_drop30", "live_summary"]


@pytest.mark.parametrize("env,msg", [
    ({"LIVE_RUNS": "main,turbo"}, "LIVE_RUNS must be"),
    ({"LIVE_WARM": "1"}, "LIVE_WARM must be"),
    ({"LIVE_DROP": "30"}, "LIVE_DROP must be"),
    ({"LIVE_WINDOW": "8x"}, "LIVE_WINDOW must be"),
    ({"LIVE_RUN_TIMEOUT_S": "5"}, "LIVE_RUN_TIMEOUT_S must be"),
    ({"LIVE_METHOD": "FF MA"}, "LIVE_METHOD must be"),
    ({"STAGE": "live", "SCENES": ""}, "STAGE=live needs SCENES"),
    ({"STAGE": "live", "OUT_REPO": ""}, "OUT_REPO"),
])
def test_live_settings_are_checked(tmp_path, env, msg):
    p = _entry(tmp_path, {"STAGE": "dry", "DRY_LIVE": "1", "OUT_REPO": "x/y", "HF_TOKEN": "t", **env}, stubs=None)
    assert p.returncode == 2 and msg in p.stderr, (p.stdout, p.stderr)


def test_live_stage_end_to_end_on_cpu(tmp_path):
    p = _entry(tmp_path, {"STAGE": "live"})
    assert p.returncode == 0, (p.stdout[-4000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert all(v == "ok" for v in st.values()), st
    assert [s for s in st if s.startswith("live_")] == ["live_weights", "live_probe", "live_main", "live_preview", "live_precise",
                                                         "live_nowarm", "live_drop30", "live_summary"]
    assert _state(tmp_path)["state"] == "ok"
    run = tmp_path / "home" / "run"
    assert "(no BUNDLE_INFO.txt)" in (run / "logs" / "unpack.log").read_text()
    assert "guard ok" in (run / "logs" / "guard_ffffffff.log").read_text()
    live = run / "reports" / "live"
    probe = json.loads((live / "probe.json").read_text())
    assert probe["ok"] and probe["python_matches"] and probe["call"]["points_source"] == "frame_points"
    assert probe["env"]["HF_HOME"] == str(tmp_path / "home" / "hf") and probe["env"]["PATCHWORK_PY_FF"] == probe["server_python"]
    res = {n: json.loads((live / n / "live_run.json").read_text()) for n in ("main", "preview", "precise", "nowarm", "drop30")}
    assert all(r["failures"] == 0 and r["method"]["runner"] == "resident" for r in res.values())
    assert res["main"]["settings"]["window"]["warm_start"] == 3 and res["nowarm"]["settings"]["window"]["warm_start"] == 0
    assert res["main"]["settings"]["preset"] == "balanced" and res["preview"]["settings"]["preset"] == "preview"
    assert res["precise"]["settings"]["preset"] == "precise" and res["drop30"]["session"]["drop"] == 0.3
    assert res["main"]["telemetry"]["first_map_s"]["virtual"] < res["nowarm"]["telemetry"]["first_map_s"]["virtual"]
    assert res["main"]["metrics"]["trajectory"]["reference_poses"].startswith("sfm_dl3dv")  # DL3DV-provided poses
    assert res["main"]["label"] == "main" and (live / "main" / "timeline.html").is_file()
    page = (live / "live_compare.html").read_text(encoding="utf-8")
    assert "href='main/timeline.html'" in page and "예시(합성)" in page and "http" not in page
    assert (run / "logs" / "live_summary.md").is_file() and (live / "live_summary.csv").is_file()
    # what the existing upload function would send (run as a process: live never imports tools): results and logs, no npz / ply
    up = subprocess.run([sys.executable, "-m", "tools.open_data.hf_upload", "--run", str(run), "--repo", "x/y", "--tag", "t", "--dry",
                         "--staging", str(tmp_path / "up")], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert up.returncode == 0, up.stderr
    info = json.loads((tmp_path / "up" / "upload_manifest.json").read_text())
    names = {q.relative_to(tmp_path / "up").as_posix() for q in (tmp_path / "up").rglob("*") if q.is_file()}
    assert {"reports/live/main/live_run.json", "reports/live/main/timeline.html", "reports/live/live_compare.html",
            "reports/live/live_summary.csv", "reports/live/probe.json", "logs/live_summary.md", "logs/live_main.log",
            "reports/live/main/_work/resident_worker.log"} <= names
    assert not [n for n in names if n.endswith((".npz", ".ply"))] and info["dropped"] == []


def test_live_probe_failure_skips_runs_keeps_logs(tmp_path):
    p = _entry(tmp_path, {"STAGE": "live", "LIVE_METHOD": "NOPE", "LIVE_RUNS": "main,nowarm"})
    assert p.returncode == 1
    st = _steps(tmp_path)
    assert st["live_weights"].startswith("FAIL") and st["live_probe"].startswith("FAIL")
    assert st["live_main"] == "skipped" and st["live_nowarm"] == "skipped" and st["live_summary"] == "ok"
    s = _state(tmp_path)
    assert s["state"] == "failed:live_probe"
    probe = json.loads((tmp_path / "home" / "run" / "reports" / "live" / "probe.json").read_text())
    assert not probe["ok"] and "unknown method" in probe["error"]
    page = (tmp_path / "home" / "run" / "reports" / "live" / "live_compare.html").read_text(encoding="utf-8")
    assert "사전 점검(probe) 실패" in page and "main, nowarm" in page


def test_live_one_run_fails_others_continue(tmp_path):
    stubs = STUBS + 'eval "real_$(declare -f s_live_run)"\ns_live_run() { [ "$1" = precise ] && { echo boom; return 1; }; real_s_live_run "$@"; }\n'
    p = _entry(tmp_path, {"STAGE": "live", "LIVE_RUNS": "main,precise,nowarm"}, stubs=stubs)
    assert p.returncode == 4, (p.stdout[-3000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert st["live_main"] == "ok" and st["live_precise"].startswith("FAIL") and st["live_nowarm"] == "ok" and st["live_summary"] == "ok"
    assert _state(tmp_path)["state"] == "partial:live_precise"
    page = (tmp_path / "home" / "run" / "reports" / "live" / "live_compare.html").read_text(encoding="utf-8")
    assert "결과가 없는 실행(실패 또는 건너뜀): precise" in page
