"""Cheap image enhancements used only when a plain read is not confident."""
from __future__ import annotations

import cv2
import numpy as np


def sharpen(img: np.ndarray, amount: float = 1.6, sigma: float = 1.5) -> np.ndarray:
    """Unsharp mask: recovers edges lost to mild blur, rain, and cheap optics."""
    blurred = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blurred, -amount, 0)


def clahe(img: np.ndarray, clip: float = 3.0) -> np.ndarray:
    """Local contrast: lifts dark frames and cuts through fog/haze."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)


def denoise(img: np.ndarray) -> np.ndarray:
    """Edge-preserving smoothing for sensor noise / night grain."""
    return cv2.bilateralFilter(img, 5, 40, 40)


def deblur(img: np.ndarray) -> np.ndarray:
    """Aggressive sharpening for motion blur (approximation; no kernel estimate)."""
    return sharpen(denoise(img), amount=2.5, sigma=2.5)


VARIANTS = [
    ("sharpen", sharpen),
    ("clahe", lambda i: sharpen(clahe(i), amount=1.0)),
    ("deblur", deblur),
]


def upscale(img: np.ndarray, factor: float) -> np.ndarray:
    return cv2.resize(img, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
