"""python -m recon.eval {run|report|synth|sfm|demo} [args...]

  run     sessions -> methods -> metrics (JSON + CSV)          (recon/eval/run_all.py)
  report  results folder -> self-contained HTML comparison     (recon/eval/report/build.py)
  synth   build the synthetic test scene + session (CPU)       (recon/eval/synth_scene.py)
  sfm     reference SfM (GLOMAP + COLMAP via pycolmap) only     (recon/eval/sfm.py)
  demo    synth + run SYN-* methods + report, all on CPU
"""

from __future__ import annotations

import sys


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if len(sys.argv) >= 2 else 2
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == "run":
        from recon.eval.run_all import main as m

        return m(rest)
    if cmd == "report":
        from recon.eval.report.build import main as m

        return m(rest)
    if cmd == "sfm":
        from recon.eval.sfm import main as m

        return m(rest)
    if cmd in ("synth", "demo"):
        import argparse
        from pathlib import Path

        ap = argparse.ArgumentParser(prog=f"python -m recon.eval {cmd}")
        ap.add_argument("--root", type=Path, default=Path("/tmp/patchwork_eval_demo"))
        ap.add_argument("--duration", type=float, default=30.0)
        a = ap.parse_args(rest)
        from recon.eval import synth_scene

        info = synth_scene.build(a.root, a.duration)
        print(f"synthetic session: {info['session']}")
        if cmd == "synth":
            return 0
        from recon.eval.run_all import main as run

        rc = run(["--sessions", str(a.root / "export"), "--out", str(a.root / "results"), "--methods", "SYN-GOOD,SYN-NOISY,SYN-PTS",
                  "--durations", "15,30", "--gt-root", str(a.root / "gt_lidar"), "--device", "cpu", "--renderer", "cpu",
                  "--truth", str(info["truth"]), "--no-lpips"])
        from recon.eval.report.build import main as rep

        return rc or rep(["--results", str(a.root / "results"), "--out", str(a.root / "report.html")])
    print(__doc__.strip())
    return 2


if __name__ == "__main__":
    sys.exit(main())
