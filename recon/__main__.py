"""python -m recon {ingest|export|purge-raw|preview|blur-selftest|eval} [args...]  (eval = python -m recon.eval run; see python -m recon.eval)"""

import sys

COMMANDS = {
    "ingest": "recon.io.ingest",
    "export": "recon.io.export",
    "purge-raw": "recon.io.purge_raw",
    "preview": "recon.viz.preview",
    "blur-selftest": "recon.privacy.selftest",
    "eval": "recon.eval.run_all",
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__.strip())
        for k, v in COMMANDS.items():
            print(f"  {k:14s} -> python -m {v} --help")
        return 2
    import importlib

    mod = importlib.import_module(COMMANDS[sys.argv[1]])
    return mod.main(sys.argv[2:])


if __name__ == "__main__":
    sys.exit(main())
