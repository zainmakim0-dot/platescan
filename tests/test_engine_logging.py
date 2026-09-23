"""CoreML's empty-frame complaint is silenced; anything else from open-image-models is kept."""
import logging
import subprocess
import sys

import pytest

from platescan import engine

YOLO_LOGGER = "open_image_models.detection.core.yolo_v9.inference"
# What open-image-models logs for a frame with no plates when the detector runs on CoreML
EMPTY_FRAME = ("[ONNXRuntimeError] : 1 : FAIL : Non-zero status code returned while running "
               "CoreML_6 node. Status Message: coreml_execution_provider.cc:222 operator() Input "
               "(/end2end/Add_1_output_0) has a dynamic shape ({-1}) but the runtime shape ({0}) "
               "has zero elements. This is not supported by the CoreML EP.")


def _record(msg: str) -> logging.LogRecord:
    return logging.LogRecord(YOLO_LOGGER, logging.WARNING, __file__, 1,
                             "An error occurred during model inference: %s", (msg,), None)


def test_filter_drops_only_the_empty_frame_message():
    f = engine._CoreMLEmptyFrameFilter()
    assert f.filter(_record(EMPTY_FRAME)) is False
    assert f.filter(_record("Input has a dynamic shape we do not support")) is True
    assert f.filter(_record("the model file is corrupt")) is True


def test_quiet_onnx_filters_the_detector_logger(caplog):
    engine._quiet_onnx()
    with caplog.at_level(logging.WARNING, logger=YOLO_LOGGER):
        log = logging.getLogger(YOLO_LOGGER)
        log.warning("An error occurred during model inference: %s", EMPTY_FRAME)
        log.warning("An error occurred during model inference: %s", "unrelated failure")
        logging.getLogger("open_image_models").error("parent logger: %s", EMPTY_FRAME)
    msgs = [r.getMessage() for r in caplog.records]
    assert not any("zero elements" in m for m in msgs), msgs
    assert any("unrelated failure" in m for m in msgs), msgs


def test_quiet_onnx_is_idempotent():
    engine._quiet_onnx()
    engine._quiet_onnx()
    filters = [f for f in logging.getLogger(YOLO_LOGGER).filters
               if isinstance(f, engine._CoreMLEmptyFrameFilter)]
    assert len(filters) == 1


def _has_coreml() -> bool:
    try:
        import onnxruntime as ort
        return "CoreMLExecutionProvider" in ort.get_available_providers()
    except Exception:
        return False


@pytest.mark.skipif(not _has_coreml(), reason="CoreML not available")
def test_a_frame_with_no_plates_prints_nothing():
    """The real thing, in a fresh process: a flat gray frame through the CoreML detector
    returns no plates and writes no onnxruntime E-lines or warnings to stderr. (Flat gray
    is a frame that makes CoreML fail on the empty NMS output; an all-black frame does not.)"""
    code = (
        "import numpy as np\n"
        "from platescan.engine import make_reader\n"
        "r = make_reader('frame')\n"
        "r.load()\n"
        "for _ in range(3):\n"
        "    assert r.read(np.full((480, 640, 3), 128, np.uint8)) == []\n"
        "print('ok')\n"
    )
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "ok"
    assert "zero elements" not in p.stderr, p.stderr
    assert "dynamic shape" not in p.stderr, p.stderr
