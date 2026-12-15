"""Build dl3dv_labels_public.csv from DL3DV's PUBLIC GitHub files (no Hugging Face access needed).

    git clone --depth 1 https://github.com/DL3DV-10K/Dataset.git /tmp/dl3dv_repo
    python -m tools.open_data.make_labels --repo /tmp/dl3dv_repo --benchmark tools/open_data/dl3dv_benchmark_hashes.txt \
        --out tools/open_data/dl3dv_labels_public.csv

Sources (read 2026-12-15):
  visualize/index.html  per-scene labels of 4,000 scenes (batch, bd/unbd, reflection, transparency, lighting,
                        category, category group, device)
  cache/DL3DV-valid.csv hash, sensitivity label, batch, duration (s)
The Benchmark hash list (140) is the folder list of hf://datasets/DL3DV/DL3DV-Benchmark (visible without the terms).
'bd' / 'unbd' (bounded / unbounded) is used as the indoor / outdoor proxy; DL3DV's README says each video is labelled
indoor/outdoor, reflection, transparency and lighting. Scenes without a public label keep empty label columns.
"""

from __future__ import annotations

import argparse
import csv
import html
import re
from pathlib import Path

COLS = ["hash", "in_benchmark", "batch", "bounded", "environment", "reflection", "transparency", "lighting", "category",
        "category_group", "device", "duration_s", "sensitivity", "label_source"]


def norm(v: str) -> str:
    v = html.unescape(v).strip()
    return "" if v.lower() == "nan" else v.replace("-", " ") if v.split("-")[0] in ("abs", "somehow") else v


def parse_visualize(text: str) -> dict[str, list[str]]:
    rows = re.findall(r"<figcaption>([0-9a-f]{64})</figcaption>.*?((?:<td>[^<]*</td>\s*)+)", text, re.S)
    return {h: re.findall(r"<td>([^<]*)</td>", tds) for h, tds in rows}


def build(repo: Path, bench: list[str]) -> list[dict]:
    lab = parse_visualize((repo / "visualize" / "index.html").read_text(encoding="utf-8"))
    with open(repo / "cache" / "DL3DV-valid.csv", newline="", encoding="utf-8") as f:
        dur = {r["hash"]: r for r in csv.DictReader(f)}
    out = []
    for h in bench:
        v = [norm(x) for x in lab.get(h, [])] + [""] * 8
        d = dur.get(h, {})
        bd = v[1]
        out.append({"hash": h, "in_benchmark": "1", "batch": v[0] or d.get("batch", ""), "bounded": bd,
                    "environment": {"bd": "indoor", "unbd": "outdoor"}.get(bd, ""), "reflection": v[2], "transparency": v[3],
                    "lighting": v[4], "category": v[5], "category_group": v[6], "device": v[7],
                    "duration_s": f"{float(d['duration']):.1f}" if d.get("duration") else "", "sensitivity": d.get("sensibility label", ""),
                    "label_source": "github DL3DV-10K/Dataset visualize/index.html" if h in lab else ""})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, type=Path)
    ap.add_argument("--benchmark", required=True, type=Path, help="one scene hash per line")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    bench = [x.strip() for x in a.benchmark.read_text().split() if re.fullmatch(r"[0-9a-f]{64}", x.strip())]
    rows = build(a.repo, bench)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    print(f"{a.out}: {len(rows)} scenes, {sum(1 for r in rows if r['label_source'])} with public labels")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
