"""Batched plate OCR with the full probability matrix.

fast-alpr reads one crop at a time and keeps only the top character per slot. Decoding the
model output here instead gives three things: every plate in a photo is read in one batch,
each character keeps its runners-up (for alternative readings and fuzzy matching), and the
v2 models' country head comes along for free.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np

logger = logging.getLogger("platescan")

# Words that show up in the onnxruntime error when a model rejects a batch dimension it
# wasn't exported for, e.g. "Got invalid dimensions for input: ... index: 0 Got: 3 Expected: 1".
_BATCH_ERROR_HINTS = ("batch", "dimension", "shape")


def _looks_like_batch_limit(exc: Exception) -> bool:
    """Heuristic: does this exception look like the model has a fixed batch size?

    Kept simple and message-based rather than probing further, so a one-off failure
    (a bad crop, a transient provider hiccup) does not permanently disable batching."""
    return any(hint in str(exc).lower() for hint in _BATCH_ERROR_HINTS)


@dataclass(frozen=True)
class OcrOut:
    text: str
    chars: tuple[float, ...]
    alts: tuple[tuple[tuple[str, float], ...], ...]
    country: str | None
    country_conf: float


def decode(probs: np.ndarray, alphabet: str, pad_char: str | None,
           region_probs: np.ndarray | None = None, region_labels=None, top: int = 3) -> OcrOut:
    """One plate: `probs` is (slots, len(alphabet)) softmax output."""
    probs = np.asarray(probs, dtype=np.float32).reshape(-1, len(alphabet))
    order = np.argsort(-probs, axis=1)[:, :top]
    text, chars, alts = [], [], []
    for slot in range(probs.shape[0]):
        ch = alphabet[order[slot, 0]].upper()  # defensive: alphabets are expected uppercase already
        if not ch.isalnum():
            continue  # padding (anywhere) or a symbol the plate alphabet does not use
        text.append(ch)
        chars.append(round(float(probs[slot, order[slot, 0]]), 4))
        alts.append(tuple((alphabet[j].upper(), round(float(probs[slot, j]), 4))
                          for j in order[slot] if alphabet[j].isalnum()))
    country, country_conf = None, 0.0
    if region_probs is not None and region_labels:
        rp = np.asarray(region_probs, dtype=np.float32).reshape(-1)
        k = int(np.argmax(rp))
        if region_labels[k] != "Unknown":
            country, country_conf = region_labels[k], round(float(rp[k]), 4)
    return OcrOut("".join(text), tuple(chars), tuple(alts), country, country_conf)


class BatchOcr:
    """Wraps a fast_plate_ocr LicensePlateRecognizer; reads many crops in one call."""

    def __init__(self, recognizer) -> None:
        self.r = recognizer
        self.cfg = recognizer.config
        self._batch_ok = True

    def _prep(self, crop: np.ndarray) -> np.ndarray:
        if self.cfg.image_color_mode == "grayscale":
            return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if self.cfg.image_color_mode == "rgb":
            return cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        return crop

    def read(self, crops: list[np.ndarray]) -> list[OcrOut]:
        if not crops:
            return []
        imgs = [self._prep(c) for c in crops]
        if self._batch_ok and len(imgs) > 1:
            try:
                return self._run(imgs)
            except Exception as exc:
                logger.warning("BatchOcr: batch read of %d crops failed (%s); "
                               "falling back to one crop at a time", len(imgs), exc)
                if _looks_like_batch_limit(exc):
                    self._batch_ok = False  # model exported with a fixed batch of 1: stop retrying
                # otherwise this looked like a one-off (bad crop, transient error): keep
                # batching enabled and just fall back for this call.
        out: list[OcrOut] = []
        for im in imgs:
            out += self._run([im])
        return out

    def _run(self, imgs: list[np.ndarray]) -> list[OcrOut]:
        # fast_plate_ocr has no public batched-inference API that also returns raw
        # probabilities, so this reaches into two internals: `core.process.preprocess_image`
        # (batches/casts the input array) and `inference.plate_recognizer.
        # _load_image_from_source` (resizes crops to the model's input size per its config).
        # Pin fast-plate-ocr in pyproject.toml so these keep matching what's installed.
        from fast_plate_ocr.core.process import preprocess_image
        from fast_plate_ocr.inference.plate_recognizer import _load_image_from_source

        x = preprocess_image(_load_image_from_source(imgs, self.cfg))
        names = [self.r.plate_output_name]
        if self.r.has_region_head:
            names.append(self.r.region_output_name)
        raw = dict(zip(names, self.r.model.run(names, {"input": x})))
        plates = raw[self.r.plate_output_name].reshape(len(imgs), self.cfg.max_plate_slots, len(self.cfg.alphabet))
        regions = raw.get(self.r.region_output_name) if self.r.has_region_head else None
        labels = self.cfg.plate_regions if self.r.has_region_head else None
        return [decode(plates[i], self.cfg.alphabet, self.cfg.pad_char,
                       None if regions is None else regions[i], labels)
                for i in range(len(imgs))]
