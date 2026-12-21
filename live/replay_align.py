"""Replay the window -> map alignment on RECORDED window poses (``window_poses.json`` of a ``--diag`` run): no model, no GPU.

    python -m live.replay_align window_poses_a.json [window_poses_b.json ...] [--json out.json]

Prints ATE % (path length) and ARE for every rule of ``live.map.ALIGN_MODES`` that needs poses and point ranges only (the files
hold no points, so ``points`` is left out), plus evaluation-only variants of the "less chaining" idea (L-004 candidate b):

* ``target_mean``  : the shared keyframes' target pose is the mean over all windows that saw them, not the first one only;
* ``joint``        : all windows solved together (generalised Procrustes over every shared keyframe) = what any smoothing over
  the last K windows could reach at best with this rule. It uses future windows, so it is no live result.

``oracle`` = every window put on the reference by itself. The numbers belong to the recorded run's settings (resolution,
window / stride).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from live.diagnose import replay, stitch
from live.evaluate import trajectory_metrics
from live.map import ALIGN_MODES, align_window
from recon.eval.metrics.pose import Alignment, chordal_rotation

POSE_MODES = tuple(m for m in ALIGN_MODES if m != "points")


def load(path: Path) -> tuple[list, dict]:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    raw = [{"ids": w["ids"], "new": w["new"], "c2w": {f: np.asarray(T, float) for f, T in zip(w["ids"], w["c2w"])},
            "ranges": {int(k): float(v) for k, v in w["ranges"].items()}, "grid": None} for w in d["windows"]]
    return raw, {int(k): np.asarray(v, float) for k, v in d["reference"].items()}


def _mean_pose(Ts: list) -> np.ndarray:
    T = np.eye(4)
    T[:3, :3] = chordal_rotation(np.tile(np.eye(3), (len(Ts), 1, 1)), np.stack([x[:3, :3] for x in Ts]))
    T[:3, 3] = np.mean([x[:3, 3] for x in Ts], axis=0)
    return T


def _apply(a: Alignment, w: dict) -> dict:
    return dict(zip(w["ids"], a.apply_poses(np.stack([w["c2w"][f] for f in w["ids"]]))))


def replay_target_mean(raw: list, mode: str) -> dict:
    seen, rng, first = {}, {}, {}
    for w in raw:
        a = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False)
        if seen:
            a, _ = align_window(w["c2w"], {f: _mean_pose(v) for f, v in seen.items()}, mode=mode, win_range=w["ranges"],
                                glob_range={f: float(np.exp(np.mean(v))) for f, v in rng.items()})
        for f, T in _apply(a, w).items():
            seen.setdefault(f, []).append(T)
            if f in w["ranges"]:
                rng.setdefault(f, []).append(np.log(a.s * w["ranges"][f]))
            first.setdefault(f, T)
    return first


def replay_joint(raw: list, mode: str, iters: int = 200) -> dict:
    ident = Alignment(1.0, np.eye(3), np.zeros(3), "identity", False)
    glob = replay_target_mean(raw, mode)
    sims = [ident] + [align_window(w["c2w"], glob, mode="centres")[0] for w in raw[1:]]
    for _ in range(iters):
        seen, rng = {}, {}
        for w, a in zip(raw, sims):
            for f, T in _apply(a, w).items():
                seen.setdefault(f, []).append(T)
                if f in w["ranges"]:
                    rng.setdefault(f, []).append(np.log(a.s * w["ranges"][f]))
        glob = {f: _mean_pose(v) for f, v in seen.items()}
        gr = {f: float(np.exp(np.mean(v))) for f, v in rng.items()}
        shared = {f: T for f, T in glob.items() if len(seen[f]) > 1}
        sims = [ident] + [align_window(w["c2w"], shared, mode=mode, win_range=w["ranges"], glob_range=gr)[0] for w in raw[1:]]
    return glob


def table(path: Path) -> dict:
    raw, ref = load(path)

    def m(g):
        r = trajectory_metrics(g, ref)
        return {"ate_pct": r["ate_pct"], "are_deg": r["are_deg"]}

    out = {}
    for mode in POSE_MODES:
        g, infos = replay(raw, mode)
        out[mode] = m(g)
        picks = [i["scale_cues"]["picked"] for i in infos if i.get("scale_cues")]
        if mode == "auto":
            out[mode]["picked"] = {k: picks.count(k) for k in sorted(set(picks))}
    for mode in ("centres+depth", "auto"):
        out[f"{mode} target_mean"] = m(replay_target_mean(raw, mode))
        out[f"{mode} joint"] = m(replay_joint(raw, mode))
    for part in ("scale", "rotation"):
        out[f"ref_{part}"] = m(replay(raw, "centres+depth", ref, part)[0])
    out["oracle"] = m(stitch(raw, ref))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.replay_align")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    res = {str(f): table(f) for f in a.files}
    names = [f.stem.replace("window_poses_", "") if f.stem != "window_poses" else f"{f.parent.parent.name}/{f.parent.name}" for f in a.files]
    print("| rule | " + " | ".join(f"{n} ATE % / ARE deg" for n in names) + " |")
    print("|---|" + "---|" * len(names))
    for k in next(iter(res.values())):
        print(f"| {k} | " + " | ".join(f"{r[k]['ate_pct']:.3f} / {r[k]['are_deg']:.2f}" for r in res.values()) + " |")
    for n, r in zip(names, res.values()):
        print(f"auto, scale cue picked ({n}): {r['auto'].get('picked')}")
    if a.json:
        a.json.write_text(json.dumps(res, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
