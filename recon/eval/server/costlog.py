#!/usr/bin/env python3
"""GPU cost log (standard library only; runs on the server and on the Mac).

    python3 costlog.py start --tag batch-20261208      # on the server, run_batch.sh calls this
    python3 costlog.py stop  --tag batch-20261208
    python3 costlog.py now                              # this instance: uptime and cost so far
    python3 costlog.py total --dir ~/Claude/PATCHWORK_data/eval_reports [--budget 300]   # on the Mac
    python3 costlog.py manual --usd 12.40 --note "Verda invoice 2026-12"                 # real invoice line

Rows go to <reports>/costlog/costlog_<host>.csv. The instance cost is estimated from the
machine's boot time (about when the instance was deployed) in Verda's 10-minute billing
increments; it is a lower bound until the instance is deleted (a shut-down instance and
any volume not deleted keep billing). Prices: USD/h per GPU, verda.com/gpu-instances (2026-11-23).
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import math
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone

PRICES = {"L40S": 2.079, "A100": 2.470}
EXIT_UNKNOWN_GPU = 3  # R3: the price is unknown, so the cost would be logged as $0 (budget warnings would never fire)
FIELDS = ["utc", "event", "tag", "host", "gpu", "price_per_h", "boot_utc", "uptime_min", "est_instance_usd", "batch_min", "batch_usd", "note"]


def utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gpu_name() -> str:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True, timeout=10)
        names = [x.strip() for x in out.stdout.splitlines() if x.strip()]
        return f"{len(names)}x {names[0]}" if names else "none"
    except Exception:
        return "none"


def price(gpu: str) -> float:
    env = os.environ.get("VERDA_PRICE_PER_H")
    if env:
        return float(env)
    n = int(gpu.split("x")[0]) if gpu[:1].isdigit() else 1
    for k, v in PRICES.items():
        if k in gpu:
            return v * n
    return 0.0


def boot_time() -> float:
    try:
        with open("/proc/uptime") as f:
            return time.time() - float(f.read().split()[0])
    except OSError:
        return time.time()


def billed_hours(minutes: float) -> float:
    return math.ceil(max(minutes, 0) / 10.0) * 10.0 / 60.0


def log_dir(args) -> str:
    d = args.dir or os.path.join(os.environ.get("PW_REPORTS", os.path.expanduser("~/pw/data/eval_reports")), "costlog")
    os.makedirs(d, exist_ok=True)
    return d


def host_id() -> str:
    return hashlib.sha256(platform.node().encode()).hexdigest()[:10]


def append(args, event: str, **kw) -> dict:
    g = gpu_name()
    p = price(g)
    bt = boot_time()
    up = (time.time() - bt) / 60.0
    row = {"utc": utc(time.time()), "event": event, "tag": args.tag or "", "host": host_id(), "gpu": g, "price_per_h": p,
           "boot_utc": utc(bt), "uptime_min": round(up, 1), "est_instance_usd": round(billed_hours(up) * p, 2),
           "batch_min": "", "batch_usd": "", "note": kw.get("note", "")}
    if p == 0:
        row["note"] = (row["note"] + " " if row["note"] else "") + "UNKNOWN_GPU_PRICE"
    path = os.path.join(log_dir(args), f"costlog_{row['host']}.csv")
    rows = read(path)
    if event == "stop":
        starts = [r for r in rows if r["event"] == "start" and r["tag"] == row["tag"]]
        if starts:
            t0 = datetime.strptime(starts[-1]["utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            m = (time.time() - t0) / 60.0
            row["batch_min"] = round(m, 1)
            row["batch_usd"] = round(m / 60.0 * p, 2)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    return row


def read(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def warn_unknown_price(row: dict) -> int:
    print(f"WARNING: no price for GPU '{row['gpu']}': this instance is logged as $0 and the budget check would be blind. "
          f"Set the hourly price and run again, e.g.  VERDA_PRICE_PER_H=3.5 python3 costlog.py {row.get('event', 'now')} ...  "
          f"(known: {', '.join(PRICES)}; prices at verda.com/gpu-instances)", file=sys.stderr)
    return EXIT_UNKNOWN_GPU


def total(args) -> int:
    files = sorted(glob.glob(os.path.join(os.path.expanduser(args.dir), "**", "costlog_*.csv"), recursive=True))
    per_host, manual = {}, 0.0
    for p in files:
        for r in read(p):
            if r["event"] == "manual":
                manual += float(r["est_instance_usd"] or 0)
                continue
            key = (r["host"], r["boot_utc"])
            per_host[key] = max(per_host.get(key, 0.0), float(r["est_instance_usd"] or 0))
    est = sum(per_host.values())
    unknown = {k for k, v in per_host.items() if v == 0.0}
    if unknown:
        print(f"WARNING: {len(unknown)} instance(s) have $0 (GPU price unknown or log too short): the total is a lower bound. "
              "Enter the real invoice with: python3 costlog.py manual --usd <amount> --note 'Verda invoice'", file=sys.stderr)
    print(f"instances seen: {len(per_host)}  estimated (lower bound): ${est:.2f}  manual lines: ${manual:.2f}")
    used = max(est, manual) if args.prefer_manual else est + manual
    print(f"counted against the budget: ${used:.2f} of ${args.budget:.0f} -> remaining ${args.budget - used:.2f}")
    if used > 0.8 * args.budget:
        print("WARNING: more than 80 % of the P0 GPU budget used (HD-20: cap $300)")
    return EXIT_UNKNOWN_GPU if unknown else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["start", "stop", "now", "total", "manual"])
    ap.add_argument("--tag")
    ap.add_argument("--dir")
    ap.add_argument("--budget", type=float, default=300.0)
    ap.add_argument("--usd", type=float)
    ap.add_argument("--note", default="")
    ap.add_argument("--prefer-manual", action="store_true", help="when invoices are entered, count them instead of estimates")
    a = ap.parse_args(argv)
    if a.cmd == "total":
        if not a.dir:
            ap.error("total needs --dir")
        return total(a)
    if a.cmd == "manual":
        if a.usd is None:
            ap.error("manual needs --usd")
        d = log_dir(a)
        path = os.path.join(d, "costlog_manual.csv")
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.DictWriter(f, FIELDS)
            if new:
                w.writeheader()
            w.writerow({"utc": utc(time.time()), "event": "manual", "tag": a.tag or "", "host": "manual", "gpu": "", "price_per_h": "",
                        "boot_utc": "", "uptime_min": "", "est_instance_usd": a.usd, "batch_min": "", "batch_usd": "", "note": a.note})
        return 0
    if a.cmd == "now":
        r = append(a, "now")
        print(f"GPU {r['gpu']} @ ${r['price_per_h']}/h - up {r['uptime_min']} min since {r['boot_utc']} -> about ${r['est_instance_usd']} so far "
              "(billing continues until the instance AND its volumes are deleted)")
        return warn_unknown_price(r) if not r["price_per_h"] else 0
    r = append(a, a.cmd, note=a.note)
    if a.cmd == "stop":
        print(f"batch '{r['tag']}': {r['batch_min']} min, about ${r['batch_usd']}; instance so far about ${r['est_instance_usd']}")
    return warn_unknown_price(r) if not r["price_per_h"] else 0


if __name__ == "__main__":
    sys.exit(main())
