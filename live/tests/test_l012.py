"""L-012: the calculation after the session, cleaning of depth maps, the finer mesh with photos on it, the material and making the mesh again from it. Synthetic, CPU."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from scipy.spatial import cKDTree

from contracts import conventions as cv
from live import accuracy, clean, dense, final, glb, material, mesh, remake, shot, texture
from live.controls import from_preset
from live.evaluate import trajectory_metrics
from live.net import protocol as P
from live.net.fake_phone import FakePhone, fetch_result, http_get, remake as ask_remake, session_frames
from live.run import run_digest
from live.tests.sim_room import K, Room, distance
from live.tests.test_l007 import hello, refused, with_server
from live.tests.test_l010 import idle

PV = from_preset("preview", warm_start=3, preview=4, preview_first=2)
N = 70


def fitted(d: dict, room: Room) -> tuple:
    """Cameras -> the true room by rotation, scale and shift of all cameras -> (path error %, rotation error deg, scale, function for points)."""
    from recon.eval.metrics.pose import align_given_rotation, chordal_rotation

    A, B = d["c2w"], np.stack([room.c2w[int(f)] for f in d["ids"]])
    R = chordal_rotation(A[:, :3, :3], B[:, :3, :3])
    s, t = align_given_rotation(A[:, :3, 3], B[:, :3, 3], R, True)
    m = trajectory_metrics({int(f): T for f, T in zip(d["ids"], A)}, dict(enumerate(room.c2w)))
    return m["ate_pct"], m["are_deg"], s, lambda X: s * X @ R.T + t


def off(d: dict, room: Room) -> np.ndarray:
    """Distance (m) of the set's points to the true surfaces."""
    T = clean.cv_poses(d["c2w"])
    return distance(fitted(d, room)[3](np.concatenate([clean.world(z[::3, ::3], c / 3, M) for z, c, M in zip(d["z"], d["cam"], T)])))


@pytest.fixture(scope="module")
def room(tmp_path_factory):
    return Room(tmp_path_factory.mktemp("room"), N, turns=1.6, fine=1)


@pytest.fixture(scope="module")
def done(room):
    st = room.live()
    before = run_digest(st)
    d, info = final.run(st, room)
    assert run_digest(st) == before  # only read
    return st, d, info


@pytest.fixture(scope="module")
def packed(room, done):
    st, d, info = done
    return material.write(d, {p.frame_id: p.image for p in st.keyframes}, st.intrinsics, info)


@pytest.fixture(scope="module")
def made(packed):
    return remake.build(material.read(packed[0]), {"quality": "draft", "texture": 2048, "print": True})


# ------------------------------------------------------------------ A
def test_the_final_poses_do_not_drift(room, done):
    st, d, info = done
    live = final.stack(st.depth, st.glob_c2w)
    a, b = fitted(live, room), fitted(d, room)
    assert info["used"] == "final" and info["steady"] and len(d["ids"]) == len(st.glob_c2w) and info["calls"]["calls"] == 2
    assert a[1] > 3 and b[1] < 1 and b[0] < 0.4 * a[0]
    o, n = np.median(off(live, room)), np.median(off(d, room))
    assert o > 0.06 and n < 0.02
    assert info["harmony"]["settled"] > info["harmony"]["live"] and info["settle"]["gap_pct_of_depth"][-1] < 0.5 * info["settle"]["gap_pct_of_depth"][0]
    assert d["metres_per_unit"] == pytest.approx(b[2], rel=0.12)  # the model's own guess of the scale (here off by about 5 %)
    json.dumps(info)
    # in the live map's world: the same cameras are nearly where they were
    k = {int(f): i for i, f in enumerate(d["ids"])}
    gap = np.linalg.norm(np.stack([d["c2w"][k[f]][:3, 3] - st.glob_c2w[f][:3, 3] for f in st.glob_c2w]), axis=1)
    assert np.median(gap) < 0.35 * st.scene_scale


def test_what_happens_when_the_model_is_not_steady_or_a_camera_flips(room, done):
    st = done[0]
    keep = room.steady
    try:
        room.flip = {final.plan(sorted(st.glob_c2w), 60)[0][20]}
        d, info = final.run(st, room)
        assert info["frames_left_out"] == list(room.flip) and info["used"] == "final" and not set(d["ids"]) & room.flip and fitted(d, room)[1] < 1
        room.flip, room.steady = set(), (9, 0.15)
        d, info = final.run(st, room)
        assert info["used"] == "live" and info["steady"] is False and "not steady" in info["why"] and d["metres_per_unit"] is None and len(d["ids"]) == len(st.glob_c2w)
        assert info["harmony"]["live_settled"] > info["harmony"]["live"]
    finally:
        room.flip, room.steady = set(), keep


def test_calls_that_fail_and_memory_that_runs_out(room, done, monkeypatch):
    st, real = done[0], Room.call

    def small(self, frames, index):
        if len(frames) > 30:
            r = real(self, frames[:3], index)
            r.status = "OOM"
            return r
        if index == final.FINAL_INDEX + 101:
            r = real(self, frames, index)
            r.status = "CRASH"
            return r
        return real(self, frames, index)

    monkeypatch.setattr(Room, "call", small)
    room.accel = "x"
    _, c2w, info = final.calls(st, room)
    assert [t["status"] for t in info["tries"]] == ["OOM", "OK"] and info["per_call"] == 30 and len(info["failed"]) == 1 and len(c2w) == len(st.glob_c2w) - info["failed"][0]["frames"]
    assert room.accel == "x" and room.frame_grid_max == mesh.GRID_PER_FRAME  # as it was
    monkeypatch.setattr(Room, "call", lambda self, frames, index: (_ for _ in ()).throw(AssertionError) if False else _dead(real, self, frames, index))
    d, info = final.run(st, room)
    assert info["used"] == "live" and info["calls"]["error"] == "first call: CRASH"
    _, _, info = final.calls(done[0], type("C", (), {"call": real.__get__(room), **{k: getattr(room, k) for k in ("frame_grid_max", "frame_points_max", "accel")}})(), left=lambda: 0.0)
    assert info["failed"][0]["why"] == "no time left"


def _dead(real, self, frames, index):
    r = real(self, frames[:3], index)
    r.status = "CRASH"
    return r


def test_the_comparisons_call_is_not_made_twice(room, done):
    st, keep = done[0], {}
    room.frame_grid_max = final.GRID
    a = accuracy.compare(st, room, keep=keep)
    room.frame_grid_max = mesh.GRID_PER_FRAME
    b = accuracy.compare(st, room)
    drop = lambda r: {k: v for k, v in r.items() if k not in ("seconds", "batch_timing_s")}  # noqa: E731
    assert json.dumps(drop(a), default=float) == json.dumps(drop(b), default=float)  # the lattice changes none of its numbers
    n = len(room.calls)
    _, c2w, info = final.calls(st, room, given=keep["first"])
    assert len(room.calls) == n + 1 and "taken over" in info["tries"][0]["status"] and len(c2w) == len(st.glob_c2w)


def test_every_frame_is_asked_for_once_and_shares_the_whole_session():
    for n in (5, 60, 61, 90, 185, 300):
        ids = [3 * i for i in range(n)]
        first, fills = final.plan(ids)
        new = [f for x, _ in fills for f in x]
        assert sorted(first + new) == ids and len(first) <= final.PER_CALL
        for x, sh in fills:
            assert len(x) + len(sh) <= final.PER_CALL and set(sh) <= set(first) and len(sh) == final.SHARED and max(sh) - min(sh) > 0.6 * ids[-1]


# ------------------------------------------------------------------ B
def test_edges_go_and_slanted_planes_stay():
    r, c = np.mgrid[0:60, 0:80]
    slant = (1 / (0.5 + 0.004 * c + 0.002 * r)).astype(np.float32)  # a plane, 1 to 2 m
    s = clean.STRENGTH["strong"]
    assert not clean.edges(slant, s["bend"], s["slope"]).any()
    z = slant.copy()
    z[20:40, 30:50] = 0.7  # something in front, with a smeared rim
    for k, w in ((29, 0.33), (50, 0.66)):
        z[20:40, k] = (1 - w) * 0.7 + w * slant[20:40, k]
    m = clean.edges(z, s["bend"], s["slope"])
    assert m[22:38, [29, 30, 49, 50]].all() and not m[:17].any() and not m[25:35, 34:46].any()


def test_a_shifted_picture_goes_and_the_room_stays(room, done):
    _, d, _ = done
    e = {**d, "c2w": d["c2w"].copy()}
    i = len(d["ids"]) // 2
    fwd = -e["c2w"][i][:3, 2]
    e["c2w"][i][:3, 3] -= 0.35 * fwd  # one frame 35 cm back: its walls float in front of the others
    for level, least in (("light", 0.5), ("medium", 0.85), ("strong", 0.85)):
        c, info = clean.clean(e, level)
        gone = 1 - (c["z"] > 0).reshape(len(c["z"]), -1).sum(1) / (d["z"] > 0).reshape(len(c["z"]), -1).sum(1)
        ok = np.delete(gone, i)
        assert gone[i] > least and np.median(ok) < 0.25 and info["removed"]["seen_through"] > 0
    c, info = clean.clean(d, "off")
    assert c is d and info["removed"] == {}


def test_what_is_seen_through_the_window_goes_with_a_stronger_setting(room, done):
    d = done[1]
    out = lambda s: int((fitted(s, room)[3](np.concatenate([clean.world(z, c, M) for z, c, M in zip(s["z"], s["cam"], clean.cv_poses(s["c2w"]))]))[:, 0] > 10.3).sum())  # noqa: E731
    a, b = out(d), out(clean.clean(d, "strong")[0])
    assert a > 2000 and b < 0.1 * a


def test_a_bare_point_map_loses_clumps_and_single_points():
    rng = np.random.default_rng(0)
    wall = np.c_[rng.uniform(0, 5, 20000), rng.uniform(0, 3, 20000), rng.normal(0, 0.01, 20000)]
    clump, lone = rng.normal([9, 1, 2], 0.05, (150, 3)), rng.uniform(-6, -3, (40, 3))
    X = np.concatenate([wall, clump, lone])
    k, info = clean.clean_points(X, "medium")
    assert k[:20000].mean() > 0.99 and not k[20000:20150].any() and k[20150:].mean() < 0.1 and info["left"] == k.sum()
    assert clean.clean_points(X, "off")[0].all()


# ------------------------------------------------------------------ E
def test_the_material_gives_back_what_went_in(room, done, packed):
    d, (b, info) = done[1], packed
    m = material.read(b)
    s = m["set"]
    k = d["z"] > 0
    assert (k == (s["z"] > 0)).all() and np.abs(s["z"][k] / d["z"][k] - 1).max() < 3e-4 and np.abs(s["c2w"] - d["c2w"]).max() < 1e-5 and np.abs(s["c2w_live"] - d["c2w_live"]).max() < 1e-5
    assert np.array_equal(s["ids"], d["ids"]) and np.abs(s["cam"] / d["cam"] - 1).max() < 1e-4 and s["metres_per_unit"] == d["metres_per_unit"]
    assert np.abs(s["conf"][:, ::2, ::2].astype(int) - d["conf"][:, ::2, ::2]).max() <= 16
    assert info["bytes"] == len(b) < 0.14e6 * len(d["ids"]) and m["manifest"]["final"]["used"] == "final"
    small, i2 = material.write(d, {p.frame_id: p.image for p in done[0].keyframes}, done[0].intrinsics, max_bytes=4 * 2 ** 20)
    assert len(small) <= 4 * 2 ** 20 and i2["photo"]["quality"] == 75 and len(material.read(small)["photos"]) == i2["n_frames"]
    # no place, no time: the photos are written anew
    im = Image.new("RGB", (64, 48), (200, 10, 10))
    ex = Image.Exif()
    ex[0x010F] = "SecretCam"
    q = io.BytesIO()
    im.save(q, "JPEG", exif=ex)
    q.seek(0)
    two = {**{a: v[:2] if isinstance(v, np.ndarray) else v for a, v in d.items()}}
    b2, _ = material.write(two, {int(f): Image.open(io.BytesIO(q.getvalue())) for f in two["ids"]}, {int(f): K for f in two["ids"]})
    assert b"SecretCam" in q.getvalue() and b"SecretCam" not in b2


def test_a_file_that_is_no_material_is_refused(packed):
    b = packed[0]

    def changed(name, f):
        src, out = zipfile.ZipFile(io.BytesIO(b)), io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for n in src.namelist():
                x = src.read(n)
                x = f(x) if n == name else x
                if x is not None:
                    z.writestr(n, x)
        return out.getvalue()

    def man(f):
        def g(x):
            j = json.loads(x)
            f(j)
            return json.dumps(j)
        return g

    big = io.BytesIO()
    Image.new("L", (9000, 9000)).save(big, "PNG")
    bad = [b"", b"PK\3\4" + b"x" * 200, b[: len(b) // 2], changed("manifest.json", lambda x: None), changed("manifest.json", lambda x: b"[1]"), changed("d/0001.png", lambda x: None), changed("d/0001.png", lambda x: big.getvalue()),
           changed("p/0000.jpg", lambda x: x[:100]), changed("manifest.json", man(lambda j: j.update(schema="live-material/2.0"))), changed("manifest.json", man(lambda j: j.update(raster=[100000, 100000]))),
           changed("manifest.json", man(lambda j: j["frames"]["rows"][0].__setitem__(5, float("nan")))), changed("manifest.json", man(lambda j: j["frames"].update(rows=[])))]
    for x in bad:
        with pytest.raises(material.MaterialError):
            material.read(x)
    assert material.read(changed("manifest.json", man(lambda j: j.update(new_key=1))))["photos"]  # a newer 1.x


# ------------------------------------------------------------------ C
def test_simplify_keeps_the_shape_and_the_manifold():
    g = np.stack(np.meshgrid(*[np.arange(70)] * 3, indexing="ij"), -1).astype(float)
    q = np.abs(g - 34.5) - [26, 18, 12]
    box = np.linalg.norm(np.maximum(q, 0), axis=-1) + np.minimum(q.max(-1), 0)
    V, T = mesh.nets(box)
    v0 = mesh.check(V, T)["volume_mm3"]
    W, F = dense.simplify(V, T, 1500)
    c = mesh.check(W, F)
    assert len(T) > 15000 and len(F) <= 1500 and c["manifold"] and c["watertight"] and c["volume_mm3"] == pytest.approx(v0, rel=0.01)
    assert cKDTree(V).query(W)[0].max() < 1.5
    # an open sheet keeps its outline
    x, y = np.meshgrid(np.arange(40.0), np.arange(30.0))
    S = np.c_[x.ravel(), y.ravel(), 0.3 * np.sin(x.ravel() / 4)]
    i = np.arange(1200).reshape(30, 40)
    a, b, c_, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    W, F = dense.simplify(S, np.r_[np.c_[a, b, c_], np.c_[a, c_, d]], 300)
    assert len(F) <= 300 and np.allclose(np.ptp(W[:, :2], axis=0), [39, 29], atol=0.05) and mesh.areas(W, F).sum() == pytest.approx(mesh.areas(S, np.r_[np.c_[a, b, c_], np.c_[a, c_, d]]).sum(), rel=0.01)


def test_walls_get_flat_and_things_on_them_stay():
    rng = np.random.default_rng(0)
    x, y = np.meshgrid(np.linspace(0, 4, 161), np.linspace(0, 2.5, 101))
    z = rng.normal(0, 0.006, x.shape)
    k = (np.abs(x - 2) < 0.25) & (np.abs(y - 1.2) < 0.2)
    z[k] += 0.15
    V = np.c_[x.ravel(), y.ravel(), z.ravel()]
    i = np.arange(x.size).reshape(x.shape)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    T = np.r_[np.c_[a, b, c], np.c_[a, c, d]]
    W, planes = dense.flatten(V, T, 0.03)
    far = ~k.ravel() & (np.abs(V[:, 0] - 2) > 0.35)
    assert len(planes) >= 1 and np.percentile(np.abs(W[far, 2]), 95) < 0.2 * np.percentile(np.abs(V[far, 2]), 95) and W[k.ravel(), 2].min() > 0.1


def test_the_finer_mesh_lies_on_the_room_and_keeps_small_things(room, done, made):
    i = made["info"]
    M = np.array(i["surface"]["map_to_file"])
    g = glb.read(made["files"]["model.glb"])
    Mg = np.array(i["glb"]["map_to_glb"])
    X = (g["V"] @ glb.ZUP_TO_YUP.T - Mg[:3, 3]) @ np.linalg.inv(Mg[:3, :3]).T  # back to the map
    R = fitted(done[1], room)[3](X)
    dist = distance(R)
    assert np.median(dist) < 0.02 and np.percentile(dist, 90) < 0.06
    cup = (np.abs(R - [1.6, 0.9, 0.7]) < [0.18, 0.09, 0.18]).all(1)  # a box of 20 x 25 x 20 cm on the table
    assert cup.sum() > 10 and len(i["flat_planes"]) >= 4
    assert i["real_size"]["box_m"][0] == pytest.approx(9.9, rel=0.15) and np.ptp(g["V"], axis=0).max() == pytest.approx(max(i["real_size"]["box_m"]), abs=0.01)  # GLB is in (estimated) metres
    s = np.linalg.norm(M[:3, 0])
    assert s == pytest.approx(i["surface"]["mm_per_model_unit"])
    assert i["print"]["status"] == "OK" and i["print"]["watertight"] and i["print"]["wall_mm_asked"] == pytest.approx(100 / (i["real_size"]["box_m"][0] * 1000) * 100, rel=0.05)


# ------------------------------------------------------------------ D
def test_the_texture_shows_the_pattern_sharply(done, packed, made):
    """The squares of 5 cm on the walls, from the session's own cameras: the textured mesh against the photos, and against the old way (one colour per vertex)."""
    from live.final_check import photo_fit

    i, g = made["info"], glb.read(made["files"]["model.glb"])
    im = Image.open(io.BytesIO(g["image"]))
    assert im.size == (2048, 2048) and g["doc"]["images"][0]["mimeType"] == "image/jpeg" and i["texture"]["seen_area"] > 0.9
    m = material.read(packed[0])
    r = photo_fit(g, made["cameras"], m["set"]["ids"], m["photos"], m["K"], range(3, 60, 8))
    plain = remake.build(m, {"quality": "draft", "texture": 0})
    o = glb.read(plain["files"]["model.glb"])
    c = o["doc"]["accessors"][o["doc"]["meshes"][0]["primitives"][0]["attributes"]["COLOR_0"]]
    assert o["image"] is None and c["normalized"] and c["type"] == "VEC4"
    M = np.array(plain["info"]["glb"]["map_to_glb"])
    V = ((o["V"] @ glb.ZUP_TO_YUP.T) - M[:3, 3]) @ np.linalg.inv(M[:3, :3]).T
    C = remake._vertex_colours(V, o["T"], m["set"], m, 0.05, mesh.Clock(0))
    old = []
    for j in range(3, 60, 8):
        T = clean.cv_poses(m["set"]["c2w"][j][None])[0]
        X = (V - T[:3, 3]) @ T[:3, :3]
        z, k = np.where(X[:, 2] > 1e-3, X[:, 2], np.nan), m["K"][j]
        tri, bary, _ = shot.raster(np.stack([k[0] * X[:, 0] / z + k[2], k[1] * X[:, 1] / z + k[3], z], 1), o["T"], 640, 480)
        e = (shot.shade(V, o["T"], tri, bary, None, colors=C, light=False).astype(float) - np.asarray(m["photos"][j], float))[tri >= 0]
        old.append(10 * np.log10(255 ** 2 / (e ** 2).mean()))
    print(r, np.median(old))
    assert r["covered_median"] > 0.9 and r["psnr_db_median"] > 17 and r["psnr_db_median"] > np.median(old) + 2


def test_seams_get_the_same_brightness(tmp_path):
    """Two photos of one wall, one of them darker: a step at the seam before, next to none after."""
    n = 41
    x, y = np.meshgrid(np.linspace(-2, 2, n), np.linspace(-0.8, 0.8, 17))
    V = np.c_[x.ravel(), y.ravel(), np.full(x.size, 3.0)]
    i = np.arange(x.size).reshape(x.shape)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    T = np.r_[np.c_[a, c, b], np.c_[a, d, c]]  # towards the cameras at z = 0
    c2w = np.stack([cv.cv_c2w_to_gl_c2w(np.array([[1.0, 0, 0, s], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])) for s in (-1.0, 1.0)])
    rng = np.random.default_rng(0)
    from scipy import ndimage

    soft = ndimage.gaussian_filter(rng.normal(0, 1, (120, 160)), 6)
    pic = [Image.fromarray(np.repeat((v + 80 * soft)[..., None], 3, 2).clip(0, 255).astype(np.uint8)) for v in (150, 115)]
    s = {"ids": np.arange(2), "z": np.full((2, 60, 80), 3.0, np.float32), "cam": np.array([[50.0, 50, 39.5, 29.5]] * 2), "c2w": c2w}
    KK = np.array([[100.0, 100, 80, 60]] * 2)
    r, q = (texture.bake(V, T, s, pic, KK, 1024, 0.05, mesh.Clock(0), level=lv) for lv in (True, False))
    assert r["info"]["patches"] == 2 and r["info"]["seam_step_before"] > 20 and r["info"]["seam_step_after"] < 4 and q["info"]["seam_step_after"] is None
    assert np.ptp(r["colors"][:, 0].reshape(x.shape)[8, 15:26]) < np.ptp(q["colors"][:, 0].reshape(x.shape)[8, 15:26]) + 5


def test_nothing_of_the_photo_outside_the_mesh_is_in_the_atlas():
    """Red outside the piece of wall that has a mesh: none of it in the texture."""
    V = np.array([[-0.5, -0.5, 3], [0.5, -0.5, 3], [0.5, 0.5, 3.0]])
    pic = np.zeros((120, 160, 3), np.uint8)
    pic[:, :, 0] = 255
    yy, xx = np.mgrid[0:120, 0:160]
    u, v = (xx + 0.5 - 80) / 100 * 3, (yy + 0.5 - 60) / 100 * 3
    k = (u > -0.62) & (v < 0.62) & (u > v - 0.17)
    pic[k] = (20, 200, 20)
    s = {"ids": np.arange(1), "z": np.full((1, 60, 80), 3.0, np.float32), "cam": np.array([[50.0, 50, 39.5, 29.5]]), "c2w": cv.cv_c2w_to_gl_c2w(np.eye(4))[None]}
    r = texture.bake(V, np.array([[0, 2, 1]]), s, [Image.fromarray(pic)], np.array([[100.0, 100, 80, 60]]), 1024, 0.05, mesh.Clock(0))
    assert r["info"]["seen_area"] == 1 and r["image"][..., 1].max() > 190 and r["image"][..., 0].max() < 150


def test_glb_is_what_the_standard_asks_for(made):
    b = made["files"]["model.glb"]
    g = glb.read(b)
    doc = g["doc"]
    assert len(b) % 4 == 0 and doc["asset"]["version"] == "2.0" and doc["extensionsUsed"] == ["KHR_materials_unlit"]
    p = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    V = g["V"] @ glb.ZUP_TO_YUP.T
    assert np.allclose(p["min"], V.min(0)) and np.allclose(p["max"], V.max(0)) and g["T"].max() == len(V) - 1 and (g["uv"] >= 0).all() and (g["uv"] <= 1).all()
    assert all(v["byteOffset"] % 4 == 0 for v in doc["bufferViews"]) and doc["bufferViews"][-1]["byteOffset"] + doc["bufferViews"][-1]["byteLength"] <= doc["buffers"][0]["byteLength"]
    assert V[:, 1].min() == pytest.approx(0, abs=1e-5)  # stands on the ground, y up


# ------------------------------------------------------------------ making it again
def test_the_same_material_and_options_give_the_same_bytes(packed, made, tmp_path):
    (tmp_path / "m.pwm").write_bytes(packed[0])
    assert remake.main([str(tmp_path / "m.pwm"), "--out", str(tmp_path / "o"), "--quality", "draft", "--texture", "2048", "--print"]) == 0
    assert {p.name: p.read_bytes() for p in (tmp_path / "o").iterdir()} == made["files"]
    r = remake.build(material.read(packed[0]), {"quality": "draft", "texture": 1024, "metres_per_unit": 2.0, "clean": "strong", "flat": False, "poses": "live"})
    assert r["info"]["real_size"]["from"] == "given" and r["info"]["flat_planes"] == [] and r["files"]["model.glb"] != made["files"]["model.glb"]
    (tmp_path / "x").write_bytes(b"no")
    assert remake.main([str(tmp_path / "x"), "--out", str(tmp_path / "p")]) == 1
    z = zipfile.ZipFile(io.BytesIO(made["files"]["model_obj.zip"]))
    obj = z.read("model.obj").decode().splitlines()
    assert z.testzip() is None and "map_Kd model_texture.jpg" in z.read("model.mtl").decode() and sum(ln.startswith("f ") for ln in obj) == made["info"]["surface"]["triangles"]


@pytest.mark.parametrize("o,field", [({"quality": "best"}, "quality"), ({"quality": ["fine"]}, "quality"), ({"texture": 100}, "texture"), ({"texture": False}, "texture"), ({"flat": 1}, "flat"), ({"wall_cm": 0}, "wall_cm"), ({"size_mm": "x"}, "size_mm"),
                                     ({"ceiling": "remove"}, "ceiling"), ({"cut_height_m": 2.0}, "cut_height_m"), ({"regions": [1]}, "regions"), ({"nonsense": 1}, "options"), ([], "options"), ({"metres_per_unit": float("nan")}, "metres_per_unit")])
def test_options_are_refused_not_ignored(o, field):
    with pytest.raises(remake.OptionsError) as e:
        remake.options(o)
    assert e.value.field == field


# ------------------------------------------------------------------ server
def test_a_session_with_everything_and_the_mesh_made_again(synth, tmp_path):
    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options={"compare": True, "final": True, "material": True, "mesh": "print", "mesh_mm": 90, "mesh_options": {"quality": "draft", "texture": 1024}})
        seen = set()
        t = asyncio.create_task(ph.run(session_frames(synth["session"])))
        while not t.done():
            if srv.session is not None:
                s = srv.session.status(0.0)
                seen.add((s["after"], s["after_step"]))
                if s["after"] == "mesh":
                    assert (await http_get("127.0.0.1", port, "/api/remake", "k", "POST", body=b"x" * 100))[0] == 409  # while a session runs
            await asyncio.sleep(0.05)
        rep = await t
        files = await fetch_result("127.0.0.1", port, "k", rep["final"]["result"])
        await idle(srv)
        left = [p for p in Path(srv.cfg.out).rglob("*") if p.suffix in (".pwm", ".jpg", ".npz") and "_work" in p.parts]
        again = await ask_remake("127.0.0.1", port, "k", files["material.pwm"], {"quality": "draft", "texture": 1024, "print": True, "size_mm": 90})
        other = await ask_remake("127.0.0.1", port, "k", files["material.pwm"], {"quality": "draft", "texture": 0, "clean": "strong"})
        bad = [await ask_remake("127.0.0.1", port, "k", files["material.pwm"], {"ceiling": "remove"}), await ask_remake("127.0.0.1", port, "k", b"z" * 500, {}), await ask_remake("127.0.0.1", port, "wrong", b"z" * 500, {})]
        srv.cfg.max_material_bytes = 1000
        bad.append(await ask_remake("127.0.0.1", port, "k", files["material.pwm"], {}) if False else ({"status": (await http_get("127.0.0.1", port, "/api/remake", "k", "POST", body=b"z" * 70_000))[0]}, {}))
        await asyncio.sleep(0.1)
        return ph.welcome, rep["final"], files, seen, left, again, other, bad, list((Path(srv.cfg.out) / "_remake").glob("*")), json.loads((await http_get("127.0.0.1", port, "/api/server", "k"))[2])

    w, f, files, seen, left, again, other, bad, disk, about = with_server(synth, tmp_path, go, settings=PV, accuracy=True)
    assert f["final"]["status"] == "OK" and f["final"]["used"] in ("final", "live") and f["final"]["calls"]["tries"][0]["status"].startswith("taken over") and f["material"]["status"] == "OK"
    assert set(files) == {"numbers.json", "map.ply", "map_shown.ply", "map_final.ply", "material.pwm", "mesh.json", "model.glb", "model_obj.zip"} | ({"model_print.stl", "model_print_obj.zip"} if f["mesh"]["print"]["status"] == "OK" else set())
    assert f["mesh"]["status"] == "OK" and f["mesh"]["size_mm"] == 90 and w["options"]["mesh_options"] == {"quality": "draft", "texture": 1024} and w["v"] == "0.4"
    assert {"accuracy", "final", "mesh"} <= {a for a, _ in seen} and ("final", "settle") in seen and left == [] and disk == []
    assert b"MADE-UP" in files["map_final.ply"][:600] and "MADE-UP" in json.loads(files["mesh.json"])["stand_in"]
    assert again[0]["state"] == "done" and all(again[1][n] == files[n] for n in again[1]) and "model.glb" in again[1]  # the same files without the model
    assert other[0]["state"] == "done" and other[1]["model.glb"] != files["model.glb"]
    assert (bad[0][0]["status"], bad[0][0]["field"]) == (400, "ceiling") and bad[1][0]["state"] == "failed" and "not a material" in bad[1][0]["why"] and bad[2][0]["status"] == 401 and bad[3][0]["status"] == 413
    assert about["v"] == "0.4" and about["choices"]["final"] == [False, True] and about["limits"]["material_bytes"] == 1000 and about["remake"] is None
    _not_uploaded(files, tmp_path)


def _not_uploaded(files, tmp_path):
    """Both upload checks (their own processes: live does not import tools) leave the material and the meshes out, by name and by content."""
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[2]
    run = lambda *a: subprocess.run([sys.executable, "-m", *a], cwd=repo, capture_output=True, text=True)  # noqa: E731
    pub = tmp_path / "public" / "session_01"
    for name in ("material.pwm", "model.glb", "map_points.npz", "run.json", "latency.json"):
        pub.mkdir(parents=True, exist_ok=True)
        (pub / name).write_bytes(files["material.pwm" if name != "model.glb" else name])
        r = run("tools.open_data.serve_upload", "--folder", str(tmp_path / "public"), "--tag", "serve-t", "--dry")
        assert r.returncode == 3 and "refused" in r.stdout, name
        (pub / name).unlink()
    rep = tmp_path / "run" / "reports" / "x"
    rep.mkdir(parents=True)
    for n in ("material.pwm", "model.glb", "model_obj.zip", "map_final.ply", "a.json"):
        (rep / n).write_bytes(b"1")
    assert run("tools.open_data.hf_upload", "--run", str(tmp_path / "run"), "--repo", "a/b", "--tag", "t", "--staging", str(tmp_path / "stage"), "--dry").returncode == 0
    assert {p.name for p in (tmp_path / "stage").rglob("*") if p.is_file()} == {"a.json", "upload_manifest.json"}


def test_the_gpu_check_runs_through(synth, tmp_path):
    from live import final_check

    assert final_check.main(["--session", str(synth["session"]), "--method", "SYN-PTS", "--runner", "inproc", "--device", "cpu", "--truth", str(synth["truth"]), "--out", str(tmp_path / "o"), "--calls", "12,60", "--quality", "draft", "--texture", "1024"]) == 0
    r = json.loads((tmp_path / "o" / "final_check.json").read_text())
    assert r["status"] == "OK" and [x["per_call"] for x in r["final"]] == [12, 60] and r["final"][0]["calls"]["calls"] > 1 and r["final"][1]["info"]["steady"] is True  # asked twice although one call took all
    assert all(k in r["final"][0] for k in ("poses", "walls", "gpu")) and r["mesh"]["final"]["photo"]["psnr_db_median"] > 12
    left = {p.name for p in (tmp_path / "o").rglob("*") if p.is_file()}
    assert "final_top.png" in left and not any(n.endswith((".pwm", ".glb", ".jpg", ".npz", ".ply")) for n in left)


def test_digest_and_old_ways_are_as_before(synth, tmp_path):
    async def go(srv, port):
        out = {}
        for name, opt in (("plain", {"result": True}), ("old", {"mesh": "surface"}), ("final", {"final": True})):
            ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options=opt)
            if name == "old":
                real = ph.hello
                ph.hello = lambda *x, **k: {**real(*x, **k), "v": "0.3"}
            rep = await ph.run(session_frames(synth["session"], 24))
            out[name] = rep["final"], await fetch_result("127.0.0.1", port, "k", rep["final"]["result"])
            await idle(srv)
        for o, field in (({"mesh_options": {}}, "mesh_options"), ({"mesh": "print", "mesh_options": {"print": True}}, "mesh_options"), ({"mesh": "print", "mesh_options": {"quality": "x"}}, "mesh_options.quality"), ({"final": True, "result": False}, "final"), ({"final": 1}, "final")):
            m = await refused(port, hello(options=o))
            assert (m["code"], m["field"]) == ("bad_options", field)
        return out

    r = with_server(synth, tmp_path, go, settings=PV)
    assert len({r[k][0]["digest"] for k in r}) == 1 and len({r[k][1]["map.ply"] for k in r}) == 1
    assert set(r["old"][1]) >= {"model.obj", "model_texture.png", "model.stl"} and json.loads(r["old"][1]["mesh.json"])["schema"] == "live-mesh/0.1" and "final" not in r["old"][0]
    assert set(r["final"][1]) == {"numbers.json", "map.ply", "map_shown.ply", "map_final.ply"} and "mesh" not in r["final"][0] and "material" not in r["final"][0]

    async def without(srv, port):
        return await refused(port, hello(options={"final": True})), (await http_get("127.0.0.1", port, "/api/remake", "k", "POST", body=b"x" * 100))[0]

    m, c = with_server(synth, tmp_path / "b", without, settings=PV, fine=False)
    assert m["field"] == "final" and m["allowed"] == [False] and c == 405


@pytest.mark.parametrize("how", ["time", "cancel"])
def test_a_calculation_that_does_not_end(synth, tmp_path, monkeypatch, how):
    """The process for the mesh hangs: ended at the limit, or by the client; the rest arrives and nothing stays on the disk."""
    import live.net.server as S

    fake = tmp_path / "py"
    fake.write_text("#!/bin/sh\nexec sleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setattr(S.sys, "executable", str(fake))

    async def go(srv, port):
        ph = FakePhone("127.0.0.1", port, token="k", source="video", pace="max", options={"final": True, "material": True, "mesh": "surface"})
        t = asyncio.create_task(ph.run(session_frames(synth["session"], 24)))
        if how == "cancel":
            while srv.session is None or srv.session.after != "mesh":
                await asyncio.sleep(0.02)
            await ph.ws.send(P.dumps({"type": "cancel"}))
        rep = await t
        await idle(srv)
        return rep["final"], list((Path(srv.cfg.out) / "_work").rglob("*.pwm"))

    f, left = with_server(synth, tmp_path / "s", go, settings=PV, remake_timeout_s=3.0)
    assert f["mesh"]["status"] == "FAILED" and left == []
    if how == "time":
        assert f["mesh"]["why"] == "longer than 3 s" and f["material"]["status"] == "OK" and {x["name"] for x in f["result"]["files"]} == {"numbers.json", "map.ply", "map_shown.ply", "material.pwm"}
    else:
        assert f["stopped_by"] == "cancel" and "result" not in f
