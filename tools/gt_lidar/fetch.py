#!/usr/bin/env python3
"""T-004 national airborne LiDAR ground-truth fetcher - CLI entry point.

Run from a terminal that can reach the internet (user's Mac or the GPU server):

    python fetch.py --help
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gtlidar.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
