"""Command line options of L-008 (latency), the same for the replay (``live.run``) and the servers (``live.net``)."""

from __future__ import annotations

FORMATS = ("full", "compact")


def add(ap, net: bool = False) -> None:
    g = ap.add_argument_group("latency (L-008)")
    if net:
        g.add_argument("--window", type=int, help="keyframes per call (default: the preset's)")
        g.add_argument("--stride", type=int, help="new keyframes between calls (default: the preset's)")
    g.add_argument("--accel", default="", help="speed switches of the wrapper joined with +: fast | safe | prep | mask_threads | mask_gpu | direct | "
                                               "fp16 | channels_last | compile (recon.eval.methods.accel); default none")
    g.add_argument("--preview", type=int, default=0, help="frames of the quick preview call between two windows, e.g. 4; 0 = off")
    g.add_argument("--preview-anchors", type=int, default=2, help="of these, the newest keyframes of the map")
    g.add_argument("--preview-every", type=int, default=1, help="preview when this many keyframes have not been shown yet")
    g.add_argument("--kf-interval", type=float, default=0.0, help="a keyframe every so many seconds whatever the picture shows; 0 = the usual rule")
    g.add_argument("--send-max-points", type=int, default=40_000, help="points per map message; the rest follows in the next one")
    g.add_argument("--send-format", default="full", choices=FORMATS, help="full = 14 bytes per point; compact = 9 (new points: no id, 16 bit colour)")


def settings_kw(a, net: bool = False) -> dict:
    """-> keyword arguments of ``live.controls.from_preset``."""
    out = {"accel": a.accel, "preview": a.preview, "preview_anchors": a.preview_anchors, "preview_every": a.preview_every, "kf_interval_s": a.kf_interval}
    return {**out, "window": a.window, "stride": a.stride} if net else out
