"""Run the unchanged pipeline (``live.pipeline.run_live``) and be told about every window call and map update.

``run_live`` has no update callback yet. Until it has one (``on_update``, listed for HUB in the L-006 report), the
module function ``live.pipeline.snapshot``, which the loop calls right after each map update, is wrapped for the
duration of the run. The wrapper only reads; the run's result is the same (``tests/test_net_e2e.py`` compares digests).
"""

from __future__ import annotations

import inspect
import threading
from typing import Callable, Optional

from live import pipeline
from live.net.timing import server_ms
from live.window import WindowCaller

_LOCK = threading.Lock()  # one observed run per process: the wrapped function is a module global


class ObservedCaller(WindowCaller):
    """``WindowCaller`` that reports when a call starts and ends (server clock, ms)."""

    on_call: Optional[Callable] = None

    def call(self, frames, index):
        t0 = server_ms()
        if self.on_call:
            self.on_call("start", index, t0, None)
        res = super().call(frames, index)
        self.last_start = t0
        if self.on_call:
            self.on_call("end", index, server_ms(), res)
        return res


def run_observed(source, settings, caller, on_update: Callable, snapshot_cap: int = pipeline.SNAPSHOT_POINTS):
    """``on_update(state, update)`` runs in the pipeline thread after each update that left a non-empty map."""
    if "on_update" in inspect.signature(pipeline.run_live).parameters:
        return pipeline.run_live(source, settings, caller, snapshot_cap=snapshot_cap, on_update=on_update)
    if not callable(getattr(pipeline, "snapshot", None)):
        raise RuntimeError("live.pipeline has neither run_live(on_update=...) nor snapshot(): live.net cannot follow the map")
    with _LOCK:
        orig = pipeline.snapshot

        def wrapped(state, update, *a, **kw):
            on_update(state, update)
            return orig(state, update, *a, **kw)

        pipeline.snapshot = wrapped
        try:
            return pipeline.run_live(source, settings, caller, snapshot_cap=snapshot_cap)
        finally:
            pipeline.snapshot = orig
