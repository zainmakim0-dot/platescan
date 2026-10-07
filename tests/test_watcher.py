import random
import string
import threading
import time

import cv2
import numpy as np
import pytest

from platescan.attrs import VehicleDetector
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import MockRegistry
from platescan.watcher import SETTLE_EXTRA, MotionGate, Track, Watcher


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


@pytest.fixture
def names_resolve(monkeypatch):
    """Camera names resolve to an ordinary LAN address (the host check passes)."""
    monkeypatch.setattr("platescan.camhosts.getaddrinfo",
                        lambda host, port, *a, **kw: [(None, None, None, "", ("192.168.1.20", 0))])


def test_a_source_that_opens_but_gives_no_frames_backs_off(monkeypatch, tmp_path, names_resolve):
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
    f = np.zeros((54, 960, 3), np.uint8)              # not upscaled: this test is about read counts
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


class ScriptedGate:
    """A motion gate that reports motion on the frames `moving(i)` says."""
    def __init__(self, moving):
        self.moving, self.i = moving, 0
    def moved(self, frame):
        self.i += 1
        return self.moving(self.i - 1)


class ArrivingPlateReader:
    """Finds the plate on a fraction p of reads; a fraction q of those read it right (0.7), the
    rest garble one random character (0.55): a plate at a gate at a poor angle."""
    TRUE = "ABC1234"

    def __init__(self, p, q, seed):
        self.rnd, self.p, self.q = random.Random(seed), p, q
    def read(self, image, tiled=False, robust=False, video=False):
        if self.rnd.random() >= self.p:
            return []
        text, conf = self.TRUE, 0.7
        if self.rnd.random() >= self.q:
            i = self.rnd.randrange(len(text))
            text, conf = text[:i] + self.rnd.choice(string.ascii_uppercase + string.digits) + text[i + 1:], 0.55
        return [r(text, conf, box=(600, 300, 680, 324))]


def _gate_confirm_times(p, q, blip_every_s, seeds=100, fps=8, arrive_s=3.0, limit_s=60.0):
    """Seconds from arrival to confirmation (None if never) and the keys confirmed, over seeded runs
    of a car pulling up (arrive_s of motion) and waiting, with a 1-frame motion blip every
    blip_every_s (0: none)."""
    times, keys = [], set()
    arrive, blip = int(arrive_s * fps), int(blip_every_s * fps)
    moving = lambda i: i < arrive or bool(blip and (i - arrive) % blip == blip - 1)
    f = np.zeros((54, 960, 3), np.uint8)              # wide enough not to be upscaled: fast
    for seed in range(seeds):
        got = []
        rec = Recognizer(ArrivingPlateReader(p, q, seed), registry=None)
        w = Watcher("test", rec, min_frames=3, reverify_s=5.0, forget_after=3.0, publish=False,
                    on_confirm=lambda t, res, fr, now: got.append((now, res.key)) or 1)
        w.gate = ScriptedGate(moving)
        for i in range(int(limit_s * fps)):
            w.process_frame(f, now=i / fps)
            if got:
                break
        times.append(got[0][0] if got else None)
        keys.update(k for _, k in got)
    return times, keys


def test_a_plate_read_half_the_time_at_a_gate_confirms_within_10_s():
    # read on half the frames, and right on half of those; the car pulls up (3 s) and waits
    times, keys = _gate_confirm_times(p=0.5, q=0.5, blip_every_s=0)
    assert sum(t is not None and t <= 10 for t in times) >= 90, times
    assert len(keys) == 1                             # always the same (true) plate


def test_a_rarely_read_plate_at_a_gate_still_confirms_within_60_s():
    # read on a quarter of the frames and right on 30% of those, with a motion blip every 4 s:
    # settling by read passes must not starve it (the old watcher: 99%; before this fix: 50%)
    times, keys = _gate_confirm_times(p=0.25, q=0.3, blip_every_s=4)
    assert sum(t is not None and t <= 60 for t in times) >= 90, times
    assert len(keys) == 1


def test_an_expired_unconfirmed_plates_reads_carry_into_its_next_track():
    # seen twice (too unsurely to count as it leaves), lost long enough to expire, then seen
    # again at the same box: the agreement continues (2 + 1 = min_frames) instead of starting over
    seen = []
    w = watcher([[r("ABC1234", 0.5)]] * 2 + [[]] * 8 + [[r("ABC1234")]], min_frames=3, forget_after=3.0,
                on_confirm=lambda t, res, f, now: seen.append(now) or 1)
    for i in range(11):
        w.process_frame(frame(), now=float(i))
    assert seen == [10.0]


def test_a_car_that_leaves_after_two_good_reads_still_counts():
    # a car that drives straight through: two agreeing reads, then gone before a third. It used
    # to be dropped without a trace; it now counts when it leaves (forget_after later)
    seen = []
    w = watcher([[r("ABC1234", 0.8)]] * 2 + [[]] * 6, min_frames=3, forget_after=3.0,
                on_confirm=lambda t, res, f, now: seen.append((now, res.key)) or 1)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert seen == [(5.0, "ABC1234")]


def test_one_very_sure_read_of_a_listed_plate_counts_as_it_leaves_but_an_unsure_one_does_not():
    for conf, counted in ((0.95, True), (0.7, False)):
        seen = []
        w = watcher([[r("ABC1234", conf)]] + [[]] * 6, min_frames=3, forget_after=3.0,
                    on_confirm=lambda t, res, f, now: seen.append(now) or 1)
        for i in range(7):
            w.process_frame(frame(), now=float(i))
        assert bool(seen) is counted, conf


def test_two_unsure_reads_do_not_count_as_they_leave():
    seen = []
    w = watcher([[r("ABC1234", 0.5)]] * 2 + [[]] * 6, min_frames=3, forget_after=3.0,
                on_confirm=lambda t, res, f, now: seen.append(now) or 1)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert seen == []


def test_a_leaving_misread_one_edit_from_a_plate_confirmed_elsewhere_does_not_count():
    # the real plate is confirmed in its own box; two strong misreads of it in another box
    # leave: one edit apart from a plate in view, so they are a misread, not a second car
    script = [[r("ABC1234")]] * 3 + [[r("ABC1234"), r("ABC1Z34", 0.9, box=(300, 10, 380, 34))]] * 2 + [[r("ABC1234")]] * 6
    seen = []
    w = watcher(script, min_frames=3, forget_after=3.0, on_confirm=lambda t, res, f, now: seen.append(res.key) or 1)
    for i in range(len(script)):
        w.process_frame(frame(), now=float(i))
    assert seen == ["ABC1234"]


def test_carried_reads_go_only_to_a_compatible_plate_at_that_box():
    # a different car in the same spot does not inherit the last one's reads
    w = watcher([[r("ABC1234")]] * 2 + [[]] * 8 + [[r("XYZ9876")]], min_frames=3, forget_after=3.0)
    for i in range(11):
        w.process_frame(frame(), now=float(i))
    assert [len(t.reads) for t in w._tracks] == [1]


def test_a_plate_one_agreeing_read_short_gets_extra_settle_passes():
    # two agreeing reads, then nothing: it is one read short of min_frames, so it keeps full-rate
    # reads for SETTLE_EXTRA more passes before dropping to the re-verify pace
    w = watcher([[r("ABC1234", 0.9)]] * 2, min_frames=3, gate=True, reverify_s=5.0, forget_after=30.0)
    f = frame()
    for i in range(40):
        w.process_frame(f, now=i * 0.1)
    assert w.reads_run == w.settle_reads + SETTLE_EXTRA
    w2 = watcher([[r("ABC1234", 0.9)], [r("XYZ9876", 0.9, box=(10, 10, 90, 34))]], min_frames=3, gate=True,
                 reverify_s=5.0, forget_after=30.0)
    for i in range(40):                               # no emerging agreement: settles as before
        w2.process_frame(f, now=i * 0.1)
    assert w2.reads_run == w2.settle_reads


def test_a_recurring_strong_misread_in_a_confirmed_plates_box_does_not_build_up_across_expiries():
    # the demo lot's MXR113 (0.91) over a confirmed MXHR133: it expires between sightings, and
    # carried reads would let it reach min_frames agreement and confirm as a second plate
    seen = []
    cycle = [[r("ABC1234"), r("XBC1Z94")]] + [[r("ABC1234")]] * 3
    w = watcher([[r("ABC1234")]] * 3 + cycle * 4, min_frames=3, forget_after=1.5,
                on_confirm=lambda t, res, f, now: seen.append(res.key) or 1)
    for i in range(3 + 4 * len(cycle)):
        w.process_frame(frame(), now=float(i))
    assert seen == ["ABC1234"]


# -- server batch ---------------------------------------------------------------------------

def test_in_view_carries_the_voted_read_and_its_character_confidences():
    from platescan.engine import vote_text
    read = PlateRead("ABC1234", 0.8, (10, 10, 90, 34), (0.99, 0.9, 0.8, 0.99, 0.95, 0.9, 0.85))
    w = watcher([[read]] * 4, min_frames=3, min_conf=0.5)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    [v] = w.state()["in_view"]
    assert v["confirmed"] is True and v["read"] == "ABC1234"
    assert v["chars"] == list(vote_text([read] * 4).chars) and len(v["chars"]) == 7
    assert v["chars"][2] == min(v["chars"]) and all(0 < c <= 1 for c in v["chars"])


def test_place_labels_never_overlaps_on_a_crowded_row():
    from platescan.watcher import _overlaps, _place_labels
    boxes = [(10 + i * 62, 300, 70 + i * 62, 330) for i in range(10)]          # 10 adjacent plates
    spots = _place_labels(boxes, [(150, 22)] * 10, bounds=(1280, 720))          # labels much wider than a plate
    placed = [s for s in spots if s is not None]
    assert spots[0] == (10, 278, 160, 300)                                       # the first sits just above
    assert any(s[1] >= 330 for s in placed)                                      # a crowded one moves below
    assert None in spots                                                         # and one with no room is left out
    assert not any(_overlaps(a, b) for i, a in enumerate(placed) for b in placed[i + 1:])
    for (x1, y1, x2, y2), s in zip(boxes, spots):
        assert s is None or s[3] == y1 or s[1] == y2                             # touching its own box
    assert _place_labels([(0, 0, 60, 20)], [(80, 22)], bounds=(1280, 720)) == [(0, 20, 80, 42)]   # top edge: below
    assert _place_labels([(1250, 100, 1275, 120)], [(80, 22)], bounds=(1280, 720)) == [(1200, 78, 1280, 100)]


def test_annotate_a_crowded_row_draws_every_box_and_non_overlapping_labels(monkeypatch):
    import platescan.watcher as wmod
    w = watcher([[r("ABC%03d" % i, box=(10 + i * 62, 300, 70 + i * 62, 330)) for i in range(10)]] * 4,
                min_frames=3)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    assert len(w._tracks) == 10
    placed = []
    real = wmod._place_labels
    monkeypatch.setattr(wmod, "_place_labels", lambda *a, **k: placed.extend(real(*a, **k)) or placed[-10:])
    out = w._annotate(frame())
    spots = [s for s in placed if s is not None]
    assert spots and not any(wmod._overlaps(a, b) for i, a in enumerate(spots) for b in spots[i + 1:])
    for x1, y1, x2, y2 in spots:                                                  # each on a dark background
        assert (out[y1 + 1, x1 + 1] == wmod.LABEL_BG).all()
    for t in w._tracks:                                                           # every box drawn, text or not
        x1, y1, x2, y2 = t.box
        assert out[(y1 + y2) // 2, x1].any()


def test_confirmed_plates_get_their_labels_first():
    from platescan.watcher import _place_labels
    boxes = [(10 + i * 62, 300, 70 + i * 62, 330) for i in range(3)]
    sizes = [(150, 22)] * 3
    plain = _place_labels(boxes, sizes, bounds=(1280, 720))
    assert plain[0] is not None and plain[2] is None                      # in order: the third has no room
    ranked = _place_labels(boxes, sizes, bounds=(1280, 720), first=[False, False, True])
    assert ranked[2] == (134, 278, 284, 300)                              # the confirmed plate goes first, above
    assert ranked[0] == (10, 330, 160, 352) and ranked[1] is None         # results stay in input order


def test_annotate_labels_confirmed_tracks_before_unconfirmed(monkeypatch):
    import platescan.watcher as wmod
    w = watcher([[r("ABC%03d" % i, box=(10 + i * 62, 300, 70 + i * 62, 330)) for i in range(3)]] * 4,
                min_frames=3)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    w._tracks[0].result = w._tracks[1].result = None                     # only the third stays confirmed
    got = {}
    real = wmod._place_labels
    monkeypatch.setattr(wmod, "_place_labels", lambda *a, **k: got.update(k) or real(*a, **k))
    w._annotate(frame())
    assert got["first"] == [False, False, True]


def _plate_key(text):
    return Recognizer(ScriptedReader([]), registry=None).resolve(r(text)).key


def test_carried_reads_never_confirm_the_last_cars_plate_on_a_car_one_edit_apart():
    # fleet plates at a depot gate: A (ABC1234, read twice, strongly) leaves before a third read;
    # B (ABC1235) stops in the same spot. Carried A reads would outweigh B's in the character
    # vote, so B's track confirmed ABC1234. It must confirm its own plate, and no later. (A's two
    # strong reads now count as it leaves, so they aren't carried at all.)
    seen = []
    script = [[r("ABC1234", 0.95)]] * 2 + [[]] * 10 + [[r("ABC1235", 0.6)]] * 8
    rec = Recognizer(ScriptedReader(script), registry=None)
    w = Watcher("test", rec, min_frames=3, forget_after=3.0, gate=False, publish=False,
                on_confirm=lambda t, res, f, now: seen.append((now, res.key)) or 1)
    for i in range(len(script)):
        w.process_frame(frame(), now=float(i))
    assert seen == [(5.0, _plate_key("ABC1234")),     # A, as it leaves
                    (14.0, _plate_key("ABC1235"))]    # B's third read, as with no carry at all


def test_an_expiring_misread_in_a_confirmed_plates_box_is_not_carried():
    # a strong read that contradicts the confirmed plate at its box gets its own track; when it
    # expires beside the still-present confirmed plate, it is a misread, not a plate to remember
    w = watcher([[r("ABC1234")]] * 3 + [[r("ABC1234"), r("XBC1Z99", 0.9)]] + [[r("ABC1234")]] * 6,
                min_frames=3, forget_after=2.0)
    for i in range(10):
        w.process_frame(frame(), now=float(i))
    assert [v["confirmed"] for v in w.state()["in_view"]] == [True] and w._carried == []


class FleetReader:
    """Reads whichever plate `plan(now)` says is at the gate: found on a fraction p of reads,
    right on a fraction q of those, else one character garbled (as ArrivingPlateReader)."""
    def __init__(self, seed, plan):
        self.rnd, self.plan, self.now = random.Random(seed), plan, 0.0
    def read(self, image, tiled=False, robust=False, video=False):
        plate, p, q = self.plan(self.now)
        if plate is None or self.rnd.random() >= p:
            return []
        text, conf = plate, 0.7
        if self.rnd.random() >= q:
            i = self.rnd.randrange(len(text))
            text, conf = text[:i] + self.rnd.choice(string.ascii_uppercase + string.digits) + text[i + 1:], 0.55
        return [r(text, conf, box=(600, 300, 680, 324))]


def test_a_depot_gate_queue_of_one_edit_apart_plates_never_confirms_the_previous_plate():
    # A (rarely read: p=.25, q=.3) pulls up (3 s), waits 20 s, leaves (2 s, unreadable); 10 s
    # later B, one edit apart, pulls up (3 s) and waits 30 s (p=.5, q=.5). Before the fix: 16%
    # of B windows confirmed A's plate and B's own plate was late.
    a_plate, b_plate, fps = "ABC1234", "ABC1235", 8
    t_leave, t_b = 23.0, 35.0
    wrong, b_on_time = 0, 0
    f = np.zeros((54, 960, 3), np.uint8)              # wide enough not to be upscaled: fast
    for seed in range(100):
        plan = lambda t: ((a_plate, 0.25, 0.3) if t < t_leave else (b_plate, 0.5, 0.5) if t >= t_b else (None, 0, 0))
        reader, got = FleetReader(seed, plan), []
        w = Watcher("test", Recognizer(reader, registry=None), min_frames=3, reverify_s=5.0, forget_after=3.0,
                    publish=False, on_confirm=lambda t, res, fr, now: got.append((now, res.key)) or 1)
        w.gate = ScriptedGate(lambda i: i / fps < 3 or t_leave <= i / fps < t_leave + 2 or t_b <= i / fps < t_b + 3)
        for i in range(int((t_b + 33) * fps)):
            reader.now = i / fps
            w.process_frame(f, now=i / fps)
            if got and got[-1][0] >= t_b:             # B confirmed: later reads join its track
                break
        b_keys = [(t, k) for t, k in got if t >= t_b]
        wrong += any(k != _plate_key(b_plate) for _, k in b_keys)
        b_on_time += any(k == _plate_key(b_plate) and t <= t_b + 30 for t, k in b_keys)
    assert wrong == 0 and b_on_time >= 90, (wrong, b_on_time)


# -- final review ---------------------------------------------------------------------------

class _NoVehicles:
    def predict(self, image):
        return []


class SlowVehicleModel(VehicleDetector):
    """A VehicleDetector whose first load is a download that lasts until the test says so."""
    def __init__(self):
        super().__init__()
        self.building, self.release = threading.Event(), threading.Event()

    def _build(self):
        self.building.set()
        self.release.wait(10)
        return _NoVehicles()


def test_a_confirm_never_waits_on_the_vehicle_model_download():
    """The first run downloads the vehicle model (115 MB). A camera confirming a plate meanwhile
    skips attributes and starts the load in the background: it never holds the watcher lock on
    the download, so state() (the camera pages) keeps answering."""
    model = SlowVehicleModel()
    rec = Recognizer(ScriptedReader([[r("ABC1234")]], repeat_last=True), MockRegistry(), model)
    confirmed = []
    w = Watcher("test", rec, gate=False, min_frames=3, on_confirm=lambda t, res, f, now: confirmed.append(res) or 1)
    run = threading.Thread(target=lambda: [w.process_frame(frame(), now=float(i)) for i in range(6)], daemon=True)
    waits = []
    try:
        run.start()
        while run.is_alive():
            t0 = time.perf_counter()
            w.state()
            waits.append(time.perf_counter() - t0)
            time.sleep(0.005)
        run.join(2)
        assert not run.is_alive() and max(waits) < 0.5, max(waits)
        assert model.building.wait(2) and not model.ready        # loading, in the background
        assert [res.key for res in confirmed] == ["ABC1234"] and confirmed[0].vehicle is None
        assert w.state()["in_view"][0]["confirmed"] is True
    finally:
        model.release.set()
    deadline = time.time() + 5
    while not model.ready and time.time() < deadline:
        time.sleep(0.01)
    assert model.ready and not rec.detector_loading()           # later confirms get attributes


class StillCapture:
    """A camera that always has the same frame."""
    def __init__(self, *a):
        pass

    def isOpened(self):
        return True

    def read(self):
        return True, np.full((240, 320, 3), 90, np.uint8)

    def set(self, *a):
        return True

    def release(self):
        pass


class RecordingStop(threading.Event):
    """A watcher's stop flag that records each wait instead of sleeping through it, and stops
    the watcher after `limit` waits."""
    def __init__(self, limit):
        super().__init__()
        self.limit, self.waits = limit, []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if len(self.waits) >= self.limit:
            self.set()
        return super().wait(0)


def test_a_frame_that_keeps_failing_backs_off_and_logs_its_traceback_once(names_resolve, monkeypatch, caplog):
    import logging

    class Exploding:
        def __init__(self, w=None):
            self.calls, self.errors, self.w = 0, [], w

        def read(self, image, tiled=False, robust=False, video=False):
            self.calls += 1
            self.errors.append(self.w.error)
            if self.calls <= 6:
                raise RuntimeError("model exploded")
            return []

    monkeypatch.setattr(cv2, "VideoCapture", StillCapture)
    reader = Exploding()
    w = Watcher("rtsp://gate.invalid/stream", Recognizer(reader, MockRegistry()), name="Gate", gate=False)
    reader.w = w
    stop = RecordingStop(limit=8)
    w._stop = stop
    with caplog.at_level(logging.INFO, logger="platescan"):
        w._run()
    assert stop.waits[:6] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]      # 1 s -> 30 s, not 8 tries a second
    assert stop.waits[6] <= 1.0 / w.max_fps                          # working again: the normal pace
    assert reader.errors[1].startswith("frame failed: model exploded; retrying in 1s")
    assert reader.errors[6].endswith("retrying in 30s") and w.error is None  # cleared by a good frame
    failed = [r for r in caplog.records if "frame failed" in r.getMessage()]
    assert len(failed) == 6 and failed[0].exc_info and not any(r.exc_info for r in failed[1:])
    assert [r.getMessage() for r in failed[1:3]] == ["frame failed on Gate (2 in a row): model exploded",
                                                    "frame failed on Gate (3 in a row): model exploded"]


def test_open_problem_never_follows_a_redirect():
    import http.server
    import threading

    from platescan import watcher

    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/cam":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/cam"
        assert watcher.open_problem(url, checked=True) == watcher.REDIRECTED
        assert hits == ["/cam"]                                     # /elsewhere never requested
    finally:
        srv.shutdown()


def test_a_visit_whose_save_hits_a_locked_database_is_kept_pending_and_saved_on_the_next_read():
    import sqlite3
    calls = []

    def confirm(t, res, f, now):
        calls.append(now)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return 9

    w = watcher([[r("ABC1234")]] * 6, min_frames=3, on_confirm=confirm)
    for i in range(6):
        w.process_frame(frame(), now=float(i))
    assert len(calls) == 2
    assert w.state()["in_view"][0]["event_id"] == 9
