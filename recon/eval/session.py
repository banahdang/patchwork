"""Read an exported session (contract 1.2.x) for evaluation.

Only reads; never writes into the session except ``derived/`` (reference SfM). The
validator in ``contracts/validate.py`` runs first; a session with errors is refused.
Poses are read with ``contracts.conventions`` (no local quaternion code).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from contracts import conventions as cv


EVAL_SFM_PREFIX = "sfm_eval_"  # = recon.eval.sfm.EVAL_PREFIX (T-019)
EVAL_SFM_PURPOSE = "evaluation_only_heldout_registration"


class SessionError(ValueError):
    pass


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_poses_csv(path: Path) -> tuple[list[int], np.ndarray, np.ndarray]:
    """poses.csv (frame_id,t_device,tx,ty,tz,qx,qy,qz,qw) -> ids, t, (N,4,4) canonical c2w."""
    rows = _read_csv(path)
    ids = [int(r["frame_id"]) for r in rows]
    t = np.array([float(r["t_device"]) for r in rows])
    T = np.stack([cv.pose_to_matrix([float(r["tx"]), float(r["ty"]), float(r["tz"])],
                                    [float(r["qx"]), float(r["qy"]), float(r["qz"]), float(r["qw"])]) for r in rows]) if rows else np.zeros((0, 4, 4))
    return ids, t, T


def write_poses_csv(path: Path, ids, t, T) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame_id", "t_device", "tx", "ty", "tz", "qx", "qy", "qz", "qw"])
        for i, ti, Ti in zip(ids, t, T):
            p, q = cv.matrix_to_pose(Ti)
            w.writerow([int(i), f"{ti:.6f}"] + [f"{v:.9f}" for v in p] + [f"{v:.9f}" for v in q])


@dataclass
class SfmRef:
    folder: Path
    tool: str
    tool_version: str
    ids: list[int]
    t: np.ndarray
    T: np.ndarray
    meta: dict
    points: Optional[np.ndarray] = None  # sparse points in the SfM world (N,3)

    def pose_of(self) -> dict[int, np.ndarray]:
        return {i: T for i, T in zip(self.ids, self.T)}


@dataclass
class Session:
    path: Path
    meta: dict
    frame_ids: list[int]
    t: np.ndarray
    rgb: dict[int, Path]
    device_T: Optional[np.ndarray] = None  # A path (arkit / arcore) device poses aligned with frame_ids
    intrinsics: Optional[dict] = None
    gps: list[dict] = field(default_factory=list)
    sfm: dict[str, SfmRef] = field(default_factory=dict)
    validation: Optional[dict] = None
    # T-019: evaluation-only registrations (derived/sfm_eval_*): held-out reference poses for the appearance placement.
    # Kept apart from ``sfm`` so nothing that hands an SfM folder to a method (B1, B2, pose reference) can pick one up.
    sfm_eval: dict[str, SfmRef] = field(default_factory=dict)

    @property
    def session_id(self) -> str:
        return self.meta["session_id"]

    @property
    def region(self) -> str:
        return self.meta["region_id"]

    @property
    def pose_source(self) -> str:
        return self.meta.get("capture", {}).get("pose_source", "none")

    @property
    def path_kind(self) -> str:
        """'A' (device AR poses) or 'S' (SfM reference)."""
        return "A" if self.pose_source in ("arkit", "arcore") else "S"

    @property
    def manual(self) -> bool:
        return self.meta.get("capture", {}).get("frame_selection") == "manual"

    @property
    def capture_path(self) -> str:
        if self.pose_source == "sfm":
            return "D1-V"
        if self.pose_source == "arkit":
            return "D1-N"
        if self.pose_source == "arcore":
            return "D2"
        return "unknown"

    def image_size(self) -> tuple[int, int]:
        from PIL import Image

        with Image.open(self.rgb[self.frame_ids[0]]) as im:
            return im.size

    def info(self) -> dict:
        m = self.meta
        cap = m.get("capture", {})
        return {
            "session_id": m["session_id"],
            "region": m["region_id"],
            "scene": m.get("scene_code"),
            "mode": m.get("method_code"),
            "device_id": m.get("device", {}).get("id"),
            "capture_path": self.capture_path,
            "pose_source": self.pose_source,
            "stabilization": cap.get("stabilization"),
            "actual_duration_s": float(self.t[-1] - self.t[0]) if len(self.t) else 0.0,
            "early_stop": bool((m.get("extensions") or {}).get("early_stop", False)),
            "place_id": _place_key(m),
            "n_frames": len(self.frame_ids),
            "extraction_fps": (cap.get("video") or {}).get("extraction", {}).get("fps"),
        }


def _place_key(meta: dict):
    ext = meta.get("extensions") or {}
    pl = ((ext.get("recon_converter") or {}).get("evidence") or {}).get("place_link")
    if isinstance(pl, dict):
        return pl.get("place_key") or pl.get("key")
    return pl


def load_sfm(folder: Path) -> SfmRef:
    meta = json.loads((folder / "sfm_meta.json").read_text(encoding="utf-8"))
    ids, t, T = read_poses_csv(folder / "poses.csv")
    pts = None
    if (folder / "points3d.npy").is_file():
        pts = np.load(folder / "points3d.npy")
    return SfmRef(folder, meta.get("tool", "?"), str(meta.get("tool_version", "?")), ids, t, T, meta, pts)


def load_session(path: Path, validate: bool = True, check_raw_hash: bool = False) -> Session:
    path = Path(path)
    if validate:
        from contracts.validate import validate_session

        rep = validate_session(path, check_parent=True, check_raw_hash=check_raw_hash)
        if not rep.ok:
            raise SessionError(f"{path}: contract validation failed: " + "; ".join(f"{i.code}: {i.message}" for i in rep.errors[:5]))
        vinfo = {"ok": True, "warnings": [i.code for i in rep.warnings], "contract_version": rep.to_dict()["contract_version"]}
    else:
        vinfo = {"ok": None}
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    device_T = None
    if (path / "poses.csv").is_file():
        ids, t, device_T = read_poses_csv(path / "poses.csv")
    elif (path / "frames.csv").is_file():
        rows = _read_csv(path / "frames.csv")
        ids = [int(r["frame_id"]) for r in rows]
        t = np.array([float(r["t_device"]) for r in rows])
    else:
        raise SessionError(f"{path}: neither poses.csv nor frames.csv")
    rgb = {}
    for p in (path / "rgb").iterdir():
        if p.stem.isdigit() and p.suffix.lower() in (".jpg", ".png"):
            rgb[int(p.stem)] = p
    missing = [i for i in ids if i not in rgb]
    if missing:
        raise SessionError(f"{path}: rgb/ misses frames {missing[:5]}")
    intr = json.loads((path / "intrinsics.json").read_text()) if (path / "intrinsics.json").is_file() else None
    gps = _read_csv(path / "gps.csv") if (path / "gps.csv").is_file() else []
    s = Session(path, meta, ids, np.asarray(t, float), rgb, device_T, intr, gps, {}, vinfo)
    derived = path / "derived"
    if derived.is_dir():
        for d in sorted(derived.iterdir()):
            if d.is_dir() and d.name.startswith("sfm_") and (d / "sfm_meta.json").is_file():
                ref = load_sfm(d)
                if d.name.startswith(EVAL_SFM_PREFIX) or ref.meta.get("purpose") == EVAL_SFM_PURPOSE:
                    s.sfm_eval[d.name] = ref
                    continue
                s.sfm.setdefault(ref.tool, ref)
                s.sfm[d.name] = ref
    return s


def find_sessions(root: Path) -> list[Path]:
    """Session folders below an export root (<region>/<session_id>/meta.json)."""
    root = Path(root)
    if (root / "meta.json").is_file():
        return [root]
    return sorted(p.parent for p in root.glob("*/*/meta.json") if not p.parent.parent.name.startswith(("_", ".")))
