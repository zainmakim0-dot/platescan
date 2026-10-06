"""Model integrity: pinned SHA-256 checks on temp files (no real model is loaded here)."""
import hashlib
import os

import pytest

from platescan import models
from platescan.models import ModelIntegrityError, PINNED, sha256_file, verify


def model_file(tmp_path, name="m.onnx", data=b"weights"):
    p = tmp_path / name
    p.write_bytes(data)
    return p, {name: hashlib.sha256(data).hexdigest()}


def test_matching_file_passes(tmp_path):
    p, pinned = model_file(tmp_path)
    verify(p, pinned, environ={})


def test_tampered_file_is_refused_with_both_hashes(tmp_path):
    p, pinned = model_file(tmp_path)
    p.write_bytes(b"weightz")
    with pytest.raises(ModelIntegrityError) as e:
        verify(p, pinned, environ={})
    msg = str(e.value)
    assert str(p) in msg and pinned["m.onnx"] in msg
    assert hashlib.sha256(b"weightz").hexdigest() in msg and "Delete" in msg


def test_unpinned_file_is_refused(tmp_path):
    p, _ = model_file(tmp_path, "other.onnx")
    with pytest.raises(ModelIntegrityError, match="PLATESCAN_SKIP_MODEL_HASH=1"):
        verify(p, {}, environ={})


def test_skip_env_turns_the_check_off(tmp_path):
    p, pinned = model_file(tmp_path)
    p.write_bytes(b"tampered")
    verify(p, pinned, environ={"PLATESCAN_SKIP_MODEL_HASH": "1"})
    with pytest.raises(ModelIntegrityError):
        verify(p, pinned, environ={"PLATESCAN_SKIP_MODEL_HASH": "0"})


def test_hashed_once_per_path_size_and_mtime(tmp_path, monkeypatch):
    p, _ = model_file(tmp_path)
    calls = []
    real = hashlib.sha256
    monkeypatch.setattr(models.hashlib, "sha256", lambda *a: calls.append(1) or real(*a))
    first = sha256_file(p)
    assert sha256_file(p) == first and len(calls) == 1
    p.write_bytes(b"changed")  # new size: hashed again
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    expected = real(b"changed").hexdigest()
    assert sha256_file(p) == expected and len(calls) == 2


def test_every_model_in_use_is_pinned():
    for name in ("yolo-v9-t-384-license-plates-end2end.onnx", "cct_s_v2_global.onnx",
                 "cct_s_v2_global_plate_config.yaml", "cct_xs_v2_global.onnx",
                 "cct_xs_v2_global_plate_config.yaml", "rf-detr-nano-384-coco.onnx"):
        assert len(PINNED[name]) == 64


def test_ensure_detection_model_verifies_the_downloaded_file(tmp_path, monkeypatch):
    p, _ = model_file(tmp_path, "rf-detr-nano-384-coco.onnx", b"not the real weights")
    import open_image_models.detection.core.hub as hub
    monkeypatch.setattr(hub, "download_model", lambda name: p)
    monkeypatch.delenv("PLATESCAN_SKIP_MODEL_HASH", raising=False)
    with pytest.raises(ModelIntegrityError, match="rf-detr-nano-384-coco.onnx"):
        models.ensure_detection_model("rf-detr-nano-384-coco")
