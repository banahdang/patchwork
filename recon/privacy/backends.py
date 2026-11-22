"""Detector backends for the blur step.

``egoblur`` (default, 1st choice, HD-12)
    Meta EgoBlur face + licence-plate detectors (TorchScript, Apache-2.0 per the
    EgoBlur README). Weights are downloaded by the user from
    https://www.projectaria.com/tools/egoblur (not reachable from the cloud
    workspace). Gen2 (default) runs through the ``egoblur`` PyPI package
    (detectron2-scripted model); Gen1 runs with plain torch + torchvision.
    Default thresholds are EgoBlur's ``camera-rgb`` values
    (face 0.67416, plate 0.74475, gen2/script/constants.py of EgoBlur 2.0.1).
``opencv`` (fallback)
    OpenCV YuNet face detector (``face_detection_yunet_2023mar.onnx``, MIT,
    opencv_zoo) at three scales (YuNet covers ~10-300 px faces per scale) +
    open-image-models YOLOv9-t licence-plate detector
    (``yolo-v9-t-640-license-plates-end2end.onnx``, MIT) on the full frame and
    overlapping square tiles. CPU only, fast.

Both are fail-closed: any missing file or dependency raises ``BlurUnavailable``.
``ColorMarkerBackend`` exists only for the test-suite and is not selectable
from the command line.
"""

from __future__ import annotations

import glob
import hashlib
from pathlib import Path

import numpy as np

from recon.privacy.blur import BlurUnavailable, Detection

README_HINT = "see recon/README.md section 'Blur models' (download on the Mac, not in the cloud workspace)"
EGOBLUR_GEN2_THRESHOLDS = {"face": 0.67416, "license_plate": 0.74475}  # camera-rgb, EgoBlur 2.0.1 constants.py
EGOBLUR_GEN1_THRESHOLDS = {"face": 0.9, "license_plate": 0.9}  # EgoBlur gen1 demo defaults
EGOBLUR_RESIZE = 1200  # gen2 demo: shortest edge 1200, longest edge capped at 1200
YUNET_FILE = "face_detection_yunet_2023mar.onnx"
LP_ONNX_FILE = "yolo-v9-t-640-license-plates-end2end.onnx"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _need(path: Path | None, what: str) -> Path:
    if path is None or not Path(path).is_file():
        raise BlurUnavailable(f"{what} not found ({path or 'no file matched'}); refusing to convert without blur - {README_HINT}")
    return Path(path)


def find_egoblur_models(models_dir: str | Path, gen: int) -> tuple[Path | None, Path | None]:
    d = Path(models_dir)
    roots = [d, d / "egoblur"]

    def first(patterns):
        for r in roots:
            for p in patterns:
                hits = sorted(glob.glob(str(r / p)))
                if hits:
                    return Path(hits[0])
        return None

    if gen == 2:
        return first(["ego_blur_face_gen2.jit", "*face*gen2*.jit"]), first(["ego_blur_lp_gen2.jit", "*lp*gen2*.jit"])
    return first(["ego_blur_face_gen1.jit", "ego_blur_face.jit"]), first(["ego_blur_lp_gen1.jit", "ego_blur_lp.jit"])


class EgoBlurBackend:
    name = "egoblur"

    def __init__(self, face_model, lp_model, gen: int = 2, device: str = "auto", thresholds: dict | None = None, nms_iou: float | None = None):
        if gen not in (1, 2):
            raise ValueError("gen must be 1 or 2")
        self.gen = gen
        self.face_path = _need(face_model, f"EgoBlur gen{gen} face model (.jit)")
        self.lp_path = _need(lp_model, f"EgoBlur gen{gen} licence-plate model (.jit)")
        self.thresholds = dict(EGOBLUR_GEN2_THRESHOLDS if gen == 2 else EGOBLUR_GEN1_THRESHOLDS, **(thresholds or {}))
        self.nms_iou = nms_iou if nms_iou is not None else (0.5 if gen == 2 else 0.3)
        try:
            import torch
            import torchvision  # noqa: F401
        except ImportError as exc:
            raise BlurUnavailable(f"PyTorch/torchvision not installed ({exc}): pip install -r recon/requirements-egoblur.txt - {README_HINT}") from exc
        self._torch = torch
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"  # EgoBlur README: CPU on macOS
        if device == "mps" and not (getattr(torch.backends, "mps", None) and torch.backends.mps.is_available()):
            raise BlurUnavailable("--blur-device mps requested but torch.backends.mps is not available")
        self.device = device
        self._sha = {"face": _sha256(self.face_path), "license_plate": _sha256(self.lp_path)}
        try:
            if gen == 2:
                self._init_gen2()
            else:
                self._face = torch.jit.load(str(self.face_path), map_location="cpu").to(device).eval()
                self._lp = torch.jit.load(str(self.lp_path), map_location="cpu").to(device).eval()
        except BlurUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - any load failure must stop the conversion
            raise BlurUnavailable(f"EgoBlur gen{gen} models failed to load on {device}: {exc}") from exc

    def _init_gen2(self) -> None:
        try:
            from gen2.script.detectron2.export.torchscript_patch import patch_instances
            from gen2.script.predictor import PATCH_INSTANCES_FIELDS, ClassID, EgoblurDetector
        except ImportError as exc:
            raise BlurUnavailable(f"EgoBlur gen2 needs the 'egoblur' package ({exc}): pip install -r recon/requirements-egoblur.txt") from exc
        self._patch = lambda: patch_instances(fields=PATCH_INSTANCES_FIELDS)
        resize = {"min_size_test": EGOBLUR_RESIZE, "max_size_test": EGOBLUR_RESIZE}
        self._face = EgoblurDetector(str(self.face_path), self.device, ClassID.FACE, self.thresholds["face"], self.nms_iou, resize_aug=resize)
        self._lp = EgoblurDetector(str(self.lp_path), self.device, ClassID.LICENSE_PLATE, self.thresholds["license_plate"], self.nms_iou, resize_aug=resize)

    def _tensor(self, rgb: np.ndarray):
        bgr_chw = np.ascontiguousarray(rgb[:, :, ::-1].transpose(2, 0, 1))
        return self._torch.from_numpy(bgr_chw).to(self.device)

    def detect(self, rgb: np.ndarray) -> list[Detection]:
        torch = self._torch
        out: list[Detection] = []
        if self.gen == 1:
            import torchvision

            for kind, model in (("face", self._face), ("license_plate", self._lp)):
                with torch.no_grad():
                    boxes, _, scores, _ = model(self._tensor(rgb))
                keep = torchvision.ops.nms(boxes, scores, self.nms_iou)
                b, s = boxes[keep].cpu().numpy(), scores[keep].cpu().numpy()
                for box, score in zip(b, s):
                    if score > self.thresholds[kind]:
                        out.append(Detection(kind, tuple(float(v) for v in box), float(score)))
            return out
        t = self._tensor(rgb)
        with self._patch():
            for kind, det in (("face", self._face), ("license_plate", self._lp)):
                res = det.run(t)
                for box in (res[0] if res else []):
                    out.append(Detection(kind, tuple(float(v) for v in box[:4]), None))
        return out

    def info(self) -> dict:
        import importlib.metadata as md

        def ver(p):
            try:
                return md.version(p)
            except md.PackageNotFoundError:
                return None

        return {
            "name": f"egoblur-gen{self.gen}",
            "device": self.device,
            "versions": {"torch": ver("torch"), "torchvision": ver("torchvision"), "egoblur": ver("egoblur")},
            "models": [
                {"kind": "face", "file": self.face_path.name, "sha256": self._sha["face"], "threshold": self.thresholds["face"], "license": "Apache-2.0 (EgoBlur README)"},
                {"kind": "license_plate", "file": self.lp_path.name, "sha256": self._sha["license_plate"], "threshold": self.thresholds["license_plate"], "license": "Apache-2.0 (EgoBlur README)"},
            ],
            "nms_iou": self.nms_iou,
            "resize": EGOBLUR_RESIZE if self.gen == 2 else None,
        }


def _nms(boxes: list[tuple[float, float, float, float]], scores: list[float], iou: float) -> list[int]:
    if not boxes:
        return []
    b = np.asarray(boxes, float)
    s = np.asarray(scores, float)
    order = s.argsort()[::-1]
    keep = []
    area = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(b[i, 0], b[order[1:], 0])
        yy1 = np.maximum(b[i, 1], b[order[1:], 1])
        xx2 = np.minimum(b[i, 2], b[order[1:], 2])
        yy2 = np.minimum(b[i, 3], b[order[1:], 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        ov = inter / np.maximum(area[i] + area[order[1:]] - inter, 1e-9)
        order = order[1:][ov <= iou]
    return keep


class OpenCVBackend:
    name = "opencv"

    def __init__(self, face_model, lp_model, face_threshold: float = 0.7, lp_threshold: float = 0.25, scales=(1.0, 0.5, 0.25)):
        self.face_path = _need(face_model, f"YuNet face model {YUNET_FILE}")
        self.lp_path = _need(lp_model, f"licence-plate model {LP_ONNX_FILE}")
        try:
            import cv2
            import onnxruntime as ort
        except ImportError as exc:
            raise BlurUnavailable(f"opencv-python-headless / onnxruntime missing ({exc}): pip install -r recon/requirements.txt") from exc
        if not hasattr(cv2, "FaceDetectorYN"):
            raise BlurUnavailable("this OpenCV build has no FaceDetectorYN (need OpenCV >= 4.5.4)")
        try:
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        except Exception:  # noqa: BLE001 - cosmetic only
            pass
        self._cv2 = cv2
        self.face_threshold, self.lp_threshold, self.scales = face_threshold, lp_threshold, tuple(scales)
        try:
            self._face = cv2.FaceDetectorYN.create(str(self.face_path), "", (320, 320), face_threshold, 0.3, 5000)
            self._lp = ort.InferenceSession(str(self.lp_path), providers=["CPUExecutionProvider"])
        except Exception as exc:  # noqa: BLE001
            raise BlurUnavailable(f"fallback blur models failed to load: {exc}") from exc
        shape = self._lp.get_inputs()[0].shape
        self._lp_size = int(shape[-1]) if isinstance(shape[-1], int) else 640
        self._lp_in = self._lp.get_inputs()[0].name
        self._sha = {"face": _sha256(self.face_path), "license_plate": _sha256(self.lp_path)}
        self._versions = {"opencv": cv2.__version__, "onnxruntime": ort.__version__}

    def _faces(self, bgr: np.ndarray) -> list[Detection]:
        cv2 = self._cv2
        h, w = bgr.shape[:2]
        boxes, scores = [], []
        for s in self.scales:
            if min(h, w) * s < 64:
                continue
            img = bgr if s == 1.0 else cv2.resize(bgr, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)
            self._face.setInputSize((img.shape[1], img.shape[0]))
            _, faces = self._face.detect(img)
            if faces is None:
                continue
            for f in faces:
                x, y, bw, bh = (float(v) / s for v in f[:4])
                boxes.append((x, y, x + bw, y + bh))
                scores.append(float(f[-1]))
        return [Detection("face", boxes[i], scores[i]) for i in _nms(boxes, scores, 0.3)]

    def _lp_tile(self, bgr: np.ndarray):
        cv2 = self._cv2
        size = self._lp_size
        h, w = bgr.shape[:2]
        r = min(size / h, size / w)
        nw, nh = int(round(w * r)), int(round(h * r))
        im = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR) if (nw, nh) != (w, h) else bgr
        dw, dh = (size - nw) / 2, (size - nh) / 2
        im = cv2.copyMakeBorder(im, int(round(dh - 0.1)), int(round(dh + 0.1)), int(round(dw - 0.1)), int(round(dw + 0.1)), cv2.BORDER_CONSTANT, value=(114, 114, 114))
        x = (im.transpose(2, 0, 1)[::-1][None].astype(np.float32)) / 255.0
        pred = self._lp.run(None, {self._lp_in: np.ascontiguousarray(x)})[0]
        out = []
        for row in np.asarray(pred).reshape(-1, pred.shape[-1]):
            score = float(row[6])
            if score < self.lp_threshold:
                continue
            x1, y1, x2, y2 = ((row[1] - dw) / r, (row[2] - dh) / r, (row[3] - dw) / r, (row[4] - dh) / r)
            out.append(((float(x1), float(y1), float(x2), float(y2)), score))
        return out

    def _plates(self, bgr: np.ndarray) -> list[Detection]:
        h, w = bgr.shape[:2]
        tiles = [(0, 0, w, h)]
        side = min(w, h)
        if max(w, h) > 1.2 * side:  # overlapping square tiles along the long axis: plates stay larger at model input
            n = int(np.ceil((max(w, h) - side) / (side * 2 / 3))) + 1
            for i in range(n):
                off = int(round(i * (max(w, h) - side) / max(1, n - 1)))
                tiles.append((off, 0, off + side, h) if w > h else (0, off, w, off + side))
        boxes, scores = [], []
        for x0, y0, x1, y1 in tiles:
            for (a, b, c, d), s in self._lp_tile(np.ascontiguousarray(bgr[y0:y1, x0:x1])):
                boxes.append((a + x0, b + y0, c + x0, d + y0))
                scores.append(s)
        return [Detection("license_plate", boxes[i], scores[i]) for i in _nms(boxes, scores, 0.4)]

    def detect(self, rgb: np.ndarray) -> list[Detection]:
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        return self._faces(bgr) + self._plates(bgr)

    def info(self) -> dict:
        return {
            "name": "opencv-yunet+yolov9lp",
            "device": "cpu",
            "versions": self._versions,
            "models": [
                {"kind": "face", "file": self.face_path.name, "sha256": self._sha["face"], "threshold": self.face_threshold, "scales": list(self.scales), "license": "MIT (opencv_zoo face_detection_yunet)"},
                {"kind": "license_plate", "file": self.lp_path.name, "sha256": self._sha["license_plate"], "threshold": self.lp_threshold, "license": "MIT (ankandrew/open-image-models)"},
            ],
        }


class ColorMarkerBackend:
    """TEST ONLY. 'Faces' are magenta blobs with a yellow strip on top (so they are found only when the
    detector sees the image upright); 'plates' are cyan blobs. Not reachable from the CLI."""

    name = "test-color-marker"

    def __init__(self, tol: int = 60):
        self.tol = tol
        self.calls = 0

    def _blobs(self, rgb, color):
        import cv2

        d = np.abs(rgb.astype(np.int16) - np.array(color, np.int16)).max(axis=2)
        mask = (d < self.tol).astype(np.uint8)
        if tuple(color) == (255, 0, 255):  # close the dark 'eyes' so a marker face stays one blob
            import cv2 as _cv2

            mask = _cv2.morphologyEx(mask, _cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        return [tuple(map(int, stats[i, :4])) for i in range(1, n) if stats[i, 4] >= 9]

    def detect(self, rgb: np.ndarray) -> list[Detection]:
        self.calls += 1
        out = []
        yellow = self._blobs(rgb, (255, 255, 0))
        for x, y, w, h in self._blobs(rgb, (255, 0, 255)):
            above = any(abs((yx + yw / 2) - (x + w / 2)) < w / 2 and 0 <= y - (yy + yh) <= max(3, h // 4) for yx, yy, yw, yh in yellow)
            if above:
                out.append(Detection("face", (x, y, x + w, y + h), 1.0))
        for x, y, w, h in self._blobs(rgb, (0, 255, 255)):
            out.append(Detection("license_plate", (x, y, x + w, y + h), 1.0))
        return out

    def info(self) -> dict:
        # Contract >= 1.2.1 requires a non-empty model list with real-looking sha256 values.
        # This backend has no model file; the digest identifies the built-in marker detector.
        return {"name": self.name, "device": "cpu", "note": "test-suite only",
                "models": [{"file": "builtin:test-color-marker", "sha256": "6a518966d0fdf73071dc4d4b70100a2c014fe69a891a4d31481cf66f9a0a0942"}]}


def make_backend(backend: str, models_dir: str | Path | None, *, face_model=None, lp_model=None, gen: int = 2, device: str = "auto"):
    """Backend for the CLI. Raises BlurUnavailable with an actionable message."""
    if backend == "egoblur":
        if models_dir and (face_model is None or lp_model is None):
            f, l = find_egoblur_models(models_dir, gen)
            face_model, lp_model = face_model or f, lp_model or l
        return EgoBlurBackend(face_model, lp_model, gen=gen, device=device)
    if backend == "opencv":
        d = Path(models_dir) if models_dir else None
        face_model = face_model or (d / YUNET_FILE if d else None)
        lp_model = lp_model or (d / LP_ONNX_FILE if d else None)
        return OpenCVBackend(face_model, lp_model)
    raise BlurUnavailable(f"unknown blur backend {backend!r} (egoblur | opencv)")
