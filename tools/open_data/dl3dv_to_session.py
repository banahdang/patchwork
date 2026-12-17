"""DL3DV scene folder -> PATCHWORK session (contract 1.2.1, region zz-misc, device token ``open``).

    python -m tools.open_data.dl3dv_to_session --scene <root>/<scene_hash> --out <export_root> \
        [--frames 60,120] [--long-side 960] [--labels tools/open_data/dl3dv_labels_public.csv] [--seq-start 1]
        [--sampling uniform|contig] [--segment-start 0.25]

T-019 --sampling contig: consecutive frames at the P0 capture rate (2 fps) instead of frames spread over the whole video.
The DL3DV frame rate is estimated from the frame numbers and the video length of the label file (or an fps key in a
downloaded transforms.json); step = nearest integer to rate / 2, and the actual rate goes to capture.video.extraction.fps.
contig sessions get the date 20240102 (uniform: 20240101), so their ids never collide.

Writes ``<export_root>/zz-misc/<YYYYMMDD>_open_<seq>/`` per frame count and validates it with
``contracts/validate.py``. Only public data comes through here: the region is fixed to zz-misc and
cannot be chosen (T-013 guard; user captures never take this route).

Accepted layouts (first that is complete wins, see LAYOUTS):
  gaussian_splat/sparse/0 (PINHOLE, undistorted)   + gaussian_splat/images[_N]
  nerfstudio/colmap/sparse/0 (OPENCV, distorted)    + nerfstudio/images[_N]
  colmap/colmap/sparse/0 (DL3DV-10K-Sample)          + colmap/images[_N]
  sparse/0                                           + images[_N]
An image folder is used only if its size is the camera size divided by its factor N (+/- 1 px), so
distorted ``images_4`` copies next to an undistorted model are refused, not silently mixed.

Poses: COLMAP world-to-camera -> ``contracts.conventions.colmap_to_gl_c2w`` (the only conversion used).
They go to ``derived/sfm_dl3dv_<variant>/`` (pose_source = sfm, no root poses.csv: the contract forbids it).

Contract fields that public data cannot fill honestly are filled with the closest legal value and
marked in ``meta.notes`` / ``extensions.open_data.contract_stand_ins`` (CR-T013-1 asks for proper values):
  * privacy: frames are NOT blurred (public dataset); faces_blurred/plates_blurred=true is forced by 1.2.
  * raw/raw_manifest.json: the source video is not downloaded; a stand-in entry (bytes 0, present false).
  * gps: zz-misc requires a location; gps.source=manual_start_point (0, 0) with h_acc_m = 20,037,508 m
    (= anywhere on Earth). No gps.csv, so the harness reports NO_GPS / NO_GT (geometry not judgeable).
  * time / clock: capture time unknown; fixed synthetic date, t_device = frame index / 2 (2 fps nominal).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from contracts import conventions as cv  # noqa: E402
from tools.open_data import colmap_bin as cb  # noqa: E402

CONVERTER = "tools.open_data.dl3dv_to_session"
VERSION = "0.1.0"
REGION = "zz-misc"  # fixed: public data only (guard)
AREA = "zz-misc-dl3dv"
DEVICE_ID = "open"
FPS_NOMINAL = 2.0  # phone frames at 2 fps (HD: extraction 2 fps) -> 60 frames = 30 s, 120 = 60 s
DEFAULT_DATE = "20240101"
WORLD_ANYWHERE_M = 20037508.0  # half the Earth's circumference: "location unknown"

LAYOUTS = [
    # name, sparse model dir, image dirs in preference order, sfm variant
    ("gaussian_splat", "gaussian_splat/sparse/0", ["gaussian_splat/images_4", "gaussian_splat/images_2", "gaussian_splat/images"], "colmap-undist"),
    ("nerfstudio", "nerfstudio/colmap/sparse/0", ["nerfstudio/images_4", "nerfstudio/images_2", "nerfstudio/images"], "colmap-opencv"),
    ("colmap", "colmap/colmap/sparse/0", ["colmap/images_4", "colmap/images_2", "colmap/images"], "colmap-sample"),
    ("plain", "sparse/0", ["images_4", "images_2", "images"], "colmap"),
]
MODEL_FILES = ("cameras.bin", "images.bin", "points3D.bin")


class ConvertError(RuntimeError):
    pass


def dir_factor(name: str) -> int:
    base = Path(name).name
    return int(base.split("_")[1]) if "_" in base and base.split("_")[1].isdigit() else 1


def select_uniform(n_total: int, n: int) -> list[int]:
    """n indices spread evenly over [0, n_total) (first and last included). Fewer if n_total < n."""
    if n_total <= 0:
        return []
    if n >= n_total:
        return list(range(n_total))
    return sorted(set(int(round(x)) for x in np.linspace(0, n_total - 1, n)))


def selection_union(n_total: int, counts: list[int]) -> list[int]:
    s: set[int] = set()
    for n in counts:
        s.update(select_uniform(n_total, n))
    return sorted(s)


# ------------------------------------------------------------------ T-019: contiguous segment at the capture frame rate
SAMPLINGS = ("uniform", "contig")
TARGET_FPS = 2.0  # P0 capture: frames extracted at 2 fps (HD-29), 60 = 30 s, 120 = 60 s
SEGMENT_START_DEFAULT = 0.25
CONTIG_DATE = "20240102"  # synthetic session date of contig sessions: ids never collide with the uniform ones (20240101_open_*)
FPS_TRANSFORMS_KEYS = ("fps", "frame_rate", "framerate", "video_fps")
_NUM_RE = re.compile(r"(\d+)(?=\.[A-Za-z0-9]+$)")


def frame_number(name: str) -> Optional[int]:
    """Trailing number of a frame file name (DL3DV: frame_00001.png -> 1); None if there is none."""
    m = _NUM_RE.search(Path(name).name)
    return int(m.group(1)) if m else None


def read_transforms(scene: Path) -> Optional[dict]:
    """nerfstudio transforms.json next to the model, if it was downloaded (optional fps hint)."""
    for rel in ("nerfstudio/transforms.json", "transforms.json", "gaussian_splat/transforms.json"):
        p = Path(scene) / rel
        if p.is_file():
            try:
                return {"path": rel, **json.loads(p.read_text(encoding="utf-8"))}
            except (OSError, ValueError):
                return {"path": rel, "unreadable": True}
    return None


def estimate_source_fps(names: list[str], duration_s: Optional[float], transforms: Optional[dict] = None) -> dict:
    """Frame rate of the registered DL3DV frame stream (frames per second of video), with its basis and uncertainty.

    Order: (1) an fps key in transforms.json (none known in DL3DV; checked anyway), (2) frame-number span / video length
    (the label's duration_s) = rate at which DL3DV extracted frames, assuming they cover the whole video evenly,
    (3) registered frames / video length. The DL3DV paper gives no extraction rate (benchmark scenes: 300-380 images)."""
    nums = [frame_number(n) for n in names]
    n = len(names)
    info = {"n_registered": n, "duration_s": duration_s, "fps": None, "basis": None, "range": None, "notes": []}
    if transforms and not transforms.get("unreadable"):
        for k in FPS_TRANSFORMS_KEYS:
            v = transforms.get(k)
            if isinstance(v, (int, float)) and v > 0:
                info.update({"fps": float(v), "basis": f"transforms.json:{k}", "range": [float(v), float(v)]})
                info["notes"].append(f"{transforms.get('path')}: '{k}' = {v}")
                return info
        nf = len(transforms.get("frames") or [])
        info["notes"].append(f"{transforms.get('path')}: no fps key ({nf} frames listed)")
    if None not in nums and n >= 2 and duration_s and duration_s > 0:
        span = max(nums) - min(nums) + 1
        f_span, f_reg = span / float(duration_s), n / float(duration_s)
        info.update({"fps": f_span, "basis": "frame_number_span/duration_s", "frame_number_min": min(nums), "frame_number_max": max(nums),
                     "frame_number_gaps": span - len(set(nums)), "range": sorted([f_reg, f_span * (1.0 + 0.05)])})
        info["notes"].append(f"{span} frame numbers ({min(nums)}..{max(nums)}, {span - len(set(nums))} not registered) over "
                             f"{duration_s} s (DL3DV label) = {f_span:.3f} fps; assumes the extracted frames cover the whole video "
                             f"evenly (start/end trimming would make the true rate up to ~5 % higher); registered/duration = {f_reg:.3f} fps")
        return info
    if duration_s and duration_s > 0 and n >= 2:
        f_reg = n / float(duration_s)
        info.update({"fps": f_reg, "basis": "registered_frames/duration_s", "range": [f_reg, f_reg * 1.25]})
        info["notes"].append("frame names carry no number: registered frames / video length (unregistered frames would make "
                             "the true rate higher)")
        return info
    info["notes"].append("no video length (label duration_s) and no fps key: rate unknown")
    return info


def select_contig(names: list[str], fps_src: Optional[float], n: int, segment_start: float = SEGMENT_START_DEFAULT,
                  target_fps: float = TARGET_FPS) -> tuple[list[int], dict]:
    """Indices (into ``names``, sorted) of a CONTIGUOUS segment sampled every ``step`` source frames, step = the integer
    nearest to fps_src / target_fps (>= 1). Works in frame-number space, so unregistered frames are skipped over by
    time, not by position; a missing frame is replaced by the nearest registered one within +-step/2 (recorded).
    The segment starts at ``segment_start`` (0..1) of the frame-number range, moved earlier if it would run past the end.
    Deterministic."""
    if not 0.0 <= segment_start <= 1.0:
        raise ConvertError(f"segment_start {segment_start} is not in 0..1")
    if not fps_src or fps_src <= 0:
        raise ConvertError("contig sampling needs the source frame rate (label duration_s or transforms.json fps)")
    nums = [frame_number(x) for x in names]
    if None in nums or len(set(nums)) != len(nums):
        nums = list(range(len(names)))  # no usable numbering: positions stand in (recorded)
        numbering = "position"
    else:
        numbering = "frame_number"
    order = sorted(range(len(names)), key=lambda i: nums[i])
    num_to_idx = {nums[i]: i for i in order}
    lo, hi = nums[order[0]], nums[order[-1]]
    step_exact = fps_src / float(target_fps)
    step = max(1, int(round(step_exact)))
    need = (n - 1) * step
    start = lo + int(round(segment_start * (hi - lo)))
    clamped = False
    if start + need > hi:
        start, clamped = max(lo, hi - need), True
    sorted_nums = np.array(sorted(num_to_idx))
    picked, subs, gaps = [], [], []
    used: set = set()
    for j in range(n):
        tgt = start + j * step
        if tgt > hi:
            break
        if tgt in num_to_idx and tgt not in used:
            got = tgt
        else:
            k = np.argsort(np.abs(sorted_nums - tgt), kind="stable")
            got = next((int(sorted_nums[q]) for q in k if abs(int(sorted_nums[q]) - tgt) <= step // 2 and int(sorted_nums[q]) not in used), None)
            if got is None:
                gaps.append(int(tgt))
                continue
            subs.append([int(tgt), got])
        used.add(got)
        picked.append(num_to_idx[got])
    picked = sorted(picked, key=lambda i: nums[i])
    fps_actual = fps_src / step
    info = {"sampling": "contig", "target_fps": float(target_fps), "source_fps": float(fps_src), "step_exact": step_exact, "step": step,
            "fps_actual": fps_actual, "spacing_s": step / fps_src, "numbering": numbering, "segment_start": float(segment_start),
            "start_number": int(start), "end_number": int(nums[picked[-1]]) if picked else None, "clamped_to_end": clamped,
            "n_requested": int(n), "n_selected": len(picked), "substituted": subs, "gaps": gaps,
            "segment_s": (nums[picked[-1]] - nums[picked[0]]) / fps_src if len(picked) > 1 else 0.0}
    return picked, info


def selection_for(names: list[str], counts: list[int], sampling: str = "uniform", fps_src: Optional[float] = None,
                  segment_start: float = SEGMENT_START_DEFAULT, target_fps: float = TARGET_FPS) -> list[int]:
    """Union of the picks for every frame count (what fetch_dl3dv downloads); the converter makes the same picks."""
    if sampling == "uniform":
        return selection_union(len(names), counts)
    if sampling != "contig":
        raise ConvertError(f"sampling {sampling!r} not in {SAMPLINGS}")
    s: set[int] = set()
    for n in counts:
        s.update(select_contig(names, fps_src, n, segment_start, target_fps)[0])
    return sorted(s)


def contig_fps(scene: Path, names: list[str], lab: dict) -> dict:
    """Source-rate estimate used by both fetch_dl3dv and the converter (same inputs -> same picks)."""
    dur = None
    try:
        dur = float(lab.get("duration_s")) if lab.get("duration_s") not in (None, "") else None
    except (TypeError, ValueError):
        dur = None
    return estimate_source_fps(names, dur, read_transforms(scene))


def image_size(path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as im:
        return im.size


def size_matches(img_wh: tuple[int, int], cam: cb.Camera, factor: int) -> bool:
    w, h = img_wh
    return abs(w - cam.width / factor) <= 1.0 and abs(h - cam.height / factor) <= 1.0


@dataclass
class SceneModel:
    root: Path
    layout: str
    variant: str
    sparse: Path
    camera: cb.Camera
    names: list[str]  # registered images, sorted by name
    poses: dict[str, np.ndarray]  # name -> canonical c2w
    image_dirs: list[str]
    flags: list[str] = field(default_factory=list)


def load_model(scene: Path, layout: Optional[str] = None) -> SceneModel:
    """First layout whose COLMAP model is present (or the named one)."""
    tried = []
    for name, sp, dirs, variant in LAYOUTS:
        if layout and name != layout:
            continue
        d = scene / sp
        if not all((d / f).is_file() for f in ("cameras.bin", "images.bin")):
            tried.append(sp)
            continue
        cams = cb.read_cameras_bin(d / "cameras.bin")
        ims = cb.read_images_bin(d / "images.bin")
        if len(cams) != 1:
            raise ConvertError(f"{d}: {len(cams)} cameras; the session contract has one camera per session")
        cam = next(iter(cams.values()))
        poses = {im.name: cv.colmap_to_gl_c2w(im.qvec_wxyz, im.tvec) for im in ims.values()}
        return SceneModel(scene, name, variant, d, cam, sorted(poses), poses, dirs)
    raise ConvertError(f"{scene}: no COLMAP model found (looked for {', '.join(tried) or layout})")


def pick_image_dir(m: SceneModel, names: list[str], prefer: Optional[str] = None) -> tuple[Path, int]:
    """Image folder that holds every selected frame at the camera size / N. Raises if none does."""
    dirs = ([prefer] if prefer else []) + [d for d in m.image_dirs if d != prefer]
    why = []
    for rel in dirs:
        d = m.root / rel
        if not d.is_dir():
            why.append(f"{rel}: missing")
            continue
        missing = [n for n in names if not (d / n).is_file()]
        if missing:
            why.append(f"{rel}: {len(missing)} selected frames missing (e.g. {missing[0]})")
            continue
        f = dir_factor(rel)
        wh = image_size(d / names[0])
        if not size_matches(wh, m.camera, f):
            why.append(f"{rel}: {wh[0]}x{wh[1]} is not camera {m.camera.width}x{m.camera.height} / {f} (other model's images?)")
            continue
        return d, f
    raise ConvertError(f"{m.root}: no usable image folder for layout {m.layout}: " + "; ".join(why))


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def read_labels(path: Optional[Path]) -> dict[str, dict]:
    if not path or not Path(path).is_file():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["hash"]: r for r in csv.DictReader(f)}


def environment_from_label(lab: dict) -> Optional[str]:
    env = (lab.get("environment") or "").strip().lower()
    if env in ("indoor", "outdoor"):
        return env
    b = (lab.get("bounded") or "").strip().lower()
    return {"bd": "indoor", "unbd": "outdoor"}.get(b)


def platform_from_label(lab: dict) -> tuple[str, str]:
    dev = (lab.get("device") or "").strip()
    low = dev.lower()
    if "iphone" in low:
        return "ios", dev
    if any(k in low for k in ("pixel", "samsung", "sumsung", "galaxy")):
        return "android", dev
    return "ios", dev or "unknown"


def default_scene_code(env: str, lab: dict) -> str:
    refl = (lab.get("reflection") or "").lower().replace("-", " ")
    if env == "indoor":
        return "S10"
    return "S8" if refl.startswith("abs reflection") else "S1"


def resize_long(img, long_side: int):
    from PIL import Image

    w, h = img.size
    s = min(1.0, long_side / float(max(w, h)))
    if s >= 1.0:
        return img
    return img.resize((max(1, int(round(w * s))), max(1, int(round(h * s)))), Image.LANCZOS)


def undistort(img, k: dict, model: str):
    """OpenCV undistortion to a pinhole with the same K (pixel-corner -> -centre origin for cv2). None if cv2 is missing."""
    try:
        import cv2
    except ImportError:
        return None
    d = list(k["distortion"])
    if model in ("SIMPLE_RADIAL",):
        dist = np.array([d[0], 0, 0, 0], float)
    elif model == "RADIAL":
        dist = np.array([d[0], d[1], 0, 0], float)
    elif model == "OPENCV":
        dist = np.array(d[:4], float)
    else:
        raise ConvertError(f"camera model {model}: undistortion not supported here")
    K = np.array([[k["fx"], 0, k["cx"] - 0.5], [0, k["fy"], k["cy"] - 0.5], [0, 0, 1.0]])
    from PIL import Image

    out = cv2.undistort(np.asarray(img.convert("RGB")), K, dist, None, K)
    return Image.fromarray(out)


def convert(scene: Path, out_root: Path, n_frames: int, seq: int, *, long_side: int = 960, labels: Optional[dict] = None,
            layout: Optional[str] = None, image_dir: Optional[str] = None, date: Optional[str] = None, scene_code: Optional[str] = None,
            environment: Optional[str] = None, dataset: str = "DL3DV/DL3DV-Benchmark", scene_hash: Optional[str] = None,
            max_points: int = 200_000, overwrite: bool = True, sampling: str = "uniform", segment_start: float = SEGMENT_START_DEFAULT,
            target_fps: float = TARGET_FPS) -> Path:
    """``sampling``: "uniform" = n frames spread over the whole video (T-013); "contig" = n consecutive frames at the
    capture rate (T-019: every ``step`` registered source frames, step = round(source fps / 2), from ``segment_start``)."""
    scene = Path(scene)
    scene_hash = scene_hash or scene.name
    lab = (labels or {}).get(scene_hash, {})
    m = load_model(scene, layout)
    if sampling not in SAMPLINGS:
        raise ConvertError(f"sampling {sampling!r} not in {SAMPLINGS}")
    fps_est, contig = None, None
    if sampling == "contig":
        fps_est = contig_fps(scene, m.names, lab)
        idx, contig = select_contig(m.names, fps_est["fps"], n_frames, segment_start, target_fps)
        date = date or CONTIG_DATE
    else:
        idx = select_uniform(len(m.names), n_frames)
        date = date or DEFAULT_DATE
    if len(idx) < 8:
        raise ConvertError(f"{scene}: only {len(idx)} registered frames")
    names = [m.names[i] for i in idx]
    src_dir, factor = pick_image_dir(m, names, image_dir)
    cam = m.camera
    k_cam = cam.pinhole()
    flags = list(m.flags)
    distorted = cam.has_distortion

    env = environment or environment_from_label(lab) or "outdoor"
    if not environment and not environment_from_label(lab):
        flags.append("ENVIRONMENT_ASSUMED_OUTDOOR")
    code = scene_code or default_scene_code(env, lab)
    platform, dev_label = platform_from_label(lab)

    day = datetime.strptime(date, "%Y%m%d").replace(tzinfo=timezone.utc)
    sid = f"{date}_{DEVICE_ID}_{seq:03d}"
    sess = Path(out_root) / REGION / sid
    if sess.exists():
        if not overwrite:
            raise ConvertError(f"{sess} exists")
        shutil.rmtree(sess)
    (sess / "rgb").mkdir(parents=True)
    (sess / "raw").mkdir()
    (sess / "privacy").mkdir()

    # ---- frames
    from PIL import Image

    n = len(names)
    out_w = out_h = None
    undist_done = False
    for i, name in enumerate(names):
        with Image.open(src_dir / name) as im0:
            im = im0.convert("RGB")
        if distorted:
            kk = {k: v / factor for k, v in k_cam.items() if k != "distortion"}
            kk["distortion"] = k_cam["distortion"]
            u = undistort(im, kk, cam.model)
            if u is not None:
                im, undist_done = u, True
        im = resize_long(im, long_side)
        if out_w is None:
            out_w, out_h = im.size
        im.save(sess / "rgb" / f"{i:06d}.jpg", quality=95)
    if distorted:
        flags.append("UNDISTORTED_BY_CONVERTER" if undist_done else "DISTORTED_IMAGES_PINHOLE_APPROX")
    sx, sy = out_w / cam.width, out_h / cam.height
    K = {"fx": k_cam["fx"] * sx, "fy": k_cam["fy"] * sy, "cx": k_cam["cx"] * sx, "cy": k_cam["cy"] * sy}
    # t_device stays on the nominal 2 fps grid for both samplings: the harness split (p0_eval 4.2, 0.5 s grid +-0.1 s) maps
    # one frame to one candidate, as for a real 2 fps extraction. contig: the true spacing is step / source fps (e.g.
    # 0.533 s at 1.876 fps); it is recorded in capture.video.extraction.fps, meta.notes and extensions.open_data.contig.
    t = [i / FPS_NOMINAL for i in range(n)]
    with open(sess / "frames.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame_id", "t_device"])
        for i, ti in enumerate(t):
            w.writerow([i, f"{ti:.3f}"])
    dur = n / FPS_NOMINAL
    intr_note = (f"DL3DV COLMAP {cam.model} {cam.width}x{cam.height} scaled to rgb/"
                 + ("; distortion removed by the converter" if undist_done else "; distortion ignored (pinhole approx.)" if distorted else ""))
    intr = {"model": "pinhole", "width": out_w, "height": out_h, **K,
            "source": {"type": "estimated", "original_width": cam.width, "original_height": cam.height, "note": intr_note[:300]}}
    (sess / "intrinsics.json").write_text(json.dumps(intr, indent=1))

    # ---- reference poses (derived/sfm_dl3dv_<variant>)
    from recon.eval.session import write_poses_csv

    d = sess / "derived" / f"sfm_dl3dv_{m.variant}"
    T = np.stack([m.poses[nm] for nm in names])
    write_poses_csv(d / "poses.csv", list(range(n)), np.array(t), T)
    pts_note, n_pts = "no points3D.bin", 0
    if (m.sparse / "points3D.bin").is_file():
        xyz, rgb = cb.read_points3d_bin(m.sparse / "points3D.bin", max_points)
        np.save(d / "points3d.npy", xyz)
        np.save(d / "points3d_rgb.npy", rgb)
        n_pts = int(len(xyz))
        pts_note = f"{n_pts} points (subsampled to <= {max_points})"
    (d / "intrinsics.json").write_text(json.dumps(intr, indent=1))
    now = datetime.now(timezone.utc)
    (d / "sfm_meta.json").write_text(json.dumps({
        "tool": "dl3dv", "tool_version": m.variant, "created_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frames_input": n, "frames_registered": n, "world_frame": {"gravity_aligned": False, "scale": "arbitrary"},
        "pose_convention_id": cv.CONVENTION_ID,
        "stats": {"n_registered": n, "n_points": n_pts, "source_registered_total": len(m.names)},
        "notes": (f"Poses from the dataset's own COLMAP model ({m.layout}: {m.sparse.relative_to(scene)}), converted with "
                  f"contracts.conventions.colmap_to_gl_c2w. Computed by DL3DV on ALL frames of the video (held-out frames "
                  f"included): use as pose reference only, never as B1/B2 input (run_all refuses: LEAK_SFM_INCLUDES_HELDOUT). {pts_note}."),
    }, indent=1))

    # ---- stand-ins required by contract 1.2.1 (CR-T013-1)
    created = _utc(now)
    vname = f"dl3dv_{scene_hash[:16]}.mp4"
    src_list = "\n".join(names).encode()
    manifest = {
        "manifest_version": "1.0.0", "session_id": sid, "created_utc": created,
        "converter": {"name": CONVERTER, "version": VERSION},
        "files": [{
            "name": vname, "role": "capture_video", "bytes": 0,
            "sha256": hashlib.sha256(scene_hash.encode() + b"\n" + src_list).hexdigest(),
            "present": False, "purged_utc": created,
            "metadata": {"stand_in": True, "dataset": dataset, "scene_hash": scene_hash,
                         "note": "STAND-IN: the DL3DV source video was never downloaded. bytes=0; sha256 = SHA-256 of "
                                 "'<scene_hash>\\n' + newline-joined source frame names, not of a video file.",
                         "source_frames": names},
        }],
        "notes": "Public dataset converted by tools/open_data (T-013). No original media of a PATCHWORK participant.",
    }
    (sess / "raw" / "raw_manifest.json").write_text(json.dumps(manifest, indent=1))

    provenance = m.sparse / "images.bin"
    blur = {
        "report_version": "1.0.0",
        "status": "not_required: public dataset",
        "backend": {
            "name": "none:public-dataset",
            "note": "NO BLUR WAS APPLIED. Frames come from a published research dataset (DL3DV). The only model entry is a "
                    "provenance hash (the dataset's COLMAP images.bin), because the 1.2 schema requires a non-empty list. "
                    "Contract 1.2.1 has no 'not_required' state (CR-T013-1).",
            "models": [{"name": "provenance-only: DL3DV images.bin (not a blur model)", "kind": "provenance", "sha256": _sha256_file(provenance)}],
        },
        "frames_total": n, "frames_processed": n, "frames_with_detections": 0,
        "per_frame": [{"frame_id": i, "blurred": False, "source": nm} for i, nm in enumerate(names)],
    }
    try:
        from recon.io.export import stamp_frame_hashes

        stamp_frame_hashes(sess, blur)
    except Exception:  # noqa: BLE001 - the hash binding is a convenience for export tools, not needed here
        pass
    (sess / "privacy" / "blur_report.json").write_text(json.dumps(blur, indent=1))

    meta = {
        "schema_version": "1.2.1",
        "session_id": sid,
        "session_uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"patchwork:open:{dataset}:{scene_hash}:{n}"
                                       + ("" if sampling == "uniform" else f":contig:{contig['start_number']}:{contig['step']}"))),
        "region_id": REGION,
        "area_id": AREA,
        "device": {"id": DEVICE_ID, "model": f"{dev_label} (DL3DV label)"[:80], "platform": platform},
        "app": {"name": "DL3DV dataset", "version": dataset.split("/")[-1][:40], "mode": f"{m.layout} {src_dir.name}",
                "converter": {"name": CONVERTER, "version": VERSION}},
        "time": {"start_utc": _utc(day), "end_utc": _utc(day + timedelta(seconds=max(1.0, dur))), "timezone": "UTC"},
        "clock_sync": {"device_clock": "video_pts", "method": "manual",
                       "pairs": [{"t_device": 0.0, "utc": _utc(day), "note": "synthetic: public dataset, capture time unknown"}],
                       "uncertainty_s": 600},
        "contributor": {"pseudonym_id": "p-dl3dvopen", "tier": "team"},
        "consent": {"status": "granted", "basis": "team_internal", "form_version": "dl3dv-10k-terms-of-use",
                    "recorded_utc": created, "research_use": True, "public_release": False},
        "environment": env,
        "scene_code": code,
        "method_code": "M3",
        "capture": {
            "pose_source": "sfm",
            "frame_selection": "interval",
            "target_duration_s": 60 if dur >= 60 else 30 if dur >= 30 else 15,
            "rgb": {"format": "jpg", "count": n},
            "stabilization": "unknown",
            "video": {"file": f"raw/{vname}", "container": "mp4", "width": cam.width, "height": cam.height,
                      "fps": FPS_NOMINAL if contig is None else round(float(fps_est["fps"]), 4),
                      "duration_s": dur, "rotation_deg": 0,
                      "extraction": {"fps": FPS_NOMINAL if contig is None else round(float(contig["fps_actual"]), 4),
                                     "rotation_applied": True, "scale": round(min(1.0, sx), 6),
                                     "tool": (f"{CONVERTER} {VERSION} (uniform pick)" if contig is None else
                                              f"{CONVERTER} {VERSION} (contig, every {contig['step']} DL3DV frames)")[:80]}},
        },
        "gps": {"source": "manual_start_point", "start_point": {"lat": 0.0, "lon": 0.0, "h_acc_m": WORLD_ANYWHERE_M}},
        "privacy": {"faces_blurred": True, "plates_blurred": True,
                    "method": "NOT BLURRED: public dataset (not_required). true only because contract 1.2 forces it; CR-T013-1"},
        "notes": ((f"PUBLIC DATASET {dataset} scene {scene_hash} (T-013 open-data rehearsal). {n} of {len(m.names)} registered frames, "
                   f"picked uniformly over the whole video and renumbered; t_device = index / {FPS_NOMINAL:g} (nominal 2 fps, real spacing differs). ")
                  if contig is None else
                  (f"PUBLIC DATASET {dataset} scene {scene_hash} (T-019 contiguous segment). {n} CONSECUTIVE samples, every {contig['step']} "
                   f"DL3DV frames from frame number {contig['start_number']} (segment_start {contig['segment_start']:g}), "
                   f"{contig['segment_s']:.1f} s of video at {contig['fps_actual']:.3f} fps (target {target_fps:g}); DL3DV frame rate "
                   f"{fps_est['fps']:.3f} fps estimated by {fps_est['basis']} (range {', '.join(f'{x:.2f}' for x in (fps_est['range'] or []))}); "
                   f"t_device = index / {FPS_NOMINAL:g} (harness 0.5 s grid; true spacing {contig['spacing_s']:.3f} s). ")) +
                 (
                  f"Stand-ins for contract fields public data cannot fill: device.platform/model from the DL3DV label "
                  f"(closest legal value), time/clock synthetic, gps start point (0,0) with h_acc {WORLD_ANYWHERE_M:.0f} m = location unknown, "
                  f"raw_manifest video entry, privacy flags (frames are NOT blurred). scene_code/environment are an approximate mapping "
                  f"of the DL3DV labels. Licence: DL3DV-10K Terms of Use + CC BY-NC 4.0 (non-commercial research; check the dataset card)."),
        "extensions": {"open_data": {
            "dataset": dataset, "scene_hash": scene_hash, "layout": m.layout, "image_dir": str(src_dir.relative_to(scene)),
            "camera_model": cam.model, "frames_selected": n, "frames_registered_source": len(m.names), "source_frames": names,
            "labels": lab, "flags": flags, "sampling": sampling,
            **({} if contig is None else {"contig": contig, "source_fps_estimate": fps_est,
                                          "source_frame_numbers": [frame_number(x) for x in names],
                                          "t_device_rule": f"index / {FPS_NOMINAL:g} (nominal grid); true spacing {contig['spacing_s']:.4f} s"}),
            "contract_stand_ins": ["device.platform", "device.model", "time", "clock_sync", "gps.start_point",
                                   "raw/raw_manifest.json capture_video", "privacy.*_blurred", "privacy/blur_report.json"],
            "cr": "CR-T013-1",
        }},
    }
    (sess / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    from contracts.validate import validate_session

    rep = validate_session(sess, check_parent=True)
    if not rep.ok:
        raise ConvertError(f"{sess}: contract validation failed: " + "; ".join(f"{i.code}: {i.message}" for i in rep.errors[:6]))
    return sess


def guard_public_only(export_root: Path) -> list[str]:
    """Problems that must stop an open-data job: any session outside zz-misc, or not made by this converter."""
    bad = []
    root = Path(export_root)
    for mp in sorted(root.glob("*/*/meta.json")):
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{mp}: unreadable ({exc})")
            continue
        if meta.get("region_id") != REGION or mp.parent.parent.name != REGION:
            bad.append(f"{mp.parent}: region {meta.get('region_id')!r} (only {REGION} public data may run here)")
        if (meta.get("app", {}).get("converter") or {}).get("name") != CONVERTER or "open_data" not in (meta.get("extensions") or {}):
            bad.append(f"{mp.parent}: not produced by {CONVERTER} (user captures never go to Hugging Face Jobs)")
        if (meta.get("device") or {}).get("id") != DEVICE_ID:
            bad.append(f"{mp.parent}: device {meta.get('device', {}).get('id')!r} != {DEVICE_ID!r}")
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        if d.name != REGION:
            bad.append(f"{d}: region folder {d.name!r} is not allowed in an open-data job")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.open_data.dl3dv_to_session", description=__doc__.split("\n\n")[0])
    ap.add_argument("--scene", required=True, type=Path, help="<dataset root>/<scene_hash>")
    ap.add_argument("--out", required=True, type=Path, help="export root; sessions go to <out>/zz-misc/<session_id>/")
    ap.add_argument("--frames", default="60,120", help="frame counts, one session each (2 fps: 60 = 30 s, 120 = 60 s)")
    ap.add_argument("--long-side", type=int, default=960)
    ap.add_argument("--labels", type=Path, default=Path(__file__).with_name("dl3dv_labels_public.csv"))
    ap.add_argument("--layout", choices=[x[0] for x in LAYOUTS])
    ap.add_argument("--image-dir", help="preferred image folder relative to the scene (size-checked)")
    ap.add_argument("--seq-start", type=int, default=1)
    ap.add_argument("--date", default=None, help=f"synthetic UTC date for the session id (capture date unknown; default {DEFAULT_DATE} "
                                                 f"for uniform, {CONTIG_DATE} for contig so the ids never collide)")
    ap.add_argument("--sampling", choices=SAMPLINGS, default="uniform",
                    help="uniform = spread over the whole video (T-013); contig = consecutive frames at ~2 fps (T-019)")
    ap.add_argument("--segment-start", type=float, default=SEGMENT_START_DEFAULT, help="contig: segment start as a fraction 0..1 of the video")
    ap.add_argument("--target-fps", type=float, default=TARGET_FPS, help="contig: target extraction rate (P0 capture: 2)")
    ap.add_argument("--scene-code")
    ap.add_argument("--environment", choices=["indoor", "outdoor"])
    ap.add_argument("--dataset", default="DL3DV/DL3DV-Benchmark")
    a = ap.parse_args(argv)
    labels = read_labels(a.labels)
    seq = a.seq_start
    for n in [int(x) for x in a.frames.split(",") if x.strip()]:
        p = convert(a.scene, a.out, n, seq, long_side=a.long_side, labels=labels, layout=a.layout, image_dir=a.image_dir, date=a.date,
                    scene_code=a.scene_code, environment=a.environment, dataset=a.dataset, sampling=a.sampling,
                    segment_start=a.segment_start, target_fps=a.target_fps)
        print(p)
        seq += 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
