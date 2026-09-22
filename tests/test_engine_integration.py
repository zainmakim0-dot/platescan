"""Runs the real models on a real photo. Slow first run (downloads models)."""
from pathlib import Path

import cv2
import pytest

from platescan.engine import PlateReader

SAMPLE = Path(__file__).parent.parent / "samples" / "car1.png"


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample image missing")
def test_reads_sample_plate():
    reader = PlateReader()
    reads = reader.read(cv2.imread(str(SAMPLE)))
    assert [r.text for r in reads] == ["5AU5341"]
    assert reads[0].confidence > 0.9
    x1, y1, x2, y2 = reads[0].box
    assert x1 < x2 and y1 < y2


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample image missing")
def test_real_model_returns_alternatives():
    import cv2
    from platescan.engine import PlateReader
    reader = PlateReader()
    reads = reader.read(cv2.imread("samples/car1.png"))
    assert reads, "no plate read"
    r = reads[0]
    assert len(r.alts) == len(r.text) and all(slot for slot in r.alts)
    assert r.alts[0][0][0] == r.text[0]
    if reader._ocr.r.has_region_head:
        assert r.country is not None
