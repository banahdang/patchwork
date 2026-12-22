"""L-007: only numbers and point maps leave the live server; anything else stops the whole upload."""

import io

import numpy as np
import pytest
from PIL import Image

from tools.open_data import serve_upload as su


def jpeg() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 10, 10)).save(b, "JPEG")
    return b.getvalue()


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "public"
    (d / "session_01").mkdir(parents=True)
    (d / "serve.log").write_text("SESSION 1: frames=3\n")
    (d / "session_01" / "latency.json").write_text("{}")
    np.savez(d / "session_01" / "map_points.npz", points=np.zeros((5, 3), np.float32), colors=np.zeros((5, 3), np.uint8), conf=np.zeros(5, np.float32), n_views=np.zeros(5, np.int32))
    return d


def run(folder, *a):
    return su.main(["--folder", str(folder), "--tag", "serve-t", *(a or ("--dry",))])


def test_numbers_pass_and_are_listed(folder, capsys):
    assert run(folder) == 0
    m = (folder / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "runs/serve-t/" in m and "session_01/map_points.npz" in m and "점 지도" in m and "?" not in m
    assert run(folder) == 0 and "no photos" in capsys.readouterr().out


@pytest.mark.parametrize("name,make", [
    ("session_01/000000.jpg", lambda p: p.write_bytes(jpeg())),
    ("session_01/rgb/000000.jpg", lambda p: p.write_bytes(jpeg())),
    ("session_01/clock.json", lambda p: p.write_bytes(jpeg())),  # a picture under an allowed name
    ("session_01/timeline.html", lambda p: p.write_text("<img src='data:image/jpeg;base64," + "A" * 64 + "'>")),
    ("session_01/run.json", lambda p: p.write_text('{"photo": "' + "A" * 64 + '"}')),
    ("session_01/meta.json", lambda p: p.write_text("{}")),
    ("selfcheck/map_points.npz", lambda p: np.savez(p, points=np.zeros((4, 3), np.float32), images=np.zeros((2, 8, 8, 3), np.uint8))),
    ("selfcheck/map_points.npz", lambda p: np.savez(p, colors=np.zeros((1, 48, 64, 3), np.uint8))),
    ("selfcheck/map_points.npz", lambda p: p.write_bytes(b"PK nonsense")),
    ("job/base.log", lambda p: p.symlink_to("/etc/hostname")),
])
def test_anything_else_stops_the_whole_upload(folder, capsys, monkeypatch, name, make):
    from tools.open_data import hf_upload

    monkeypatch.setattr(hf_upload, "upload", lambda *a, **k: pytest.fail("uploaded"))
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    make(p)
    assert run(folder, "--repo", "a/b") == 3 and "refused, nothing uploaded" in capsys.readouterr().out


def test_upload_problems_are_one_line(folder, capsys, monkeypatch):
    from tools.open_data import hf_upload

    def boom(*a, **k):
        raise SystemExit("refused: a/b is PUBLIC;\nmore")

    monkeypatch.setattr(hf_upload, "upload", boom)
    assert run(folder, "--repo", "a/b") == 1
    out = capsys.readouterr().out.strip()
    assert "PUBLIC" in out and "\n" not in out
    monkeypatch.setattr(hf_upload, "upload", lambda f, r, t: "u")
    assert run(folder, "--repo", "a/b") == 0 and "runs/serve-t/" in capsys.readouterr().out
    assert su.main(["--folder", str(folder), "--tag", "live-1", "--dry"]) == 2
