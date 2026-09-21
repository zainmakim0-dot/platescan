import numpy as np

from platescan.engine import PlateRead
from platescan.registry import MockRegistry
from platescan.watch import Watcher


class ScriptedReader:
    """Returns a scripted sequence of reads, one list per call."""
    def __init__(self, script):
        self.script = list(script)
    def read(self, image, tiled=False, robust=False, video=False):
        return self.script.pop(0) if self.script else []


def r(text, conf=0.9, box=(10, 10, 90, 34)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


def frame():
    return np.zeros((720, 1280, 3), np.uint8)


def test_confirms_after_agreeing_frames_and_survives_a_bad_frame(tmp_path):
    script = [[r("ABC1234")], [r("ABC1234")], [r("ABC1Z34", 0.4)], [r("ABC1234")], [r("ABC1234")]]
    w = Watcher("test", ScriptedReader(script), MockRegistry(), log_path=tmp_path / "s.csv", min_frames=3)
    for i in range(5):
        w.process_frame(frame(), now=float(i))
    s = w.sightings()
    assert len(s) == 1 and s[0].plate == "ABC1234"
    assert len((tmp_path / "s.csv").read_text().strip().splitlines()) == 2  # header + one row
    st = w.state()
    assert st["live"][0]["confirmed"] is True and st["frames"] == 5


def test_does_not_confirm_a_flickering_read():
    script = [[r("AAAA111", 0.5)], [r("BBBB222", 0.5)], [r("CCCC333", 0.5)], [r("AAAA111", 0.5)]]
    w = Watcher("test", ScriptedReader(script), MockRegistry(), min_frames=3)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    assert w.sightings() == []


def test_low_res_frames_are_upscaled_and_boxes_mapped_back():
    seen = {}
    class Probe:
        def read(self, image, tiled=False, robust=False, video=False):
            seen["shape"] = image.shape
            return [r("ABC1234", box=(20, 20, 180, 68))]
    w = Watcher("test", Probe(), None, min_frames=1)
    reads = w.process_frame(np.zeros((360, 640, 3), np.uint8), now=0.0)
    assert seen["shape"][:2] == (720, 1280)
    assert reads[0].box == (10, 10, 90, 34)


def test_same_car_seen_twice_quickly_is_one_sighting():
    script = [[r("ABC1234")]] * 3 + [[]] * 2 + [[r("ABC1234")]] * 3
    w = Watcher("test", ScriptedReader(script), MockRegistry(), min_frames=3, forget_after=1.0)
    for i in range(8):
        w.process_frame(frame(), now=i * 0.5)
    assert len(w.sightings()) == 1
