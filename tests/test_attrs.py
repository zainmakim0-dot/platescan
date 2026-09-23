import threading
import time

import cv2
import numpy as np
import pytest

from platescan.attrs import VehicleDetector, describe, estimate_color, name_color

COLORS_BGR = {"red": (40, 40, 200), "blue": (190, 90, 30), "white": (245, 245, 245),
              "black": (22, 22, 22), "green": (60, 150, 50), "yellow": (40, 210, 230)}


def fake_car(bgr):
    """A 400x300 'car': body colour, a dark windscreen, a white plate, grey road."""
    img = np.full((300, 400, 3), 110, np.uint8)
    cv2.rectangle(img, (40, 40), (360, 260), bgr, -1)
    cv2.rectangle(img, (80, 50), (320, 110), (35, 35, 35), -1)
    cv2.rectangle(img, (160, 200), (240, 230), (250, 250, 250), -1)
    return img


@pytest.mark.parametrize("name", list(COLORS_BGR))
def test_estimate_color_with_vehicle_box(name):
    got = estimate_color(fake_car(COLORS_BGR[name]), (160, 200, 240, 230), (40, 40, 360, 260))
    assert got is not None and got[0] == name


@pytest.mark.parametrize("name", ["red", "blue", "white", "black"])
def test_estimate_color_without_vehicle_box(name):
    got = estimate_color(fake_car(COLORS_BGR[name]), (160, 200, 240, 230), None)
    assert got is not None and got[0] == name


def test_name_color_greys():
    assert name_color((250, 128, 128)) == "white"
    assert name_color((180, 128, 128)) == "silver"
    assert name_color((110, 128, 128)) == "gray"
    assert name_color((30, 128, 128)) == "black"


def test_describe_picks_vehicle_containing_plate():
    img = fake_car(COLORS_BGR["red"])
    dets = [("truck", 0.8, (0, 0, 60, 60)), ("car", 0.9, (40, 40, 360, 260))]
    v = describe(img, (160, 200, 240, 230), dets)
    assert v.kind == "car" and v.box == (40, 40, 360, 260) and v.color == "red"
    v = describe(img, (160, 200, 240, 230), [])
    assert v.kind is None and v.color == "red"


def test_detect_loads_model_exactly_once_under_concurrency(monkeypatch):
    """Four threads calling detect() before the model is loaded must not race and each
    build their own ONNX session: create_detector should run exactly once."""
    calls = []
    calls_lock = threading.Lock()

    class FakePredictor:
        def predict(self, image):
            return []

    def slow_create_detector(*args, **kwargs):
        time.sleep(0.2)  # wide enough that unsynchronized threads would overlap
        with calls_lock:
            calls.append(1)
        return FakePredictor()

    monkeypatch.setattr("open_image_models.create_detector", slow_create_detector)

    det = VehicleDetector()
    img = np.zeros((10, 10, 3), np.uint8)
    threads = [threading.Thread(target=det.detect, args=(img,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1
