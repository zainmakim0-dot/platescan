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


CPU = ["CPUExecutionProvider"]
COREML = ["CoreMLExecutionProvider", "CPUExecutionProvider"]


def test_auto_puts_only_the_detector_on_coreml(monkeypatch):
    """CoreML rebuilds the OCR whenever the batch size (plates per image) changes, so the
    OCR stays on CPU; the fixed-size detector gets an explicit CoreML-then-CPU list."""
    import onnxruntime as ort
    monkeypatch.setattr(ort, "get_available_providers",
                        lambda: ["CoreMLExecutionProvider", "AzureExecutionProvider", "CPUExecutionProvider"])
    assert engine.PlateReader._provider_lists("auto") == (COREML, CPU)
    assert engine.PlateReader._provider_lists("cpu") == (CPU, CPU)
    assert engine.PlateReader._provider_lists("coreml") == (COREML, COREML)


def test_auto_falls_back_to_cpu_without_coreml(monkeypatch):
    import onnxruntime as ort
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    assert engine.PlateReader._provider_lists("auto") == (CPU, CPU)


def test_frame_models_are_the_ruled_pair():
    # Coordinator ruling (model-choice.md): live frames vote across frames, and cct-xs-v2
    # matched cct-s-v2 on the videos at about 30% of the per-frame cost.
    assert engine.FRAME_MODELS == ("yolo-v9-t-384-license-plate-end2end", "cct-xs-v2-global-model")
    assert engine.PHOTO_MODELS == ("yolo-v9-t-384-license-plate-end2end", "cct-s-v2-global-model")


def test_defaults_are_valid_choices():
    assert engine.PROVIDERS in ("cpu", "auto")
    for det, ocr in (engine.PHOTO_MODELS, engine.FRAME_MODELS):
        assert det.startswith("yolo-v9-") and det.endswith("-license-plate-end2end")
        assert ocr.startswith("cct-") and ocr.endswith("-global-model")
    # the old names still point at the photo pair
    assert (engine.DETECTOR, engine.OCR) == engine.PHOTO_MODELS
