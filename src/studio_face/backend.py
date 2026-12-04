"""YuNet face detector + SFace embedder for the take identity gate (neutral: no AFP / Muse imports).

Same models and settings as ``film_pipeline.drama.autoqc`` (model folder: ``FILM_PIPELINE_MODELS`` or
``%LOCALAPPDATA%/film_pipeline/models``). cv2 / numpy are imported lazily.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

YUNET_FILE = "face_detection_yunet_2023mar.onnx"
SFACE_FILE = "face_recognition_sface_2021dec.onnx"


@dataclass(frozen=True)
class FaceBox:
    x: float
    y: float
    w: float
    h: float
    score: float
    center_x_norm: float
    height_ratio: float            # h / frame height
    landmarks: list[float] = field(default_factory=list)   # 5 points, x/y


def models_dir() -> Path:
    env = os.environ.get("FILM_PIPELINE_MODELS")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "film_pipeline" / "models"


def _model_path(name: str) -> Path:
    path = models_dir() / name
    if not path.is_file():
        raise FileNotFoundError(
            f"QC model {name} not found in {models_dir()}; run "
            "`python tools/drama_fetch_qc_models.py` (needs extra `qc`)")
    return path


def models_available() -> bool:
    try:
        _model_path(YUNET_FILE), _model_path(SFACE_FILE)
        return True
    except FileNotFoundError:
        return False


_CACHE: dict[str, Any] = {}
# YuNet (setInputSize + detect) and SFace (alignCrop + feature) are shared stateful instances: parallel audit workers
# must not interleave calls on them.
_MODEL_LOCK = threading.RLock()


def _detector():
    import cv2
    from .cpu_governor import apply_worker_governor
    apply_worker_governor(set_cv2=True)
    if "yunet" not in _CACHE:
        _CACHE["yunet"] = cv2.FaceDetectorYN.create(
            str(_model_path(YUNET_FILE)), "", (320, 320), 0.7, 0.3, 50)
    return _CACHE["yunet"]


def _recognizer():
    import cv2
    from .cpu_governor import apply_worker_governor
    apply_worker_governor(set_cv2=True)
    if "sface" not in _CACHE:
        _CACHE["sface"] = cv2.FaceRecognizerSF.create(
            str(_model_path(SFACE_FILE)), "")
    return _CACHE["sface"]


def detect_faces(frame, *, min_score: float = 0.7) -> list[FaceBox]:
    height, width = frame.shape[:2]
    with _MODEL_LOCK:
        det = _detector()
        det.setInputSize((width, height))
        det.setScoreThreshold(min_score)
        _, rows = det.detect(frame)
    boxes = []
    for r in [] if rows is None else rows:
        x, y, w, h = (float(v) for v in r[:4])
        boxes.append(FaceBox(
            x=x, y=y, w=w, h=h, score=float(r[14]),
            center_x_norm=(x + w / 2) / width, height_ratio=h / height,
            landmarks=[float(v) for v in r[4:14]]))
    return sorted(boxes, key=lambda b: b.x)


def _face_row(box: FaceBox):
    import numpy as np
    return np.array([box.x, box.y, box.w, box.h, *box.landmarks, box.score],
                    dtype=np.float32)


def face_embedding(frame, box: FaceBox) -> list[float]:
    with _MODEL_LOCK:
        rec = _recognizer()
        aligned = rec.alignCrop(frame, _face_row(box))
        return [float(v) for v in rec.feature(aligned).flatten()]
