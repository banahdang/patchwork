"""L-008: speed switches of the MapAnything wrapper. With torch only (skipped in the CPU workspace without it), and the parts
that need upstream's own functions only where ``mapanything`` is importable; the network itself is a stand-in everywhere."""

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from recon.eval.methods import accel


def test_switch_names():
    assert accel.parse("") == () == accel.parse(None)
    assert accel.parse("fast") == ("prep", "mask_gpu", "direct") and accel.canonical("compile+fast") == "prep+mask_gpu+direct+compile"
    assert accel.canonical(accel.canonical("safe+fp16")) == "prep+mask_threads+fp16"
    for bad in ("turbo", "fast+mask_threads", "prep,direct"):
        with pytest.raises(ValueError):
            accel.parse(bad)


def test_default_is_off(monkeypatch):
    monkeypatch.delenv("PW_MA_ACCEL", raising=False)
    monkeypatch.delenv("PW_INFER_SPLIT", raising=False)
    assert accel.from_env() == () and not accel.split_wanted()


def test_frame_cache_same_arrays_and_ids(tmp_path):
    from recon.eval.methods.base import resize_to_patch_grid

    rng = np.random.default_rng(0)
    real, stage = tmp_path / "rgb", tmp_path / "stage"
    real.mkdir(), stage.mkdir()
    for i in range(4):
        Image.fromarray(rng.integers(0, 255, (90, 160, 3), dtype=np.uint8)).save(real / f"{i:06d}.jpg")
        (stage / f"{i + 10:06d}.jpg").symlink_to(real / f"{i:06d}.jpg")  # another name for the same picture
    c = accel.FrameCache(limit=3)
    calls = []

    def view(p):
        calls.append(p.frame_id)
        return {"img": p.array.copy()}

    files = sorted(real.glob("*.jpg"))
    a, va = c.get(files[:3], 140, 14, view)
    va[0]["img"] = "moved to the device"  # what infer() does with the dict it gets
    b, vb = c.get([stage / "000011.jpg", stage / "000012.jpg", files[3]], 140, 14, view)
    assert (c.hits, c.misses) == (2, 4) and len(calls) == 4 and len(c.d) == 3
    assert [p.frame_id for p in b] == [11, 12, 3]
    for p, f in zip(b, (files[1], files[2], files[3])):
        q = resize_to_patch_grid(f, 140, 14)
        assert (p.array == q.array).all() and (p.sx, p.sy, p.full_size) == (q.sx, q.sy, q.full_size)
    assert isinstance(vb[0]["img"], np.ndarray)
    files[3].unlink()
    Image.fromarray(rng.integers(0, 255, (90, 160, 3), dtype=np.uint8)).save(files[3], quality=50)
    assert not (c.get([files[3]], 140, 14, view)[0][0].array == b[2].array).all()  # a rewritten file is read again


# ------------------------------------------------------------------ with torch
def scene(n=4, h=70, w=112, seed=0):
    rng = np.random.default_rng(seed)
    u, v = np.meshgrid(np.arange(w), np.arange(h))
    pts, zs, valid = [], [], []
    for i in range(n):
        z = (3 + np.sin(u / 20 + i) + np.cos(v / 15) + 0.002 * rng.normal(size=(h, w)) + 2.0 * (u > 50 + 3 * i)).astype(np.float32)
        pts.append(np.stack([(u - w / 2) / 100 * z, (v - h / 2) / 100 * z, z], -1).astype(np.float32))
        zs.append(z)
        valid.append(rng.random((h, w)) > 0.02)
    valid[-1][:] = False  # a frame without any valid point
    return np.stack(pts), np.stack(zs), np.stack(valid)


def upstream():
    pytest.importorskip("torch")
    return pytest.importorskip("mapanything.utils.inference")


def test_edge_mask_torch_finds_the_step():
    torch = pytest.importorskip("torch")
    h, w = 70, 112
    u, v = np.meshgrid(np.arange(w), np.arange(h))
    z = np.where(u > 50, 5.0, 3.0).astype(np.float32)
    p = np.stack([(u - w / 2) / 100 * z, (v - h / 2) / 100 * z, z], -1).astype(np.float32)
    m = np.ones((2, h, w), bool)
    m[1] = False  # a frame without any valid point
    e = accel.edge_masks_torch(torch, *(torch.from_numpy(np.stack([a, a])) for a in (p, z)), torch.from_numpy(m)).numpy()
    cut = ~e[0]
    assert cut[:, 50:52].all() and not cut[:, :49].any() and not cut[:, 53:].any() and not e[1].any()


def test_edge_masks_equal_upstream():
    upstream()
    import torch
    from mapanything.utils.geometry import depth_edge, normals_edge, points_to_normals

    p, z, m = scene(n=6, h=140, w=238)
    want = []
    for a, b, c in zip(p, z, m):
        if not c.any():
            want.append(c)
            continue
        n, nm = points_to_normals(a, mask=c)
        want.append(c & ~(depth_edge(b, rtol=0.03, mask=c) & normals_edge(n, tol=5.0, mask=nm)))
    want = np.stack(want)
    assert (np.stack(accel.edge_masks_threads(list(p), list(z), list(m))) == want).all()
    got = accel.edge_masks_torch(torch, *map(torch.from_numpy, (p, z, m))).numpy()
    assert (got != want).mean() < 1e-3  # last-digit rounding at the thresholds only (measured 0.04 %)


class FakeMA:
    """``MapAnything.infer`` with upstream's own input handling and post-processing around a made-up forward pass."""

    def __new__(cls, torch, inf):
        class Net(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.dense_head = torch.nn.Conv2d(3, 1, 3, padding=1)
                torch.nn.init.constant_(self.dense_head.weight, 0.05)
                torch.nn.init.constant_(self.dense_head.bias, 2.0)
                self.asked, self.fail_compiled = [], False

            def forward(self, views):
                if self.fail_compiled and self.dense_head._compiled_call_impl is not None:
                    raise RuntimeError("cannot run this program")
                x = torch.cat([v["img"] for v in views])
                z = self.dense_head(x).permute(0, 2, 3, 1)
                out = []
                for i in range(len(x)):
                    h, w = z.shape[1:3]
                    u, v = torch.meshgrid(torch.arange(w) + 0.5, torch.arange(h) + 0.5, indexing="xy")
                    ray = torch.stack([(u - w / 2) / 100, (v - h / 2) / 100, torch.ones_like(u)], -1)[None]
                    cam = ray * z[i: i + 1] * (1 + 0.8 * (u > w / 2)[None, ..., None])
                    ln = ray.norm(dim=-1, keepdim=True)
                    t = torch.tensor([[0.1 * i, 0.0, 0.0]])
                    out.append({"pts3d": cam + t, "pts3d_cam": cam, "ray_directions": ray / ln, "depth_along_ray": cam.norm(dim=-1, keepdim=True),
                                "cam_trans": t, "cam_quats": torch.tensor([[0.0, 0, 0, 1]]), "metric_scaling_factor": torch.ones(1, 1),
                                "non_ambiguous_mask": z[i: i + 1, ..., 0] > 1.8, "conf": torch.ones(1, h, w)})
                return out

            @torch.no_grad()
            def infer(self, views, memory_efficient_inference, use_amp, amp_dtype, apply_mask, mask_edges, apply_confidence_mask, confidence_percentile):
                self.asked.append((memory_efficient_inference, use_amp, amp_dtype))
                views = inf.preprocess_input_views_for_inference(inf.validate_input_views_for_inference(views))
                return inf.postprocess_model_outputs_for_inference(self.forward(views), views, apply_mask=apply_mask, mask_edges=mask_edges)

        return Net()


@pytest.fixture
def wrapper(tmp_path, monkeypatch):
    inf = upstream()
    pytest.importorskip("mapanything.utils.image")
    import torch

    from recon.eval.methods.mapanything import MapAnythingMethod

    m = MapAnythingMethod()
    m.torch, m.device, m.model = torch, "cpu", FakeMA(torch, inf)
    rng = np.random.default_rng(1)
    for i in range(5):
        a = Image.fromarray(rng.integers(0, 255, (9, 16, 3), dtype=np.uint8)).resize((320, 180), Image.BICUBIC)
        a.save(tmp_path / f"{i:06d}.jpg")
    for k, v in {"PW_WRAPPER_OUTPUT": "frame_points", "PW_FRAME_POINTS_MAX": "4000", "PW_INPUT_LONG_SIDE": "224", "PW_FRAME_GRID_MAX": "200"}.items():
        monkeypatch.setenv(k, v)

    monkeypatch.setattr(accel, "NEEDS_GPU", ())  # the GPU switches also run on the CPU: enough to test what they do

    def run(switches=None, split=False):
        monkeypatch.delenv("PW_MA_ACCEL", raising=False)
        if switches is not None:
            monkeypatch.setenv("PW_MA_ACCEL", switches)
        monkeypatch.setenv("PW_INFER_SPLIT", "1" if split else "0")
        return m.run(Path(tmp_path))

    return m, run


def same(a, b) -> bool:
    return (a.c2w == b.c2w).all() and a.intrinsics == b.intrinsics and all((a.frame_points[k] == b.frame_points[k]).all() for k in a.frame_points)


def test_wrapper_switches(wrapper):
    m, run = wrapper
    base = run()
    assert "accel" not in base.extra and "infer_split_s" not in base.extra and m.model.asked[-1] == (True, True, "bf16")
    assert len(base.frame_points["points"]) > 1000
    for s in ("prep", "mask_threads", "safe", "safe"):  # the second time from the cache
        assert same(base, run(s)), s
    assert m.cache.hits == 10
    assert same(base, run("direct+prep")) and m.model.asked[-1] == (False, True, "bf16")
    run("fp16")
    assert m.model.asked[-1] == (True, True, "fp16")
    o = run("fast", split=True)
    assert set(o.extra["infer_split_s"]) == {"forward", "mask"} and o.extra["accel"]["on"] == ["prep", "mask_gpu", "direct"]
    assert np.allclose(o.c2w, base.c2w) and abs(len(o.frame_points["points"]) / len(base.frame_points["points"]) - 1) < 0.01
    assert "forward" not in vars(m.model) and same(base, run(split=True)) and same(base, run())
    json.dumps(o.extra)


def test_channels_last_and_compile_go_on_and_off(wrapper, monkeypatch):
    m, run = wrapper
    torch, head = m.torch, m.model.dense_head
    base = run()
    head.weight.data = head.weight.data.clone()
    a = run("channels_last")
    assert head.weight.is_contiguous(memory_format=torch.channels_last) and np.allclose(a.c2w, base.c2w)
    monkeypatch.setattr(torch.nn.Module, "compile", lambda self, **k: setattr(self, "_compiled_call_impl", self._call_impl))
    run("compile")
    assert head._compiled_call_impl is not None and m.switches.state == ("compile",)
    assert same(base, run()) and head._compiled_call_impl is None
    m.model.fail_compiled = True
    o = run("compile")  # falls back instead of losing the window
    assert same(base, o) and "cannot run this program" in o.extra["accel"]["dropped"]["compile"] and m.switches.state == ()
    n = len(m.model.asked)
    assert run("compile").extra["accel"]["dropped"]["compile"] and len(m.model.asked) == n + 1  # not tried again
    m.model.fail_compiled = False
    m.reset_accel()  # a new run (warm-up) does try it again
    assert run("compile").extra["accel"]["on"] == ["compile"]


@pytest.mark.parametrize("switch", ["prep", "mask_threads", "mask_gpu", "direct", "fp16", "channels_last", "compile"])
@pytest.mark.parametrize("error", ["RuntimeError", "OutOfMemoryError"])
def test_every_switch_falls_back_to_the_plain_path(wrapper, monkeypatch, capsys, switch, error):
    """The window with the failure gives the plain result, the switch stays off and the reason is in the result and in the log."""
    m, run = wrapper
    torch, net = m.torch, m.model
    base = run()

    def boom(*a, **k):
        raise {"RuntimeError": RuntimeError, "OutOfMemoryError": torch.OutOfMemoryError}[error](f"made up for {switch}")

    monkeypatch.setattr(torch.nn.Module, "compile", boom if switch == "compile" else lambda self, **k: None)
    real_infer = net.infer
    if switch == "prep":
        monkeypatch.setattr(accel.FrameCache, "get", boom)
    elif switch in ("mask_threads", "mask_gpu"):
        monkeypatch.setattr(accel, "edge_masks_torch" if switch == "mask_gpu" else "edge_masks_threads", boom)
    elif switch == "channels_last":
        real_to = type(net.dense_head).to
        monkeypatch.setattr(type(net.dense_head), "to", lambda self, *a, **k: boom() if k.get("memory_format") is torch.channels_last else real_to(self, *a, **k))
    elif switch != "compile":
        monkeypatch.setattr(net, "infer", lambda views, **k: boom() if (not k["memory_efficient_inference"] if switch == "direct" else k["amp_dtype"] == "fp16") else real_infer(views, **k))
    o = run(switch, split=True)
    assert same(base, o)
    a = o.extra["accel"]
    assert a["asked"] == [switch] and a["on"] == [] and f"{error}: made up for {switch}" in a["dropped"][switch]
    assert f"[accel] {switch} is OFF" in capsys.readouterr().err
    o = run(switch)
    assert same(base, o) and o.extra["accel"]["dropped"] and "OFF" not in capsys.readouterr().err  # not tried a second time
    assert same(base, run())  # nothing of the switch is left behind
    json.dumps(o.extra)


def test_only_the_failing_one_of_fast_goes(wrapper, monkeypatch):
    m, run = wrapper
    base = run()
    monkeypatch.setattr(accel, "edge_masks_torch", lambda *a: (_ for _ in ()).throw(RuntimeError("no such kernel")))
    o = run("fast")
    assert same(base, o) and o.extra["accel"]["on"] == ["prep", "direct"] and list(o.extra["accel"]["dropped"]) == ["mask_gpu"]


def test_an_error_of_the_plain_path_is_not_blamed_on_the_switches(wrapper, monkeypatch, tmp_path):
    m, run = wrapper
    run()
    real = m.model.infer

    def broken(*a, **k):
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(m.model, "infer", broken)
    with pytest.raises(RuntimeError, match="out of memory"):
        run("fast+fp16")
    assert m.switches.dropped == {}
    monkeypatch.setattr(m.model, "infer", real)
    (tmp_path / "000004.jpg").write_bytes(b"not a picture")
    with pytest.raises(Exception):
        run("fast")
    assert m.switches.dropped == {}


def test_without_a_gpu_the_default_is_the_plain_result(wrapper, monkeypatch):
    m, run = wrapper
    monkeypatch.setattr(accel, "NEEDS_GPU", ("mask_gpu", "direct", "fp16", "channels_last", "compile"))
    base, o = run(), run("fast")
    assert same(base, o) and m.model.asked[-1] == (True, True, "bf16")
    if not m.torch.cuda.is_available():
        assert o.extra["accel"]["on"] == ["prep"] and o.extra["accel"]["dropped"] == {"mask_gpu": "no GPU", "direct": "no GPU"}
