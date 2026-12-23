"""Resident worker: load a method wrapper ONCE in its own Python environment and serve window requests.

Server (runs in the method's environment, e.g. the ``ff`` venv = ``PATCHWORK_PY_FF``)::

    python -m live.resident --method FF-MA --device cuda [--weights ...] [--truth ...]

Protocol: one JSON object per line. Requests on stdin, replies on stdout. The server moves every stray print of the
model libraries to stderr (fd 1 -> fd 2 before anything is imported), so stdout carries the protocol only.

    -> (server start)                       <- {"event": "hello", "pid", "python", ...}
                                            <- {"event": "ready", "load_s", "import_s", "versions", "env"} | {"event": "fatal", ...}
    {"op": "warmup", "size": [W, H], "n": 2} <- {"ok": true, "warmup_s", "timing", "gpu_mem_peak_gib"}
    {"op": "run", "id": k, "input": dir, "out": dir, "frame_points_max": n}
                                            <- {"id", "status": "OK"|"OOM"|"CRASH", "timing", "gpu_mem_peak_gib", "points_source", ...}
    {"op": "quit"}                          <- {"ok": true}

``run`` / ``warmup`` also take ``input_long_side`` (px, 0 = wrapper default), ``frame_grid_max`` (L-003) and ``accel`` (speed
switches of the wrapper, L-008); a wrapper that measures it reports ``infer_split_s`` (network / edge mask) back. A reply repeats
the request ``id``; the client skips replies to other ids (none can occur today: a timed-out server is killed).

``run`` calls ``wrapper.run(input_dir)`` exactly as the P0 worker does (same staging folder with the window's frames
only, same ``C-img`` config, no poses in), with ``PW_WRAPPER_OUTPUT=frame_points`` so a point-map wrapper returns its
per-frame points (``frame_points``, the same arrays as the worker's ``frame_points.npz``) without the per-call
point -> Gaussian rule and diagnostics. The reply's files: ``<out>/cameras.npz`` (frame_ids, c2w, K, as the worker) and
``<out>/frame_points.npz`` (or ``gaussian_points.npz`` for Gaussian-only wrappers).

Client: :class:`ResidentWorker` (used by ``live.window.WindowCaller(runner="resident")``).
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[1]
LIVE_ENV = {"PW_P2G_ALT": "none", "PW_WRAPPER_OUTPUT": "frame_points", "PW_INFER_SPLIT": "1"}  # split: L-008, two more clock reads per call


# ====================================================================== server
def _classify(exc: BaseException) -> str:
    name, msg = type(exc).__name__.lower(), str(exc).lower()
    return "OOM" if ("outofmemory" in name or "out of memory" in msg) else "CRASH"


def _warm_frames(folder: Path, size, n: int) -> None:
    """``n`` deterministic grey-noise JPEGs of the camera size (no session content: the server only knows the resolution)."""
    import numpy as np
    from PIL import Image

    folder.mkdir(parents=True, exist_ok=True)
    w, h = int(size[0]), int(size[1])
    rng = np.random.default_rng(0)
    for i in range(max(2, int(n))):
        a = (96 + 64 * rng.random((h, w, 1))).repeat(3, 2).astype(np.uint8)
        Image.fromarray(a).save(folder / f"{i:06d}.jpg", quality=90)


def _write_output(mo, out: Path) -> dict:
    import numpy as np

    out.mkdir(parents=True, exist_ok=True)
    np.savez(out / "cameras.npz", frame_ids=np.asarray(mo.frame_ids), c2w=np.asarray(mo.c2w),
             K=np.array([[k["fx"], k["fy"], k["cx"], k["cy"]] for k in mo.intrinsics]))
    if mo.frame_points:
        np.savez(out / "frame_points.npz", **mo.frame_points)
        return {"points_source": "frame_points", "n_points": int(len(mo.frame_points["points"]))}
    from recon.eval.gaussians import SH_C0

    g = mo.gaussians
    col = (np.clip(g.sh0 * SH_C0 + 0.5, 0, 1) * 255).round().astype(np.uint8)
    np.savez(out / "gaussian_points.npz", points=g.means.astype(np.float32), colors=col)
    return {"points_source": "gaussians", "n_points": int(len(g))}


def _run_once(m, inp: Path, config: str = "C-img") -> tuple:
    from recon.eval.metrics.resources import GpuMemSampler, StageTimer

    timer = StageTimer()
    with GpuMemSampler() as mem:
        mo = m.run(inp, config, None, None, timer=timer)
        with timer.stage("finalize"):
            mo.finalize()
    return mo, dict(timer.stages), mem.result()


def serve(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.resident")
    ap.add_argument("--method", required=True)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--weights")
    ap.add_argument("--truth", type=Path)
    a = ap.parse_args(argv)

    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)  # anything the libraries print goes to stderr (the log), never into the protocol
    sys.stdout = sys.stderr

    def send(obj) -> None:
        proto.write(json.dumps(obj, default=str) + "\n")
        proto.flush()

    send({"event": "hello", "pid": os.getpid(), "python": sys.executable, "cwd": os.getcwd(), "method": a.method,
          "device": a.device, "hf_home": os.environ.get("HF_HOME"), "pythonpath": os.environ.get("PYTHONPATH")})
    os.environ.update(LIVE_ENV)
    try:
        t0 = time.perf_counter()
        import random

        import numpy as np

        random.seed(0)
        np.random.seed(0)
        try:
            import torch

            torch.manual_seed(0)
        except Exception:  # noqa: BLE001 - CPU stand-ins run without torch
            pass
        from recon.eval.methods import make
        from recon.eval.metrics.resources import env_info

        m = make(a.method, weights=a.weights, truth=a.truth)
        t_import = time.perf_counter() - t0
        t1 = time.perf_counter()
        m.load(a.device)
        t_load = time.perf_counter() - t1
        try:
            versions = m.versions()
        except Exception as exc:  # noqa: BLE001
            versions = {"error": str(exc)}
        send({"event": "ready", "import_s": t_import, "load_s": t_load, "versions": versions, "env": env_info(),
              "spec": {"code": m.spec.code, "kind": m.spec.kind, "output": m.spec.output, "env": m.spec.env}})
    except BaseException as exc:  # noqa: BLE001 - the client must learn why
        send({"event": "fatal", "status": _classify(exc), "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-4000:]})
        return 3

    n_calls = 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            send({"ok": False, "status": "CRASH", "error": f"bad request: {exc}"})
            continue
        op = req.get("op")
        if op == "quit":
            send({"ok": True, "op": "quit", "n_calls": n_calls})
            return 0
        if op == "ping":
            send({"ok": True, "op": "ping"})
            continue
        if op not in ("run", "warmup"):
            send({"ok": False, "status": "CRASH", "error": f"unknown op {op!r}"})
            continue
        rid = req.get("id")
        try:
            os.environ["PW_FRAME_POINTS_MAX"] = str(int(req.get("frame_points_max", 40_000)))
            os.environ["PW_INPUT_LONG_SIDE"] = str(int(req.get("input_long_side", 0)))  # L-003: per call, 0 = wrapper default
            os.environ["PW_FRAME_GRID_MAX"] = str(int(req.get("frame_grid_max", 0)))
            os.environ["PW_MA_ACCEL"] = str(req.get("accel") or "")  # L-008: per call, "" = as before
            t0 = time.perf_counter()
            if op == "warmup":
                import shutil
                import tempfile

                getattr(m, "reset_accel", lambda: None)()  # a new run tries every speed switch again
                tmp = Path(tempfile.mkdtemp(prefix="live_warm_"))
                _warm_frames(tmp, req["size"], req.get("n", 2))
                mo, timing, mem = _run_once(m, tmp)
                shutil.rmtree(tmp, ignore_errors=True)
                send({"ok": True, "op": "warmup", "id": rid, "warmup_s": time.perf_counter() - t0, "timing": timing, "gpu_mem_peak_gib": mem,
                      "infer_split_s": mo.extra.get("infer_split_s"), "accel": mo.extra.get("accel")})
                continue
            mo, timing, mem = _run_once(m, Path(req["input"]), req.get("config", "C-img"))
            t1 = time.perf_counter()
            info = _write_output(mo, Path(req["out"]))
            timing["write"] = time.perf_counter() - t1
            n_calls += 1
            send({"ok": True, "op": "run", "id": rid, "status": "OK", "call_index": n_calls, "timing": timing, "gpu_mem_peak_gib": mem,
                  "frame_ids": [int(f) for f in mo.frame_ids], "model_hw": mo.extra.get("model_hw"),
                  "infer_split_s": mo.extra.get("infer_split_s"), "accel": mo.extra.get("accel"), **info})
        except BaseException as exc:  # noqa: BLE001 - one failed window must not kill the server
            st = _classify(exc)
            if st == "OOM":
                try:
                    import torch

                    torch.cuda.empty_cache()
                except Exception:  # noqa: BLE001
                    pass
            send({"ok": False, "op": op, "id": rid, "status": st, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-4000:]})
            if isinstance(exc, KeyboardInterrupt):
                return 1
    return 0


# ====================================================================== client
class WorkerError(RuntimeError):
    def __init__(self, status: str, message: str):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


class ResidentWorker:
    """Spawn ``python -m live.resident`` with the method environment's interpreter and talk to it line by line."""

    def __init__(self, method: str, device: str, python: str, env: dict, log_path: Path, weights: Optional[str] = None,
                 truth: Optional[Path] = None, load_timeout_s: float = 1800.0):
        self.method, self.device, self.python, self.env = method, device, python, env
        self.log_path, self.weights, self.truth, self.load_timeout_s = Path(log_path), weights, truth, load_timeout_s
        self.proc: Optional[subprocess.Popen] = None
        self.q: "queue.Queue" = queue.Queue()
        self.hello: dict = {}
        self.ready: dict = {}
        self.starts: list = []  # one record per (re)start: spawn/import/load seconds
        self._log = None

    @property
    def pid_path(self) -> Path:
        return self.log_path.with_suffix(".pid")

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def command(self) -> list:
        cmd = [self.python, "-m", "live.resident", "--method", self.method, "--device", self.device]
        if self.weights:
            cmd += ["--weights", self.weights]
        if self.truth:
            cmd += ["--truth", str(self.truth)]
        return cmd

    def start(self) -> dict:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "a", encoding="utf-8")
        self._log.write(f"\n=== start {time.strftime('%Y-%m-%dT%H:%M:%S')} {' '.join(self.command())}\n")
        self._log.flush()
        t0 = time.perf_counter()
        self.q = queue.Queue()
        self.proc = subprocess.Popen(self.command(), cwd=str(REPO), env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._log, text=True, bufsize=1)

        self.pid_path.write_text(str(self.proc.pid), encoding="utf-8")  # the GPU stage cleans up exactly this process

        def reader(stream, q):
            for ln in stream:
                q.put(ln)
            q.put(None)

        threading.Thread(target=reader, args=(self.proc.stdout, self.q), daemon=True).start()
        self.hello = self._next(60.0, want="event")
        if self.hello.get("event") != "hello":
            self.stop(kill=True)  # L-003 (QA L-002 L2): never leave a server behind that did not say hello
            raise WorkerError("CRASH", f"no hello from the resident worker: {self.hello}")
        msg = self._next(self.load_timeout_s, want="event")
        if msg.get("event") != "ready":
            self.stop(kill=True)
            raise WorkerError(msg.get("status", "CRASH"), f"{msg.get('error')} (see {self.log_path})")
        self.ready = msg
        rec = {"wall_s": time.perf_counter() - t0, "import_s": msg.get("import_s"), "load_s": msg.get("load_s"),
               "python": self.hello.get("python"), "pid": self.hello.get("pid")}
        self.starts.append(rec)
        return rec

    def _next(self, timeout: float, want: str = "") -> dict:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                self.stop(kill=True)
                raise WorkerError("TIMEOUT", f"no reply within {timeout:.0f} s (see {self.log_path})")
            try:
                ln = self.q.get(timeout=left)
            except queue.Empty:
                continue
            if ln is None:
                rc = self.proc.wait() if self.proc else None
                raise WorkerError("CRASH", f"resident worker exited (code {rc}) - see {self.log_path}")
            ln = ln.strip()
            if not ln.startswith("{"):
                continue  # the server keeps stdout clean; tolerate anything else anyway
            try:
                return json.loads(ln)
            except json.JSONDecodeError:
                continue

    def request(self, req: dict, timeout: float) -> dict:
        if not self.alive:
            self.start()
        try:
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self.stop(kill=True)
            raise WorkerError("CRASH", f"resident worker is gone: {exc}")
        end = time.monotonic() + timeout
        while True:
            r = self._next(max(0.0, end - time.monotonic()))
            if "id" not in req or r.get("id") in (None, req["id"]):
                return r

    def stop(self, kill: bool = False) -> None:
        if self.proc is None:
            return
        if not kill and self.alive:
            try:
                self.proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                kill = True
        if self.alive:
            self.proc.kill()
            self.proc.wait(timeout=20)
        for s in (self.proc.stdin, self.proc.stdout):
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        if self._log:
            self._log.close()
            self._log = None
        self.pid_path.unlink(missing_ok=True)
        self.proc = None


if __name__ == "__main__":
    sys.exit(serve())
