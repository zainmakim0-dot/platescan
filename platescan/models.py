"""Model integrity: every model file is checked against a pinned SHA-256 before it is loaded.

The model packages download their weights on first use from GitHub release URLs and load
whatever file is in ~/.cache. Nothing checks the download, so a file that was truncated,
replaced upstream, or changed on disk would load and quietly read plates differently (or run
someone else's ONNX graph). The hashes below are the files the accuracy benchmarks in
docs/superpowers/plans/model-choice.md were measured with; a file that doesn't match is
refused rather than trusted.

Each file is hashed once per process, keyed by path, size and modification time, so building
another reader (one per camera) doesn't re-read 120 MB of weights.

PLATESCAN_SKIP_MODEL_HASH=1 turns the check off. It is for development only: trying a model
that isn't pinned here, such as the ones scripts/bench_*.py compare.
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

SKIP_ENV = "PLATESCAN_SKIP_MODEL_HASH"

PINNED: dict[str, str] = {
    # Plate detector, open_image_models "yolo-v9-t-384-license-plate-end2end"
    # (~/.cache/open-image-models/, from the ankandrew/open-image-models GitHub releases).
    "yolo-v9-t-384-license-plates-end2end.onnx":
        "888397b96d761c89db40bc9c305838e8652660f5e282c2cadebbe8d2951a77a8",
    # Photo OCR, fast_plate_ocr "cct-s-v2-global-model" (~/.cache/fast-plate-ocr/, from the
    # ankandrew/fast-plate-ocr GitHub releases). The YAML sets the alphabet and input size, so
    # it changes what the model's output means and is pinned too.
    "cct_s_v2_global.onnx": "384bbbd2cea3ef54761d3df70822ef3a349ee1a112aeafddbe0e3ba06bc6e47b",
    "cct_s_v2_global_plate_config.yaml": "0335c74a305173bb6f393efed0fde03cadeaa0b649ed8e19f431016d8232d0a6",
    # Live-camera OCR, fast_plate_ocr "cct-xs-v2-global-model" (same source as cct-s-v2).
    "cct_xs_v2_global.onnx": "8031afb5fdc6b4d80462c9d542f1284ebd2cfddf5dbacd62609848d7e2855f44",
    "cct_xs_v2_global_plate_config.yaml": "0335c74a305173bb6f393efed0fde03cadeaa0b649ed8e19f431016d8232d0a6",
    # Vehicle detector (attrs.py), open_image_models "rf-detr-nano-384-coco" (~/.cache/open-image-models/).
    "rf-detr-nano-384-coco.onnx": "fdcdd1c566ed4ab4d3700ca1ce6f03edadfec2a0655432e40e4c2734623feaec",
}

_hashes: dict[tuple[str, int, int], str] = {}
_lock = threading.Lock()


class ModelIntegrityError(RuntimeError):
    """A model file is not the pinned one (or isn't pinned at all), so it was not loaded."""


def sha256_file(path: str | Path) -> str:
    """The file's SHA-256, computed once per (path, size, mtime) in this process."""
    p = Path(path)
    st = p.stat()
    key = (str(p.resolve()), st.st_size, st.st_mtime_ns)
    with _lock:
        cached = _hashes.get(key)
    if cached is not None:
        return cached
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    digest = h.hexdigest()
    with _lock:
        _hashes[key] = digest
    return digest


def verify(path: str | Path, pinned: dict[str, str] | None = None, environ=None) -> None:
    """Raise ModelIntegrityError unless the file's SHA-256 matches its pinned hash."""
    environ = os.environ if environ is None else environ
    if environ.get(SKIP_ENV) == "1":
        return
    pinned = PINNED if pinned is None else pinned
    p = Path(path)
    expected = pinned.get(p.name)
    if expected is None:
        raise ModelIntegrityError(
            f"Model file {p} is not one platescan has a pinned hash for, so it was not loaded. "
            f"To try an unpinned model during development, set {SKIP_ENV}=1.")
    actual = sha256_file(p)
    if actual != expected:
        raise ModelIntegrityError(
            f"Model file {p} is not the expected one, so it was not loaded. "
            f"Expected SHA-256 {expected}, got {actual}. The download may be incomplete or the "
            f"file was changed. Delete {p} and start platescan again to download it again.")


def ensure_plate_models(detector: str, ocr: str) -> None:
    """Download (if needed) and verify the plate detector and OCR model before fast_alpr loads them.

    This uses the packages' own download functions, which return the cached file when it is
    there, so fast_alpr then finds exactly the files checked here and downloads nothing."""
    from fast_plate_ocr.inference import hub as ocr_hub
    from open_image_models.detection.core.hub import download_model

    verify(download_model(detector))
    for path in ocr_hub.download_model(ocr):
        verify(path)


def ensure_detection_model(name: str) -> None:
    """Download (if needed) and verify an open_image_models detector (the vehicle model)."""
    from open_image_models.detection.core.hub import download_model

    verify(download_model(name))
