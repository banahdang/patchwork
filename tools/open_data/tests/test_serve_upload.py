"""L-007: only numbers and point maps leave the live server; anything else stops the whole upload."""

import base64
import io
import json
import re
import time
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from tools.open_data import hf_upload
from tools.open_data import serve_upload as su


def picture(fmt="JPEG", side=(320, 240)) -> bytes:
    b = io.BytesIO()
    a = np.random.default_rng(0).random((side[1], side[0], 3)) * 255
    Image.fromarray(a.astype(np.uint8)).save(b, fmt)
    return b.getvalue()


J = picture()
SMALL = picture(side=(32, 32))
B = base64.b64encode(J).decode()


def arrays(n=50):
    g = np.random.default_rng(1)
    return dict(points=g.random((n, 3)).astype(np.float32), colors=g.integers(0, 256, (n, 3), np.uint8), conf=g.random(n).astype(np.float32), n_views=g.integers(1, 9, n))


def page(n=(30, 40), **more) -> str:
    """The data block as live.timeline_page writes it."""
    g, e = np.random.default_rng(2), lambda a: base64.b64encode(a.tobytes()).decode()
    snaps = [{"update": k, "t": 1.5 * k, "n_map": m, "n_shown": m, "pos": e(g.integers(-32768, 32767, 3 * m).astype("<i2")), "rgb": e(g.integers(0, 256, 3 * m).astype(np.uint8)),
              "conf": e(g.integers(0, 256, m).astype(np.uint8)), "n_cams": 3} for k, m in enumerate(n)]
    d = {"lo": [0, 0, 0], "ext": [1, 1, 1], "snaps": snaps, "cams": [[0, 0, 0]], "fwd": [[0, 0, 1]], "updates": [{"i": 0, "status": "OK"}], "conf_min": 0.4, "sensitivity": 0.5, **more}
    return f'<html><script type="application/json" id="data">{json.dumps(d)}</script><script>im.src=\'data:image/jpeg;base64,\'+v.photo</script></html>'


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "public"
    (d / "session_01").mkdir(parents=True)
    (d / "serve.log").write_text("SESSION 1: frames=3\n")
    (d / "session_01" / "latency.json").write_text("{}")
    (d / "session_01" / "timeline.html").write_text(page())
    np.savez_compressed(d / "session_01" / "map_points.npz", **arrays())
    return d


def run(folder, *a):
    return su.main(["--folder", str(folder), "--tag", "serve-t", *(a or ("--dry",))])


def test_numbers_pass_and_are_listed(folder, capsys):
    assert run(folder) == 0
    m = (folder / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "runs/serve-t/" in m and "저장소째 삭제" in m and "session_01/map_points.npz" in m and "점 지도" in m and "?" not in m
    assert run(folder) == 0 and "no photos" in capsys.readouterr().out


def with_member(p, name, data):
    np.savez(p, **arrays())
    with zipfile.ZipFile(p, "a") as z:
        z.writestr(name, data)


def with_comment(p):
    np.savez(p, **arrays())
    with zipfile.ZipFile(p, "a") as z:
        z.comment = J[:60000]


def in_a_member(p):
    """Bytes after the array inside its own .npy member."""
    np.savez(p, **arrays())
    with zipfile.ZipFile(p) as z:
        m = {n: z.read(n) for n in z.namelist()}
    m["conf.npy"] += SMALL
    with zipfile.ZipFile(p, "w") as z:
        for n, b in m.items():
            z.writestr(n, b)


def jpeg_as_points(p):
    n = len(J) // 12
    np.savez(p, **{**arrays(n), "points": np.frombuffer(J[: 12 * n], np.float32).reshape(n, 3)})


PIXELS = np.asarray(Image.open(io.BytesIO(J)).convert("RGB")).reshape(-1, 3)
N = len(PIXELS)
QA = {  # the 17 ways of the QA report (L-007 round 1); 11 of them used to pass
    "jpg file": ("session_01/a.jpg", J),
    "png under an allowed name": ("session_01/clock.json", picture("PNG", (32, 32))),
    "jpg as serve.log": ("serve.log", J),
    "data URI in html": ("session_01/timeline.html", f"<img src='data:image/jpeg;base64,{B}'>"),
    "data URI in log": ("job/base.log", "x data:image/png;base64," + B),
    "jpg after text in log": ("job/base.log", b"hello\n" + J),
    "base64 in log": ("serve.log", "dump " + B),
    "base64 in json, other key": ("session_01/latency.json", json.dumps({"capture": {"thumb": B}})),
    "base64 in json, key img": ("session_01/latency.json", json.dumps({"img": B})),
    "escaped slash": ("session_01/latency.json", '{"a":"data:image\\/jpeg;base64,' + B + '"}'),
    "data URI with a parameter": ("session_01/timeline.html", "data:image/jpeg;charset=x;base64," + B),
    "js variable in html": ("session_01/timeline.html", f"<script>const thumb='{B}'</script>"),
    "newline, then jpg": ("session_01/run.json", b"\n" + J),
    "all pixels as colours": ("session_01/map_points.npz", lambda p: np.savez(p, points=np.zeros((N, 3), np.float32), colors=PIXELS, conf=np.zeros(N, np.float32), n_views=np.zeros(N, np.int32))),
    "jpg after the npz": ("session_01/map_points.npz", lambda p: (np.savez(p, **arrays()), p.open("ab").write(J))),
    "one more zip member": ("session_01/map_points.npz", lambda p: with_member(p, "photo.jpg", J)),
    "zip comment": ("session_01/map_points.npz", with_comment),
}
MORE = {
    "sub folder": ("session_01/rgb/000000.jpg", J),
    "other name": ("session_01/meta.json", "{}"),
    "link": ("job/base.log", lambda p: p.symlink_to("/etc/hostname")),
    "small jpg, base64 in a log": ("job/base.log", base64.b64encode(SMALL)),
    "webp, base64 in a log": ("job/base.log", base64.b64encode(picture("WEBP", (32, 32)))),
    "gif in a log": ("job/base.log", b"x" + picture("GIF", (8, 8))),
    "heic head in a log": ("job/base.log", b"some text\0\0\0\x18ftypheic\0\0\0\0mif1heic"),
    "heic, base64": ("job/base.log", b"x " + base64.b64encode(b"\0\0\0\x18ftypheic\0\0\0\0mif1heic" + bytes(range(60)))),
    "base64 in lines": ("job/base.log", re.sub("(.{76})", r"\1\n", base64.b64encode(np.random.default_rng(3).bytes(9000)).decode())),
    "base64 without a known head": ("job/base.log", base64.b64encode(np.random.default_rng(3).bytes(9000))),
    "base64 in short json strings": ("session_01/latency.json", json.dumps({"a": [B[k: k + 180] for k in range(1000, 9000, 180)]})),
    "long json string": ("session_01/latency.json", json.dumps({"error": "a b" * 300})),
    "hex": ("job/base.log", SMALL.hex()),
    "python bytes": ("job/base.log", repr(SMALL)),
    "latin-1 as utf-8": ("job/base.log", J.decode("latin-1").encode()),
    "percent data URI": ("job/base.log", "data:image/jpeg,%FF%D8%FF"),
    "upper case, spaces": ("job/base.log", "DATA: image/jpeg ;BASE64," + "A" * 40),
    "json unicode escapes": ("session_01/latency.json", '{"a":"\\u0064ata:image/jpeg;base64,' + "A" * 40 + '"}'),
    "not json": ("session_01/run.json", "hello"),
    "page with views": ("session_01/timeline.html", page(views=[{"photo": "A" * 64}])),
    "page: field longer than its points": ("session_01/timeline.html", page().replace('"n_shown": 30', '"n_shown": 29')),
    "page: jpg as positions": ("session_01/timeline.html", re.sub(r'"pos": "[^"]+"', '"pos": "' + base64.b64encode(J[:180]).decode() + '"', page((30,)))),
    "page: too many points": ("session_01/timeline.html", page((60_000, 60_000))),
    "npz: another array": ("selfcheck/map_points.npz", lambda p: np.savez(p, points=np.zeros((4, 3), np.float32), images=np.zeros((2, 8, 8, 3), np.uint8))),
    "npz: picture shape": ("selfcheck/map_points.npz", lambda p: np.savez(p, **{**arrays(), "colors": np.zeros((1, 48, 64, 3), np.uint8)})),
    "npz: other type": ("selfcheck/map_points.npz", lambda p: np.savez(p, **{**arrays(), "conf": np.zeros(50)})),
    "npz: other lengths": ("selfcheck/map_points.npz", lambda p: np.savez(p, **{**arrays(), "colors": np.zeros((60, 3), np.uint8)})),
    "npz: too many points": ("selfcheck/map_points.npz", lambda p: np.savez_compressed(p, **{k: np.zeros((su.MAX_POINTS + 1, *v.shape[1:]), v.dtype) for k, v in arrays().items()})),
    "npz: bytes in a member": ("selfcheck/map_points.npz", in_a_member),
    "npz: jpg as points": ("selfcheck/map_points.npz", jpeg_as_points),
    "npz: bytes in front": ("selfcheck/map_points.npz", lambda p: (np.savez(p, **arrays()), p.write_bytes(J + p.read_bytes()))),
    "npz: nonsense": ("selfcheck/map_points.npz", b"PK nonsense"),
    **{f"too large: {n}": (n, " " * (size + 1)) for n, size in (("job/base.log", 3 * su.MIB), ("session_01/latency.json", 8 * su.MIB), ("session_01/timeline.html", 1_300_000), ("job/plan.txt", 256 * su.KIB))},
}


@pytest.mark.parametrize("case", [*QA, *MORE])
def test_anything_else_stops_the_whole_upload(folder, capsys, monkeypatch, case):
    monkeypatch.setattr(hf_upload, "upload", lambda *a, **k: pytest.fail("uploaded"))
    assert len(QA) == 17
    name, make = {**QA, **MORE}[case]
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if callable(make):
        make(p)
    else:
        p.write_bytes(make if isinstance(make, bytes) else make.encode())
    assert run(folder, "--repo", "a/b") == 3 and "refused, nothing uploaded" in (out := capsys.readouterr().out)
    assert name in out


def test_large_real_looking_output_is_not_mistaken(folder):
    """Numbers and colours contain FF D8 FF by chance (bright light: 255 216 255), logs contain hashes, paths, colours and bars."""
    n = su.MAX_POINTS
    a = arrays(n)
    a["colors"][::7] = (255, 216, 255)
    np.savez_compressed(folder / "session_01" / "map_points.npz", **a)
    assert b"\xff\xd8\xff" in a["colors"].tobytes()
    (folder / "session_01" / "timeline.html").write_text(page((15_000, *[400] * 100)))
    g = np.random.default_rng(5)
    legs = {k: 12.345678901234567 for k in ("capture_to_send", "uplink", "server_wait", "server_process", "server_send_wait", "downlink", "display")}
    (folder / "session_01" / "latency.json").write_text(json.dumps({"device": {"ua": "Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36"}, "digest": "ab" * 32, "frames": [
        {"seq": k, "bytes": int(g.integers(1e5)), "keyframe": True, "update": k // 5, "legs_ms": legs, "total_ms": 1234.5678901234} for k in range(1500)],
        "windows": [{"index": k, "error": None, "new_frames": list(range(10)), "x": g.random(150).tolist()} for k in range(300)]}, indent=1))
    log = ["\x1b[32m+ torch==2.5.1\x1b[0m", "  Downloading https://files.pythonhosted.org/packages/" + "ab/" * 20 + "x-1.0-cp311-manylinux_2_17_x86_64.whl", "━" * 60, "-" * 3000, "#" * 3000,
           "sha256:" + "0f" * 32, "nvcc -I/opt/pw/venvs/ff/lib/python3.11/site-packages/torch/include -c a.cu " * 40, "\r 50%|█████     | 5/10", "데이터 준비", "/9j/ is not a picture"]
    logs = folder.parent / "logs"
    logs.mkdir()
    (logs / "bootstrap.log").write_bytes(b"\x07\xff\xfe broken \x00" + "\n".join(log * 3000).encode())  # the end is kept, odd bytes are dropped
    t = time.perf_counter()
    assert su.main(["--folder", str(folder), "--tag", "serve-t", "--logs", str(logs), "--dry"]) == 0, su.check(folder)
    assert time.perf_counter() - t < 30
    assert 1e6 < (folder / "job" / "bootstrap.log").stat().st_size <= 2 * su.MIB


def test_upload_problems_are_one_line(folder, capsys, monkeypatch):
    def boom(*a, **k):
        raise SystemExit("refused: a/b is PUBLIC;\nmore")

    monkeypatch.setattr(hf_upload, "upload", boom)
    assert run(folder, "--repo", "a/b") == 1
    out = capsys.readouterr().out.strip()
    assert "PUBLIC" in out and "\n" not in out
    monkeypatch.setattr(hf_upload, "upload", lambda f, r, t, create: "u" if create is False else pytest.fail("would create the repo"))
    assert run(folder, "--repo", "a/b") == 0 and "runs/serve-t/" in capsys.readouterr().out
    assert su.main(["--folder", str(folder), "--tag", "live-1", "--dry"]) == 2


def test_the_repo_must_exist_and_is_never_created(folder, capsys, monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    from huggingface_hub.errors import RepositoryNotFoundError

    state, calls = {}, []

    class Api:
        def __init__(self, token=None):
            pass

        def repo_info(self, repo, repo_type):
            assert repo_type == "dataset"
            if isinstance(state["info"], Exception):
                raise state["info"]
            return state["info"]

        def create_repo(self, *a, **k):
            pytest.fail("created")

        def upload_folder(self, **k):
            calls.append((k["repo_id"], k["path_in_repo"]))

    monkeypatch.setattr(hub, "HfApi", Api)
    missing = RepositoryNotFoundError.__new__(RepositoryNotFoundError)
    for info, word in ((missing, "does not exist"), (SimpleNamespace(private=False), "not a private"), (SimpleNamespace(), "not a private")):
        state["info"] = info
        assert run(folder, "--repo", "banahdang/other-name") == 1 and word in capsys.readouterr().out
        assert su.main(["--check-repo", "banahdang/other-name"]) == 1
        out = capsys.readouterr().out
        assert out.startswith("OUT_REPO=fail(") and word in out and "\n" not in out.strip()
    assert not calls
    state["info"] = SimpleNamespace(private=True)
    assert su.main(["--check-repo", "banahdang/other-name"]) == 0 and run(folder, "--repo", "banahdang/other-name") == 0
    assert calls == [("banahdang/other-name", "runs/serve-t")]
    state["info"] = OSError("no network")
    assert su.main(["--check-repo", "a/b"]) == 0 and "OUT_REPO=not checked" in capsys.readouterr().out
