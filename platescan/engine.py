"""Wrapper around the detector + OCR models. Loads lazily, returns plain data."""
from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass
from typing import Protocol

import numpy as np

from .normalize import clean_plate, confidence_score

DETECTOR = "yolo-v9-t-384-license-plate-end2end"
OCR = "cct-xs-v1-global-model"


@dataclass(frozen=True)
class PlateRead:
    text: str
    confidence: float  # 0..1, weakest character
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in source-image pixels

    def to_dict(self) -> dict:
        d = asdict(self)
        d["box"] = list(self.box)
        return d


class Reader(Protocol):
    def read(self, image: np.ndarray) -> list[PlateRead]: ...


def _quiet_onnx() -> None:
    # onnxruntime prints CoreML partition warnings on every model load.
    os.environ.setdefault("ORT_LOGGING_LEVEL", "3")
    logging.getLogger("open_image_models").setLevel(logging.WARNING)


class PlateReader:
    """Detects plates in a BGR image and reads their text.

    Model files download to ~/.cache on first use (about 10 MB total).
    """

    def __init__(self, min_confidence: float = 0.0) -> None:
        self.min_confidence = min_confidence
        self._alpr = None

    def load(self) -> None:
        if self._alpr is None:
            _quiet_onnx()
            from fast_alpr import ALPR

            self._alpr = ALPR(detector_model=DETECTOR, ocr_model=OCR)

    def read(self, image: np.ndarray) -> list[PlateRead]:
        self.load()
        reads: list[PlateRead] = []
        for r in self._alpr.predict(image):
            if r.ocr is None:
                continue
            text = clean_plate(r.ocr.text)
            conf = round(confidence_score(r.ocr.confidence), 4)
            if not text or conf < self.min_confidence:
                continue
            b = r.detection.bounding_box
            reads.append(PlateRead(text, conf, (int(b.x1), int(b.y1), int(b.x2), int(b.y2))))
        reads.sort(key=lambda p: p.confidence, reverse=True)
        return reads
