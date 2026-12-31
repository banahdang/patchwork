"""L-011: a mesh to take home (open surface, closed solid for printing), its files read back by independent parsers, and whether the batch is a reference at all. Synthetic, CPU."""

from __future__ import annotations

import asyncio
import io
import json
import struct
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from live import accuracy, mesh, mesh_files
from live.controls import from_preset
from live.net import protocol as P
from live.net.fake_phone import FakePhone, fetch_result, http_get, session_frames
from live.net.serve import mesh_line, parse_args
from live.net.server import LiveSession
from live.pipeline import run_live
from live.source import ReplaySource
from live.tests.test_l007 import hello, refused, with_server
from live.tests.test_l010 import idle
from live.window import WindowCaller
from recon.eval.synth_scene import look_at_c2w

PV = from_preset("preview", warm_start=3, preview=4, preview_first=2)


# ------------------------------------------------------------------ a room with boxes, by ray casting
def room(n=24, noise=0.005, h=60, w=80, outside=False, seed=0) -> dict:
    """Depth pictures inside a room without a ceiling (or, ``outside``, all round one box), in an arbitrary turned and scaled world."""
    rng = np.random.default_rng(seed)
    boxes = [((-2.5, 0, -2), (2.5, 2.6, 2), None), ((-1.8, 0, -1.8), (-0.4, 0.8, -1.0), (0.7, 0.3, 0.2)), ((-0.3, 0, 0.2), (0.4, 0.45, 0.8), (0.3, 0.65, 0.3))]
    if outside:
        boxes = [((-1, 0, -0.6), (1, 1.2, 0.6), (0.7, 0.3, 0.2))]
    K = np.array([0.82 * w, 0.82 * w, (w - 1) / 2, (h - 1) / 2])
    S, s = Rotation.from_euler("xyz", [170, 20, 5], degrees=True).as_matrix(), 0.4
    Z, C, T = [], [], []
    r, c = np.mgrid[0:h, 0:w]
    ray = np.stack([(c - K[2]) / K[0], (r - K[3]) / K[1], np.ones((h, w))], -1)
    for i in range(n):
        a = 2 * np.pi * i / n
        M = look_at_c2w(np.array([3 * np.cos(a), 1.6, 3 * np.sin(a)]), np.array([0, 0.5, 0.0])) if outside else \
            look_at_c2w(np.array([0.8 * np.cos(a), 1.4, 0.6 * np.sin(a)]), np.array([-2.2 * np.cos(a), 0.6, -1.8 * np.sin(a)]))
        G = cv.gl_c2w_to_cv_c2w(M)
        D, o = ray @ G[:3, :3].T, G[:3, 3]
        best, col = np.full((h, w), np.inf), np.zeros((h, w, 3))
        with np.errstate(divide="ignore", invalid="ignore"):
            for lo, hi, cc in boxes:
                p, q = (np.array(lo) - o) / D, (np.array(hi) - o) / D
                tn, tf = np.minimum(p, q).max(-1), np.maximum(p, q).min(-1)
                t = tf if cc is None else np.where((tn < tf) & (tn > 0), tn, np.inf)
                k = t < best
                best[k] = t[k]
                col[k] = (0.8, 0.7, 0.6) if cc is None else cc
        y = o[1] + D[..., 1] * best
        z = np.where(np.isfinite(best) & (y < 1.9), best, 0) * (1 + rng.normal(0, noise, (h, w)))
        M = M.copy()
        M[:3, :3], M[:3, 3] = S @ M[:3, :3], s * S @ M[:3, 3] + 1
        Z.append((s * z).astype(np.float32)), C.append((col * 255).astype(np.uint8)), T.append(M)
    return {"ids": np.arange(n), "z": np.stack(Z), "rgb": np.stack(C), "cam": np.tile(K.astype(np.float32), (n, 1)), "c2w": np.stack(T)}


@pytest.fixture(scope="module")
def made():
    r = mesh.build(room(), "print")
    return r, mesh_files.files(r, 40 * 2 ** 20)


# ------------------------------------------------------------------ parsers that share nothing with the writers
def read_obj(files: dict, name: str) -> dict:
    V, C, vt, F, G, lib, use = [], [], [], [], [], None, None
    for ln in files[name].decode("ascii").splitlines():
        k = ln.split()
        if not k or k[0] == "#":
            continue
        if k[0] == "v":
            V.append([float(x) for x in k[1:4]]), C.append([float(x) for x in k[4:]])
        elif k[0] == "vt":
            vt.append([float(x) for x in k[1:]])
        elif k[0] == "f":
            q = [x.split("/") for x in k[1:]]
            F.append([int(a) for a, _ in q]), G.append([int(b) for _, b in q])
        elif k[0] == "mtllib":
            lib = k[1]
        elif k[0] == "usemtl":
            use = k[1]
    m = {k[0]: k[1:] for k in (ln.split() for ln in files[lib].decode("ascii").splitlines()) if k and k[0] != "#"}
    assert m["newmtl"] == [use]
    return {"V": np.array(V), "C": np.array(C), "vt": np.array(vt), "F": np.array(F) - 1, "G": np.array(G) - 1, "tex": np.asarray(Image.open(io.BytesIO(files[m["map_Kd"][0]])).convert("RGB"), float)}


def read_stl(b: bytes) -> np.ndarray:
    assert not b.startswith(b"solid")
    n, = struct.unpack_from("<I", b, 80)
    assert len(b) == 84 + 50 * n
    return np.frombuffer(b, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n, 84)


def closed(F: np.ndarray) -> bool:
    """Every directed edge exactly once, and its opposite too."""
    n = int(F.max()) + 1
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    a, b = np.sort(e[:, 0] * n + e[:, 1]), np.sort(e[:, 1] * n + e[:, 0])
    return len(np.unique(a)) == len(a) and np.array_equal(a, b)


def test_files_can_be_read_again_and_the_texture_shows_the_vertex_colours(made):
    r, f = made
    i = json.loads(f["mesh.json"])
    assert i["files"] == {n: len(b) for n, b in f.items() if n != "mesh.json"} and i["left_out"] == []
    for base, key in (("model", "surface"), ("model_print", "print")):
        z = zipfile.ZipFile(io.BytesIO(f[f"{base}_obj.zip"]))
        assert z.testzip() is None and sorted(z.namelist()) == sorted([f"{base}.obj", f"{base}.mtl", f"{base}_texture.png"])
        z = {n: z.read(n) for n in z.namelist()}
        if key == "surface":
            assert all(z[n] == f[n] for n in z)
        o = read_obj(z, f"{base}.obj")
        assert (len(o["V"]), len(o["F"])) == (i[key]["vertices"], i[key]["triangles"]) and o["F"].min() == 0 and o["F"].max() == len(o["V"]) - 1
        assert o["G"].min() == 0 and o["G"].max() == len(o["vt"]) - 1 and (o["vt"] >= 0).all() and (o["vt"] <= 1).all()
        S = o["tex"].shape[0]
        px = np.stack([o["vt"][:, 0] * S - 0.5, (1 - o["vt"][:, 1]) * S - 0.5], 1)
        assert np.abs(px - px.round()).max() < 0.05  # corners in the middle of a texel
        q = px.round().astype(int)[o["G"]]
        assert np.abs(o["tex"][q[..., 1], q[..., 0]] - 255 * o["C"][o["F"]]).max() <= 1.0
        # inside a triangle: bilinear sampling gives the mix of the three corners, nothing of the neighbour
        rng = np.random.default_rng(0)
        w = rng.dirichlet([1, 1, 1], len(o["F"]))
        p = (px[o["G"]] * w[..., None]).sum(1)
        a, d = np.floor(p).astype(int), p - np.floor(p)
        b = np.minimum(a + 1, S - 1)
        t = o["tex"]
        got = (t[a[:, 1], a[:, 0]] * ((1 - d[:, 0]) * (1 - d[:, 1]))[:, None] + t[a[:, 1], b[:, 0]] * (d[:, 0] * (1 - d[:, 1]))[:, None]
               + t[b[:, 1], a[:, 0]] * ((1 - d[:, 0]) * d[:, 1])[:, None] + t[b[:, 1], b[:, 0]] * (d[:, 0] * d[:, 1])[:, None])
        assert np.percentile(np.abs(got - 255 * (o["C"][o["F"]] * w[..., None]).sum(1)).max(1), 99) < 4
        st = read_stl(f[f"{base}.stl"])
        assert len(st) == len(o["F"]) and np.abs(st["v"] - o["V"][o["F"]]).max() < 1e-3
        n = np.cross(st["v"][:, 1] - st["v"][:, 0], st["v"][:, 2] - st["v"][:, 0])
        assert (np.einsum("ij,ij->i", n, st["n"]) >= 0).all()
        text = z[f"{base}.obj"][:600].decode()
        assert "REAL size is not known" in text and "mm per model unit" in text and "estimated" in text


def test_the_print_version_is_closed_and_has_the_size(made):
    r, f = made
    i = json.loads(f["mesh.json"])["print"]
    assert i["status"] == "OK" and i["watertight"] and i["manifold"] and i["boundary_edges"] == i["nonmanifold_edges"] == i["nonmanifold_vertices"] == 0 and i["pieces"] == 1
    V, F, _ = r["print"]
    assert closed(F)  # by another way than ``mesh.check``
    st = read_stl(f["model_print.stl"])["v"].astype(float)
    _, idx = np.unique(st.reshape(-1, 3), axis=0, return_inverse=True)
    assert closed(idx.reshape(-1, 3))  # as a slicer sees it: only positions
    assert np.ptp(V, axis=0).max() == pytest.approx(100.0) and V[:, 2].min() == pytest.approx(0, abs=1e-9)
    vol = np.einsum("ij,ij->i", st[:, 0], np.cross(st[:, 1], st[:, 2])).sum() / 6
    assert vol == pytest.approx(i["volume_mm3"], rel=1e-3) and 0 < vol < np.prod(np.ptp(V, axis=0)) and i["wall_mm"] >= 1.99
    bottom = V[F][(V[F][:, :, 2] < 0.3).all(1)]
    ar = 0.5 * np.linalg.norm(np.cross(bottom[:, 1] - bottom[:, 0], bottom[:, 2] - bottom[:, 0]), axis=1).sum()
    assert ar > 0.6 * np.prod(np.ptp(V, axis=0)[:2])  # it stands on a plate


def test_the_surface_is_where_the_room_is_and_up_is_up(made):
    r, f = made
    i = json.loads(f["mesh.json"])
    assert not i["surface"]["watertight"] and i["surface"]["boundary_edges"] > 0 and i["surface"]["nonmanifold_edges"] == 0 and i["up"]["estimated"]
    V, T, C = r["surface"]
    M = np.array(i["surface"]["map_to_file"])
    S = Rotation.from_euler("xyz", [170, 20, 5], degrees=True).as_matrix()
    up = M[:3, :3] @ S @ [0, 1, 0]
    assert up[2] / np.linalg.norm(up) > np.cos(np.radians(1.0))
    X = ((V - M[:3, 3]) @ np.linalg.inv(M[:3, :3]).T - 1) @ S / 0.4  # back into the room, metres
    d = np.min([np.abs(X[:, 0] + 2.5), np.abs(X[:, 0] - 2.5), np.abs(X[:, 2] + 2), np.abs(X[:, 2] - 2), np.abs(X[:, 1])], axis=0)
    red = C[:, 0] > 1.5 * C[:, 1]
    assert np.median(d[~red]) < 0.01 and np.percentile(d[~red], 80) < 0.03 and red.sum() > 200
    b = X[red]
    assert (np.abs(b[:, 0] + 1.1) < 0.8).mean() > 0.97 and (b[:, 1] < 0.9).mean() > 0.97  # the red box where it stands
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    floor = np.abs(X[T][:, :, 1]).max(1) < 0.05
    assert (n[floor, 2] > 0).mean() > 0.99  # the outside is the cameras' side


def test_a_scanned_box_stays_a_box(tmp_path):
    r = mesh.build(room(outside=True), "print", size_mm=60)
    i = r["info"]
    assert i["print"]["status"] == "OK" and np.ptp(r["print"][0], axis=0).max() == pytest.approx(60) and i["print"]["filled_hollow_frac"] < 0.95
    e = np.sort(np.ptp(r["surface"][0], axis=0))
    assert e[2] / e[0] == pytest.approx(2 / 1.2, abs=0.12)


def test_well_composed_sets_give_manifolds_whatever_they_look_like():
    for seed in range(12):
        rng = np.random.default_rng(seed)
        s = np.zeros((16, 16, 16), bool)
        s[2:-2, 2:-2, 2:-2] = rng.random((12, 12, 12)) < (0.05, 0.2, 0.4)[seed % 3]
        w = mesh.well_composed(np.pad(s, 3))
        assert (w >= np.pad(s, 3)).all()
        V, T = mesh.nets(np.where(w, -1.0, 1.0) * rng.uniform(0.05, 1, w.shape))
        c = mesh.check(V, T)
        assert c["manifold"] and c["boundary_edges"] == 0 and closed(T)
    raw = np.zeros((6, 6, 6), bool)
    raw[2, 2, 2] = raw[3, 3, 2] = True  # two voxels along one edge: without the repair the edge has four triangles
    assert not mesh.check(*mesh.nets(np.where(raw, -1.0, 1.0)))["manifold"]


def test_check_finds_what_is_wrong():
    V, T = mesh.nets(np.where(np.pad(np.ones((3, 3, 3), bool), 2), -1.0, 1.0))
    assert mesh.check(V, T)["watertight"] and mesh.check(V, T)["volume_mm3"] > 0
    a = mesh.check(V, T[1:])
    assert not a["watertight"] and a["boundary_edges"] == 3
    b = mesh.check(V, np.r_[T[:1, ::-1], T[1:]])
    assert b["flipped_edges"] == 3 and not b["watertight"]
    W, F = np.r_[V, V + [1, 0, 0]], np.r_[T, T + len(V)]
    F = np.where(F == len(V), 0, F)  # two bodies that share one vertex
    assert mesh.check(W, F)["nonmanifold_vertices"] == 1


def test_no_surface_and_no_time_are_said(monkeypatch):
    with pytest.raises(mesh.MeshError, match="at least two pictures"):
        mesh.build(room(n=2), "surface")
    with pytest.raises(mesh.MeshError, match="longer than"):
        mesh.build(room(n=6), "surface", limit_s=1e-6)

    def fail(*a, **k):
        raise mesh.MeshError("the solid could not be made a clean volume")

    monkeypatch.setattr(mesh, "well_composed", fail)
    r = mesh.build(room(n=12), "print")
    f = mesh_files.files(r, 40 * 2 ** 20, stand_in=True)
    i = json.loads(f["mesh.json"])
    assert i["print"] == {"status": "FAILED", "why": "the solid could not be made a clean volume"} and not any("print" in n for n in f) and "model_obj.zip" in f
    assert "MADE-UP" in i["stand_in"] and b"MADE-UP" in f["model.obj"][:600] and b"MADE-UP" in f["model.stl"][:80]
    small = mesh_files.files(r, 3 * 2 ** 20)
    j = json.loads(small["mesh.json"])
    assert sum(map(len, small.values())) <= 3 * 2 ** 20 and j["left_out"] and set(j["left_out"]) & set(small) == set()


# ------------------------------------------------------------------ in the live run
def live(synth, tmp_path, name, **kw):
    from recon.eval.session import load_session

    c = WindowCaller("SYN-PTS", tmp_path / name, truth=synth["truth"], runner="inproc", frame_points_max=PV.window.frame_points_max, frame_grid_max=mesh.GRID_PER_FRAME if kw else 0)
    return run_live(ReplaySource(load_session(synth["session"], validate=False)), PV, c, **kw), c


def test_keeping_the_depth_changes_nothing_else(synth, tmp_path):
    from live.run import run_digest

    (a, _), (b, cb) = live(synth, tmp_path, "a"), live(synth, tmp_path, "b", keep_depth=True)
    assert run_digest(a) == run_digest(b) and not a.depth and set(b.depth) == set(b.glob_c2w) and cb.frame_grid_max == mesh.GRID_PER_FRAME
    assert all(w["grid"] is None for w in b.raw)  # not kept for every window
    d = mesh.collect(b)
    # the depth and the fitted camera give the points of the map again
    p = mesh._points({**d, "c2w_cv": np.stack([cv.gl_c2w_to_cv_c2w(T) for T in d["c2w"]])})
    from scipy.spatial import cKDTree

    dist = cKDTree(p).query(b.gmap.export(0.5, 2)["points"])[0] / b.scene_scale
    assert np.median(dist) < 0.01 and d["rgb"][d["z"] > 0].std() > 20


def test_a_session_with_a_mesh(synth, tmp_path):
    async def go(srv, port):
        out = {}
        for name, opt in (("off", {"result": True}), ("print", {"mesh": "print", "mesh_mm": 80})):
            ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options=opt)
            rep = await ph.run(session_frames(synth["session"]))
            files = await fetch_result("127.0.0.1", port, "k", rep["final"]["result"])
            await idle(srv)
            left = [p for p in (Path(srv.cfg.out) / "_work").rglob("*") if p.is_file() and p.suffix != ".log"]
            out[name] = (ph.welcome, rep["final"], files, srv.last_result, left)
        return out

    r = with_server(synth, tmp_path, go, settings=PV, uploads="maps")
    (wa, fa, a, ra, la), (wb, fb, b, rb, lb) = r["off"], r["print"]
    assert set(a) == {"numbers.json", "map.ply", "map_shown.ply"} and "mesh" not in fa and wa["options"] == {"preset": "preview", "refine": False, "compare": False, "result": True}
    assert set(b) == set(a) | {"mesh.json", "model.obj", "model.mtl", "model_texture.png", "model.stl", "model_obj.zip", "model_print_obj.zip", "model_print.stl"}
    assert fa["digest"] == fb["digest"] and a["map.ply"] == b["map.ply"] and la == lb == []
    assert fb["mesh"]["status"] == "OK" and fb["mesh"]["print"]["watertight"] and fb["mesh"]["seconds"] < 60 and wb["options"]["result"] is True and wb["options"]["mesh_mm"] == 80.0
    assert np.ptp(read_stl(b["model_print.stl"])["v"].reshape(-1, 3), axis=0).max() == pytest.approx(80, abs=1e-2)
    assert not any(x[:3] == b"\xff\xd8\xff" or b"\xff\xd8\xff\xe0" in x for x in b.values())  # no photo
    # C: the points of the screen, the thresholds, and what the 3D of a stand-in is
    n = json.loads(b["numbers.json"])
    head = lambda x: x[: x.index(b"end_header")].decode()  # noqa: E731
    cnt = lambda x: int(head(x).split("element vertex ")[1].split()[0])  # noqa: E731
    assert (n["settings"]["conf_min"], n["settings"]["min_views"]) == (PV.map.conf_min, PV.map.min_views) and n["mesh"]["status"] == "OK"
    dt = np.dtype([(k, "<f4") for k in "xyz"] + [(k, "u1") for k in "rgb"] + [("c", "<f4"), ("v", "<i4")])
    q = np.frombuffer(b["map.ply"][b["map.ply"].index(b"end_header") + 11:], dt)
    assert cnt(b["map_shown.ply"]) == pytest.approx(int(((q["c"] >= PV.map.conf_min) & (q["v"] >= PV.map.min_views)).sum()), abs=5) and cnt(b["map_shown.ply"]) < cnt(b["map.ply"])  # abs: float32 at the limit
    assert all("MADE-UP" in head(b[k]) for k in ("map.ply", "map_shown.ply")) and "views >= 2" in head(b["map_shown.ply"])
    assert "print=OK" in mesh_line("S", rb) and mesh_line("S", ra) is None


def test_mesh_options_are_checked_and_old_clients_still_connect(synth, tmp_path):
    async def go(srv, port):
        for opt, field, allowed in (({"mesh": "cad"}, "mesh", list(P.MESHES)), ({"mesh": True}, "mesh", list(P.MESHES)), ({"mesh": ["print"]}, "mesh", list(P.MESHES)), ({"mesh": "print", "result": False}, "mesh", ["off"]),
                                    ({"mesh": "print", "mesh_mm": 5}, "mesh_mm", [20.0, 500.0]), ({"mesh_mm": "big"}, "mesh_mm", [20.0, 500.0])):
            m = await refused(port, hello(options=opt))
            assert (m["code"], m["field"], m["allowed"]) == ("bad_options", field, allowed)
        a = json.loads((await http_get("127.0.0.1", port, "/api/server", "k"))[2])
        assert a["choices"]["mesh"] == ["off", "surface", "print"] and a["uploads"] == "none" and a["limits"]["mesh_mm"] == [20.0, 500.0]
        for v in ("0.1", "0.2", "0.3"):
            ph = FakePhone("127.0.0.1", port, token="k", realtime=False)
            real = ph.hello
            ph.hello = lambda *x, real=real, v=v, **k: {**real(*x, **k), "v": v}
            rep = await ph.run(session_frames(synth["session"], 8))
            assert rep["final"]["error"] is None and "mesh" not in rep["final"]
            await idle(srv)

    with_server(synth, tmp_path, go, settings=PV)

    async def without(srv, port):
        return await refused(port, hello(options={"mesh": "surface"})), json.loads((await http_get("127.0.0.1", port, "/api/server", "k"))[2])

    m, a = with_server(synth, tmp_path / "b", without, settings=PV, mesh=False)
    assert m["field"] == "mesh" and m["allowed"] == ["off"] and a["choices"]["mesh"] == ["off"]


@pytest.mark.parametrize("how", ["time", "cancel", "crash"])
def test_a_mesh_that_does_not_come_leaves_the_rest_and_no_files(synth, tmp_path, monkeypatch, how):
    """The process hangs (or dies): ended at the limit or by the client; the other files are there, nothing stays on the disk."""
    import live.net.server as S

    fake = tmp_path / "py"
    fake.write_text("#!/bin/sh\n" + ("exit 3\n" if how == "crash" else "exec sleep 60\n"))
    fake.chmod(0o755)
    monkeypatch.setattr(S.sys, "executable", str(fake))

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options={"mesh": "surface"})
        t0 = time.monotonic()
        t = asyncio.create_task(ph.run(session_frames(synth["session"], 24)))
        if how == "cancel":
            while srv.session is None or srv.session.after != "mesh":
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.5)
            await ph.ws.send(P.dumps({"type": "cancel"}))
        rep = await t
        await idle(srv)
        return rep["final"], time.monotonic() - t0, list((Path(srv.cfg.out) / "_work").rglob("in.npz"))

    f, took, left = with_server(synth, tmp_path / "s", go, settings=PV, mesh_timeout_s=3.0)
    assert f["mesh"]["status"] == "FAILED" and left == [] and took < 40
    if how == "cancel":
        assert f["mesh"]["why"] == "cancelled" and f["stopped_by"] == "cancel" and "result" not in f
    else:
        assert f["mesh"]["why"] == ("longer than 3 s" if how == "time" else "the mesh process ended with code 3")
        assert {x["name"] for x in f["result"]["files"]} == {"numbers.json", "map.ply", "map_shown.ply"}


def test_a_method_without_depth_says_so(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options={"mesh": "print"})
        return (await ph.run(session_frames(synth["session"], 16)))["final"]

    f = with_server(synth, tmp_path, go, settings=PV, method="SYN-GOOD")
    assert f["mesh"]["status"] == "FAILED" and "no depth maps" in f["mesh"]["why"] and f["result"]["id"]


def test_ten_minutes_unless_said_otherwise():
    assert parse_args(["--mode", "cpu", "--run", "x", "--tag", "serve-t"]).minutes == 10
    sh = (Path(__file__).resolve().parents[2] / "tools/open_data/hf_job_entry.sh").read_text()
    assert 'SERVE_MINUTES="${SERVE_MINUTES:-10}"' in sh


# ------------------------------------------------------------------ B: is the batch a reference
def test_one_flipped_camera_is_told_from_a_path_that_is_off():
    rng = np.random.default_rng(0)
    T = np.tile(np.eye(4), (30, 1, 1))
    T[:, :3, :3] = Rotation.from_rotvec(np.radians(np.linspace(0, 500, 30))[:, None] * [0, 1, 0]).as_matrix()
    T[:, :3, 3] = np.cumsum(rng.normal(0, 0.2, (30, 3)), 0)
    S = Rotation.random(random_state=1).as_matrix()

    def moved(E, flip=()):
        A = T.copy()
        A[:, :3, :3] = A[:, :3, :3] @ Rotation.from_rotvec(np.radians(rng.normal(0, E / 3 ** 0.5, (30, 3)))).as_matrix()
        for i in flip:
            A[i, :3, :3] = A[i, :3, :3] @ Rotation.from_euler("y", 163, degrees=True).as_matrix()
        A[:, :3, :3], A[:, :3, 3] = S @ A[:, :3, :3], 2.3 * A[:, :3, 3] @ S.T + 5  # another world and scale: must not matter
        return accuracy.per_frame(dict(enumerate(A)), dict(enumerate(T)), 1.0)

    a, b, c = moved(3)["rotation_deg"], moved(3, (7,)), moved(30)["rotation_deg"]
    assert a["n_over_30"] == 0 and 1.5 < a["median"] < 4
    assert b["rotation_deg"]["n_over_30"] == 1 and b["rotation_deg"]["median"] < 4 and b["rotation_deg"]["max"] == pytest.approx(163, abs=8) and max(b["rows"], key=lambda r: r[1])[0] == 7
    assert c["median"] > 15 and max(r[2] for r in b["rows"]) < 1e-6


def test_the_reference_is_stable_only_when_it_was_measured_and_agrees():
    ok = {"status": "OK", "ate_pct": 0.2, "ate_pct_of_scene": 2.0, "are_deg": 0.8}
    assert accuracy.reference_check(ok)[0] is True
    s, d = accuracy.reference_check({**ok, "ate_pct": 2.09, "ate_pct_of_scene": 21.8, "are_deg": 29.8})  # 2026-12-31
    assert s is False and d["over"] == ["ate_pct", "ate_pct_of_scene", "are_deg"]
    assert accuracy.reference_check({**ok, "are_deg": 2.5})[1]["over"] == ["are_deg"] and accuracy.reference_check({"status": "SKIPPED", "why": "no time left"})[0] is None


def test_the_session_says_whether_the_reference_is_stable(synth, tmp_path):
    st, c = live(synth, tmp_path, "a", keep_depth=True)
    r = accuracy.compare(st, c)
    assert r["reference_stable"] in (True, False) and r["reference_stable"] == (not r["reference_check"]["over"]) and len(r["repeat"]["rows"]) == r["repeat"]["n"]
    assert f"reference_stable={r['reference_stable']}" in accuracy.line("S", r) and json.dumps(r)
    assert accuracy.compare(st, c, limit_s=1e-6)["reference_stable"] is None
    assert LiveSession._accuracy.__doc__
