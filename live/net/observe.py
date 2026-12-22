"""Follow a running pipeline: every window call (``ObservedCaller``) and every map update (``run_live(on_update=...)``, L-007)."""

from __future__ import annotations

from typing import Callable, Optional

from live import pipeline
from live.net.timing import server_ms
from live.window import WindowCaller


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


def run_observed(source, settings, caller, on_update: Callable, **kw):
    """``on_update(state, update)`` runs in the pipeline thread after each update that left a non-empty map."""
    return pipeline.run_live(source, settings, caller, on_update=on_update, **kw)
