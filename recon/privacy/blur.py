"""Face and licence-plate blur applied to frames before they are written (HUB HD-12).

``FrameBlurrer.process`` takes a frame that exists only in memory, turns it
upright for the detector (detectors are trained on upright images; NeRFCapture
frames are stored in sensor orientation, i.e. on their side when the phone was
held in portrait), detects faces and plates, blurs the boxes and turns the
result back. ``np.rot90`` is lossless, so pixels outside the boxes are
unchanged. The caller writes only the returned image.

Fail-closed: a backend that cannot load raises ``BlurUnavailable``; the
converter then stops - it never writes frames without blur.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

KINDS = ("face", "license_plate")


class BlurUnavailable(RuntimeError):
    """The blur backend cannot run (weights missing, dependency missing). Never continue without blur."""


@dataclass
class Detection:
    kind: str  # "face" | "license_plate"
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels of the image given to the detector
    score: float | None = None


# --------------------------------------------------------------------------
# Orientation
# --------------------------------------------------------------------------


def orientation_from_c2w(c2w: np.ndarray, min_tilt: float = 0.5) -> int | None:
    """Quarter turns (np.rot90 k) that make the stored image upright, from a canonical c2w pose.

    World +Y is up (patchwork-gl-c2w-v1); camera +Y is the image's up. The world
    up vector expressed in camera axes tells where "up" lies in the image.
    Returns None when the camera looks almost straight up or down.
    """
    r = np.asarray(c2w, float)[:3, :3]
    up_c = r.T @ np.array([0.0, 1.0, 0.0])
    x, y = float(up_c[0]), float(up_c[1])
    if math.hypot(x, y) < min_tilt:
        return None
    a = math.degrees(math.atan2(-x, y))  # 0: upright, +90: up points to image left
    return int(-round(a / 90.0)) % 4


def session_orientations(c2ws: list[np.ndarray]) -> list[int]:
    """Per-frame k; frames with an undefined k get the session's most common k (0 if none)."""
    ks = [orientation_from_c2w(m) for m in c2ws]
    known = [k for k in ks if k is not None]
    mode = max(set(known), key=known.count) if known else 0
    return [mode if k is None else k for k in ks]


def rotate_boxes(boxes: list[tuple[float, float, float, float]], k: int, w: int, h: int) -> list[tuple[float, float, float, float]]:
    """Map boxes from an image of size (w, h) into ``np.rot90(image, k)`` coordinates."""
    k %= 4
    out = []
    for x1, y1, x2, y2 in boxes:
        pts = [(x1, y1), (x2, y1), (x1, y2), (x2, y2)]
        if k == 1:
            pts = [(y, w - x) for x, y in pts]
        elif k == 2:
            pts = [(w - x, h - y) for x, y in pts]
        elif k == 3:
            pts = [(h - y, x) for x, y in pts]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        out.append((min(xs), min(ys), max(xs), max(ys)))
    return out


# --------------------------------------------------------------------------
# Blur
# --------------------------------------------------------------------------


def scaled_box(box, scale: float, w: int, h: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = box
    cx, cy, bw, bh = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) * scale, (y2 - y1) * scale
    return (
        max(0, int(math.floor(cx - bw / 2))),
        max(0, int(math.floor(cy - bh / 2))),
        min(w, int(math.ceil(cx + bw / 2))),
        min(h, int(math.ceil(cy + bh / 2))),
    )


def blur_boxes(img: np.ndarray, dets: list[Detection], scale: float = 1.2) -> np.ndarray:
    """Irreversibly blur each (enlarged) box: coarse pixelation then a wide Gaussian."""
    import cv2

    out = img.copy()
    h, w = img.shape[:2]
    for d in dets:
        x1, y1, x2, y2 = scaled_box(d.box, scale, w, h)
        bw, bh = x2 - x1, y2 - y1
        if bw < 1 or bh < 1:
            continue
        roi = out[y1:y2, x1:x2]
        small = cv2.resize(roi, (max(1, bw // 16), max(1, bh // 16)), interpolation=cv2.INTER_AREA)
        big = cv2.resize(small, (bw, bh), interpolation=cv2.INTER_LINEAR)
        k = max(3, (max(bw, bh) // 4) | 1)
        out[y1:y2, x1:x2] = cv2.GaussianBlur(big, (k, k), 0)
    return out


@dataclass
class FrameRecord:
    frame_id: int
    k: int
    counts: dict
    boxes: list  # [x1, y1, x2, y2, kind, score] in stored-image pixels (before box enlargement)
    seconds: float


@dataclass
class FrameBlurrer:
    backend: object
    box_scale: float = 1.2
    records: list[FrameRecord] = field(default_factory=list)
    started: float = field(default_factory=time.time)

    def process(self, rgb: np.ndarray, frame_id: int, k: int = 0) -> tuple[np.ndarray, bool]:
        """Return (image to write, changed). ``rgb`` is HxWx3 uint8 in stored orientation."""
        if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
            raise ValueError(f"frame {frame_id}: expected HxWx3 uint8, got {rgb.shape} {rgb.dtype}")
        t0 = time.time()
        k %= 4
        up = np.ascontiguousarray(np.rot90(rgb, k)) if k else rgb
        dets = list(self.backend.detect(up))
        for d in dets:
            if d.kind not in KINDS:
                raise ValueError(f"backend returned unknown kind {d.kind!r}")
        counts = {kind: sum(d.kind == kind for d in dets) for kind in KINDS}
        if not dets:
            self.records.append(FrameRecord(frame_id, k, counts, [], time.time() - t0))
            return rgb, False
        blurred = blur_boxes(up, dets, self.box_scale)
        out = np.ascontiguousarray(np.rot90(blurred, -k)) if k else blurred
        uh, uw = up.shape[:2]
        stored = rotate_boxes([d.box for d in dets], -k, uw, uh) if k else [d.box for d in dets]
        boxes = [[round(b[0], 1), round(b[1], 1), round(b[2], 1), round(b[3], 1), d.kind, None if d.score is None else round(float(d.score), 4)] for b, d in zip(stored, dets)]
        self.records.append(FrameRecord(frame_id, k, counts, boxes, time.time() - t0))
        return out, True

    def report(self, frames_written: int) -> dict:
        totals = {kind: sum(r.counts[kind] for r in self.records) for kind in KINDS}
        info = self.backend.info() if hasattr(self.backend, "info") else {"name": type(self.backend).__name__}
        secs = [r.seconds for r in self.records]
        return {
            "report_version": "0.1.0",
            "backend": info,
            "params": {"box_scale": self.box_scale, "blur": "pixelate(1/16) + gaussian(k=max(w,h)/4)", "orientation": "detector sees the upright image (np.rot90 k per frame)"},
            "frames_total": frames_written,
            "frames_processed": len(self.records),
            "frames_with_detections": sum(1 for r in self.records if r.boxes),
            "detections": totals,
            "seconds_total": round(sum(secs), 3),
            "seconds_per_frame": round(sum(secs) / len(secs), 4) if secs else None,
            "per_frame": [
                {"frame_id": r.frame_id, "k": r.k, "face": r.counts["face"], "license_plate": r.counts["license_plate"], "boxes": r.boxes}
                for r in self.records
            ],
        }
