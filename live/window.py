"""Window caller: run an existing ``recon.eval`` method wrapper on the last N keyframes.

The call goes through the **unchanged P0 path**: a staging folder that holds only the
window's input frames (symlinks, as ``run_all.stage_inputs``) -> ``python -m
recon.eval.worker`` in the method's environment -> ``method_out/`` (``cameras.npz``,
``frame_points.npz``, ``status.json``). So a GPU wrapper (FF-MA, FF-VG, ...) drops in by
method code, with no change here.

Per-frame points come from ``frame_points.npz`` (T-017, enabled with
``PW_FRAME_POINTS_MAX``); wrappers that only emit Gaussians fall back to the Gaussian
means (no per-frame attribution, ``points_source="gaussians"``).

Timing per call keeps **model load** (``load_cold``) apart from **inference**
(preprocess + infer + postprocess) and the remaining process overhead. The worker starts a
new process per call, so every call pays the load. ``runner="inproc"`` loads the wrapper
once in this process and reuses it (a preview of the resident-server design of the next
card; same staging folder, same wrapper code).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from live.source import FramePacket

REPO = Path(__file__).resolve().parents[1]


@dataclass
class WindowResult:
    index: int
    frame_ids: list[int]
    c2w: dict  # frame_id -> canonical 4x4 in the window's (method) world
    intrinsics: dict  # frame_id -> {fx, fy, cx, cy} full-frame pixels
    points: np.ndarray  # (M,3) window world
    colors: np.ndarray  # (M,3) uint8
    frame: np.ndarray  # (M,) frame id per point (-1 = unknown)
    status: str
    timing: dict = field(default_factory=dict)
    points_source: str = "frame_points"
    error: Optional[str] = None


class WindowCaller:
    def __init__(self, method: str, work_dir: Path, truth: Optional[Path] = None, runner: str = "worker", device: str = "cpu",
                 frame_points_max: int = 40_000, keep_outputs: bool = False, timeout_s: float = 900.0, weights: Optional[str] = None):
        if runner not in ("worker", "inproc"):
            raise ValueError("runner must be worker or inproc")
        from recon.eval.methods import all_specs

        specs = all_specs()
        if method not in specs:
            raise KeyError(f"unknown method {method}; known: {sorted(specs)}")
        self.method, self.spec = method, specs[method]
        self.work_dir, self.truth, self.runner, self.device = Path(work_dir), truth, runner, device
        self.frame_points_max, self.keep_outputs, self.timeout_s, self.weights = int(frame_points_max), keep_outputs, timeout_s, weights
        self._model = None
        self.n_calls = 0

    # ------------------------------------------------------------------ staging (same shape as run_all.stage_inputs)
    def stage(self, frames: Sequence[FramePacket], index: int) -> Path:
        inp = self.work_dir / "_stage" / f"w{index:04d}" / "input"
        if inp.exists():
            shutil.rmtree(inp)
        inp.mkdir(parents=True)
        for p in frames:
            src = Path(p.image)
            dst = inp / f"{int(p.frame_id):06d}{src.suffix.lower()}"
            try:
                dst.symlink_to(src.resolve())
            except OSError:
                shutil.copy(src, dst)
        if sorted(int(q.stem) for q in inp.iterdir()) != sorted(int(p.frame_id) for p in frames):
            raise RuntimeError("staging folder does not hold exactly the window frames")
        return inp

    def env(self) -> dict:
        return dict(os.environ, PYTHONPATH=str(REPO) + os.pathsep + os.environ.get("PYTHONPATH", ""),
                    PW_FRAME_POINTS_MAX=str(self.frame_points_max), PW_P2G_ALT="none")

    # ------------------------------------------------------------------ call
    def call(self, frames: Sequence[FramePacket], index: int) -> WindowResult:
        t0 = time.perf_counter()
        inp = self.stage(frames, index)
        t_stage = time.perf_counter() - t0
        out = self.work_dir / "_calls" / f"w{index:04d}" / "method_out"
        if out.exists():
            shutil.rmtree(out)
        if self.runner == "worker":
            res = self._call_worker(inp, out, index)
        else:
            res = self._call_inproc(inp, out, index)
        res.timing["stage"] = t_stage
        res.timing["wall"] = time.perf_counter() - t0
        known = sum(res.timing.get(k, 0.0) for k in ("stage", "load", "preprocess", "infer", "postprocess"))
        res.timing["overhead"] = max(0.0, res.timing["wall"] - known)
        if not self.keep_outputs:
            shutil.rmtree(self.work_dir / "_stage" / f"w{index:04d}", ignore_errors=True)
            shutil.rmtree(out.parent, ignore_errors=True)
        self.n_calls += 1
        return res

    def _call_worker(self, inp: Path, out: Path, index: int) -> WindowResult:
        from recon.eval.run_all import python_for_env

        cmd = [python_for_env(self.spec.env), "-m", "recon.eval.worker", "--method", self.method, "--input", str(inp),
               "--out", str(out), "--repeats", "1", "--device", self.device, "--no-warmup"]
        if self.truth:
            cmd += ["--truth", str(self.truth)]
        if self.weights:
            cmd += ["--weights", self.weights]
        try:
            proc = subprocess.run(cmd, cwd=str(REPO), env=self.env(), timeout=self.timeout_s, capture_output=True, text=True)
        except subprocess.TimeoutExpired:
            return self._failed(index, "TIMEOUT", f"> {self.timeout_s} s")
        st_path = out / "status.json"
        if not st_path.is_file():
            return self._failed(index, "CRASH", (proc.stderr or proc.stdout)[-2000:])
        st = json.loads(st_path.read_text())
        if st.get("status") != "OK":
            return self._failed(index, st.get("status", "CRASH"), st.get("error"))
        ts = st.get("timing_s", {})
        timing = {"load": float(ts.get("load_cold", 0.0)), "preprocess": float(ts.get("preprocess", 0.0)),
                  "infer": float(ts.get("infer", 0.0)), "postprocess": float(ts.get("postprocess", 0.0)),
                  "spz": float(ts.get("spz", 0.0))}
        return self._read_out(out, index, timing)

    def _call_inproc(self, inp: Path, out: Path, index: int) -> WindowResult:
        from recon.eval.methods import make
        from recon.eval.metrics.resources import StageTimer

        timing = {"load": 0.0}
        old = {k: os.environ.get(k) for k in ("PW_FRAME_POINTS_MAX", "PW_P2G_ALT")}
        os.environ.update(PW_FRAME_POINTS_MAX=str(self.frame_points_max), PW_P2G_ALT="none")
        try:
            if self._model is None:
                t = time.perf_counter()
                self._model = make(self.method, weights=self.weights, truth=self.truth)
                self._model.load(self.device)
                timing["load"] = time.perf_counter() - t
            timer = StageTimer()
            mo = self._model.run(inp, "C-img", None, None, timer=timer)
            mo.finalize()
            for k in ("preprocess", "infer", "postprocess"):
                timing[k] = float(timer.stages.get(k, 0.0))
        except Exception as exc:  # noqa: BLE001 - recorded like the worker does
            return self._failed(index, "CRASH", f"{type(exc).__name__}: {exc}")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return self._from_output(mo, index, timing)

    # ------------------------------------------------------------------ results
    def _failed(self, index: int, status: str, err) -> WindowResult:
        return WindowResult(index, [], {}, {}, np.zeros((0, 3)), np.zeros((0, 3), np.uint8), np.zeros(0, np.int64), status, {}, "none", str(err))

    def _read_out(self, out: Path, index: int, timing: dict) -> WindowResult:
        z = np.load(out / "cameras.npz")
        ids = [int(i) for i in z["frame_ids"]]
        c2w = {i: np.asarray(T, float) for i, T in zip(ids, z["c2w"])}
        K = {i: dict(zip(("fx", "fy", "cx", "cy"), map(float, k))) for i, k in zip(ids, z["K"])}
        fp = out / "frame_points.npz"
        if fp.is_file():
            f = np.load(fp)
            return WindowResult(index, ids, c2w, K, f["points"].astype(np.float64), f["colors"].astype(np.uint8),
                                f["frame"].astype(np.int64), "OK", timing, "frame_points")
        from recon.eval.gaussians import SH_C0, read_ply

        g = read_ply(out / "gaussians.ply")
        col = (np.clip(g.sh0 * SH_C0 + 0.5, 0, 1) * 255).round().astype(np.uint8)
        return WindowResult(index, ids, c2w, K, g.means.astype(np.float64), col, np.full(len(g), -1, np.int64), "OK", timing, "gaussians")

    def _from_output(self, mo, index: int, timing: dict) -> WindowResult:
        ids = [int(i) for i in mo.frame_ids]
        c2w = {i: np.asarray(T, float) for i, T in zip(ids, mo.c2w)}
        K = {i: dict(k) for i, k in zip(ids, mo.intrinsics)}
        if mo.frame_points:
            f = mo.frame_points
            return WindowResult(index, ids, c2w, K, np.asarray(f["points"], np.float64), np.asarray(f["colors"], np.uint8),
                                np.asarray(f["frame"], np.int64), "OK", timing, "frame_points")
        from recon.eval.gaussians import SH_C0

        g = mo.gaussians
        col = (np.clip(g.sh0 * SH_C0 + 0.5, 0, 1) * 255).round().astype(np.uint8)
        return WindowResult(index, ids, c2w, K, g.means.astype(np.float64), col, np.full(len(g), -1, np.int64), "OK", timing, "gaussians")


def plan_windows(n_keyframes: int, window: int, stride: int) -> list[tuple[int, int]]:
    """[start, end) index ranges of the keyframe list that a live run calls, in order (used for the batch comparison too)."""
    out, end = [], min(window, n_keyframes)
    if n_keyframes == 0:
        return out
    out.append((max(0, end - window), end))
    while end < n_keyframes:
        end = min(end + stride, n_keyframes)
        out.append((max(0, end - window), end))
    return out
