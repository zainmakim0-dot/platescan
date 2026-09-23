import random
import time

import cv2
import numpy as np

from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import MockRegistry
from platescan.watcher import MotionGate, Track, Watcher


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
    real, quiet = w.gate.moved, []
    def spy(f):
        moved = real(f)
        quiet.append(not moved)
        return moved
    w.gate.moved = spy
    times = [i * 0.1 for i in range(60)]
    for now in times[:3]:
        w.process_frame(frame(0), now=now)
    for now in times[3:]:                             # drives off, then a still, empty scene
        w.process_frame(frame(60), now=now)
    first_quiet = next(t for t, q in zip(times[3:], quiet[3:]) if q)
    assert first_quiet < 0.2 + 3.0                    # precondition: the gate went quiet while the track lived
    assert len(leaves) == 1 and w.state()["in_view"] == []
    assert w.frames_skipped > 0                       # and the empty scene idles once it has gone


def test_a_plate_that_never_confirms_drops_to_the_reverify_pace_on_a_still_scene():
    seen = []
    rec = Recognizer(ScriptedReader([[r("QQQ9999", 0.4)]], repeat_last=True), registry=None)
    w = Watcher("test", rec, reverify_s=5.0, on_confirm=lambda *a: seen.append(a))
    f = frame()
    for i in range(80):                               # 10 s of a still scene at 8 fps
        w.process_frame(f, now=i / 8)
    assert seen == [] and w.state()["in_view"][0]["confirmed"] is False
    assert 12 <= w.reads_run <= 14                    # 12 reads, then one re-read per reverify_s


def test_direction_of_a_jittery_parked_plate_is_parked():
    # a 36x20 px plate, the size of the demo lot's plates, with every edge jittering +-3 px
    f, parked = frame(), 0
    for seed in range(50):
        rnd = random.Random(seed)
        j = lambda: rnd.randint(-3, 3)
        script = [[r("ABC1234", box=(600 + j(), 300 + j(), 636 + j(), 320 + j()))] for _ in range(41)]
        w = watcher(script, min_frames=3, publish=False)
        for i in range(41):                           # one read a second for 40 s
            w.process_frame(f, now=float(i))
        parked += w.state()["in_view"][0]["direction"] == "parked"
    assert parked >= 49


def test_direction_of_a_car_that_drove_in_and_sat_still_becomes_parked():
    drive_in = [[r("ABC1234", box=(600, 300, 600 + 40 + 10 * i, 320 + 3 * i))] for i in range(8)]
    w = watcher(drive_in + [[r("ABC1234", box=(600, 300, 710, 341))]] * 60, min_frames=3, publish=False)
    f = frame()
    for i in range(68):
        w.process_frame(f, now=float(i))
        if i == 12:
            assert w.state()["in_view"][0]["direction"] == "approaching"
    assert w.state()["in_view"][0]["direction"] == "parked"


def test_a_different_plate_in_a_confirmed_plates_box_gets_its_own_track():
    seen = []
    w = watcher([[r("ABC1234")]] * 3 + [[r("ABC1Z34")]] + [[r("XYZ9876")]] * 3, min_frames=3,
                on_confirm=lambda t, res, f, now: seen.append((res.key, t.id)) or len(seen))
    for i in range(7):
        w.process_frame(frame(), now=i * 0.5)
        if i == 3:                                    # a one-character misread stays on the same track
            assert len(w.state()["in_view"]) == 1
    assert [k for k, _ in seen] == ["ABC1234", "XYZ9876"] and seen[0][1] != seen[1][1]


def test_a_garbled_low_confidence_read_in_a_confirmed_plates_box_is_not_a_new_plate():
    # e.g. the demo's JRMH958 (0.44) over a confirmed RJRH958: as a new track it would hold the
    # motion gate open with robust reads until it expired
    seen = []
    w = watcher([[r("ABC1234")]] * 3 + [[r("XBQ1Z99", 0.44)]], min_frames=3,
                on_confirm=lambda *a: seen.append(a) or len(seen))
    for i in range(4):
        w.process_frame(frame(), now=i * 0.5)
    assert len(seen) == 1 and [v["plate"] for v in w.state()["in_view"]] == ["ABC1234"]


def test_stop_flushes_leaves_on_the_frame_clock():
    leaves = []
    w = watcher([[r("ABC1234")]] * 3, min_frames=3, on_leave=lambda t, now: leaves.append(now))
    for i in range(3):                                # video time 0..2 s, not wall-clock time
        w.process_frame(frame(), now=float(i))
    w.stop()
    assert leaves == [2.0]


class DeadCapture:
    """Opens fine but never yields a frame (a wedged device, an undecodable file)."""
    reads: dict = {}

    def __init__(self, src):
        self.src = src

    def isOpened(self):
        return True

    def read(self):
        DeadCapture.reads[self.src] = DeadCapture.reads.get(self.src, 0) + 1
        return False, None

    def set(self, *a):
        return True

    def release(self):
        pass


def test_a_source_that_opens_but_gives_no_frames_backs_off(monkeypatch, tmp_path):
    bogus = tmp_path / "bogus.mp4"
    bogus.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(cv2, "VideoCapture", DeadCapture)
    DeadCapture.reads = {}
    rec = Recognizer(ScriptedReader([]), MockRegistry())
    ws = [Watcher(str(bogus), rec, loop=True), Watcher("rtsp://camera.invalid/stream", rec)]
    for w in ws:
        w.start()
    time.sleep(1.5)
    errors = [w.error for w in ws]
    for w in ws:
        w.stop()
    assert all(errors), errors
    assert all(1 <= DeadCapture.reads.get(w.source, 0) <= 3 for w in ws), DeadCapture.reads


def test_open_asks_opencv_for_timeouts_on_a_url_source(monkeypatch):
    # A bad RTSP/HTTP reconnect must not hang forever: _open() asks OpenCV itself to give up.
    calls = []

    class FakeCap:
        def isOpened(self):
            return True

    def fake_video_capture(*args, **kwargs):
        calls.append(args)
        return FakeCap()

    monkeypatch.setattr(cv2, "VideoCapture", fake_video_capture)
    rec = Recognizer(ScriptedReader([]), MockRegistry())
    w = Watcher("rtsp://camera.invalid/stream", rec)
    assert w._open() is not None
    [args] = calls
    assert args[0] == "rtsp://camera.invalid/stream" and args[1] == cv2.CAP_ANY
    assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in args[2] and cv2.CAP_PROP_READ_TIMEOUT_MSEC in args[2]


def test_open_skips_timeout_props_for_a_local_file_or_device_index(monkeypatch, tmp_path):
    calls = []

    class FakeCap:
        def isOpened(self):
            return True

    def fake_video_capture(*args, **kwargs):
        calls.append(args)
        return FakeCap()

    monkeypatch.setattr(cv2, "VideoCapture", fake_video_capture)
    rec = Recognizer(ScriptedReader([]), MockRegistry())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00")

    Watcher(str(video), rec)._open()
    assert calls == [(str(video),)]                      # an existing local file: no timeout props

    calls.clear()
    Watcher("0", rec)._open()
    assert calls == [(0,)]                                # a webcam index: no timeout props


def test_a_parked_car_that_stops_being_read_expires_after_missed_reverifies():
    # The car leaves without the gate noticing (identical frames): the re-verify reads come back
    # empty, and after two missed re-verifies stillness stops vouching for it.
    leaves = []
    w = watcher([[r("ABC1234")]] * 3, min_frames=3, gate=True, reverify_s=5.0, forget_after=3.0,
                on_confirm=lambda *a: 1, on_leave=lambda t, now: leaves.append(now))
    f = frame()
    for i in range(200):
        w.process_frame(f, now=i * 0.1)
        if i == 90:                                   # one missed re-verify (~5.2 s) is not enough
            assert len(w.state()["in_view"]) == 1
    assert len(leaves) == 1 and leaves[0] < 14.0 and w.state()["in_view"] == []


def test_publish_false_never_encodes_a_jpeg():
    w = watcher([[r("ABC1234")]], min_frames=1, publish=False)
    w.process_frame(frame(), now=0.0)
    assert w.jpeg() is None and w.wait_frame(0, timeout=0.01) == (0, None)


def _jittered_parked_track(seed: int, times: list[float]) -> Track:
    # a 36x20 px plate, the size of the demo lot's plates, with every edge jittering +-3 px
    rnd = random.Random(seed)
    j = lambda: rnd.randint(-3, 3)
    t = Track(1, (600, 300, 636, 320), times[0], times[0])
    for now in times:
        t.box = (600 + j(), 300 + j(), 636 + j(), 320 + j())
        t.last_seen = now
        t.observe(now, t.box)
    return t


def test_direction_of_a_jittery_parked_plate_is_parked_at_8fps_and_at_the_reverify_pace():
    cadences = {
        "8 fps for 40 s": [i / 8 for i in range(40 * 8 + 1)],
        "one re-verify read per 5 s for 60 s": [i * 5.0 for i in range(13)],
        "settle burst, then one per 5 s": [i / 8 for i in range(12)] + [1.5 + i * 5.0 for i in range(1, 12)],
    }
    for name, times in cadences.items():
        parked = sum(_jittered_parked_track(seed, times).direction(1280) == "parked" for seed in range(1000))
        assert parked >= 990, (name, parked)


def test_direction_of_an_old_track_with_few_samples_in_its_window_is_parked():
    # e.g. a parked car whose re-verify reads mostly miss or garble its plate: stillness kept it
    # in view, but its direction window holds only a sample or two
    t = Track(1, (600, 300, 636, 320), 0.0, 0.0)
    t.observe(0.0, t.box)
    t.observe(35.0, t.box)                            # drops the t=0 sample from the window
    t.last_seen = 40.0
    assert len(t.history) == 1 and t.direction(1280) == "parked"
    young = Track(2, (600, 300, 636, 320), 0.0, 0.0)
    young.observe(0.0, young.box)
    young.last_seen = 10.0
    assert young.direction(1280) is None


def test_a_parked_car_still_drives_away_after_a_long_stay():
    # the old-track (linear size) thresholds must still see a clear departure
    t = _jittered_parked_track(0, [i * 5.0 for i in range(13)])
    for i in range(1, 17):                            # pulls away over 2 s at 8 fps: shrinks and slides
        now = 60.0 + i / 8
        t.box = (600 + 20 * i, 300, 636 + 20 * i - i, 320 - i // 2)
        t.last_seen = now
        t.observe(now, t.box)
    assert t.direction(1280) in ("leaving", "left-to-right")


class FlakyReader:
    """Finds the plate on a seeded fraction of reads: a detector that only now and then sees it."""
    def __init__(self, rate, seed, text="QQQ9999", conf=0.4):
        self.rnd, self.rate, self.text, self.conf, self.calls = random.Random(seed), rate, text, conf, []
    def read(self, image, tiled=False, robust=False, video=False):
        self.calls.append(robust)
        return [r(self.text, self.conf)] if self.rnd.random() < self.rate else []


def test_an_intermittently_detected_plate_that_never_confirms_settles_to_the_reverify_pace():
    # Counting sightings, a plate found on half the reads needed ~24 reads to settle and churned:
    # two missed re-verifies let it go, and each re-find restarted the full-rate robust reads.
    f = np.zeros((360, 640, 3), np.uint8)             # small: this test is about read counts
    for rate in (0.5, 0.25):
        for seed in range(10):
            rec = Recognizer(FlakyReader(rate, seed), registry=None)
            w = Watcher("test", rec, reverify_s=5.0, publish=False, on_confirm=lambda *a: 1 / 0)
            for i in range(60 * 8):                   # 60 s of a still scene at 8 fps
                w.process_frame(f, now=i / 8)
            assert w.reads_run <= 30, (rate, seed, w.reads_run)   # the re-verify pace alone is 12


def test_a_plate_first_found_by_a_reverify_read_still_confirms_quickly():
    # missed by the first read of a still scene, found 5 s later: it gets min_frames passes
    seen = []
    w = watcher([[]] + [[r("ABC1234")]] * 10, min_frames=3, gate=True, reverify_s=5.0,
                on_confirm=lambda t, res, f, now: seen.append(now) or 1)
    f = frame()
    for i in range(60):
        w.process_frame(f, now=i / 8)
    assert len(seen) == 1 and seen[0] - 5.0 < 0.5


def test_a_weak_garbled_read_on_a_reverify_does_not_count_as_a_miss():
    # the parked plate's re-verify reads come back as a weak garble of it (the demo's JRMH958
    # over RJRH958): the car is still there, so it must not be let go after two re-verifies
    leaves = []
    w = watcher([[r("ABC1234")]] * 3 + [[r("XBQ1Z99", 0.44)]], repeat_last=True, min_frames=3, gate=True,
                reverify_s=5.0, forget_after=3.0, on_confirm=lambda *a: 1,
                on_leave=lambda t, now: leaves.append(now))
    f = frame()
    for i in range(300):                              # 30 s of a still scene at 10 fps: ~6 re-verifies
        w.process_frame(f, now=i * 0.1)
    assert w.reads_run >= 8                           # precondition: the re-verifies did run
    assert leaves == [] and [v["plate"] for v in w.state()["in_view"]] == ["ABC1234"]
    assert w._tracks[0].misses == 0


def test_a_settled_unconfirmed_plate_does_not_hold_the_scene_at_full_rate_after_motion():
    # the demo lot's garbles (MXH113, 1LFW824) are found now and then and never confirm: after
    # every bit of motion they held the scene at full rate, robust reads, until they expired
    confirmed, ghost = r("ABC1234"), r("QQQ9999", 0.4, box=(400, 300, 480, 324))
    rec = Recognizer(ScriptedReader([[confirmed, ghost]] * 12 + [[confirmed]], repeat_last=True), registry=None)
    w = Watcher("test", rec, min_frames=3, reverify_s=5.0, forget_after=3.0, on_confirm=lambda *a: 1)
    still, flash = frame(0), frame(60)
    for i in range(30):                               # 3 s still: both settle, then no reads
        w.process_frame(still, now=i * 0.1)
    assert w.reads_run == 12 and [v["confirmed"] for v in w.state()["in_view"]] == [True, False]
    w.process_frame(flash, now=3.0)                   # one moving frame: read; only ABC1234 is seen
    runs = w.reads_run
    for i in range(31, 61):                           # still again until 6 s
        w.process_frame(still, now=i * 0.1)
    assert w.reads_run == runs                        # no full-rate reads waiting on the garble
    assert [v["confirmed"] for v in w.state()["in_view"]] == [True]    # the garble expired, unread
