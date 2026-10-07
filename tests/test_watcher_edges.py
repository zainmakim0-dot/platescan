"""Watcher edge cases: stop() keeps briefly seen plates (R8), a plate leaving by the frame's side
is sideways (R9), the wall clock stepping back (R13), one-character junk (R14)."""
import types

import numpy as np

import platescan.watcher as watcher_mod
from platescan.alerts import AlertService
from platescan.cameras import VisitRecorder
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.watcher import Track, Watcher

from .test_cameras import LoopReader, img, rd


def _env(tmp_path, reads):
    st = Store(tmp_path / "w.db")
    settings = dict(DEFAULT_SETTINGS, notify_macos=False)
    alerts = AlertService(st, None, [], lambda: settings)
    rec = Recognizer(LoopReader(list(reads)), None, None, lambda: settings)
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    return st, rec, vr


def _watcher(rec, vr, **kw):
    w = Watcher("x", rec, gate=False, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave, **kw)
    vr.wall = w.wall
    return w


def test_stop_keeps_a_plate_seen_too_briefly_to_confirm(tmp_path):
    st, rec, vr = _env(tmp_path, [rd()])
    w = _watcher(rec, vr, min_frames=3)
    for i in range(2):  # two agreeing sure reads, then the camera is edited (restart)
        w.process_frame(img(), now=1000.0 + i)
    assert vr.created == []
    w.stop()
    [eid] = vr.created
    assert st.get_event(eid)["plate"] == "AXJL595"


def test_plate_cut_by_the_frame_side_is_sideways_not_leaving():
    t = Track(1, (700, 200, 780, 230), 0.0, 0.0)
    for i, x in enumerate(range(700, 960, 8)):  # slides out of the right edge, the box clipped
        box = (x, 200, min(960, x + 80), 230)
        t.box, t.last_seen = box, i * 0.125
        t.observe(t.last_seen, box)
    assert t.direction(960) == "left-to-right"
    # the same shrinking plate away from the edge is leaving
    t2 = Track(2, (400, 200, 480, 230), 0.0, 0.0)
    for i in range(30):
        w = 80 - 2 * i
        box = (440 - w // 2, 200, 440 + w // 2, 200 + max(4, 30 - i))
        t2.box, t2.last_seen = box, i * 0.125
        t2.observe(t2.last_seen, box)
    assert t2.direction(960) == "leaving"


def test_wall_clock_set_back_neither_freezes_tracks_nor_stores_negative_dwell(tmp_path, monkeypatch):
    clock = {"mono": 500.0, "wall": 1_800_000_000.0}
    fake = types.SimpleNamespace(monotonic=lambda: clock["mono"], time=lambda: clock["wall"],
                                 perf_counter=watcher_mod.time.perf_counter)
    monkeypatch.setattr(watcher_mod, "time", fake)
    monkeypatch.setattr("platescan.cameras.time", fake, raising=False)
    st, rec, vr = _env(tmp_path, [rd()])
    w = _watcher(rec, vr, min_frames=2, forget_after=3.0)

    def tick(jump=0.0):
        clock["mono"] += 1.0
        clock["wall"] += 1.0 + jump
        w.process_frame(img())

    for _ in range(5):
        tick()
    [eid] = vr.created
    rec.reader.reads = []
    tick(jump=-3600.0)  # the Mac's clock is set back an hour
    for _ in range(10):
        tick()
    assert w._tracks == []  # the car left: its track expired on the monotonic clock
    e = st.get_event(eid)
    assert e["last_seen"] >= e["first_seen"] and e["dwell"] >= 0
    assert w.state()["in_view"] == []


def test_one_character_junk_is_never_a_visit(tmp_path):
    st, rec, vr = _env(tmp_path, [rd("E", conf=0.62, box=(100, 150, 133, 175))])
    w = _watcher(rec, vr, min_frames=3)
    for i in range(8):
        w.process_frame(img(), now=1000.0 + i)
    w.stop()
    assert vr.created == [] and st.search()[1] == 0


def test_short_read_needs_a_home_format_length_or_a_list_match(tmp_path):
    st, rec, vr = _env(tmp_path, [rd("ABC12", conf=0.95)])  # 5 chars; Ontario plates have 6 or 7
    w = _watcher(rec, vr, min_frames=3)
    for i in range(8):
        w.process_frame(img(), now=1000.0 + i)
    w.stop()
    assert vr.created == []


def test_a_plate_already_at_the_edge_does_not_read_as_leaving():
    # a second track picks up the clipped plate in its last few frames at the right edge
    t = Track(3, (922, 327, 960, 382), 0.0, 0.0)
    for i, (x, a) in enumerate(((930, 3300), (934, 3021), (938, 2295), (941, 2090))):
        w = int(a / 55)
        box = (x - w // 2, 327, min(960, x + w // 2), 382)
        t.box, t.last_seen = (922, 327, 960, 382), i * 0.125
        t.observe(t.last_seen, box)
    assert t.direction(960) == "left-to-right"


def test_visit_keeps_its_direction_when_a_track_cannot_tell(tmp_path):
    st, rec, vr = _env(tmp_path, [rd()])
    eid = st.add_event(plate="AXJL595", display="AXJL-595", source="camera", camera_id=1, first_seen=1.0,
                       direction="left-to-right")
    tr = types.SimpleNamespace(id=9, event_id=eid, result=None, last_seen=2.0, frames=3, frame_w=640,
                               direction=lambda w: None)
    vr._plates[eid] = "AXJL595"
    vr.update(tr, 2.0)
    assert st.get_event(eid)["direction"] == "left-to-right"


def test_a_deleted_visit_is_not_resurrected_from_frames_before_the_deletion(tmp_path):
    import cv2
    st, rec, vr = _env(tmp_path, [rd()])
    w = _watcher(rec, vr, min_frames=2, sync_every=1.0)
    before = np.full((360, 640, 3), 40, np.uint8)
    after = np.full((360, 640, 3), 200, np.uint8)
    for i in range(6):  # the car is in view and confirmed
        w.process_frame(before, now=1000.0 + i)
    [old] = vr.created
    deleted_at = 1005.5
    st.delete_plate("AXJL595")  # a data-subject delete of this very plate
    for i in range(6, 14):  # the car stays in view
        w.process_frame(after, now=1000.0 + i)
    new = [e for e in vr.created if e != old]
    assert len(new) == 1
    e = st.get_event(new[0])
    assert e["first_seen"] >= deleted_at and e["frames"] <= 8
    frame = cv2.imread(str(st.media_dir / e["frame_path"]))
    assert abs(float(frame.mean()) - 200) < 10  # its photo was taken after the deletion
    assert st.get_event(old) is None


def test_track_restart_forgets_everything():
    t = Track(1, (0, 0, 10, 5), 1.0, 9.0, reads=[rd()], frames=40, result=object(), event_id=3,
              best=rd(), best_frame=np.zeros((2, 2, 3), np.uint8))
    t.observe(5.0, (0, 0, 10, 5))
    t.restart(20.0)
    assert (t.result, t.event_id, t.reads, t.best, t.best_frame, t.history, t.frames) == \
        (None, None, [], None, None, [], 0)
    assert t.first_seen == t.last_seen == 20.0 and not t.confirmed
