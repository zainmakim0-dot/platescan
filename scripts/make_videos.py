"""Synthesize test videos from the ten-car photo.

lot.mp4      fixed low-res parking-lot camera (640x360), rain, grain, slight shake, 12 s @ 10 fps
driving.mp4  dashcam passing the row at speed: pan + per-frame motion blur that varies with the
             simulated shutter, rain, 1280x720, 8 s @ 15 fps
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from degrade import rain, noise, motion_blur, dark, reseed  # noqa: E402

SRC = Path(__file__).resolve().parent.parent / "samples" / "ten_cars.jpg"
OUT = Path(__file__).resolve().parent.parent / "samples"


def writer(path, size, fps):
    return cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)


def make_lot(seconds=12, fps=10, size=(640, 360)):
    reseed(11)
    img = cv2.imread(str(SRC))
    rng = np.random.default_rng(3)
    w = writer(OUT / "lot.mp4", size, fps)
    for i in range(seconds * fps):
        dx, dy = rng.integers(-3, 4), rng.integers(-3, 4)
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        f = cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), borderMode=cv2.BORDER_REFLECT)
        f = rain(f, streaks=900, length=14)
        f = noise(f, 10)
        f = cv2.resize(f, size, interpolation=cv2.INTER_AREA)
        w.write(f)
    w.release()


def make_driving(seconds=8, fps=15, size=(1280, 720)):
    reseed(5)
    img = cv2.imread(str(SRC))
    H, W = img.shape[:2]
    # zoom into the row of cars and pan across it
    crop_h = int(H * 0.62); crop_w = int(crop_h * size[0] / size[1])
    y0 = int(H * 0.35)
    n = seconds * fps
    w = writer(OUT / "driving.mp4", size, fps)
    for i in range(n):
        t = i / (n - 1)
        x0 = int((W - crop_w) * t)
        f = img[y0:y0 + crop_h, x0:x0 + crop_w]
        f = cv2.resize(f, size, interpolation=cv2.INTER_LINEAR)
        # blur strength swings with speed / rolling shutter: 3..15 px
        k = int(3 + 12 * (0.5 + 0.5 * np.sin(i * 0.9)))
        f = motion_blur(f, k | 1)
        f = rain(f, streaks=1200, length=16)
        w.write(f)
    w.release()


def make_driving_night(seconds=8, fps=15, size=(1280, 720)):
    reseed(9)
    img = dark(cv2.imread(str(SRC)), 2.0)
    H, W = img.shape[:2]
    crop_h = int(H * 0.62); crop_w = int(crop_h * size[0] / size[1])
    y0 = int(H * 0.35)
    n = seconds * fps
    w = writer(OUT / "driving_night.mp4", size, fps)
    for i in range(n):
        t = i / (n - 1)
        x0 = int((W - crop_w) * t)
        f = cv2.resize(img[y0:y0 + crop_h, x0:x0 + crop_w], size)
        k = int(3 + 10 * (0.5 + 0.5 * np.sin(i * 0.9)))
        f = noise(motion_blur(f, k | 1), 12)
        w.write(f)
    w.release()


if __name__ == "__main__":
    make_lot(); make_driving(); make_driving_night()
    for name in ("lot.mp4", "driving.mp4", "driving_night.mp4"):
        print(name, (OUT / name).stat().st_size // 1024, "KB")
