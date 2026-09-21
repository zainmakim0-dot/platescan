from pathlib import Path

import cv2
import numpy as np
import pytest

from platescan.engine import PlateReader, merge_reads, PlateRead

SAMPLE = Path(__file__).parent.parent / "samples" / "car1.png"


def test_merge_keeps_best_of_overlapping_boxes():
    a = PlateRead("ABC1234", 0.9, (10, 10, 100, 40))
    b = PlateRead("ABC1234", 0.95, (12, 11, 102, 41))
    c = PlateRead("XYZ9876", 0.8, (300, 300, 380, 330))
    out = merge_reads([a, b, c])
    assert [r.text for r in out] == ["ABC1234", "XYZ9876"]
    assert out[0].confidence == 0.95


def test_merge_drops_partial_read_inside_a_full_plate():
    full = PlateRead("LVJY164", 0.99, (297, 709, 400, 775))
    partial = PlateRead("164", 0.62, (350, 712, 398, 772))   # tile edge cut the plate
    out = merge_reads([partial, full])
    assert [r.text for r in out] == ["LVJY164"]


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample image missing")
def test_tiled_read_finds_every_plate_in_a_mosaic():
    car = cv2.imread(str(SAMPLE))
    small = cv2.resize(car, None, fx=0.5, fy=0.5)
    row = np.hstack([small, small, small])
    mosaic = np.vstack([row, row, row])          # 9 cars, each plate ~40px wide
    reader = PlateReader()
    plain = reader.read(mosaic)
    tiled = reader.read(mosaic, tiled=True)
    assert len(tiled) >= len(plain)
    assert len(tiled) == 9
    assert {r.text for r in tiled} == {"5AU5341"}


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample image missing")
def test_robust_read_recovers_motion_blur():
    car = cv2.imread(str(SAMPLE))
    k = np.zeros((9, 9), np.float32); k[4, :] = 1 / 9
    blurred = cv2.filter2D(car, -1, k)
    reader = PlateReader()
    plain = reader.read(blurred)
    robust = reader.read(blurred, robust=True)
    from platescan.registry import _edit_distance
    assert len(robust) == 1
    # deblurring must get within one character of the truth on a 9 px streak
    assert _edit_distance(robust[0].text, "5AU5341") <= 1
