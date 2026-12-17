"""Download only what one DL3DV scene needs (inside a Hugging Face Job; needs HF_TOKEN with the terms accepted).

    python -m tools.open_data.fetch_dl3dv --repo DL3DV/DL3DV-Benchmark --scene <hash> --dest /data/dl3dv \
        --frames 60,120 [--image-dirs gaussian_splat/images_4,gaussian_splat/images]

1. COLMAP model files of every known layout (cameras/images/points3D.bin only; never database.db or *.h5).
2. The first layout whose model is present -> registered frames -> the union of the picks for --frames
   (--sampling uniform: spread over the video; contig (T-019): consecutive frames at ~2 fps from --segment-start, the
   DL3DV frame rate estimated from frame numbers + the label's video length, or an fps key in nerfstudio/transforms.json,
   which is fetched by name when it exists; estimate, basis and uncertainty go to fetch.json).
3. Image folders in preference order: download ONE frame, check its size against camera / N, and only then the
   selected frames of the first folder that fits (so a distorted images_4 next to an undistorted model is skipped).
Writes <dest>/<hash>/fetch.json (layout, image_dir, frame names, bytes) for the converter and the log.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools.open_data import dl3dv_to_session as dc  # noqa: E402

ALLOWED_REPOS = ("DL3DV/DL3DV-Benchmark", "DL3DV/DL3DV-10K-Sample")
DEFAULT_IMAGE_DIRS = ("gaussian_splat/images_4", "gaussian_splat/images_2", "gaussian_splat/images",
                      "nerfstudio/images_4", "colmap/images_4")


def model_patterns(h: str) -> list[str]:
    return [f"{h}/{sp}/{f}" for _, sp, _, _ in dc.LAYOUTS for f in dc.MODEL_FILES]


def _get(dl, repo: str, path: str, dest: Path, token, tries: int = 2):
    """One named file, with retries on transient errors (404 = not there: raise at once)."""
    last = None
    for k in range(tries):
        try:
            return dl(repo, path, repo_type="dataset", local_dir=dest, token=token)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if "404" in str(exc) or type(exc).__name__ in ("EntryNotFoundError", "GatedRepoError", "RepositoryNotFoundError"):
                raise
            time.sleep(2 * (k + 1))
    raise last


TRANSFORMS_FILES = ("nerfstudio/transforms.json",)  # T-019: optional fps hint for contig (small; a 404 is fine)


def fetch(repo: str, h: str, dest: Path, counts: list[int], image_dirs: list[str], token=None, sampling: str = "uniform",
          segment_start: float = dc.SEGMENT_START_DEFAULT, labels: Optional[dict] = None, dl=None) -> dict:
    """``sampling`` = uniform (T-013) | contig (T-019: consecutive frames at ~2 fps, see dl3dv_to_session.select_contig).
    Only the selected frames are downloaded, by name. ``dl`` replaces hf_hub_download in tests."""
    if dl is None:
        from huggingface_hub import hf_hub_download as dl
    hf_hub_download = dl
    if sampling not in dc.SAMPLINGS:
        raise SystemExit(f"sampling {sampling!r} not in {dc.SAMPLINGS}")

    if repo not in ALLOWED_REPOS:
        raise SystemExit(f"refused: {repo} is not an allowed public dataset {ALLOWED_REPOS}")
    t0 = time.time()
    dest = Path(dest)
    # Never list the repo: DL3DV-Benchmark is >1 TB and the recursive tree API stalls / returns HTTP 500
    # (job of 2026-12-17). Ask for each known file by name; a layout that is absent just 404s.
    for pat in model_patterns(h):
        try:
            _get(hf_hub_download, repo, pat, dest, token)
        except Exception:  # noqa: BLE001 - this layout is not in the scene
            pass
    scene = dest / h
    m = dc.load_model(scene)
    fps_est, contig = None, None
    if sampling == "contig":
        for rel in TRANSFORMS_FILES:
            try:
                _get(hf_hub_download, repo, f"{h}/{rel}", dest, token)
            except Exception:  # noqa: BLE001 - optional hint
                pass
        lab = (labels if labels is not None else dc.read_labels(Path(dc.__file__).with_name("dl3dv_labels_public.csv"))).get(h, {})
        fps_est = dc.contig_fps(scene, m.names, lab)
        idx = dc.selection_for(m.names, counts, "contig", fps_est["fps"], segment_start)
        contig = {str(n): dc.select_contig(m.names, fps_est["fps"], n, segment_start)[1] for n in counts}
    else:
        idx = dc.selection_union(len(m.names), counts)
    names = [m.names[i] for i in idx]
    tried = []
    for rel in [d for d in image_dirs if d.split("/")[0] == m.layout or (m.layout == "plain" and "/" not in d)]:
        try:
            p = hf_hub_download(repo, f"{h}/{rel}/{names[0]}", repo_type="dataset", local_dir=dest, token=token)
        except Exception as exc:  # noqa: BLE001 - folder missing in this layout
            tried.append(f"{rel}: {type(exc).__name__}")
            continue
        wh = dc.image_size(Path(p))
        if not dc.size_matches(wh, m.camera, dc.dir_factor(rel)):
            tried.append(f"{rel}: {wh[0]}x{wh[1]} != camera {m.camera.width}x{m.camera.height}/{dc.dir_factor(rel)}")
            continue
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda n: _get(hf_hub_download, repo, f"{h}/{rel}/{n}", dest, token, tries=4), names))
        nbytes = sum((scene / rel / n).stat().st_size for n in names)
        info = {"repo": repo, "scene": h, "layout": m.layout, "camera": [m.camera.model, m.camera.width, m.camera.height],
                "image_dir": rel, "n_registered": len(m.names), "n_frames": len(names), "bytes": nbytes, "tried": tried,
                "seconds": round(time.time() - t0, 1), "sampling": sampling}
        if contig is not None:
            info.update({"segment_start": segment_start, "source_fps_estimate": fps_est, "contig": contig,
                         "frame_names": names})
        (scene / "fetch.json").write_text(json.dumps(info, indent=1))
        return info
    raise SystemExit(f"{h}: no image folder fits the {m.layout} model: {tried}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.fetch_dl3dv")
    ap.add_argument("--repo", default="DL3DV/DL3DV-Benchmark")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--dest", required=True, type=Path)
    ap.add_argument("--frames", default="60,120")
    ap.add_argument("--image-dirs", default=",".join(DEFAULT_IMAGE_DIRS))
    ap.add_argument("--sampling", choices=dc.SAMPLINGS, default="uniform")
    ap.add_argument("--segment-start", type=float, default=dc.SEGMENT_START_DEFAULT)
    a = ap.parse_args(argv)
    info = fetch(a.repo, a.scene, a.dest, [int(x) for x in a.frames.split(",") if x], [d for d in a.image_dirs.split(",") if d],
                 sampling=a.sampling, segment_start=a.segment_start)
    print(json.dumps(info))
    return 0


if __name__ == "__main__":
    sys.exit(main())
