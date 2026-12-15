"""Synthetic DL3DV-shaped scene for tests (CPU): recon.eval.synth_scene -> <root>/<hash>/gaussian_splat/...

The frames are the synthetic scene's CPU renders; the COLMAP model holds the TRUE poses (in the synthetic
session world) written with contracts.conventions.gl_c2w_to_colmap, a PINHOLE camera and a subset of the
scene points. ``truth_for_session`` writes the SYN-* truth file for a converted session (frame ids renumbered).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from contracts import conventions as cv
from tools.open_data import colmap_bin as cb

HASH = "f" * 8 + "0123456789abcdef" * 3 + "e" * 8  # 64 hex chars, clearly synthetic


def build(root: Path, duration_s: float = 30.0, fps: float = 4.0, layout: str = "gaussian_splat", wrong_images_4: bool = True) -> dict:
    from recon.eval import synth_scene

    root = Path(root)
    work = root / "_synth_src"
    s = synth_scene.build(work, duration_s=duration_s, fps=fps)
    z = np.load(s["truth"])
    T = z["c2w"]
    fx, fy, cx, cy = (float(v) for v in z["K"])
    W, H = synth_scene.W, synth_scene.H
    scene = root / HASH
    base = scene / ("gaussian_splat" if layout == "gaussian_splat" else "nerfstudio")
    sparse = base / ("sparse/0" if layout == "gaussian_splat" else "colmap/sparse/0")
    img = base / "images"
    img.mkdir(parents=True, exist_ok=True)
    names = []
    for i in range(len(T)):
        nm = f"frame_{i + 1:05d}.png"
        Image.open(s["session"] / "rgb" / f"{i:06d}.jpg").convert("RGB").save(img / nm)
        names.append(nm)
    if layout == "gaussian_splat":
        cam = cb.Camera(1, "PINHOLE", W, H, np.array([fx, fy, cx, cy]))
        # images_2: correct half size (accepted); images_4: wrong size (an undistorted model next to distorted copies -> refused)
        (base / "images_2").mkdir(exist_ok=True)
        for nm in names:
            Image.open(img / nm).resize((W // 2, H // 2), Image.LANCZOS).save(base / "images_2" / nm)
        if wrong_images_4:
            (base / "images_4").mkdir(exist_ok=True)
            for nm in names:
                Image.open(img / nm).resize((W // 4 + 3, H // 4 + 2)).save(base / "images_4" / nm)
    else:
        cam = cb.Camera(1, "OPENCV", W, H, np.array([fx, fy, cx, cy, 0.0, 0.0, 0.0, 0.0]))
    ims = []
    for i, (nm, Ti) in enumerate(zip(names, T)):
        q, t = cv.gl_c2w_to_colmap(Ti)
        ims.append(cb.Image(i + 1, q, t, 1, nm))
    pts = np.random.default_rng(1).choice(len(z["means"]), 3000, replace=False)
    rgb = np.clip(0.5 + 0.2820947917738781 * z["sh0"][pts], 0, 1) * 255
    cb.write_model(sparse, [cam], ims, z["means"][pts], rgb.astype(np.uint8))
    return {"scene": scene, "truth": s["truth"], "names": names, "work": work}


def truth_for_session(truth_npz: Path, session: Path, out_dir: Path) -> Path:
    """SYN-* truth with c2w indexed by the converted session's frame ids."""
    z = dict(np.load(truth_npz))
    meta = json.loads((Path(session) / "meta.json").read_text())
    src = meta["extensions"]["open_data"]["source_frames"]
    idx = [int(Path(n).stem.split("_")[1]) - 1 for n in src]
    z["c2w"] = z["c2w"][idx]
    z["t"] = np.arange(len(idx)) / 2.0
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{meta['session_id']}.npz"
    np.savez(p, **z)
    return p


def cleanup(info: dict) -> None:
    shutil.rmtree(info["work"], ignore_errors=True)
