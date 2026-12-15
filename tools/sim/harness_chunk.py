"""Run the evaluation harness (recon.eval.run_all) on a list of sessions in one process (rehearsal workers).

    python3 -m tools.sim.harness_chunk <file with one session path per line> <run_all args...>
"""

from __future__ import annotations

import sys
import time
from pathlib import Path


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    paths = [Path(x) for x in Path(argv[0]).read_text().split("\n") if x.strip()]
    from recon.eval import run_all

    a = run_all.parse_args(argv[1:])
    a.out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for p in paths:
        t0 = time.perf_counter()
        try:
            run_all.run_session(p, a)
            print(f"SESSION DONE {p.name} {time.perf_counter() - t0:.1f} s", flush=True)
        except Exception as exc:  # noqa: BLE001 - same policy as run_all.main: keep going
            bad += 1
            print(f"SESSION FAILED {p}: {type(exc).__name__}: {exc}", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
