"""Wrapper around the detector + OCR models. Loads lazily, returns plain data."""
from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass
from typing import Protocol

import cv2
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


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    return inter / float(area(a) + area(b) - inter)


def _overlap_of_smaller(a, b) -> float:
    """Intersection as a fraction of the smaller box: catches a partial read of a plate
    that a tile edge sliced through, whose box sits inside the full plate's box."""
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area = lambda r: max(1, (r[2] - r[0]) * (r[3] - r[1]))
    return inter / float(min(area(a), area(b)))


def merge_reads(reads: list[PlateRead], iou_threshold: float = 0.4,
                containment: float = 0.6) -> list[PlateRead]:
    """Drop duplicate detections of the same plate (from overlapping tiles), keeping the
    most confident read for each physical plate. Result is sorted by confidence."""
    kept: list[PlateRead] = []
    for r in sorted(reads, key=lambda p: p.confidence, reverse=True):
        dup = any(_iou(r.box, k.box) > iou_threshold or _overlap_of_smaller(r.box, k.box) > containment
                  for k in kept)
        if not dup:
            kept.append(r)
    return kept


def tile_windows(w: int, h: int, tile: int = 640, overlap: float = 0.2):
    """Yield (x, y, x2, y2) windows covering the image with some overlap."""
    if max(w, h) <= tile:
        yield (0, 0, w, h)
        return
    step = int(tile * (1 - overlap))
    xs = list(range(0, max(1, w - tile + 1), step)) or [0]
    ys = list(range(0, max(1, h - tile + 1), step)) or [0]
    if xs[-1] + tile < w:
        xs.append(w - tile)
    if ys[-1] + tile < h:
        ys.append(h - tile)
    for y in ys:
        for x in xs:
            yield (max(0, x), max(0, y), min(w, x + tile), min(h, y + tile))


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

    def read(self, image: np.ndarray, tiled: bool = False) -> list[PlateRead]:
        """Read plates in a BGR image.

        With `tiled=True`, also scans overlapping 640px windows so small plates in a
        large, wide photo (many cars) are seen at a usable resolution. Slower, but
        still well under a second for a typical photo."""
        self.load()
        reads = self._read_once(image)
        if tiled:
            # Pass 2: overlapping tiles at native scale. Pass 3: tiles over a 2x upscale,
            # which gives the OCR more pixels on small, distant plates.
            for scale in (1.0, 2.0):
                img = image if scale == 1.0 else cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                h, w = img.shape[:2]
                for x1, y1, x2, y2 in tile_windows(w, h):
                    for r in self._read_once(img[y1:y2, x1:x2]):
                        bx1, by1, bx2, by2 = r.box
                        box = tuple(int(v / scale) for v in (bx1 + x1, by1 + y1, bx2 + x1, by2 + y1))
                        reads.append(PlateRead(r.text, r.confidence, box))
            reads = merge_reads(reads)
        reads.sort(key=lambda p: p.confidence, reverse=True)
        return reads

    def _read_once(self, image: np.ndarray) -> list[PlateRead]:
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
        return reads
