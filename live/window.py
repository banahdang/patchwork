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
once in this process and reuses it (same staging folder, same wrapper code).
``runner="resident"`` (L-002) starts ``python -m live.resident`` ONCE with the method environment's interpreter
(``run_all.python_for_env``, e.g. ``PATCHWORK_PY_FF``), loads the model there once (before the stream: ``open()``),
optionally warms it up on grey frames of the camera size, and sends every window as a request (``live.resident``).
resident / inproc ask the wrapper for per-frame points only (``PW_WRAPPER_OUTPUT=frame_points``: no per-call
point -> Gaussian rule or diagnostics); the points are the same arrays as the worker's ``frame_points.npz``.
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
RUNNERS = ("worker", "resident", "inproc")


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
    grid: Optional[dict] = None  # L-003: pixel-lattice points {points, frame, pix, conf} (align mode "points")
    model_input: dict = field(default_factory=dict)  # L-003: {"input_long_side" asked, "model_hw" the wrapper reported}
    radius: Optional[np.ndarray] = None  # L-004: (M,) pixel footprint (depth / focal, window world) x sqrt(point stride)
    info: dict = field(default_factory=dict)  # resident: gpu memory, call index, worker-side timing


class WindowCaller:
    def __init__(self, method: str, work_dir: Path, truth: Optional[Path] = None, runner: str = "worker", device: str = "cpu",
                 frame_points_max: int = 40_000, keep_outputs: bool = False, timeout_s: float = 900.0, weights: Optional[str] = None,
                 load_timeout_s: float = 1800.0, input_long_side: int = 0, frame_grid_max: int = 0):
        if runner not in RUNNERS:
            raise ValueError(f"runner must be one of {RUNNERS}")
        from recon.eval.methods import all_specs

        specs = all_specs()
        if method not in specs:
            raise KeyError(f"unknown method {method}; known: {sorted(specs)}")
        self.method, self.spec = method, specs[method]
        self.work_dir, self.truth, self.runner, self.device = Path(work_dir), truth, runner, device
        self.frame_points_max, self.keep_outputs, self.timeout_s, self.weights = int(frame_points_max), keep_outputs, timeout_s, weights
        self._model = None
        self.n_calls = 0
        self.load_timeout_s = load_timeout_s
        self.input_long_side, self.frame_grid_max = int(input_long_side), int(frame_grid_max)  # L-003, both per call
        self.resident = None  # live.resident.ResidentWorker
        self.accel = ""  # L-008: speed switches the wrapper is asked for with every call (live.controls), set by run_live
        self.accel_off: Optional[str] = None  # why they are not asked for any more: a call with them took the worker process down
        self.startup: dict = {}  # resident: spawn / import / load / warm-up seconds (before the stream)
        self.restarts = 0

    # ------------------------------------------------------------------ resident lifetime
    def open(self, warmup_size: Optional[tuple] = None, warmup_n: int = 2) -> dict:
        """resident: start the server and load the model before the stream (+ optional warm-up on grey frames of
        ``warmup_size`` = (W, H)). Other runners: nothing. Returns the start-up record (also in ``self.startup``)."""
        if self.runner != "resident":
            return {}
        from live.resident import ResidentWorker, WorkerError
        from recon.eval.run_all import python_for_env

        self.resident = ResidentWorker(self.method, self.device, python_for_env(self.spec.env), self.env(resident=True),
                                       self.work_dir / "resident_worker.log", self.weights, self.truth, self.load_timeout_s)
        rec = self.resident.start()
        self.startup = {"python": rec["python"], "spawn_wall_s": rec["wall_s"], "import_s": rec["import_s"], "load_s": rec["load_s"],
                        "versions": self.resident.ready.get("versions"), "env": self.resident.ready.get("env"),
                        "warmup_s": None, "warmup_gpu_mem_peak_gib": None}
        if warmup_size:
            try:
                r = self.resident.request({"op": "warmup", "size": list(warmup_size), "n": warmup_n,
                                           "frame_points_max": self.frame_points_max, "input_long_side": self.input_long_side,
                                           "frame_grid_max": self.frame_grid_max}, self.timeout_s)
            except WorkerError as exc:
                r = {"ok": False, "error": str(exc)}
            self.startup["warmup_s"] = r.get("warmup_s")
            self.startup["warmup_gpu_mem_peak_gib"] = r.get("gpu_mem_peak_gib")
            if not r.get("ok"):
                self.startup["warmup_error"] = r.get("error")
        return self.startup

    def warm(self, ws, size: tuple) -> Optional[dict]:
        """L-008: before the stream, calls on grey frames with the speed switches of ``ws`` (WindowSettings). With ``compile`` once per
        number of frames the stream will ask for: every new number costs a compilation. Nothing without switches."""
        if self.runner != "resident" or not ws.accel:
            return None
        from live.resident import WorkerError

        self.accel_off = None
        first = ws.warm_start or ws.window
        ns = sorted({*range(first, ws.window, ws.stride), ws.window, *([ws.preview] if ws.preview else [])}) if "compile" in ws.accel else [ws.window]
        rec = {"accel": ws.accel, "calls": []}
        for n in ns:
            for _ in range(2 if "compile" in ws.accel else 1):  # the second call shows the time after the compilation
                try:
                    r = self.resident.request({"op": "warmup", "size": list(size), "n": n, "frame_points_max": self.frame_points_max,
                                               "input_long_side": self.input_long_side, "frame_grid_max": self.frame_grid_max, "accel": self.asked(ws.accel)}, self.timeout_s)
                except WorkerError as exc:  # the process is gone: the plain wrapper from here on; request() starts a new one
                    r = {"error": str(exc)}
                    self.accel_off = self.accel_off or str(exc)[:300]
                rec["calls"].append({"n": n, "s": r.get("warmup_s"), "infer_s": (r.get("timing") or {}).get("infer"), "error": r.get("error"), "accel": r.get("accel")})
        if self.accel_off and not self.resident.alive:
            self.restarts += 1
            self.resident.start()  # now, not during the stream
        rec["total_s"] = float(sum(c["s"] or 0.0 for c in rec["calls"]))
        self.startup["accel_warmup"] = rec
        return rec

    def asked(self, accel: str) -> str:
        return "" if self.accel_off else accel

    def use_accel(self, accel: str) -> None:
        self.accel = self.asked(accel)

    def close(self) -> None:
        if self.resident is not None:
            self.resident.stop()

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

    def call_env(self) -> dict:
        return {"PW_INPUT_LONG_SIDE": str(self.input_long_side), "PW_FRAME_GRID_MAX": str(self.frame_grid_max), "PW_MA_ACCEL": self.accel}

    def env(self, resident: bool = False) -> dict:
        e = dict(os.environ, PYTHONPATH=str(REPO) + os.pathsep + os.environ.get("PYTHONPATH", ""),
                 PW_FRAME_POINTS_MAX=str(self.frame_points_max), PW_P2G_ALT="none", **self.call_env())
        if resident:
            from live.resident import LIVE_ENV

            e.update(LIVE_ENV, PYTHONUNBUFFERED="1")
        return e

    # ------------------------------------------------------------------ call
    def call(self, frames: Sequence[FramePacket], index: int) -> WindowResult:
        t0 = time.perf_counter()
        out = self.work_dir / "_calls" / f"w{index:04d}" / "method_out"
        try:
            inp = self.stage(frames, index)
            t_stage = time.perf_counter() - t0
            if out.exists():
                shutil.rmtree(out)
            res = getattr(self, f"_call_{self.runner}")(inp, out, index)
            wall = time.perf_counter() - t0
        finally:
            if not self.keep_outputs:  # also after an error: what is in there was made from the pictures (QA L-009 F2)
                shutil.rmtree(self.work_dir / "_stage" / f"w{index:04d}", ignore_errors=True)
                shutil.rmtree(out.parent, ignore_errors=True)
        res.timing["stage"] = t_stage
        res.timing["wall"] = wall
        known = sum(res.timing.get(k, 0.0) for k in ("stage", "load", "preprocess", "infer", "postprocess"))
        res.timing["overhead"] = max(0.0, res.timing["wall"] - known)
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

    def _call_resident(self, inp: Path, out: Path, index: int) -> WindowResult:
        from live.resident import WorkerError

        timing = {"load": 0.0}
        try:
            if self.resident is None:
                self.open()
                timing["load"] = float(self.startup.get("spawn_wall_s") or 0.0)  # started lazily: the load is on this call
            elif not self.resident.alive:  # died or timed out earlier: restart (the load is paid by this call)
                self.restarts += 1
                timing["load"] = float(self.resident.start()["wall_s"])
            r = self.resident.request({"op": "run", "id": index, "input": str(inp), "out": str(out),
                                       "frame_points_max": self.frame_points_max, "input_long_side": self.input_long_side,
                                       "frame_grid_max": self.frame_grid_max, "accel": self.accel}, self.timeout_s)
        except WorkerError as exc:
            if self.accel:
                self.accel_off, self.accel = f"{exc.status}: {exc.message}"[:300], ""
                print(f"[accel] off from now on: a call with {self.accel_off}", file=sys.stderr, flush=True)
            return self._failed(index, exc.status, exc.message)
        if not r.get("ok"):
            return self._failed(index, r.get("status", "CRASH"), r.get("error"))
        wt = r.get("timing", {})
        timing.update(preprocess=float(wt.get("preprocess", 0.0)), infer=float(wt.get("infer", 0.0)),
                      postprocess=float(wt.get("postprocess", 0.0)) + float(wt.get("finalize", 0.0)))
        res = self._read_out(out, index, timing)
        res.model_input = {"input_long_side": self.input_long_side, "model_hw": r.get("model_hw")}
        _add_split(res.timing, r.get("infer_split_s"))
        res.info = {"gpu_mem_peak_gib": r.get("gpu_mem_peak_gib"), **({"accel": r["accel"]} if r.get("accel") else {}), "call_index": r.get("call_index"), "worker_timing_s": wt,
                    "pid": self.resident.hello.get("pid")}
        return res

    def _call_inproc(self, inp: Path, out: Path, index: int) -> WindowResult:
        from recon.eval.methods import make
        from recon.eval.metrics.resources import StageTimer

        timing = {"load": 0.0}
        old = {k: os.environ.get(k) for k in ("PW_FRAME_POINTS_MAX", "PW_P2G_ALT", "PW_WRAPPER_OUTPUT", "PW_INPUT_LONG_SIDE",
                                              "PW_FRAME_GRID_MAX", "PW_MA_ACCEL", "PW_INFER_SPLIT")}
        os.environ.update(PW_FRAME_POINTS_MAX=str(self.frame_points_max), PW_P2G_ALT="none", PW_WRAPPER_OUTPUT="frame_points", PW_INFER_SPLIT="1",
                          **self.call_env())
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
            _add_split(timing, mo.extra.get("infer_split_s"))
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
        gp = out / "gaussian_points.npz"  # resident server, Gaussian-only wrappers
        if gp.is_file() and not fp.is_file():
            g = np.load(gp)
            return WindowResult(index, ids, c2w, K, g["points"].astype(np.float64), g["colors"].astype(np.uint8),
                                np.full(len(g["points"]), -1, np.int64), "OK", timing, "gaussians")
        if fp.is_file():
            with np.load(fp) as z2:
                f = {k: z2[k] for k in z2.files}
            return WindowResult(index, ids, c2w, K, f["points"].astype(np.float64), f["colors"].astype(np.uint8),
                                f["frame"].astype(np.int64), "OK", timing, "frame_points", grid=_grid(f), radius=_radius(f))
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
                                np.asarray(f["frame"], np.int64), "OK", timing, "frame_points", grid=_grid(f), radius=_radius(f),
                                model_input={"input_long_side": self.input_long_side, "model_hw": mo.extra.get("model_hw")},
                                info={"accel": mo.extra["accel"]} if mo.extra.get("accel") else {})
        from recon.eval.gaussians import SH_C0

        g = mo.gaussians
        col = (np.clip(g.sh0 * SH_C0 + 0.5, 0, 1) * 255).round().astype(np.uint8)
        return WindowResult(index, ids, c2w, K, g.means.astype(np.float64), col, np.full(len(g), -1, np.int64), "OK", timing, "gaussians")


def accel_report(asked: str, windows: list, off: Optional[str] = None) -> dict:
    """What became of the speed switches of a run: ``asked`` (settings), ``on`` (at its last call), ``dropped`` {switch: why}. ``reported``
    False = the wrapper of this method has no such switches (they changed nothing)."""
    info = [a for w in windows if (a := (w.get("worker") or {}).get("accel")) and a.get("asked")]
    dropped = {k: v for a in info for k, v in a["dropped"].items()}
    if off:
        dropped.update({s: off for s in asked.split("+") if s not in dropped})
    return {"asked": asked, "reported": bool(info) or bool(off), "on": [] if off or not info else info[-1]["on"], "dropped": dropped}


def accel_text(r: dict) -> str:
    """For logs: on(...) | off | unused | fell_back(switch: why; ...)."""
    if not r["asked"]:
        return "off"
    if r["dropped"]:
        return f"fell_back(on={'+'.join(r['on']) or 'none'}; " + "; ".join(f"{k}: {v}" for k, v in r["dropped"].items())[:300] + ")"
    return f"on({'+'.join(r['on'])})" if r["reported"] else "unused(this method has no speed switches)"


def _add_split(timing: dict, split: Optional[dict]) -> None:
    """Parts of ``infer`` a wrapper measured itself (L-008): ``infer_forward`` (network), ``infer_mask`` (edge mask, when a switch moved it)."""
    for k, v in (split or {}).items():
        timing[f"infer_{k}"] = float(v)


def _radius(f: dict) -> Optional[np.ndarray]:
    """Footprint of a kept point: one model pixel, widened by sqrt(k) because only every k-th pixel was kept."""
    if "radius" not in f:
        return None
    k = float(np.max(f["stride"])) if "stride" in f else 1.0
    return np.asarray(f["radius"], np.float64) * np.sqrt(k)


def _grid(f: dict) -> Optional[dict]:
    if "grid_points" not in f:
        return None
    return {"points": np.asarray(f["grid_points"], np.float64), "frame": np.asarray(f["grid_frame"], np.int64),
            "pix": np.asarray(f["grid_pix"], np.int64), "conf": np.asarray(f["grid_conf"], np.float64),
            "hw": f.get("grid_hw")}


def plan_windows(n_keyframes: int, window: int, stride: int, first: Optional[int] = None) -> list[tuple[int, int]]:
    """[start, end) index ranges of the keyframe list that a live run calls, in order (late policy ``wait``).

    ``first`` (L-002 warm start): the first call fires at ``first`` keyframes (2..window) instead of ``window``; the window
    then grows by ``stride`` per call until it reaches ``window`` keyframes and slides from there."""
    out = []
    if n_keyframes == 0:
        return out
    end = min(first if first else window, n_keyframes)
    out.append((max(0, end - window), end))
    while end < n_keyframes:
        end = min(end + stride, n_keyframes)
        out.append((max(0, end - window), end))
    return out
