"""Write virtual captures as the user's ``_inbox/<YYYYMMDD>_<device>/`` day folders; truth goes elsewhere.

Layout (``root`` = a fake ``PATCHWORK_data``)::

    sessions/_inbox/20261130_iph13mini/   IMG_0401.MOV ... 261130110730.zip  20261130_iph13mini_track.gpx  memo.txt
    admin/contributors.json
    _truth/shots/<day>/<file>.json        place, method, true camera path (ENU), intrinsics, defects  (never in _inbox)
    _truth/previews/<day>/<file>.png      first upright frame (report)
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PIL import Image

from recon.tests import synth
from tools.sim import capture
from tools.sim.capture import GpxOpts, Shot

VIDEO_FPS = 4.0  # container frame rate of the virtual phone (extraction is 2 fps, ADR 3.8)


def day_key(sh: Shot, device: str = "iph13mini") -> str:
    from datetime import timedelta

    return (sh.start_utc + timedelta(hours=capture.TZ_OFFSET_H)).strftime("%Y%m%d") + "_" + device


def materialize(shots: list[Shot], root: Path, rng, *, day_gpx: dict | None = None, day_device: dict | None = None,
                no_memo_line: set = frozenset(), extra_lines: dict | None = None) -> dict:
    """Render and write every shot. ``day_gpx``: day -> GpxOpts or None (no GPX file). Returns {day: [shots]}."""
    root = Path(root)
    inbox = root / "sessions" / "_inbox"
    truth = root / "_truth"
    synth.make_contributors(root / "admin" / "contributors.json", who=("p-sim7k2m9q", "p-8h2c5v1n"))
    days: dict[str, list[Shot]] = defaultdict(list)
    for sh in shots:
        days[day_key(sh, (day_device or {}).get(day_key(sh), "iph13mini"))].append(sh)
    for day, lst in days.items():
        d = inbox / day
        d.mkdir(parents=True, exist_ok=True)
        tdir = truth / "shots" / day
        tdir.mkdir(parents=True, exist_ok=True)
        pdir = truth / "previews" / day
        pdir.mkdir(parents=True, exist_ok=True)
        for sh in lst:
            if sh.kind == "video":
                if (d / sh.file).exists():
                    continue
                tr = capture.write_video(d / sh.file, sh, VIDEO_FPS, rng)
                Image.fromarray(tr.pop("mid_frame")).save(pdir / (sh.file + ".png"))
                tr.pop("first_frame")
                c2w = np.asarray(tr["c2w_enu"])
                step = int(VIDEO_FPS)
                sh.truth.update(tr)
                sh.truth["cam_enu_1hz"] = c2w[::step, :3, 3].tolist()
            elif sh.kind == "nerfcapture":
                sh.truth.update(capture.write_nerfcapture(d / sh.file, sh))
                sh.truth["cam_enu_1hz"] = [[0.0, 0.0, 0.0]]
            rec = {"file": sh.file, "kind": sh.kind, "place": sh.place.key, "scene": sh.place.scene, "method": sh.method,
                   "block": sh.block, "tags": sh.tags, "start_utc": sh.start_utc.isoformat(), "duration_s": sh.duration_s,
                   "lat": sh.place.lat, "lon": sh.place.lon, "indoor": sh.place.indoor, "defects": asdict(sh.defects),
                   "memo": sh.memo, **{k: v for k, v in sh.truth.items() if k not in ("cam_enu_1hz",)}}
            (tdir / (sh.file + ".json")).write_text(json.dumps(rec, default=float), encoding="utf-8")
        opts = (day_gpx or {}).get(day, GpxOpts())
        if opts is not None:
            pts = capture.gpx_points_for(lst, rng)
            capture.write_gpx(d / f"{day}_track.gpx", pts, opts, rng)
        lines = [capture.memo_line(sh.memo) for sh in lst if sh.file not in no_memo_line]
        lines += (extra_lines or {}).get(day, [])
        (d / "memo.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dict(days)
