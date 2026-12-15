import os
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from recon.tests import synth  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not installed")

# Optional real blur models / EgoBlur demo images for integration tests (never committed; set both to enable):
BLUR_MODELS = Path(os.environ.get("PATCHWORK_BLUR_MODELS") or "__unset__")
BLUR_ASSETS = Path(os.environ.get("PATCHWORK_BLUR_ASSETS") or "__unset__")


def make_day(root: Path, day: str = "20261208_iph13mini") -> Path:
    d = root / "sessions" / "_inbox" / day
    d.mkdir(parents=True, exist_ok=True)
    synth.make_contributors(root / "admin" / "contributors.json", who=("p-a1b2c3d4", "p-8h2c5v1n", "p-t005mock01"))
    return d


@pytest.fixture
def pw(tmp_path):
    """Empty PATCHWORK_data layout with a contributor registry."""
    root = tmp_path / "PATCHWORK_data"
    make_day(root)
    return root


@pytest.fixture(scope="session")
def converted(tmp_path_factory):
    """One inbox day (Malmo): M1 video (portrait, Apple creationdate), NeRFCapture zip (shuffled manifest,
    portrait hold, one marker face), GPX with a pin; converted once with the marker backend."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg missing")
    from recon.io import ingest
    from recon.privacy.backends import ColorMarkerBackend

    root = tmp_path_factory.mktemp("conv") / "PATCHWORK_data"
    day = make_day(root)
    synth.make_video(day / "IMG_0518.MOV", creation_utc=synth.utc(2026, 12, 8, 13, 5, 0), duration=6, rotation=-90)
    gt = synth.make_nerfcapture_zip(day / "261208141502.zip", start_utc=synth.utc(2026, 12, 8, 13, 15, 10), n=16, w=240, h=180)
    synth.make_gpx(day / "20261208_iph13mini_track.gpx", synth.utc(2026, 12, 8, 12, 50), waypoints=[(synth.utc(2026, 12, 8, 13, 4, 0), "S3")])
    (day / "memo.txt").write_text(
        "# synthetic\n"
        "file=IMG_0518.MOV scene=S3 method=M1 len=60 env=outdoor region=se-malmo stab=on app=camera who=p-a1b2c3d4 start=14:05 note=M1 영상\n"
        "file=261208141502.zip scene=S3 method=M1 len=30 env=outdoor region=se-malmo app=nerfcapture who=p-a1b2c3d4 start=14:15 note=D1-N\n",
        encoding="utf-8",
    )
    backend = ColorMarkerBackend()
    rc = ingest.main(["--inbox", str(root / "sessions" / "_inbox"), "--out", str(root / "sessions")], backend=backend)
    return {"root": root, "day": day, "rc": rc, "gt": gt, "backend": backend,
            "video": root / "sessions" / "se-malmo" / "20261208_iph13mini_001",
            "nc": root / "sessions" / "se-malmo" / "20261208_iph13mini_002"}


def confirm_blur(sessions: Path, which: list[str], now: str | None = None) -> int:
    """What the person does after conversion (T-014b): make the sample sheet, 'look' at it, record the confirmation."""
    from recon.io import blur_confirm, purge_raw

    blur_confirm.main(["--sessions", str(sessions), "--sheet", *which])
    return purge_raw.main(["--sessions", str(sessions), "--confirm-blur", *which, "--sample-viewed", "--preview-upright"] + (["--now", now] if now else []))
