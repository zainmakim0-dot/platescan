"""Runs the real RF-DETR detector + plate reader on a real photo.

Slow first run: downloads the RF-DETR nano model (~120 MB) to ~/.cache.
"""
from pathlib import Path

import cv2
import pytest

TEN_CARS = Path(__file__).parent.parent / "samples" / "ten_cars.jpg"

# Labelled by looking at samples/ten_cars.jpg. Silver and gray count as one class,
# because the photo's light makes them ambiguous.
TEN_CAR_COLORS = {"RCKW386": "white", "LVJY164": "black", "DSMM012": "silver", "LXZV892": "blue",
                  "LLHW824": "red", "RHNP855": "gray", "BEPC330": "black", "MXHR133": "silver",
                  "RJRH958": "gray", "AXJL555": "blue"}


@pytest.mark.skipif(not TEN_CARS.exists(), reason="sample image missing")
def test_colour_estimates_on_ten_cars():
    from platescan.attrs import VehicleDetector, describe
    from platescan.engine import PlateReader
    img = cv2.imread(str(TEN_CARS))
    reads = PlateReader().read(img, tiled=True, robust=True)
    dets = VehicleDetector().detect(img)
    assert sum(1 for d in dets if d[0] == "car") >= 8
    same = lambda a, b: a == b or {a, b} <= {"silver", "gray"}
    hits = 0
    for r in reads:
        v = describe(img, r.box, dets)
        if r.text in TEN_CAR_COLORS and v is not None and same(v.color, TEN_CAR_COLORS[r.text]):
            hits += 1
        if r.text in TEN_CAR_COLORS:
            print(r.text, "->", v.color if v else None, "expected", TEN_CAR_COLORS[r.text])
    assert hits >= 8, hits
