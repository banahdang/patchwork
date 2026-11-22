"""Check that the blur backend works on this machine and how fast it is.

    python -m recon.privacy.selftest --fetch-assets PATCHWORK_data/models/blur/test_assets   # once, needs internet
    python -m recon.privacy.selftest --backend egoblur --models-dir PATCHWORK_data/models/blur \
        --assets PATCHWORK_data/models/blur/test_assets

The assets are EgoBlur's own demo images (Apache-2.0 repository): one with
faces, one with licence plates. The test passes when at least one face and one
plate are found, then times N full-HD portrait frames and projects the time for
a 120-frame session (60 s video at 2 fps).
"""

from __future__ import annotations

import argparse
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

from recon.privacy.backends import make_backend
from recon.privacy.blur import BlurUnavailable, FrameBlurrer

ASSETS = {
    "faces.png": "https://raw.githubusercontent.com/facebookresearch/EgoBlur/main/gen2/demo_assets/test_face_image.png",
    "plates.png": "https://raw.githubusercontent.com/facebookresearch/EgoBlur/main/gen2/demo_assets/test_lp_image.png",
    "person.jpg": "https://raw.githubusercontent.com/facebookresearch/EgoBlur/main/gen1/demo_assets/test_image.jpg",
}


def fetch(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for name, url in ASSETS.items():
        with urllib.request.urlopen(url, timeout=60) as r:
            (dst / name).write_bytes(r.read())
        print(f"fetched {dst / name}")


def load(p: Path) -> np.ndarray:
    with Image.open(p) as im:
        return np.asarray(im.convert("RGB"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m recon.privacy.selftest", description=__doc__.split("\n\n")[0])
    ap.add_argument("--backend", default="egoblur", choices=["egoblur", "opencv"])
    ap.add_argument("--models-dir")
    ap.add_argument("--egoblur-gen", type=int, default=2, choices=[1, 2])
    ap.add_argument("--blur-device", default="auto", choices=["auto", "cpu", "mps", "cuda"])
    ap.add_argument("--assets", help="folder with faces.png / plates.png / person.jpg")
    ap.add_argument("--fetch-assets", metavar="DIR", help="download the EgoBlur demo images into DIR and exit")
    ap.add_argument("--frames", type=int, default=10, help="frames to time")
    args = ap.parse_args(argv)
    if args.fetch_assets:
        fetch(Path(args.fetch_assets))
        return 0
    try:
        t0 = time.time()
        be = make_backend(args.backend, args.models_dir, gen=args.egoblur_gen, device=args.blur_device)
        print(f"backend {be.info()['name']} on {be.info()['device']} loaded in {time.time() - t0:.1f} s")
    except BlurUnavailable as exc:
        print(f"FAIL blur unavailable: {exc}")
        return 2
    ok = True
    sample = None
    if args.assets:
        a = Path(args.assets)
        for name, kind in (("faces.png", "face"), ("person.jpg", "face"), ("plates.png", "license_plate")):
            if not (a / name).is_file():
                print(f"skip {name} (not in {a})")
                continue
            img = load(a / name)
            sample = img if name == "person.jpg" else sample
            t = time.time()
            dets = be.detect(img)
            n = sum(d.kind == kind for d in dets)
            print(f"{'ok  ' if n else 'FAIL'} {name} {img.shape[1]}x{img.shape[0]}: {n} {kind} box(es), all {[(d.kind, [round(v) for v in d.box]) for d in dets]}  {time.time() - t:.2f} s")
            ok &= n > 0
    if sample is None:
        rng = np.random.default_rng(0)
        sample = rng.integers(0, 255, (1920, 1080, 3), dtype=np.uint8)
    frame = np.asarray(Image.fromarray(sample).resize((1080, 1920)))
    fb = FrameBlurrer(be)
    t = time.time()
    for i in range(args.frames):
        fb.process(frame, i, 0)
    spf = (time.time() - t) / max(1, args.frames)
    print(f"{spf:.2f} s per 1080x1920 frame -> about {spf * 120 / 60:.1f} min for a 120-frame session")
    print("PASS" if ok else "FAIL: a demo image gave no detection")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
