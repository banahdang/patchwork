"""HD-12 last gate: push_sessions.sh must stop BEFORE any ssh/rsync call (fake ssh/rsync record calls)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from recon.eval import synth_scene
from recon.eval.server import push_guard
from recon.io import export as exp

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "recon/eval/server/mac/push_sessions.sh"
SID = f"zz-misc/{synth_scene.SESSION_ID}"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("push_base")
    info = synth_scene.build(root, duration_s=15.0)
    sessions = root / "sessions" / "zz-misc"
    sessions.mkdir(parents=True)
    shutil.copytree(info["session"], sessions / synth_scene.SESSION_ID)
    from recon.tests.conftest import confirm_blur

    assert confirm_blur(root / "sessions", ["all"], "2026-12-14T09:00:00Z") == 0  # T-014b: the person's blur confirmation (admin/)
    assert exp.main(["--sessions", str(root / "sessions"), "--out", str(root / "push_export"), "--all"]) == 0
    return root


@pytest.fixture
def env(tmp_path, base):
    """Fresh copy of the export folder + fake ssh/rsync on PATH + a verda.env."""
    data = tmp_path / "data"
    data.mkdir()
    shutil.copytree(base / "push_export", data / "export")
    shutil.copytree(base / "admin", data / "admin")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("ssh", "rsync"):
        f = bindir / name
        f.write_text(f'#!/bin/bash\necho "{name.upper()} $*" >> "{log}"\n')
        f.chmod(0o755)
    venv = tmp_path / "verda.env"
    venv.write_text("VERDA_HOST=203.0.113.9\n")
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", VERDA_ENV=str(venv), PATCHWORK_DATA=str(data),
             PW_PY=os.environ.get("PW_PY", "python3"), HOME=str(tmp_path))
    return data / "export", e, log


def push(env, *args):
    _, e, log = env
    p = subprocess.run(["bash", str(SCRIPT), *args], env=e, capture_output=True, text=True, cwd=str(log.parent))
    calls = log.read_text().splitlines() if log.exists() else []
    return p, calls


def sdir(env):
    return env[0] / SID


def rewrite_manifest(export: Path):
    """What a forger would do: re-hash everything so the manifest agrees with the files."""
    m = json.loads((export / "export_manifest.json").read_text())
    files = {p.relative_to(export / SID).as_posix(): exp.sha256_file(p) for p in sorted((export / SID).rglob("*")) if p.is_file()}
    m["exports"][-1]["sessions"][0]["sha256"] = files
    (export / "export_manifest.json").write_text(json.dumps(m))


def test_good_export_is_sent(env):
    p, calls = push(env)
    assert p.returncode == 0, p.stderr
    assert any(c.startswith("RSYNC") for c in calls)
    p, calls = push(env, SID)
    assert p.returncode == 0 and any(c.startswith("RSYNC") for c in calls)


@pytest.mark.parametrize("ids", [(), (SID,)])
def test_unblurred_session_blocked(env, ids):
    meta = sdir(env) / "meta.json"
    m = json.loads(meta.read_text())
    m["privacy"]["faces_blurred"] = False
    meta.write_text(json.dumps(m))
    rewrite_manifest(env[0])  # manifest agrees; only the blur flag is wrong
    p, calls = push(env, *ids)
    assert p.returncode == 2 and calls == [] and "blur" in p.stderr


def test_missing_blur_report_blocked(env):
    (sdir(env) / "privacy" / "blur_report.json").unlink()
    rewrite_manifest(env[0])
    p, calls = push(env)
    assert p.returncode == 2 and calls == []


@pytest.mark.parametrize("name", ["a.heic", "a.m4v", "a.avi", "a.mkv", "a.webm", "a.dng", "a.mov", "a.MP4", "a.zip", "a.gpx", "a.dat", "noext"])
def test_forbidden_extension_blocked(env, name):
    (sdir(env) / "derived" / name).write_bytes(b"x")
    p, calls = push(env)
    assert p.returncode == 2 and calls == [] and name in p.stderr
    p, calls = push(env, SID)  # also when only one session is named
    assert p.returncode == 2 and calls == []


def test_forbidden_extension_blocked_even_with_forged_manifest(env):
    (sdir(env) / "rgb" / "extra.heic").write_bytes(b"x")
    rewrite_manifest(env[0])
    p, calls = push(env)
    assert p.returncode == 2 and calls == [] and "heic" in p.stderr


def test_raw_media_blocked(env):
    (sdir(env) / "raw" / "clip.jpg").write_bytes(b"x")
    p, calls = push(env)
    assert p.returncode == 2 and calls == []


def test_empty_manifest_blocked(env):
    (env[0] / "export_manifest.json").write_text('{"sessions": []}')
    p, calls = push(env)
    assert p.returncode == 2 and calls == []


def test_manifest_missing_blocked(env):
    (env[0] / "export_manifest.json").unlink()
    p, calls = push(env)
    assert p.returncode == 2 and calls == []


def test_manifest_hash_mismatch_blocked(env):
    f = next((sdir(env) / "rgb").glob("*.jpg"))
    f.write_bytes(f.read_bytes() + b"tampered")
    p, calls = push(env)
    assert p.returncode == 2 and calls == [] and "sha256" in p.stderr


def test_file_not_in_manifest_blocked(env):
    (sdir(env) / "notes.txt").write_text("hi")
    p, calls = push(env)
    assert p.returncode == 2 and calls == [] and "not in the export manifest" in p.stderr


def test_other_session_in_folder_blocks_all(env):
    other = env[0] / "zz-misc" / "20261208_iph13mini_009"
    shutil.copytree(sdir(env), other)  # unlisted copy, e.g. pasted by hand
    p, calls = push(env)
    assert p.returncode == 2 and calls == []


@pytest.mark.parametrize("bad", ["../x/y", "zz-misc/..", "/abs/path", "zz-misc"])
def test_bad_ids_blocked(env, bad):
    p, calls = push(env, bad)
    assert p.returncode == 2 and calls == []


def test_guard_function_lists_reasons(env):
    assert push_guard.check_push(env[0]) == []
    (sdir(env) / "frames.csv").write_text("tampered")
    assert any("frames.csv" in e for e in push_guard.check_push(env[0]))
