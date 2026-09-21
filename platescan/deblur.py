"""Motion deblur for plate crops.

A moving camera smears every plate along roughly the same streak. We do not know the
streak, so we try a small bank of linear kernels with Wiener deconvolution on a 3x
upscaled crop and keep whichever the OCR is most confident about. The winning kernel is
remembered and tried first on the next plate in the same image, so the cost is paid once.
"""
from __future__ import annotations

import cv2
import numpy as np

# Streak lengths in pixels of the 3x crop (native blur of 3..15 px), coarse to fine.
LENGTHS_COARSE = (15, 27, 39)
LENGTHS_FINE = (9, 21, 33, 45)
ANGLES = (0.0, 6.0, -6.0)


def motion_kernel(length: int, angle_deg: float) -> np.ndarray:
    k = np.zeros((length, length), np.float32)
    k[length // 2, :] = 1.0
    if angle_deg:
        M = cv2.getRotationMatrix2D((length / 2 - 0.5, length / 2 - 0.5), angle_deg, 1.0)
        k = cv2.warpAffine(k, M, (length, length))
    return k / max(float(k.sum()), 1e-6)


def wiener(img: np.ndarray, kernel: np.ndarray, snr: float = 0.02) -> np.ndarray:
    """Per-channel Wiener deconvolution in the frequency domain."""
    h, w = img.shape[:2]
    kh, kw = kernel.shape
    if kh > h or kw > w:
        return img
    kpad = np.zeros((h, w), np.float32)
    kpad[:kh, :kw] = kernel
    kpad = np.roll(kpad, (-(kh // 2), -(kw // 2)), axis=(0, 1))
    Kf = np.fft.fft2(kpad)
    filt = np.conj(Kf) / (np.abs(Kf) ** 2 + snr)
    out = np.empty_like(img, dtype=np.float32)
    for c in range(img.shape[2]):
        out[:, :, c] = np.real(np.fft.ifft2(np.fft.fft2(img[:, :, c].astype(np.float32)) * filt))
    return np.clip(out, 0, 255).astype(np.uint8)


def candidate_kernels(first: tuple[int, float] | None = None):
    """Yield (length, angle) to try, best guess first, coarse before fine."""
    seen = set()
    order = []
    if first:
        order.append(first)
    for L in LENGTHS_COARSE:
        for a in ANGLES:
            order.append((L, a))
    for L in LENGTHS_FINE:
        order.append((L, 0.0))
    for k in order:
        if k not in seen:
            seen.add(k)
            yield k
