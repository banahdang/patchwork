"""Sample plan of p0_eval 3.2, single-region branch (HD-30/31), as virtual captures.

pilot 10 (D1-V S1,S3,S9 x M1,M2 = 6; D1-N S1,S9 = 2; 4K S1,S3 M1 = 2) + P1 24 (S1-S4 x M1-M3 x 2 places)
+ 1G 8 (S1-S4 M1, 2 new places each) + 1N 4 (D1-N S1,S3,S9,S11 after M3, HD-15) + P2 12 (S5,S7,S9,S11)
+ P3 9 (S6,S8,S10) = 67 captures. All in se-malmo; Lund captures are ``area=lund`` (HD-31).
Place coordinates are approximate real spots near Malmo / Lund; the scenes themselves are synthetic.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from tools.sim import world
from tools.sim.capture import Defects, Intr, Shot

WHO = "p-sim7k2m9q"
# key, scene, lat, lon, memo area
PLACES = [
    # pilot
    ("pilot-alley", "S1", 55.6001, 13.0002, "davidshall"),
    ("pilot-facade", "S3", 55.6012, 13.0061, "triangeln"),
    ("pilot-room", "S9", 55.5953, 13.0004, "home-a"),
    # priority 1: two places per scene, >= 500 m apart (p0_eval 3.2 single-region branch)
    ("p1-alley-a", "S1", 55.6066, 12.9990, "gamla-staden"),
    ("p1-alley-b", "S1", 55.5905, 13.0080, "mollevangen"),
    ("p1-plaza-a", "S2", 55.6046, 12.9988, "lilla-torg"),
    ("p1-plaza-b", "S2", 55.5912, 13.0105, "mollevangstorget"),
    ("p1-facade-a", "S3", 55.6090, 13.0002, "centralen"),
    ("p1-facade-b", "S3", 55.5980, 13.0010, "operan"),
    ("p1-street-a", "S4", 55.6000, 12.9850, "regementsgatan"),
    ("p1-street-b", "S4", 55.5970, 13.0150, "amiralsgatan"),
    # 1G: new places, >= 500 m from the priority-1 places of the same scene (Lund ones: area=lund, HD-31)
    ("g-alley-lund", "S1", 55.7040, 13.1935, "lund"),
    ("g-alley-vh", "S1", 55.6130, 12.9780, "vastra-hamnen"),
    ("g-plaza-lund", "S2", 55.7047, 13.1910, "lund"),
    ("g-plaza-varn", "S2", 55.6040, 13.0210, "varnhem"),
    ("g-facade-lund", "S3", 55.7030, 13.1960, "lund"),
    ("g-facade-hyllie", "S3", 55.5640, 12.9750, "hyllie"),
    ("g-street-lund", "S4", 55.7065, 13.1870, "lund"),
    ("g-street-foren", "S4", 55.5935, 13.0040, "foreningsgatan"),
    # priority 2 and 3
    ("p2-lot", "S5", 55.6200, 13.0050, "norra-hamnen"),
    ("p2-night", "S7", 55.6052, 12.9968, "gamla-staden"),
    ("p2-room", "S9", 55.5950, 13.0000, "home-b"),
    ("p2-corridor-lund", "S11", 55.7110, 13.2100, "lund"),
    ("p3-park", "S6", 55.5920, 12.9930, "pildammsparken"),
    ("p3-glass", "S8", 55.6080, 12.9950, "malmo-live"),
    ("p3-hall", "S10", 55.6092, 13.0005, "centralen-hall"),
]


def places(seed: int = 11) -> dict:
    return {k: world.build_place(k, sc, la, lo, seed + i) for i, (k, sc, la, lo, _) in enumerate(PLACES)}


def area_of(key: str) -> str:
    return next((a for k, _, _, _, a in PLACES if k == key), key)


def dist_m(a, b) -> float:
    la1, lo1 = math.radians(a[0]), math.radians(a[1])
    la2, lo2 = math.radians(b[0]), math.radians(b[1])
    x = (lo2 - lo1) * math.cos(0.5 * (la1 + la2))
    return 6_371_000 * math.hypot(x, la2 - la1)


def _utc(day: str, hh: int, mm: int) -> datetime:
    """Local Stockholm (CET, +1) wall time -> UTC."""
    y, m, d = int(day[:4]), int(day[4:6]), int(day[6:])
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc) - timedelta(hours=1)


class Builder:
    def __init__(self, P: dict, dur_s: float):
        self.P = P
        self.dur = dur_s
        self.shots: list[Shot] = []
        self.counter = 400

    def fname(self, kind: str, start: datetime) -> str:
        if kind == "nerfcapture":
            loc = start + timedelta(hours=1)
            return loc.strftime("%y%m%d%H%M%S") + ".zip"
        self.counter += 1
        return f"IMG_{self.counter:04d}.MOV"

    def add(self, block, key, method, start, kind="video", intr=None, defects=None, tags=(), memo=None, dur=None):
        pl = self.P[key]
        d = defects or Defects()
        if pl.night:
            d.gain, d.noise_sigma = 0.18, 7.0
        if method == "M3" and d.motion_blur == 1:
            d.motion_blur = 3  # walking: motion blur
        if method == "M2":
            d.exposure_drift = max(d.exposure_drift, 0.15)
        sh = Shot(self.fname(kind, start), kind, pl, method, start, dur or (self.dur if kind == "video" else 16.0),
                  defects=d, intr=intr or Intr(), block=block, tags=list(tags))
        loc = start + timedelta(hours=1)
        sh.memo = {"file": sh.file, "scene": pl.scene, "method": method, "len": 15, "env": "indoor" if pl.indoor else "outdoor",
                   "region": "se-malmo", "area": area_of(key), "stab": d.stab if kind == "video" else None,
                   "app": "blackmagic" if kind == "video" else "nerfcapture", "who": WHO, "start": loc.strftime("%H:%M"),
                   "note": f"SIMULATED T-011 {block} {key}"}
        if memo:
            sh.memo.update(memo)
        self.shots.append(sh)
        return sh

    def place_visit(self, block, key, day, hh, mm, methods=("M1", "M2", "M3"), nc=False, intr=None, tags=()):
        """HD-15: M1 -> M2 -> M3 within 10 minutes, D1-N right after M3 back at the M1 spot."""
        t = _utc(day, hh, mm)
        for m in methods:
            self.add(block, key, m, t, intr=intr, tags=tags)
            t += timedelta(minutes=2, seconds=30)
        if nc:
            self.add("1N" if block != "pilot" else "pilot", key, "M1", t, kind="nerfcapture", tags=tags)


def sample_plan(P: dict, dur_s: float = 16.0) -> list[Shot]:
    b = Builder(P, dur_s)
    # pilot (11-29)
    b.place_visit("pilot", "pilot-alley", "20261129", 10, 0, ("M1", "M2"), nc=True)
    b.place_visit("pilot", "pilot-facade", "20261129", 10, 40, ("M1", "M2"))
    b.place_visit("pilot", "pilot-room", "20261129", 12, 0, ("M1", "M2"), nc=True)
    for key, (hh, mm) in (("pilot-alley", (10, 20)), ("pilot-facade", (10, 55))):  # 4K comparison, same place
        b.add("pilot-4K", key, "M1", _utc("20261129", hh, mm), intr=Intr().scaled(2.0), tags=["4K"])
    # priority 1: place a on 11-30, place b on 12-01; 1N S1/S3 with place a
    for day, suf in (("20261130", "a"), ("20261201", "b")):
        for i, sc in enumerate(("alley", "plaza", "facade", "street")):
            nc = suf == "a" and sc in ("alley", "facade")
            b.place_visit("P1", f"p1-{sc}-{suf}", day, 10 + i, 0, nc=nc)
    # 1G: M1 only, new places (Lund 12-02, Malmo 12-03)
    for i, key in enumerate(("g-alley-lund", "g-plaza-lund", "g-facade-lund", "g-street-lund")):
        b.place_visit("1G", key, "20261202", 11 + i // 3, 20 * (i % 3), ("M1",))
    for i, key in enumerate(("g-alley-vh", "g-plaza-varn", "g-facade-hyllie", "g-street-foren")):
        b.place_visit("1G", key, "20261203", 10 + i, 0, ("M1",))
    # priority 2 (12-04; night 12-05 evening, HD-27: after dusk + 30 min) with 1N S9 / S11
    b.place_visit("P2", "p2-lot", "20261204", 10, 0)
    b.place_visit("P2", "p2-room", "20261204", 12, 0, nc=True)
    b.place_visit("P2", "p2-corridor-lund", "20261204", 14, 0, nc=True)
    b.place_visit("P2", "p2-night", "20261205", 17, 30)
    # priority 3 (12-06)
    b.place_visit("P3", "p3-park", "20261206", 10, 0)
    b.place_visit("P3", "p3-glass", "20261206", 11, 0)
    b.place_visit("P3", "p3-hall", "20261206", 12, 0)
    return b.shots


def block_counts(shots) -> dict:
    out: dict[str, int] = {}
    for s in shots:
        out[s.block] = out.get(s.block, 0) + 1
    return out


def check_separation(min_m: float = 500.0) -> list[str]:
    """p0_eval 3.2 single-region rule: P1 places of a scene >= 500 m apart; 1G places >= 500 m from P1 places of that scene."""
    rows = {k: (sc, (la, lo)) for k, sc, la, lo, _ in PLACES}
    bad = []
    for sc in ("S1", "S2", "S3", "S4"):
        p1 = [k for k in rows if k.startswith("p1-") and rows[k][0] == sc]
        g = [k for k in rows if k.startswith("g-") and rows[k][0] == sc]
        if dist_m(rows[p1[0]][1], rows[p1[1]][1]) < min_m:
            bad.append(f"{sc}: P1 places {p1} closer than {min_m} m")
        for x in g:
            for y in p1:
                if dist_m(rows[x][1], rows[y][1]) < min_m:
                    bad.append(f"{sc}: 1G {x} is {dist_m(rows[x][1], rows[y][1]):.0f} m from {y}")
    return bad
