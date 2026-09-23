"""make_reader picks the measured model pair and provider for each kind of input.

No models are loaded: PlateReader is lazy until the first read."""
import pytest

from platescan import engine


def test_photo_reader_uses_photo_models_and_providers():
    r = engine.make_reader("photo", min_confidence=0.2, threads=4)
    assert (r.detector, r.ocr) == engine.PHOTO_MODELS
    assert r.providers == engine.PROVIDERS
    assert r.min_confidence == 0.2 and r.threads == 4
    assert r._alpr is None  # still lazy


def test_frame_reader_uses_frame_models():
    r = engine.make_reader("frame", min_confidence=0.3)
    assert (r.detector, r.ocr) == engine.FRAME_MODELS
    assert r.providers == engine.PROVIDERS
    assert r.min_confidence == 0.3 and r.threads == 2


def test_default_kind_is_photo():
    r = engine.make_reader()
    assert (r.detector, r.ocr) == engine.PHOTO_MODELS


def test_unknown_kind_is_rejected():
    with pytest.raises(ValueError):
        engine.make_reader("video")


def test_auto_puts_only_the_detector_on_coreml():
    """CoreML rebuilds the OCR whenever the batch size (plates per image) changes, so the
    OCR stays on CPU; the fixed-size detector uses onnxruntime's default (CoreML first)."""
    cpu = ["CPUExecutionProvider"]
    assert engine.PlateReader._provider_lists("auto") == (None, cpu)
    assert engine.PlateReader._provider_lists("cpu") == (cpu, cpu)
    det, ocr = engine.PlateReader._provider_lists("coreml")
    assert det == ocr and det[0] == "CoreMLExecutionProvider"


def test_defaults_are_valid_choices():
    assert engine.PROVIDERS in ("cpu", "auto")
    for det, ocr in (engine.PHOTO_MODELS, engine.FRAME_MODELS):
        assert det.startswith("yolo-v9-") and det.endswith("-license-plate-end2end")
        assert ocr.startswith("cct-") and ocr.endswith("-global-model")
    # the old names still point at the photo pair
    assert (engine.DETECTOR, engine.OCR) == engine.PHOTO_MODELS
