"""Command line options of L-008 (latency), the same for the replay (``live.run``) and the servers (``live.net``), and the check of a job's
settings before anything is started (standard library only: it runs before the installation):

    python3 -m live.options [--grid 10:5,10:2+fast] [--curve 3,4] [--presets preview,balanced] [--window 8] [--accel fast] ...
"""

from __future__ import annotations

import argparse
import re
import sys

from live.controls import from_preset
from recon.eval.accel_names import GROUPS, SWITCHES, canonical

FORMATS = ("full", "compact")
SESSION_PRESETS = "preview,balanced,precise"  # L-010: what a phone session may ask for


def add(ap, net: bool = False) -> None:
    g = ap.add_argument_group("latency (L-008)")
    if net:
        g.add_argument("--window", type=int, help="keyframes per call (default: the preset's)")
        g.add_argument("--stride", type=int, help="new keyframes between calls (default: the preset's)")
    g.add_argument("--accel", help="speed switches of the wrapper joined with +: fast | safe | prep | mask_threads | mask_gpu | direct | "
                                   "fp16 | channels_last | compile (recon.eval.methods.accel); off = none; default fast")
    g.add_argument("--preview", type=int, default=0, help="frames of the quick preview call between two windows, e.g. 4; 0 = off")
    g.add_argument("--preview-anchors", type=int, default=2, help="of these, the newest keyframes of the map")
    g.add_argument("--preview-every", type=int, default=1, help="preview when this many keyframes have not been shown yet")
    g.add_argument("--preview-first", type=int, default=2 if net else 0, help="with --preview: a first preview of so many keyframes before the first window (L-009); 0 = off")
    g.add_argument("--start-fast", action="store_true", help="until the first map a keyframe about every 0.4 s, also when the picture hardly changes (L-009; other keyframes, so another map)")
    g.add_argument("--kf-interval", type=float, default=0.0, help="a keyframe every so many seconds whatever the picture shows; 0 = the usual rule")
    g.add_argument("--send-max-points", type=int, default=40_000, help="points per map message; the rest follows in the next one")
    g.add_argument("--send-format", default="full", choices=FORMATS, help="full = 14 bytes per point; compact = 9 for a new, 13 for a changed one (16 bit colour)")


def settings_kw(a, net: bool = False) -> dict:
    """-> keyword arguments of ``live.controls.from_preset``."""
    out = {"accel": a.accel, "preview": a.preview, "preview_anchors": a.preview_anchors, "preview_every": a.preview_every, "kf_interval_s": a.kf_interval,
           "preview_first": a.preview_first, "start_fast": a.start_fast}
    return {**out, "window": a.window, "stride": a.stride} if net else out


def session_presets(a, **kw) -> dict:
    """L-010: name -> Settings of the presets a session may choose besides the server's own (``--session-presets``). ``--window`` / ``--stride`` belong to the server's
    own preset; everything else (previews, switches, late policy) is the same for all."""
    from live.controls import PRESETS

    names = [n.strip() for n in a.session_presets.split(",") if n.strip()]
    if any(n not in PRESETS for n in names):
        raise ValueError(f"--session-presets: only {', '.join(PRESETS)}")
    return {n: from_preset(n, **kw, **settings_kw(a)) for n in names if n != a.preset}


# ---------------------------------------------------------------------------------------------- points of the latency grid (live.lat_grid)
def parse_point(text: str) -> dict:
    head, *sw = text.strip().split("+")
    m = re.fullmatch(r"(\d+):(\d+)(?::(\d+))?", head)
    if not m:
        raise ValueError(f"grid point must start with window:stride[:long_side], got {text!r}")
    kw = {"window": int(m[1]), "stride": int(m[2]), "input_long_side": int(m[3] or 0)}
    accel = []  # a point without switches is the plain wrapper, whatever the default is
    for s in sw:
        if s in SWITCHES or s in GROUPS:
            accel.append(s)
        elif p := re.fullmatch(r"pv(\d+)(?:\.(\d+))?", s):
            kw.update(preview=int(p[1]), preview_anchors=int(p[2] or 2))
        elif s == "drop":
            kw["late_policy"] = "drop"
        elif s == "compact":
            kw["send_format"] = "compact"
        elif p := re.fullmatch(r"cap(\d+)", s):
            kw["send_max_points"] = int(p[1])
        else:
            raise ValueError(f"unknown switch {s!r} in grid point {text!r}")
    kw["accel"] = canonical("+".join(accel))
    from_preset("preview", **{k: v for k, v in kw.items() if not k.startswith("send_")})  # fail before the model is loaded
    if kw.get("send_max_points", 1) < 1:
        raise ValueError(f"capN needs N >= 1 in {text!r}")
    return {"name": text.strip(), "folder": re.sub(r"[^A-Za-z0-9]+", "_", text.strip()), "kw": kw}


def parse_points(text: str) -> list:
    out = [parse_point(p) for p in text.split(",") if p.strip()]
    if not out:
        raise ValueError("no grid points")
    if len({p["folder"] for p in out}) != len(out):
        raise ValueError("a grid point is given twice")
    return out


# ---------------------------------------------------------------------------------------------- check before a job starts
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m live.options", description="exit 2 with the reason if these settings cannot run")
    add(ap, net=True)
    ap.set_defaults(preview_first=0)  # the server's own default is passed by the job script
    ap.add_argument("--late-policy", default="wait", choices=("wait", "drop"))
    ap.add_argument("--presets", default="preview")
    ap.add_argument("--warm", type=int, default=0)
    ap.add_argument("--anchors", type=int, default=0)
    ap.add_argument("--l003-grid", default="", help="window:stride:long_side,...")
    ap.add_argument("--grid", default="")
    ap.add_argument("--grid-kf", type=float, default=0.5)
    ap.add_argument("--curve", default="")
    a = ap.parse_args(argv)
    what = ""
    try:
        first = None
        for p in a.presets.split(","):
            what = f"preset {p} with these settings"
            s = from_preset(p, warm_start=a.warm, late_policy=a.late_policy, **settings_kw(a, net=True))
            first = first or s.window
        if a.anchors:
            what = f"{a.anchors} anchors"
            from_preset("preview", anchors=a.anchors, **settings_kw(a, net=True))
        what = "points per message"
        if a.send_max_points < 1:
            raise ValueError("must be at least 1")
        for p in filter(None, a.l003_grid.split(",")):
            what = f"grid point {p}"
            n, st, side = map(int, p.split(":"))
            from_preset("preview", window=n, stride=st, input_long_side=side)
        if a.grid:
            what = "latency grid"
            parse_points(a.grid)
            from_preset("preview", kf_interval_s=a.grid_kf)
        what = "curve"
        if any(int(n) < 2 for n in filter(None, a.curve.split(","))):
            raise ValueError("a call needs at least 2 frames")
    except (ValueError, KeyError) as exc:
        print(f"{what}: {exc}", file=sys.stderr)
        return 2
    w = first
    print(f"window {w.window} stride {w.stride} accel {w.accel or 'off'} preview {w.preview or 'off'}{f' (first {w.preview_first})' if w.preview_first else ''} late policy {w.late_policy}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
