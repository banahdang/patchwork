"""What a map update costs on the way out (L-008): the message a phone would get, built by the replay too.

``map_snapshot`` is the copy the server hands to its sender; ``Publisher`` builds the same messages without a phone, so that the
replay reports the same field (``publish``: seconds, points, bytes) as the network path. A map message holds only the difference
to the one before (``live.net.protocol.DeltaEncoder``).
"""

from __future__ import annotations

import time

from live.net import protocol as P


def map_snapshot(st, update: int, t_ready: float = 0.0) -> P.MapSnapshot:
    """The confirmed map as it is shown (points that pass the settings' filters), copied in the pipeline thread."""
    rec, g, mp = st.windows[-1], st.gmap, st.settings.map
    conf = g.confidence()
    m = (conf >= mp.conf_min) & (g.n_views >= mp.min_views)
    a = rec.get("alignment") or {}
    state = "failed" if rec["status"] != "OK" else ("degraded" if a.get("degenerate") else "ok")
    return P.MapSnapshot(update, g.keys[m].copy(), g.points()[m], g.colors()[m], conf[m], float(g.voxel), dict(st.glob_c2w),
                         {"state": state, "n_keyframes": len(st.keyframes), "n_updates": len(st.windows), "newest_frame": max(st.glob_c2w)}, t_ready)


class Publisher:
    def __init__(self, max_points: int = 40_000, fmt: str = "full"):
        self.enc, self.fmt = P.DeltaEncoder(max_points, fmt), fmt

    def update(self, st, index: int) -> dict:
        t = time.perf_counter()
        s, n, size, parts, done = map_snapshot(st, index), 0, 0, 0, False
        while not done:
            h, payload, done = self.enc.encode(s)
            size += len(P.pack(h, payload))
            n, parts = n + h["n"], parts + 1
        return {"s": time.perf_counter() - t, "points": n, "points_shown": len(s.keys), "bytes": size, "messages": parts}

    def preview(self, layer: dict) -> dict:
        t = time.perf_counter()
        h, payload = P.encode_preview(layer)
        return {"s": time.perf_counter() - t, "points": h["n"], "bytes": len(P.pack(h, payload)), "messages": 1}
