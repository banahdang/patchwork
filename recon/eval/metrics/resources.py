"""Speed, GPU memory and output size (SPD-1..5).

* Stage timer: ``time.perf_counter`` with ``torch.cuda.synchronize()`` at each stage
  boundary when torch + CUDA are present (p0_eval 5.1 SPD-2).
* GPU memory: NVML sampled at 10 Hz in a thread for this process (primary) and
  ``torch.cuda.max_memory_allocated`` (secondary). Both are optional: on a CPU-only
  machine the fields stay ``None``.
* Sizes in MiB (2**20 bytes).
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

MIB = float(1 << 20)
GIB = float(1 << 30)


def _cuda_sync():
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.synchronize()
    except Exception:
        pass


class StageTimer:
    def __init__(self):
        self.stages: dict[str, float] = {}
        self._t0 = None

    @contextmanager
    def stage(self, name: str):
        _cuda_sync()
        t0 = time.perf_counter()
        try:
            yield
        finally:
            _cuda_sync()
            self.stages[name] = self.stages.get(name, 0.0) + time.perf_counter() - t0

    def total(self, names) -> float:
        return float(sum(self.stages.get(n, 0.0) for n in names))


class GpuMemSampler:
    """Peak GPU memory of this process via NVML at ``hz`` (falls back to device-wide used memory)."""

    def __init__(self, hz: float = 10.0, device_index: int = 0):
        self.hz = hz
        self.idx = device_index
        self.peak_bytes: Optional[int] = None
        self.mode = None
        self._stop = threading.Event()
        self._thread = None

    def _sample(self, nv, h) -> Optional[int]:
        pid = os.getpid()
        try:
            procs = nv.nvmlDeviceGetComputeRunningProcesses(h)
            for p in procs:
                if p.pid == pid and p.usedGpuMemory is not None:
                    self.mode = "nvml_process"
                    return int(p.usedGpuMemory)
        except Exception:
            pass
        try:
            self.mode = self.mode or "nvml_device_used"
            return int(nv.nvmlDeviceGetMemoryInfo(h).used)
        except Exception:
            return None

    def _run(self):
        try:
            import pynvml as nv

            nv.nvmlInit()
            h = nv.nvmlDeviceGetHandleByIndex(self.idx)
        except Exception:
            return
        while not self._stop.is_set():
            v = self._sample(nv, h)
            if v is not None:
                self.peak_bytes = max(self.peak_bytes or 0, v)
            self._stop.wait(1.0 / self.hz)
        try:
            nv.nvmlShutdown()
        except Exception:
            pass

    def __enter__(self):
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats()
        except Exception:
            pass
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        return False

    def result(self) -> dict:
        torch_peak = None
        try:
            import torch

            if torch.cuda.is_available():
                torch_peak = torch.cuda.max_memory_allocated() / GIB
        except Exception:
            pass
        return {
            "nvml": self.peak_bytes / GIB if self.peak_bytes is not None else None,
            "nvml_mode": self.mode,
            "torch": torch_peak,
        }


def file_mib(path) -> Optional[float]:
    p = Path(path)
    return p.stat().st_size / MIB if p.is_file() else None


def env_info() -> dict:
    """GPU name, driver, CUDA, torch version (whatever is available) for the result JSON."""
    info = {"gpu": None, "driver": None, "cuda": None, "torch": None, "container_digest": os.environ.get("PATCHWORK_CONTAINER_DIGEST"),
            "hostname_hash": None, "python": None}
    import platform
    import hashlib

    info["python"] = platform.python_version()
    info["hostname_hash"] = hashlib.sha256(platform.node().encode()).hexdigest()[:12]
    try:
        import torch

        info["torch"] = torch.__version__
        info["cuda"] = torch.version.cuda
        if torch.cuda.is_available():
            info["gpu"] = torch.cuda.get_device_name(0)
    except Exception:
        pass
    try:
        import pynvml as nv

        nv.nvmlInit()
        d = nv.nvmlSystemGetDriverVersion()
        info["driver"] = d.decode() if isinstance(d, bytes) else d
        if info["gpu"] is None:
            n = nv.nvmlDeviceGetName(nv.nvmlDeviceGetHandleByIndex(0))
            info["gpu"] = n.decode() if isinstance(n, bytes) else n
        nv.nvmlShutdown()
    except Exception:
        pass
    return info
