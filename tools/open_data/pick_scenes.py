"""Pick 6-9 DL3DV-Benchmark scenes for the T-013 open-data rehearsal from a label CSV.

    python -m tools.open_data.pick_scenes                                   # public labels shipped here
    python -m tools.open_data.pick_scenes --meta benchmark-meta.csv         # a meta file read after accepting the terms
    python -m tools.open_data.pick_scenes --outdoor 5 --indoor 3 --out picks.csv

Rules (deterministic; ties broken by hash):
  * only scenes with a known environment (indoor/outdoor or bd/unbd) and a phone device (iPhone/Pixel/Samsung);
    drones and unknown devices are left out because P0 is about phone captures;
  * duration 55-160 s (DL3DV videos; we keep 60/120 frames spread over the whole video);
  * per environment: one "stress" scene (absolute reflection or absolute transparency), the others "normal"
    (no absolute reflection/transparency, natural light preferred outdoors), at most one scene per category and,
    while possible, one per category group;
  * iPhone captures score higher (closest to the project's iPhone 13 mini); outdoors, street-like categories
    (street view, square, bus stop, city hall, landmark, residential) score higher (closest to S1-S4).
Column names are matched loosely (see ALIASES) so a meta CSV from the gated repo can be used as is.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALIASES = {
    "hash": ["hash", "scene", "scene_hash", "id"],
    "environment": ["environment", "indoor_outdoor", "scene_type", "env"],
    "bounded": ["bounded", "bd_unbd", "boundary"],
    "reflection": ["reflection", "reflective"],
    "transparency": ["transparency", "transparent"],
    "lighting": ["lighting", "light"],
    "category": ["category", "scene_category"],
    "category_group": ["category_group", "group", "main_category"],
    "device": ["device", "camera", "capture_device"],
    "duration_s": ["duration_s", "duration"],
}
# outdoor categories closest to P0's street / building scenes (S1-S4) get a bonus
STREET_LIKE = ("street view", "square", "bus stops", "city halls", "landmarks", "residential area", "street")
PHONES = ("iphone", "pixel", "samsung", "sumsung", "galaxy")


def load(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return []
    keys = {k.lower().strip(): k for k in rows[0]}
    out = []
    for r in rows:
        o = {}
        for want, names in ALIASES.items():
            src = next((keys[n] for n in names if n in keys), None)
            o[want] = (r.get(src) or "").strip() if src else ""
        out.append(o)
    return out


def env_of(r: dict) -> str:
    e = r["environment"].lower()
    if e in ("indoor", "outdoor"):
        return e
    return {"bd": "indoor", "unbd": "outdoor"}.get(r["bounded"].lower(), "")


def norm(v: str) -> str:
    return v.lower().replace("-", " ").strip()


def is_stress(r: dict) -> bool:
    return norm(r["reflection"]).startswith("abs reflection") or norm(r["transparency"]).startswith("abs transparent")


def score(r: dict, env: str) -> float:
    s = 0.0
    rf, tr, li = norm(r["reflection"]), norm(r["transparency"]), norm(r["lighting"])
    s += {"abs nonreflection": 2, "somehow nonreflection": 1}.get(rf, 0)
    s += {"abs nontransparent": 1, "somehow nontransparent": 0.5}.get(tr, 0)
    if env == "outdoor" and li == "nlight":
        s += 1
    if "iphone" in r["device"].lower():
        s += 1
    if env == "outdoor" and norm(r["category"]) in STREET_LIKE:
        s += 1
    try:
        d = float(r["duration_s"])
        s += 0.5 if 60 <= d <= 110 else 0
    except ValueError:
        pass
    return s


def scene_code(env: str, r: dict) -> str:
    if env == "indoor":
        return "S10"
    return "S8" if norm(r["reflection"]).startswith("abs reflection") else "S1"


def pick(rows: list[dict], n_out: int, n_in: int, within: set[str] | None = None) -> list[dict]:
    pool = []
    for r in rows:
        env = env_of(r)
        if not env or (within and r["hash"] not in within):
            continue
        if not any(p in r["device"].lower() for p in PHONES):
            continue
        try:
            if not 55 <= float(r["duration_s"]) <= 160:
                continue
        except ValueError:
            continue
        pool.append({**r, "env": env})
    chosen = []
    for env, n in (("outdoor", n_out), ("indoor", n_in)):
        if n <= 0:
            continue
        cand = [r for r in pool if r["env"] == env]
        stress = sorted((r for r in cand if is_stress(r)), key=lambda r: (-score(r, env), r["hash"]))
        normal = sorted((r for r in cand if not is_stress(r)), key=lambda r: (-score(r, env), r["hash"]))
        picked, cats, groups = [], set(), set()
        if stress:
            picked.append({**stress[0], "role": f"{env}-stress"})
            cats.add(stress[0]["category"])
            groups.add(stress[0]["category_group"])
        for strict in (True, False):
            for r in normal:
                if len(picked) >= n:
                    break
                if r["hash"] in {p["hash"] for p in picked} or r["category"] in cats or (strict and r["category_group"] in groups):
                    continue
                picked.append({**r, "role": f"{env}-normal"})
                cats.add(r["category"])
                groups.add(r["category_group"])
        chosen += picked[:n]
    for r in chosen:
        r["scene_code"] = scene_code(r["env"], r)
        r["score"] = f"{score(r, r['env']):.1f}"
    return chosen


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.pick_scenes")
    ap.add_argument("--meta", type=Path, default=HERE / "dl3dv_labels_public.csv")
    ap.add_argument("--within", type=Path, default=HERE / "dl3dv_benchmark_hashes.txt", help="restrict to these hashes ('' = all)")
    ap.add_argument("--outdoor", type=int, default=5)
    ap.add_argument("--indoor", type=int, default=3)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    within = set(a.within.read_text().split()) if a.within and str(a.within) and a.within.is_file() else None
    picks = pick(load(a.meta), a.outdoor, a.indoor, within)
    cols = ["hash", "role", "env", "scene_code", "category", "category_group", "reflection", "transparency", "lighting", "device", "duration_s", "score"]
    w = csv.DictWriter(open(a.out, "w", newline="") if a.out else sys.stdout, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(picks)
    print("SCENES=" + ",".join(r["hash"] for r in picks), file=sys.stderr)
    if len(picks) < a.outdoor + a.indoor:
        print(f"WARNING: only {len(picks)} scenes matched (labels missing?)", file=sys.stderr)
    return 0 if picks else 1


if __name__ == "__main__":
    sys.exit(main())
