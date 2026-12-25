"""Keyframe selection v0 (deliberately simple).

A frame becomes a keyframe when, relative to the last keyframe:

* the time gap is at least ``min_dt_s`` (otherwise never), and
* the gap reaches ``max_dt_s`` (always), or
* with a device pose: the camera moved >= ``trans_m`` or turned >= ``rot_deg``;
  without one: the mean absolute difference of 32x24 grey thumbnails >= ``img_diff``.

The first frame is always a keyframe. Thresholds come from ``live.controls`` (sensitivity).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from PIL import Image

from live.controls import KeyframeSettings
from live.source import FramePacket

THUMB = (32, 24)


def thumbnail(path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("L").resize(THUMB, Image.BILINEAR), np.float32) / 255.0


def rotation_deg(Ra: np.ndarray, Rb: np.ndarray) -> float:
    c = (np.trace(Ra.T @ Rb) - 1.0) / 2.0
    return float(np.degrees(np.arccos(np.clip(c, -1.0, 1.0))))


@dataclass
class Decision:
    frame_id: int
    keep: bool
    reason: str
    score: Optional[float] = None


@dataclass
class KeyframeSelector:
    cfg: KeyframeSettings
    last: Optional[FramePacket] = None
    _last_thumb: Optional[np.ndarray] = None
    log: list = field(default_factory=list)

    def decide(self, p: FramePacket, hurry: bool = False) -> Decision:
        """``hurry`` (L-009, before the first map): only the time counts."""
        if self.last is None:
            d = Decision(p.frame_id, True, "first")
        else:
            dt = p.t - self.last.t
            if dt < self.cfg.min_dt_s:
                d = Decision(p.frame_id, False, "min_dt", dt)
            elif hurry:
                d = Decision(p.frame_id, True, "start", dt)
            elif dt >= self.cfg.max_dt_s:
                d = Decision(p.frame_id, True, "max_dt", dt)
            elif p.device_c2w is not None and self.last.device_c2w is not None:
                tr = float(np.linalg.norm(p.device_c2w[:3, 3] - self.last.device_c2w[:3, 3]))
                rot = rotation_deg(self.last.device_c2w[:3, :3], p.device_c2w[:3, :3])
                keep = tr >= self.cfg.trans_m or rot >= self.cfg.rot_deg
                d = Decision(p.frame_id, keep, "pose_motion" if keep else "pose_still", max(tr / self.cfg.trans_m, rot / self.cfg.rot_deg))
            else:
                th = thumbnail(p.image)
                if self._last_thumb is None:
                    self._last_thumb = thumbnail(self.last.image)
                diff = float(np.abs(th - self._last_thumb).mean())
                keep = diff >= self.cfg.img_diff
                d = Decision(p.frame_id, keep, "image_change" if keep else "image_still", diff)
                if keep:
                    self._last_thumb = th
        if d.keep:
            if d.reason != "image_change":
                self._last_thumb = None  # recomputed lazily from the new keyframe
            self.last = p
        self.log.append(d)
        return d

    def summary(self) -> dict:
        reasons: dict = {}
        for d in self.log:
            reasons[d.reason] = reasons.get(d.reason, 0) + 1
        return {"n_seen": len(self.log), "n_keyframes": sum(d.keep for d in self.log), "reasons": reasons}
