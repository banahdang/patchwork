"""Resident T2 worker (L-005): keeps the gsplat trainer's process and CUDA context alive and hands the GPU back every N steps.

    python -m live.refiner --device cuda --backend gsplat|stub [--stub-model setup_s,ms_per_step,finish_s]

A process of its own, beside the model worker (``live.resident``), not inside it: an out-of-memory error or crash of the
refinement cannot take the live map down, and its random state does not depend on when the model was called. Price: a second
CUDA context (the refinement itself used at most 1.2 GiB in the L-004 GPU run, the model 11-13 GiB; the card has 48).

Protocol (JSON lines, stdout clean as in ``live.resident``)::

    <- {"event": "hello"} , {"event": "ready", "load_s", "warmup_s"}
    -> {"op": "begin", "id", "init": dir, "train": dir, "out": dir, "steps": n, "chunk": c}
    <- {"id", "event": "yield", "step": k}        before step 0, c, 2c, ... : the GPU is idle until
    -> {"op": "go"[, "chunk": c]}                 the scheduler answers (L-009: c = steps until the next yield, from here on)
    -> {"op": "abort"}                            or gives the job up: "done" with ok = false follows
    <- {"id", "event": "done", "ok": true, ...}   after the last step, with <out>/ written

``chunk`` 0 = never yield. The optimisation is the harness's X-REF ``lowop`` run, unchanged (``GsplatTrainer.step_hook`` only
waits between two steps), so the result does not depend on how the pieces were interleaved with other work.

``--backend stub`` (CPU tests): no optimisation, the initial points come back; the seconds it reports are MODELLED
(``model_s``), not measured.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from live.resident import ResidentWorker, WorkerError

STUB_MODEL = "0.3,13,0.2"  # setup s, ms per step, finish s: 300 steps = 4.4 s, inside the 3.3-5.0 s measured in L-004


def stub_model(text: str) -> tuple[float, float, float]:
    try:
        a, b, c = (float(x) for x in text.split(","))
    except ValueError:
        raise ValueError(f"stub model must be setup_s,ms_per_step,finish_s (got {text!r})") from None
    if min(a, b, c) < 0:
        raise ValueError("stub model: seconds must be >= 0")
    return a, b, c


# ====================================================================== server
def _job(trainer_of, req: dict, device: str, on_step) -> dict:
    from recon.eval.gaussians import write_ply
    from recon.eval.methods.gsplat_train import refine_config
    from recon.eval.metrics.resources import StageTimer

    import numpy as np

    tr = trainer_of(Path(req["init"]))
    tr.load(device)  # seeds the random state of this job (the kernels are already compiled)
    t = getattr(tr, "torch", None)
    cuda = t is not None and t.cuda.is_available()
    if cuda:
        t.cuda.reset_peak_memory_stats()

    def hook(step: int) -> None:
        if cuda:
            t.cuda.synchronize()  # the time of this piece ends when its kernels have finished
        on_step(step)

    tr.step_hook = hook
    mo = tr.run(Path(req["train"]), config=refine_config("FF-LIVE", int(req["steps"]), "lowop"), timer=StageTimer())
    out = Path(req["out"])
    out.mkdir(parents=True, exist_ok=True)
    np.savez(out / "cameras.npz", frame_ids=np.asarray(mo.frame_ids), c2w=mo.c2w,
             K=np.array([[k["fx"], k["fy"], k["cx"], k["cy"]] for k in mo.intrinsics]))
    write_ply(out / "gaussians.ply", mo.gaussians)
    rf = {k: v for k, v in (mo.extra.get("refine") or {}).items() if k not in ("params", "loop_s", "loop_s_at_step", "ms_per_step")}  # those include the waits
    r = {"n_gaussians": len(mo.gaussians), "refine": rf, "gpu_mem_peak_gib": t.cuda.max_memory_allocated() / 2 ** 30 if cuda else None}
    if cuda:
        r["gpu_mem_reserved_gib"] = t.cuda.max_memory_reserved() / 2 ** 30
        del tr, mo
        t.cuda.empty_cache()  # give the memory back to the model worker between segments
    return r


def _warm_job(folder: Path) -> dict:
    """A tiny made-up job (two grey views of 2,000 points): first-use costs of the training loop are paid before the stream."""
    import numpy as np
    from PIL import Image

    from recon.eval.gaussians import from_points
    from recon.eval.methods.base import MethodOutput

    r = np.random.default_rng(0)
    P = np.c_[r.uniform(-1, 1, (2000, 2)), r.uniform(-4, -3, 2000)]
    c2w = np.tile(np.eye(4), (2, 1, 1))
    c2w[1, 0, 3] = 0.2
    fp = {"points": P.astype(np.float32), "colors": np.full((2000, 3), 128, np.uint8), "frame": np.repeat([0, 1], 1000), "radius": np.full(2000, 0.02, np.float32)}
    MethodOutput([0, 1], c2w, [{"fx": 300.0, "fy": 300.0, "cx": 160.0, "cy": 90.0}] * 2, from_points(np.zeros((1, 3)), np.zeros((1, 3)), np.ones(1)), {},
                 frame_points=fp).save(folder / "init")
    (folder / "train").mkdir()
    for i in range(2):
        Image.fromarray((96 + 64 * r.random((180, 320, 3))).astype(np.uint8)).save(folder / "train" / f"{i:06d}.jpg")
    return {"init": str(folder / "init"), "train": str(folder / "train"), "out": str(folder / "out"), "steps": 80}


def serve(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.refiner")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--backend", default="auto", choices=("auto", "gsplat", "stub"))
    ap.add_argument("--stub-model", default=STUB_MODEL)
    ap.add_argument("--stub-sleep", action="store_true", help="the stub really takes its modelled seconds (live server tests)")
    a = ap.parse_args(argv)
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def send(obj) -> None:
        proto.write(json.dumps(obj, default=str) + "\n")
        proto.flush()

    send({"event": "hello", "pid": os.getpid(), "python": sys.executable, "device": a.device})
    try:
        t0 = time.perf_counter()
        from live.refine import _trainer, pick_backend

        backend = pick_backend(a.backend, a.device)
        m_setup, m_step, m_end = stub_model(a.stub_model)
        load_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        warm_err = None
        if backend != "stub":
            import shutil

            tmp = Path(tempfile.mkdtemp(prefix="live_refwarm_"))
            try:
                _job(lambda d: _trainer(backend, d), _warm_job(tmp), a.device, lambda s: None)
            except Exception as exc:  # noqa: BLE001 - a warm-up that fails says so; the real jobs decide
                warm_err = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            shutil.rmtree(tmp, ignore_errors=True)
        send({"event": "ready", "import_s": load_s, "load_s": load_s, "warmup_s": time.perf_counter() - t0, "warmup_error": warm_err, "backend": backend})
    except BaseException as exc:  # noqa: BLE001 - the client must learn why
        send({"event": "fatal", "status": "CRASH", "error": f"{type(exc).__name__}: {exc}"})
        return 3

    stub = backend == "stub"
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        if req.get("op") == "quit":
            send({"ok": True})
            return 0
        if req.get("op") != "begin":
            continue  # a "go" that belongs to a job that has already failed
        rid, steps = req.get("id"), int(req["steps"])
        chunk, due_at = [int(req.get("chunk") or 0)], [0]  # steps between two yields, step of the next one
        paid = {"s": 0.0}  # stub: modelled seconds already reported

        def due(step: Optional[int]) -> dict:
            """Modelled seconds since the last report (stub only)."""
            if not stub:
                return {}
            total = m_setup + (steps if step is None else step) * m_step / 1000.0 + (m_end if step is None else 0.0)
            d, paid["s"] = total - paid["s"], total
            if a.stub_sleep:
                time.sleep(d)
            return {"model_s": d}

        def on_step(step: int) -> None:
            if not chunk[0] or step != due_at[0]:
                return
            send({"id": rid, "event": "yield", "step": step, **due(step)})
            while True:
                ln = sys.stdin.readline()
                if not ln:
                    raise SystemExit(0)  # the client is gone
                msg = json.loads(ln)
                op = msg.get("op")
                if op == "go":
                    chunk[0] = max(1, int(msg.get("chunk") or chunk[0]))
                    due_at[0] = step + chunk[0]
                    return
                if op == "quit":
                    raise SystemExit(0)
                raise RuntimeError(f"expected go, got {op!r}: job {rid} is given up")

        try:
            r = _job(lambda d: _trainer(backend, d), req, a.device, on_step)
            if stub:  # the stub's run() has no steps: yield where the real one would
                for s in range(steps):
                    on_step(s)
            send({"id": rid, "event": "done", "ok": True, "backend": backend, **due(None), **r})
        except Exception as exc:  # noqa: BLE001 - one failed segment must not stop the others
            send({"id": rid, "event": "done", "ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-3000:]})
            t = sys.modules.get("torch")
            if t is not None and t.cuda.is_available():
                t.cuda.empty_cache()
    return 0


# ====================================================================== client
class RefineWorker(ResidentWorker):
    """Client: ``begin`` a job, then ``step()`` until it returns done. Every call blocks for exactly one piece of GPU work."""

    def __init__(self, device: str, python: str, env: dict, log_path: Path, backend: str = "auto", model: str = STUB_MODEL,
                 load_timeout_s: float = 600.0, timeout_s: float = 300.0, stub_sleep: bool = False):
        super().__init__("X-REF", device, python, env, log_path, load_timeout_s=load_timeout_s)
        stub_model(model)
        self.backend, self.model, self.timeout_s, self.stub_sleep = backend, model, timeout_s, stub_sleep
        self._open: Optional[dict] = None

    def command(self) -> list:
        return [self.python, "-m", "live.refiner", "--device", self.device, "--backend", self.backend, "--stub-model", self.model] + (["--stub-sleep"] if self.stub_sleep else [])

    def begin(self, job: dict) -> None:
        self._open = {"op": "begin", **job}

    def step(self, chunk: Optional[int] = None) -> dict:
        """The next piece (of ``chunk`` steps, default: as before): {"done", "ok", "step", "s", ...}; ``s`` = seconds it held the GPU (measured here; modelled for the stub)."""
        if self._open is None:
            raise RuntimeError("no open job")
        t0 = time.perf_counter()
        msg = self._open if self._open.get("op") == "begin" else {"op": "go", **({"chunk": int(chunk)} if chunk else {})}
        rid = self._open["id"]
        try:
            if msg["op"] == "go" and not self.alive:  # died while it waited: a new process would know nothing of this job
                raise WorkerError("CRASH", f"the refinement worker is gone (see {self.log_path})")
            r = self.request({**msg, "id": rid}, self.timeout_s)
        except WorkerError as exc:
            r = {"event": "done", "ok": False, "error": str(exc)}
        s = time.perf_counter() - t0
        done = r.get("event") != "yield"
        self._open = None if done else {"id": rid}
        return {**r, "done": done, "wall_s": s, "s": float(r.get("model_s", s))}

    ABORT_S = 5.0

    def stop(self, kill: bool = False) -> None:
        """``kill``: returns at once. The live map may be waiting for this call (a piece that gave no answer), so it is not held up until the
        system has taken the process away; a thread does that."""
        if not kill:
            return super().stop()
        p, log, self.proc, self._log = self.proc, self._log, None, None
        if p is None:
            return
        self.pid_path.unlink(missing_ok=True)
        p.kill()

        def reap():
            p.wait()
            for s in (p.stdin, p.stdout, log):
                try:
                    s.close()
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=reap, daemon=True).start()

    def abort(self) -> None:
        """Give up the open job; the process stays for the next one (killed when it gives no answer)."""
        if self._open is not None and self._open.get("op") != "begin" and self.alive:
            try:
                self.request({"op": "abort", "id": self._open["id"]}, self.ABORT_S)
            except WorkerError:
                pass  # it is gone or was stopped
        self._open = None


if __name__ == "__main__":
    sys.exit(serve())
