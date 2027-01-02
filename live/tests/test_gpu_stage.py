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
SYN_HASH2 = "a" * 8 + "0123456789abcdef" * 3 + "e" * 8

STUBS = r'''
LOG="$PW_HOME/calls.txt"
FFPY="$(command -v python3)"; HUBPY="$FFPY"
s_env() { echo "env (stub: no GPU)"; }
s_base() { echo "base (stub: no apt / uv)"; }
s_fetch() {  # a synthetic DL3DV-shaped scene instead of the download (same folder layout) + an fps hint
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" -c "import json, sys; from tools.open_data import synth_dl3dv as sd; i = sd.build(sys.argv[1], duration_s=16.0); (i['scene'] / 'transforms.json').write_text(json.dumps({'fps': 4.0}))" "$RUN/data/_src_$1"
  ln -sfn "$RUN/data/_src_$1/"[0-9a-f]*[0-9a-f] "$RUN/data/$1"   # the synthetic scene has one fixed folder name
}
eval "real_$(declare -f s_convert)"
s_convert() {  # the real converter, then the SYN-PTS truth of the converted session (CPU stand-in for the model)
  real_s_convert "$@" || return 1
  cd "$PW_REPO" && PYTHONPATH="$PW_REPO" "$HUBPY" -c "import sys; from pathlib import Path; from tools.open_data import synth_dl3dv as sd; print(sd.truth_for_session(Path(sys.argv[1]) / '_synth_src' / 'truth' / '20261207_iph13mini_001.npz', Path(sys.argv[2]), Path(sys.argv[3])))" "$RUN/data/_src_$1" "$PW_SESSIONS/zz-misc/${SESSION_DATE}_open_$(printf %03d "$2")" "$PW_HOME/truth"
  "$HUBPY" - "$PW_HOME/truth/${SESSION_DATE}_open_$(printf %03d "$2").npz" "$PW_SESSIONS/zz-misc/${SESSION_DATE}_open_$(printf %03d "$2")/intrinsics.json" <<'PY'
import json, sys
import numpy as np
z, k = dict(np.load(sys.argv[1])), json.load(open(sys.argv[2]))  # the converter resized the images: K in session pixels
z["K"] = np.array([k[x] for x in ("fx", "fy", "cx", "cy")])
np.savez(sys.argv[1], **z)
PY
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
                                      "bootstrap", "live_weights", "live_probe", "live_aaaaaaaa_main", "live_aaaaaaaa_seg",
                                      "live_aaaaaaaa_anchor", "live_aaaaaaaa_seg10", "live_aaaaaaaa_seg600", "live_aaaaaaaa_seg10x600", "live_aaaaaaaa_balseg",
                                      "fetch_bbbbbbbb", "convert_bbbbbbbb", "guard_bbbbbbbb", "live_bbbbbbbb_main", "live_bbbbbbbb_seg",
                                      "live_bbbbbbbb_anchor", "live_grid", "live_summary"]
    plan = (tmp_path / "home" / "run" / "plan.txt").read_text()
    assert "frames=60 " in plan and "sampling=contig" in plan and "selftest=none" in plan and "deadline_min=40" in plan
    assert "boot_envs=ff boot_args=--no-selftest --no-weights" in plan and "live: runs=main,seg,anchor,seg10,seg600,seg10x600,balseg runs_more=main,seg,anchor grid" in plan
    assert "t2_steps=300,1000/300" in plan
    q = _entry(tmp_path / "s", {"STAGE": "dry", "DRY_LIVE": "1", "SCENES": "a" * 64, "LIVE_RUNS": "main,drop30", "SAMPLING": "uniform",
                                "LIVE_GRID": "", "LIVE_RUNS_MORE": ""}, stubs=None)
    assert q.returncode == 0 and "sampling=uniform" in q.stdout
    assert [s for s in _steps(tmp_path / "s") if s.startswith("live_")] == ["live_weights", "live_probe", "live_aaaaaaaa_main",
                                                                            "live_aaaaaaaa_drop30", "live_summary"]


@pytest.mark.parametrize("env,msg", [
    ({"LIVE_RUNS": "main,turbo"}, "LIVE_RUNS must be"),
    ({"LIVE_RUNS": "final", "LIVE_FINAL_CALLS": "9"}, "LIVE_FINAL_CALLS must be"),
    ({"LIVE_RUNS_MORE": "main,"}, "LIVE_RUNS_MORE must be"),
    ({"LIVE_GRID": "10:5"}, "LIVE_GRID must be"),
    ({"LIVE_T2_STEPS": "300,"}, "LIVE_T2_STEPS must be"),
    ({"LIVE_T2_STEPS_MORE": "0"}, "LIVE_T2_STEPS_MORE must be"),
    ({"LIVE_T2_TIMEOUT_S": "x"}, "LIVE_T2_TIMEOUT_S must be"),
    ({"LIVE_ANCHORS": "0"}, "LIVE_ANCHORS must be"),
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


def test_the_check_of_the_final_calculation_on_cpu(tmp_path):
    """L-012: LIVE_RUNS=final with the resident worker; only numbers and renders are staged for the upload."""
    p = _entry(tmp_path, {"STAGE": "live", "LIVE_RUNS": "final", "LIVE_RUNS_MORE": "", "LIVE_GRID": "", "LIVE_FINAL_CALLS": "12,60", "LIVE_FINAL_QUALITY": "draft"})
    assert p.returncode == 0, (p.stdout[-4000:], p.stderr[-2000:])
    run = tmp_path / "home" / "run"
    out = run / "reports" / "live" / "ffffffff" / "final"
    r = json.loads((out / "final_check.json").read_text())
    assert r["status"] == "OK" and r["live"]["poses"]["ate_pct"] >= 0 and r["mesh"]["final"]["surface"]["status"] == "OK" and not (out / "_work").exists()
    from_run = subprocess.run([sys.executable, "-m", "tools.open_data.hf_upload", "--run", str(run), "--repo", "a/b", "--tag", "t", "--staging", str(tmp_path / "up"), "--dry"], cwd=REPO, capture_output=True, text=True)
    assert from_run.returncode == 0, from_run.stderr
    kinds = {f.suffix for f in (tmp_path / "up").rglob("*") if f.is_file()}
    assert ".png" in kinds and not kinds & {".pwm", ".glb", ".zip", ".stl", ".jpg", ".ply", ".npz"}


def test_live_stage_end_to_end_on_cpu(tmp_path):
    """Two scenes, all kinds of runs, the grid, the summary and the upload staging (SYN-PTS stand-in, cpu)."""
    p = _entry(tmp_path, {"STAGE": "live", "SCENES": f"{SYN_HASH},{SYN_HASH2}", "LIVE_RUNS": "main,alignpts,preview,precise,nowarm,drop30",
                          "LIVE_RUNS_MORE": "main,alignpts", "LIVE_GRID": "10:5:518,8:4:420"})
    assert p.returncode == 0, (p.stdout[-4000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert all(v == "ok" for v in st.values()), st
    assert [s for s in st if s.startswith("live_")] == ["live_weights", "live_probe"] + [f"live_ffffffff_{n}" for n in (
        "main", "alignpts", "preview", "precise", "nowarm", "drop30")] + ["live_aaaaaaaa_main", "live_aaaaaaaa_alignpts", "live_grid", "live_summary"]
    assert _state(tmp_path)["state"] == "ok"
    run = tmp_path / "home" / "run"
    assert "(no BUNDLE_INFO.txt)" in (run / "logs" / "unpack.log").read_text()
    assert "guard ok" in (run / "logs" / "guard_ffffffff.log").read_text()
    live = run / "reports" / "live"
    probe = json.loads((live / "probe.json").read_text())
    assert probe["ok"] and probe["python_matches"] and probe["call"]["points_source"] == "frame_points"
    assert probe["env"]["HF_HOME"] == str(tmp_path / "home" / "hf") and probe["env"]["PATCHWORK_PY_FF"] == probe["server_python"]
    sc = live / "ffffffff"
    res = {n: json.loads((sc / n / "live_run.json").read_text()) for n in ("main", "alignpts", "preview", "precise", "nowarm", "drop30")}
    assert all(r["failures"] == 0 and r["method"]["runner"] == "resident" for r in res.values())
    assert res["main"]["settings"]["window"]["warm_start"] == 3 and res["nowarm"]["settings"]["window"]["warm_start"] == 0
    assert {n: res[n]["settings"]["preset"] for n in ("main", "preview", "precise")} == {"main": "preview", "preview": "preview", "precise": "precise"}
    assert res["drop30"]["session"]["drop"] == 0.3 and res["alignpts"]["settings"]["map"]["align"] == "points"
    # the resolution setting reaches the wrapper on every call
    assert [res[n]["windows"][0]["model_input"]["input_long_side"] for n in ("preview", "main", "precise")] == [0, 0, 0]
    assert res["main"]["telemetry"]["first_map_s"]["virtual"] < res["nowarm"]["telemetry"]["first_map_s"]["virtual"]
    assert res["main"]["metrics"]["trajectory"]["reference_poses"].startswith("sfm_dl3dv")  # DL3DV-provided poses
    d = res["main"]["diagnosis"]
    assert d["harness_equivalent"]["trajectory"]["ate_pct"] > 0 and {"centres", "centres+depth", "points"} <= set(d["align_replay"])
    assert "diagnosis" not in res["alignpts"] and {"pose", "auto"} <= set(res["preview"]["diagnosis"]["align_replay"])
    # one timeline per scene, small
    pages = sorted(q.relative_to(live).as_posix() for q in live.rglob("timeline.html"))
    assert pages == ["aaaaaaaa/main/timeline.html", "ffffffff/main/timeline.html"]
    assert all((live / q).stat().st_size <= 2 ** 20 for q in pages)
    grid = json.loads((live / "grid" / "grid.json").read_text())
    assert [(r["window"], r["stride"], r["input_long_side"], r["failures"]) for r in grid["rows"]] == [(10, 5, 518, 0), (8, 4, 420, 0)]
    assert grid["rows"][1]["model_hw"] == [73, 97]  # an explicit resolution reaches the wrapper
    assert json.loads((live / "aaaaaaaa" / "scene.json").read_text())["runs"] == ["main", "alignpts"]
    assert not list(live.rglob("*.pid")) and not list(live.rglob("_calls"))
    page = (live / "live_compare.html").read_text(encoding="utf-8")
    assert "href='ffffffff/main/timeline.html'" in page and "href='aaaaaaaa/main/timeline.html'" in page and "설정 격자" in page
    assert "예시(합성)" in page and "http" not in page and page.count("<h2>장면:") == 2 and "라이브 오차 분해" in page
    assert (run / "logs" / "live_summary.md").is_file() and (live / "live_summary.csv").is_file()
    # what the existing upload function would send (run as a process: live never imports tools): results and logs, no npz / ply
    up = subprocess.run([sys.executable, "-m", "tools.open_data.hf_upload", "--run", str(run), "--repo", "x/y", "--tag", "t", "--dry",
                         "--staging", str(tmp_path / "up")], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert up.returncode == 0, up.stderr
    info = json.loads((tmp_path / "up" / "upload_manifest.json").read_text())
    names = {q.relative_to(tmp_path / "up").as_posix() for q in (tmp_path / "up").rglob("*") if q.is_file()}
    assert {"reports/live/ffffffff/main/live_run.json", "reports/live/ffffffff/main/timeline.html", "reports/live/ffffffff/main/window_poses.json",
            "reports/live/live_compare.html", "reports/live/live_summary.csv", "reports/live/probe.json", "reports/live/grid/grid.json",
            "logs/live_summary.md", "logs/live_ffffffff_main.log", "reports/live/ffffffff/main/_work/resident_worker.log"} <= names
    assert not [n for n in names if n.endswith((".npz", ".ply"))] and info["dropped"] == []


def test_live_probe_failure_skips_runs_keeps_logs(tmp_path):
    p = _entry(tmp_path, {"STAGE": "live", "LIVE_METHOD": "NOPE", "LIVE_RUNS": "main,nowarm"})
    assert p.returncode == 1
    st = _steps(tmp_path)
    assert st["live_weights"].startswith("FAIL") and st["live_probe"].startswith("FAIL")
    assert st["live_ffffffff_main"] == "skipped" and st["live_ffffffff_nowarm"] == "skipped" and st["live_summary"] == "ok"
    assert "live_grid" not in st
    s = _state(tmp_path)
    assert s["state"] == "failed:live_probe"
    probe = json.loads((tmp_path / "home" / "run" / "reports" / "live" / "probe.json").read_text())
    assert not probe["ok"] and "unknown method" in probe["error"]
    page = (tmp_path / "home" / "run" / "reports" / "live" / "live_compare.html").read_text(encoding="utf-8")
    assert "사전 점검(probe) 실패" in page and "main, nowarm" in page


# QA L-002 M1 / L3: REAL failures of live.run (not a stubbed step function). A wrapper around the method environment's python
# makes one run exit badly or hang after its resident worker is up; the clean-up in the entry script must still run.
BREAK_PY = r"""#!/usr/bin/env python3
import os, subprocess, sys, time
real, a = os.environ["REAL_PY"], sys.argv[1:]
label = a[a.index("--label") + 1] if "--label" in a else ""
mode = {"ffffffff/precise": os.environ.get("BREAK_MODE", "")}.get(label)
if not mode:
    os.execv(real, [real] + a)
work = os.path.join(a[a.index("--out") + 1], "_work")
os.makedirs(os.path.join(work, "_calls", "w0000"))
os.makedirs(os.path.join(work, "_stage", "w0000"))
# a resident worker in its own process group: timeout's group signal does not reach it, as with a stuck server
srv = subprocess.Popen([real, "-c", "import time; time.sleep(600)", os.environ.get("BREAK_MODULE") or "live.resident"], start_new_session=True)
open(os.path.join(work, "refine_worker.pid" if os.environ.get("BREAK_MODULE") else "resident_worker.pid"), "w").write(str(srv.pid))
open(os.environ["SRV_PID_FILE"], "w").write(str(srv.pid))
if mode == "hang":
    time.sleep(600)
sys.exit(7)
"""


def _gone(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"  # killed, not reaped by anyone
    except OSError:
        return True


@pytest.mark.parametrize("mode,module", [("exit", ""), ("hang", ""), ("exit", "live.refiner")])
def test_live_run_fails_or_hangs_cleanup_runs(tmp_path, mode, module):
    py = tmp_path / "break_py"
    py.write_text(BREAK_PY)
    py.chmod(0o755)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "live.resident"])  # somebody else's server
    # the wrapper replaces $FFPY only for live.run / live.grid (the resident worker itself is started by the real python)
    stubs = STUBS + f'eval "real_$(declare -f s_live_run)"\ns_live_run() {{ local FFPY="{py}"; real_s_live_run "$@"; }}\n'
    try:
        p = _entry(tmp_path, {"STAGE": "live", "LIVE_RUNS": "main,precise,nowarm", "LIVE_GRID": "", "BREAK_MODE": mode, "BREAK_MODULE": module, "REAL_PY": sys.executable,
                              "SRV_PID_FILE": str(tmp_path / "srv.pid"), "LIVE_RUN_TIMEOUT_S": "40"}, stubs=stubs)
        assert p.returncode == 4, (p.stdout[-3000:], p.stderr[-2000:])
        st = _steps(tmp_path)
        assert st["live_ffffffff_main"] == "ok" and st["live_ffffffff_nowarm"] == "ok" and st["live_summary"] == "ok"
        assert st["live_ffffffff_precise"] == ("FAIL(124)" if mode == "hang" else "FAIL(7)")
        assert _state(tmp_path)["state"] == "partial:live_ffffffff_precise"
        run = tmp_path / "home" / "run"
        log = (run / "logs" / "live_ffffffff_precise.log").read_text()
        assert "cleanup: stopping the resident worker" in log and ("TIMEOUT: live.run" in log) == (mode == "hang")
        work = run / "reports" / "live" / "ffffffff" / "precise" / "_work"
        assert not (work / "_calls").exists() and not (work / "_stage").exists() and not list(work.glob("*.pid"))
        assert _gone(int((tmp_path / "srv.pid").read_text()))
        assert other.poll() is None  # only the server of this run was stopped
        page = (run / "reports" / "live" / "live_compare.html").read_text(encoding="utf-8")
        assert "결과가 없는 실행(실패 또는 건너뜀): precise" in page
    finally:
        other.kill()
        other.wait()


def test_live_uploads_after_every_run_and_bad_scene_is_skipped(tmp_path):
    """QA L-002 M4: results leave the container during the job; a second scene that cannot be fetched stops nothing else."""
    stubs = STUBS + r'''
do_upload() { write_status "$1"; echo "$1" >> "$PW_HOME/uploads.txt"; }
eval "real_$(declare -f s_fetch)"
s_fetch() { case "$1" in aaaaaaaa*) echo "no such scene"; return 1 ;; esac; real_s_fetch "$@"; }
'''
    p = _entry(tmp_path, {"STAGE": "live", "SCENES": f"{SYN_HASH},{SYN_HASH2}", "LIVE_RUNS": "main,preview", "LIVE_GRID": "6:3:420"}, stubs=stubs)
    assert p.returncode == 4, (p.stdout[-3000:], p.stderr[-2000:])
    st = _steps(tmp_path)
    assert st["fetch_aaaaaaaa"] == "FAIL(1)" and "live_aaaaaaaa_main" not in st and st["live_grid"] == "ok"
    assert (tmp_path / "home" / "uploads.txt").read_text().split() == [
        "running:after_live_ffffffff_main", "running:after_live_ffffffff_preview", "running:after_live_grid", "partial:fetch_aaaaaaaa"]
    page = (tmp_path / "home" / "run" / "reports" / "live" / "live_compare.html").read_text(encoding="utf-8")
    assert "main, seg, anchor" in page  # the scene without results is listed
