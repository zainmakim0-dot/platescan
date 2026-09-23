import numpy as np

from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import MockRegistry
from platescan.watcher import MotionGate, Watcher


class ScriptedReader:
    """Returns a scripted sequence of reads, one list per call, and records the flags."""
    def __init__(self, script, repeat_last=False):
        self.script, self.repeat_last, self.calls = list(script), repeat_last, []
    def read(self, image, tiled=False, robust=False, video=False):
        self.calls.append({"robust": robust, "video": video, "shape": image.shape})
        if self.script:
            out = self.script.pop(0)
            if not self.script and self.repeat_last:
                self.script.append(out)
            return out
        return []


def r(text, conf=0.9, box=(10, 10, 90, 34)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


def frame(v=0):
    return np.full((720, 1280, 3), v, np.uint8)


def watcher(script, **kw):
    kw.setdefault("gate", False)
    rec = Recognizer(ScriptedReader(script, kw.pop("repeat_last", False)), MockRegistry())
    return Watcher("test", rec, **kw)


def test_confirms_after_agreeing_frames_and_survives_a_bad_frame():
    seen = []
    w = watcher([[r("ABC1234")], [r("ABC1234")], [r("ABC1Z34", 0.4)], [r("ABC1234")], [r("ABC1234")]],
                min_frames=3, on_confirm=lambda t, res, f, now: seen.append((res.key, now)) or 7)
    for i in range(5):
        w.process_frame(frame(), now=float(i))
    assert seen == [("ABC1234", 3.0)]
    st = w.state()
    assert st["in_view"][0]["confirmed"] is True and st["in_view"][0]["event_id"] == 7 and st["frames"] == 5


def test_does_not_confirm_a_flickering_read():
    seen = []
    w = watcher([[r("AAAA111", 0.5)], [r("BBBB222", 0.5)], [r("CCCC333", 0.5)], [r("AAAA111", 0.5)]],
                on_confirm=lambda *a: seen.append(a))
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    assert seen == []


def test_low_res_frames_are_upscaled_and_boxes_mapped_back():
    w = watcher([[r("ABC1234", box=(20, 20, 180, 68))]], min_frames=1)
    reads = w.process_frame(np.zeros((360, 640, 3), np.uint8), now=0.0)
    assert w.recognizer.reader.calls[0]["shape"][:2] == (720, 1280)
    assert reads[0].box == (10, 10, 90, 34)


def test_zone_and_min_plate_width_filter_reads():
    w = watcher([[r("ABC1234", box=(10, 10, 90, 34)), r("XYZ9876", box=(900, 500, 1000, 530)),
                  r("SMALL12", box=(900, 400, 920, 410))]],
                min_frames=1, zone=[0.5, 0.5, 1.0, 1.0], min_plate_px=40)
    reads = w.process_frame(frame(), now=0.0)
    assert [x.text for x in reads] == ["XYZ9876"]


def test_motion_gate_skips_ocr_on_a_static_confirmed_scene():
    w = watcher([[r("ABC1234")]], repeat_last=True, min_frames=3, gate=True, reverify_s=5.0)
    for i in range(3):                                # three reads confirm the plate
        w.process_frame(frame(), now=float(i) * 0.1)
    runs = w.reads_run
    for i in range(3, 30):                            # static frames for 2.7 s: no OCR
        w.process_frame(frame(), now=float(i) * 0.1)
    assert w.reads_run == runs and w.frames_skipped >= 20
    assert w.state()["in_view"][0]["dwell"] >= 2.6    # last_seen kept fresh while idle
    w.process_frame(frame(), now=6.0)                 # re-verify after reverify_s
    assert w.reads_run == runs + 1


def test_confirmed_tracks_use_the_cheap_read():
    w = watcher([[r("ABC1234")]], repeat_last=True, min_frames=2)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    flags = [c["robust"] for c in w.recognizer.reader.calls]
    assert flags[:2] == [True, True] and flags[-1] is False


def test_direction_from_track_history():
    growing = [[r("ABC1234", box=(600, 300, 600 + 40 + 10 * i, 320 + 3 * i))] for i in range(8)]
    w = watcher(growing, min_frames=3)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert w.state()["in_view"][0]["direction"] == "approaching"
    moving = [[r("XYZ9876", box=(100 + 60 * i, 300, 180 + 60 * i, 330))] for i in range(8)]
    w = watcher(moving, min_frames=3)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert w.state()["in_view"][0]["direction"] == "left-to-right"


def test_update_is_throttled_and_leave_fires_once():
    updates, leaves = [], []
    w = watcher([[r("ABC1234")]] * 6 + [[]] * 10, min_frames=2, sync_every=2.0, forget_after=1.0,
                on_confirm=lambda *a: 1, on_update=lambda t, now: updates.append(now),
                on_leave=lambda t, now: leaves.append(now))
    for i in range(16):
        w.process_frame(frame(), now=i * 0.5)
    assert len(updates) >= 1 and all(b - a >= 2.0 for a, b in zip(updates, updates[1:]))
    assert len(leaves) == 1 and w.state()["in_view"] == []


def test_motion_gate_unit():
    g = MotionGate()
    a = np.zeros((360, 640, 3), np.uint8)
    assert g.moved(a) is True          # first frame
    assert g.moved(a) is False
    b = a.copy()
    b[100:260, 200:440] = 255
    assert g.moved(b) is True


def test_jpeg_and_wait_frame():
    w = watcher([[r("ABC1234")]], min_frames=1)
    w.process_frame(frame(), now=0.0)
    seq, jpg = w.wait_frame(0, timeout=0.1)
    assert seq >= 1 and jpg[:2] == b"\xff\xd8" and w.jpeg() == jpg


def test_a_car_that_drives_off_is_forgotten_even_when_the_scene_goes_still():
    # The plate is last read at 0.2 s; the departure moves the scene for a moment and then it
    # is still again well inside forget_after. Stillness must not keep the departed car alive.
    leaves = []
    w = watcher([[r("ABC1234")]] * 3, min_frames=3, gate=True, forget_after=3.0,
                on_confirm=lambda *a: 1, on_leave=lambda t, now: leaves.append(now))
    for i in range(3):
        w.process_frame(frame(0), now=i * 0.1)
    for i in range(3, 60):                            # drives off, then 4 s of a still, empty scene
        w.process_frame(frame(60), now=i * 0.1)
    assert w.frames_skipped > 0                       # the gate did go quiet before the track expired
    assert len(leaves) == 1 and w.state()["in_view"] == []
