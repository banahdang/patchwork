"""Speed switches of the MapAnything wrapper (L-008). Off by default: without ``PW_MA_ACCEL`` the wrapper runs as before.

``PW_MA_ACCEL`` = switches joined with ``+`` (read on every call, so one loaded model can be compared with itself):

=============  ==============================================================================================  =================
switch         what it does                                                                                    result
=============  ==============================================================================================  =================
prep           decoded + resized + normalised input frames are kept (a window repeats N - S of its frames);    same numbers
               the new ones are decoded in parallel threads
mask_threads   upstream's own edge mask (numpy, one frame after the other on the CPU) in parallel threads      same numbers
mask_gpu       the same edge rule in torch on the model's device                                               < 1 % of pixels
direct         dense head without upstream's "memory efficient" path (three cache flushes per call)            same maths
fp16           autocast fp16 instead of bf16                                                                   slightly other
channels_last  channels_last weights for the convolutions of the dense head                                    slightly other
compile        torch.compile of encoder, multi-view transformer and dense head; the first call of every        slightly other
               number of frames is slow (warm it up before the stream)
=============  ==============================================================================================  =================

``fast`` = prep + mask_gpu + direct, ``safe`` = prep + mask_threads. Autocast itself is already on upstream (bf16).

Where the time of the ``infer`` stage goes is measured for every call that asks for it (``PW_INFER_SPLIT=1``): ``forward`` = the
network, ``mask`` = the edge mask when it is computed here, ``rest`` = everything else inside ``infer`` (upload of the images,
upstream post-processing, which holds upstream's CPU edge mask unless one of the mask switches is on).
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from recon.eval.methods.base import Prepped, resize_to_patch_grid

SWITCHES = ("prep", "mask_threads", "mask_gpu", "direct", "fp16", "channels_last", "compile")
GROUPS = {"fast": ("prep", "mask_gpu", "direct"), "safe": ("prep", "mask_threads")}
EDGE_NORMAL_DEG, EDGE_DEPTH_RTOL = 5.0, 0.03  # upstream defaults of infer(), which the wrapper uses
CACHE_FRAMES = 64


def parse(text: str | None) -> tuple:
    """"fast+compile" -> the switches in a fixed order. ValueError for unknown or contradicting ones."""
    on = set()
    for p in (text or "").strip().split("+"):
        if not p:
            continue
        if p not in GROUPS and p not in SWITCHES:
            raise ValueError(f"unknown speed switch {p!r}; known: {', '.join((*SWITCHES, *GROUPS))}")
        on |= set(GROUPS.get(p, (p,)))
    if {"mask_threads", "mask_gpu"} <= on:
        raise ValueError("mask_threads and mask_gpu exclude each other")
    return tuple(s for s in SWITCHES if s in on)


def canonical(text: str | None) -> str:
    return "+".join(parse(text))


def from_env() -> tuple:
    return parse(os.environ.get("PW_MA_ACCEL"))


def split_wanted() -> bool:
    return os.environ.get("PW_INFER_SPLIT", "").strip() == "1"


def n_threads() -> int:
    try:
        n = len(os.sched_getaffinity(0))
    except AttributeError:
        n = os.cpu_count() or 1
    return max(1, min(16, n))


_POOL: list = []


def pool() -> ThreadPoolExecutor:
    if not _POOL:
        _POOL.append(ThreadPoolExecutor(n_threads(), thread_name_prefix="accel"))
    return _POOL[0]


# ---------------------------------------------------------------------------------------------- input frames
class FrameCache:
    """Prepared input frames by file (real path, size, modification time) and input size. The last ``CACHE_FRAMES`` are kept."""

    def __init__(self, limit: int = CACHE_FRAMES):
        self.limit, self.d = limit, OrderedDict()
        self.hits = self.misses = 0

    def get(self, files: list, long_side: int, patch: int, make_view) -> tuple:
        """-> (Prepped list, view list), as ``resize_to_patch_grid`` and ``make_view(prepped)`` give them, frame by frame."""
        keys = []
        for f in files:
            r = Path(f).resolve()
            st = r.stat()
            keys.append((str(r), st.st_size, st.st_mtime_ns, long_side, patch))
        new = [i for i, k in enumerate(keys) if k not in self.d]
        self.hits, self.misses = self.hits + len(files) - len(new), self.misses + len(new)

        def one(i):
            p = resize_to_patch_grid(files[i], long_side, patch)
            return p, make_view(p)

        got = dict(zip(new, pool().map(one, new)))
        preps, views = [], []
        for i, k in enumerate(keys):
            p, v = got[i] if i in got else self.d.pop(k)
            self.d[k] = (p, v)
            preps.append(Prepped(int(Path(files[i]).stem), p.array, p.sx, p.sy, p.crop_x0, p.crop_y0, p.full_size))
            views.append(dict(v))  # infer() writes the device copies into this dict: never into the kept one
        while len(self.d) > max(self.limit, len(files)):
            self.d.popitem(last=False)
        return preps, views


# ---------------------------------------------------------------------------------------------- edge mask
def edge_masks_threads(pts: list, depth: list, valid: list) -> list:
    """Upstream's rule with upstream's functions, one thread per frame: the arrays are those of ``infer(mask_edges=True)``."""
    import warnings

    from mapanything.utils.geometry import depth_edge, normals_edge, points_to_normals

    def one(a):
        p, z, m = a
        if not m.any():
            return m
        n, nm = points_to_normals(p, mask=m)
        return m & ~(depth_edge(z, rtol=EDGE_DEPTH_RTOL, mask=m) & normals_edge(n, tol=EDGE_NORMAL_DEG, mask=nm))

    with warnings.catch_warnings():  # upstream silences them per call, which threads undo for each other
        warnings.simplefilter("ignore", RuntimeWarning)
        return list(pool().map(one, zip(pts, depth, valid)))


def edge_masks_torch(torch, pts, depth, valid):
    """The same rule for all frames at once: ``pts`` (N,H,W,3), ``depth`` (N,H,W), ``valid`` (N,H,W) bool -> (N,H,W) bool.

    As upstream: normal = mean of the four neighbour triangles whose corners are valid; edge = depth range in the 3 x 3
    neighbourhood > 3 % of the depth AND a normal more than 5 degrees off within two pixels. In upstream a cosine that float32
    rounds to more than 1 gives NaN and takes the pixel out of the second test, about every third pixel. So the rounding matters:
    every sum is written out in numpy's order, single operations that IEEE 754 fixes (no ``norm`` / ``cross`` / ``sum`` kernels, whose
    order differs). Only ``acos`` may still differ in its last digit. Upstream's validity window is the transpose of its normal window
    (``sliding_window_2d(mask, axis=(-3, -2))`` on a 2-D array); that is kept too, because the point is to give the same mask."""
    F = torch.nn.functional
    pts, depth = pts.float(), depth.float()
    N, H, W = valid.shape
    P = pts.new_zeros((3, N, H + 2, W + 2))
    P[:, :, 1:-1, 1:-1] = pts.permute(3, 0, 1, 2)
    M = torch.zeros((N, H + 2, W + 2), dtype=torch.bool, device=valid.device)
    M[:, 1:-1, 1:-1] = valid
    c = P[:, :, 1:-1, 1:-1]
    side = [(P[:, :, :-2, 1:-1] - c, M[:, :-2, 1:-1]), (P[:, :, 1:-1, :-2] - c, M[:, 1:-1, :-2]),
            (P[:, :, 2:, 1:-1] - c, M[:, 2:, 1:-1]), (P[:, :, 1:-1, 2:] - c, M[:, 1:-1, 2:])]  # up, left, down, right

    def dot(a, b):
        x, y, z = a[0] * b[0], a[1] * b[1], a[2] * b[2]
        return (x + y) + z

    def unit(a):
        return a / (torch.sqrt(dot(a, a)) + 1e-12)

    normal, nmask = None, torch.zeros_like(valid)
    for i in range(4):
        (a, ma), (b, mb) = side[i], side[(i + 1) % 4]
        ab, ba = [a[1] * b[2], a[2] * b[0], a[0] * b[1]], [a[2] * b[1], a[0] * b[2], a[1] * b[0]]
        ok = ma & mb & valid
        n = unit(torch.stack([u - v for u, v in zip(ab, ba)])) * ok
        normal = n if normal is None else normal + n
        nmask = nmask | ok
    normal = unit(normal)
    normal = unit(torch.where(nmask, normal, torch.zeros_like(normal)))
    nb = F.pad(normal, (1, 1, 1, 1), mode="replicate")
    mb = F.pad(nmask[:, None].float(), (1, 1, 1, 1), mode="replicate")[:, 0] > 0.5
    worst = torch.zeros_like(depth)
    for dy in range(3):
        for dx in range(3):
            ang = torch.acos(dot(normal, nb[:, :, dy: dy + H, dx: dx + W]))
            worst = torch.maximum(worst, torch.where(mb[:, dx: dx + H, dy: dy + W], ang, torch.zeros_like(ang)))  # keeps NaN
    pool3 = lambda x: F.max_pool2d(x[:, None], 3, stride=1, padding=1)[:, 0]  # noqa: E731
    low = torch.full_like(depth, float("-inf"))
    turn = pool3(torch.where(torch.isnan(worst), low, worst)) > np.deg2rad(EDGE_NORMAL_DEG)
    spread = pool3(torch.where(valid, depth, low)) + pool3(torch.where(valid, -depth, low))
    return valid & ~((spread / depth > EDGE_DEPTH_RTOL) & turn)


# ---------------------------------------------------------------------------------------------- the model
class ModelSwitches:
    """Puts ``channels_last`` / ``compile`` on and off on a loaded model."""

    PARTS = ("encoder", "info_sharing", "dense_head")

    def __init__(self, torch, model):
        self.torch, self.model, self.state, self.compile_error = torch, model, (), None

    def _parts(self) -> list:
        return [m for m in (getattr(self.model, n, None) for n in self.PARTS) if m is not None]

    def set(self, on: tuple) -> None:
        want = tuple(s for s in on if s in ("channels_last", "compile"))
        if self.compile_error:
            want = tuple(s for s in want if s != "compile")
        if want == self.state:
            return
        if ("channels_last" in want) != ("channels_last" in self.state):
            fmt = self.torch.channels_last if "channels_last" in want else self.torch.contiguous_format
            head = getattr(self.model, "dense_head", None)
            if head is not None:
                head.to(memory_format=fmt)
        if ("compile" in want) != ("compile" in self.state):
            for m in self._parts():
                if "compile" in want:
                    m.compile(dynamic=False)  # one program per number of frames; the live windows use two or three of them
                else:
                    m._compiled_call_impl = None  # what nn.Module.compile() sets
        self.state = want

    def drop_compile(self, exc: BaseException) -> None:
        """A program that cannot be built or run must not cost the stream: go on without."""
        self.compile_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        self.set(self.state)


@contextmanager
def timed_forward(torch, model, wanted: bool, out: dict):
    """Seconds inside ``model.forward`` -> ``out['forward']`` (``infer`` calls it directly, so module hooks do not see it)."""
    if not wanted or not hasattr(model, "forward"):
        yield
        return

    def sync():
        if torch.cuda.is_available():
            torch.cuda.synchronize()

    f = model.forward
    had = "forward" in vars(model)

    def timed(*a, **k):
        sync()
        t = time.perf_counter()
        try:
            return f(*a, **k)
        finally:
            sync()
            out["forward"] = out.get("forward", 0.0) + time.perf_counter() - t

    model.forward = timed
    try:
        yield
    finally:
        if had:
            model.forward = f
        else:
            del model.forward
