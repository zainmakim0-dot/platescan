import logging

import numpy as np
import pytest

from platescan.engine import PlateRead
from platescan.pipeline import Recognizer, crop_plate
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store


class FakeReader:
    def __init__(self, reads):
        self.reads = reads
        self.calls = []
    def read(self, image, tiled=False, robust=False, video=False):
        self.calls.append((tiled, robust, video))
        return list(self.reads)


class FakeVehicles:
    def __init__(self):
        self.n = 0
    def detect(self, image):
        self.n += 1
        return [("car", 0.9, (0, 0, 300, 200))]


def read(text, conf=0.95, box=(100, 150, 180, 175), **kw):
    return PlateRead(text, conf, box, tuple([conf] * len(text)), **kw)


def img():
    im = np.full((200, 300, 3), (40, 40, 200), np.uint8)
    im[150:175, 100:180] = 250
    return im


def reg(tmp_path):
    p = tmp_path / "plates.csv"
    p.write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n00001,RCKW-386,V20SX\n")
    return CsvRegistry(p)


def test_photo_mode_resolves_format_list_vehicle_and_candidates(tmp_path):
    r = Recognizer(FakeReader([read("AXJL595", country="Canada", country_conf=0.97)]), reg(tmp_path), FakeVehicles())
    [res] = r.analyze(img(), "photo")
    assert r.reader.calls == [(True, True, False)]
    d = res.to_dict()
    assert d["plate"] == "AXJL595" and d["display"] == "AXJL-595" and d["region"] == "CA-ON"
    assert d["country"] == "Canada" and d["record"]["special_code"] == "84CRO"
    assert d["vehicle"]["kind"] == "car" and d["vehicle"]["color"] == "red"
    assert isinstance(d["candidates"], list) and res.crop is not None and "crop" not in d


def test_near_match_uses_list_plate_and_keeps_read(tmp_path):
    chars = (0.99, 0.99, 0.99, 0.99, 0.99, 0.6, 0.99)  # the S is the weak character
    rd = PlateRead("AXJL5S5", 0.6, (100, 150, 180, 175), chars)
    [res] = Recognizer(FakeReader([rd]), reg(tmp_path)).analyze(img(), "photo")
    assert res.key == "AXJL595" and res.display == "AXJL-595" and res.match.kind in ("corrected", "near")
    assert res.to_dict()["text"] == "AXJL5S5"
    assert res.region == "CA-ON" and res.region_name == "Ontario"


def test_plain_mode_skips_attributes_and_filters_low_confidence(tmp_path):
    v = FakeVehicles()
    settings = dict(DEFAULT_SETTINGS, min_confidence=0.5)
    r = Recognizer(FakeReader([read("AXJL595"), read("ZZZZ999", conf=0.3)]), reg(tmp_path), v, lambda: settings)
    res = r.analyze(img(), "plain")
    assert [x.key for x in res] == ["AXJL595"] and v.n == 0 and res[0].vehicle is None
    assert r.reader.calls == [(False, False, False)]
    with pytest.raises(ValueError):
        r.analyze(img(), "frame")                        # camera frames go through a Watcher


def test_vehicle_attrs_off(tmp_path):
    v = FakeVehicles()
    s = dict(DEFAULT_SETTINGS, vehicle_attrs=False)
    [res] = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), v, lambda: s).analyze(img(), "photo")
    assert v.n == 0 and res.vehicle is None


def test_candidates_mark_listed(tmp_path):
    # confident enough that the list does not snap it, but the model's runner-up is on the list
    alts = tuple(((c, 0.99),) for c in "AXJL5") + ((("5", 0.97), ("9", 0.03)), (("5", 0.99),))
    rd = PlateRead("AXJL555", 0.97, (100, 150, 180, 175), (0.99,) * 5 + (0.97, 0.99), alts=alts)
    [res] = Recognizer(FakeReader([rd]), reg(tmp_path)).analyze(img(), "plain")
    c = {x["plate"]: x for x in res.to_dict()["candidates"]}
    assert c["AXJL595"]["listed"] is True and c["AXJL595"]["display"] == "AXJL-595"


def test_save_writes_events_and_media(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), FakeVehicles())
    res = r.analyze(img(), "photo")
    ids = r.save(st, res, img(), "photo", when=1000.0)
    e = st.get_event(ids[0])
    assert res[0].event_id == ids[0]
    assert e["plate"] == "AXJL595" and e["display"] == "AXJL-595" and e["special_code"] == "84CRO"
    assert e["vehicle_type"] == "car" and e["vehicle_color"] == "red" and e["region"] == "CA-ON"
    assert e["crop_url"] and e["frame_url"] and e["source"] == "photo"


def test_crop_plate_pads_and_clips():
    c = crop_plate(img(), (0, 0, 40, 20))
    assert c.shape[0] >= 20 and c.shape[1] >= 40


class RaisingVehicles:
    def __init__(self):
        self.n = 0
    def detect(self, image):
        self.n += 1
        raise RuntimeError("boom")


def test_vehicle_detector_raises_logs_and_disables_after_first_failure(tmp_path, caplog):
    v = RaisingVehicles()
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), v)
    with caplog.at_level(logging.WARNING, logger="platescan"):
        [res] = r.analyze(img(), "photo")
    assert res.key == "AXJL595"
    assert v.n == 1
    assert any("vehicle detector unavailable" in m for m in caplog.messages)
    r.analyze(img(), "photo")
    assert v.n == 1  # broken detector is not retried


def test_save_media_raising_still_creates_event(tmp_path, monkeypatch):
    st = Store(tmp_path / "db.sqlite")

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(st, "save_media", boom)
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), FakeVehicles())
    res = r.analyze(img(), "photo")
    ids = r.save(st, res, img(), "photo", when=1000.0)
    e = st.get_event(ids[0])
    assert e is not None and e["plate"] == "AXJL595"
    assert res[0].event_id == ids[0]


def test_candidates_exclude_final_registry_matched_key(tmp_path):
    chars = (0.99, 0.99, 0.99, 0.99, 0.99, 0.6, 0.99)  # the S is the weak character
    # explicit alts: only slot 5 has more than one option, so candidates() yields exactly
    # "AXJL595" (the plate the registry near-match snaps to) and "AXJL545" (a genuine
    # alternative reading that stays on the list of candidates).
    alts = (
        (("A", 0.99),), (("X", 0.99),), (("J", 0.99),), (("L", 0.99),), (("5", 0.99),),
        (("9", 0.9), ("4", 0.08)),
        (("5", 0.99),),
    )
    rd = PlateRead("AXJL5S5", 0.6, (100, 150, 180, 175), chars, alts=alts)
    [res] = Recognizer(FakeReader([rd]), reg(tmp_path)).analyze(img(), "photo")
    assert res.key == "AXJL595"
    plates = {c["plate"] for c in res.to_dict()["candidates"]}
    assert "AXJL595" not in plates
    assert "AXJL545" in plates


def test_describe_raising_leaves_vehicle_none(tmp_path, monkeypatch, caplog):
    def boom(*a, **kw):
        raise RuntimeError("bad crop")

    monkeypatch.setattr("platescan.pipeline.describe", boom)
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), FakeVehicles())
    with caplog.at_level(logging.WARNING, logger="platescan"):
        [res] = r.analyze(img(), "photo")
    assert res.vehicle is None
    assert any("vehicle attributes unavailable" in m for m in caplog.messages)


def test_saved_event_records_image_size_and_vehicle_rgb(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), FakeVehicles())
    big = np.full((1500, 2000, 3), (40, 40, 200), np.uint8)
    big[150:175, 100:180] = 250
    res = r.analyze(big, "photo")
    [eid] = r.save(st, res, big, "photo", when=1000.0)
    e = st.get_event(eid)
    assert (e["image_w"], e["image_h"]) == (2000, 1500)          # the box's space, not the saved frame's
    import cv2
    assert cv2.imread(str(st.media_dir / e["frame_path"])).shape[1] == 1280
    assert e["box"] == [100, 150, 180, 175]
    assert e["vehicle_color"] == "red" and e["vehicle_rgb"] == list(res[0].vehicle.rgb)
    assert len(e["vehicle_rgb"]) == 3 and all(isinstance(v, int) for v in e["vehicle_rgb"])
    assert r.event_fields(res[0], "photo", 1.0)["image_w"] is None   # no image given: unknown
