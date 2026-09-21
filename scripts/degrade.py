"""Synthetic degradations that mimic bad weather and bad cameras."""
from __future__ import annotations

import numpy as np
import cv2

rng = np.random.default_rng(7)


def reseed(seed: int = 7) -> None:
    global rng
    rng = np.random.default_rng(seed)


def blur(img, k=5):
    return cv2.GaussianBlur(img, (k | 1, k | 1), 0)


def motion_blur(img, k=9):
    kernel = np.zeros((k, k), np.float32); kernel[k // 2, :] = 1.0 / k
    return cv2.filter2D(img, -1, kernel)


def noise(img, sigma=25):
    n = rng.normal(0, sigma, img.shape).astype(np.float32)
    return np.clip(img.astype(np.float32) + n, 0, 255).astype(np.uint8)


def dark(img, gamma=2.8):
    lut = np.array([((i / 255.0) ** gamma) * 255 for i in range(256)]).astype(np.uint8)
    return cv2.LUT(img, lut)


def low_contrast_fog(img, alpha=0.55):
    fog = np.full_like(img, 200)
    return cv2.addWeighted(img, 1 - alpha, fog, alpha, 0)


def low_res(img, scale=0.4):
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR)


def jpeg(img, q=15):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def rain(img, streaks=1800, length=18, thickness=1):
    out = img.copy()
    h, w = img.shape[:2]
    layer = np.zeros_like(img)
    for _ in range(streaks):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        cv2.line(layer, (x, y), (x + 3, y + length), (210, 210, 210), thickness)
    layer = cv2.GaussianBlur(layer, (3, 3), 0)
    out = cv2.addWeighted(out, 1.0, layer, 0.55, 0)
    return cv2.GaussianBlur(out, (3, 3), 0)


def raindrops_on_lens(img, drops=60, r=(6, 22)):
    out = img.copy()
    h, w = img.shape[:2]
    blurred = cv2.GaussianBlur(img, (0, 0), 6)
    mask = np.zeros((h, w), np.uint8)
    for _ in range(drops):
        x, y, rad = int(rng.integers(0, w)), int(rng.integers(0, h)), int(rng.integers(*r))
        cv2.circle(mask, (x, y), rad, 255, -1)
    out[mask > 0] = blurred[mask > 0]
    return out


def night_glare(img):
    d = dark(img, 2.2)
    return noise(d, 18)


DEGRADATIONS = {
    "clean": lambda i: i,
    "blur": lambda i: blur(i, 7),
    "motion_blur": lambda i: motion_blur(i, 11),
    "noise": lambda i: noise(i, 30),
    "dark": lambda i: dark(i, 3.0),
    "fog": lambda i: low_contrast_fog(i, 0.6),
    "low_res": lambda i: low_res(i, 0.45),
    "jpeg": lambda i: jpeg(i, 12),
    "rain": lambda i: rain(i),
    "rain_heavy": lambda i: rain(rain(i, 2500), 1500, 26),
    "lens_drops": lambda i: raindrops_on_lens(i),
    "night": night_glare,
    "rain_dark_lowres": lambda i: low_res(rain(dark(i, 2.0)), 0.55),
    "driving": lambda i: jpeg(low_res(rain(motion_blur(i, 9)), 0.7), 40),
    "driving_fast": lambda i: motion_blur(rain(i), 13),
    "driving_night": lambda i: noise(motion_blur(dark(i, 2.2), 9), 12),
}
