import threading
import time

import cv2
import numpy as np
import pytest

import platescan.cameras as cameras_module
from platescan.alerts import AlertService
from platescan.cameras import CameraManager, LiveSessions, VisitRecorder, probe_source
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.watcher import Track, Watcher


class LoopReader:
    def __init__(self, reads):
        self.reads = reads
    def read(self, image, tiled=False, robust=False, video=False):
        return list(self.reads)


def rd(text="AXJL595", conf=0.95, box=(100, 150, 180, 175)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


@pytest.fixture
def env(tmp_path):
    st = Store(tmp_path / "c.db")
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    reg = CsvRegistry(tmp_path / "plates.csv")
    settings = dict(DEFAULT_SETTINGS, notify_macos=False)
    alerts = AlertService(st, None, [], lambda: settings)
    make = lambda reads=(rd(),): Recognizer(LoopReader(list(reads)), reg, None, lambda: settings)
    return st, alerts, settings, make


def img():
    return np.full((360, 640, 3), 90, np.uint8)


def test_visit_recorder_merges_revisits_within_gap(env):
    st, alerts, settings, make = env
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    w = Watcher("x", rec, gate=False, min_frames=2, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave,
                forget_after=1.0)
    for i in range(4):
        w.process_frame(img(), now=1000.0 + i)
    [eid] = vr.created
    e = st.get_event(eid)
    assert e["plate"] == "AXJL595" and e["special_code"] == "84CRO" and e["source"] == "camera"
    assert e["camera_id"] == 1 and e["crop_url"] and e["frame_url"]
    w.recognizer.reader.reads = []
    for i in range(4, 8):                                   # car leaves
        w.process_frame(img(), now=1000.0 + i)
    assert st.get_event(eid)["last_seen"] >= 1003.0
    w.recognizer.reader.reads = [rd()]
    for i in range(100, 104):                               # back within 600 s: same visit
        w.process_frame(img(), now=1000.0 + i)
    assert vr.created == [eid] and st.search()[1] == 1
    assert st.get_event(eid)["last_seen"] >= 1102.0
    w.recognizer.reader.reads = []
    for i in range(104, 108):
        w.process_frame(img(), now=1000.0 + i)
    w.recognizer.reader.reads = [rd()]
    for i in range(1000, 1004):                             # back after the gap: a new visit
        w.process_frame(img(), now=1000.0 + i)
    assert len(vr.created) == 2 and st.search()[1] == 2


def test_visit_recorder_raises_alerts(env):
    st, alerts, settings, make = env
    st.add_watch("AXJL*", "Watch me")
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    w = Watcher("x", rec, gate=False, min_frames=2, on_confirm=vr.confirm)
    for i in range(3):
        w.process_frame(img(), now=1000.0 + i)
    assert [a["reason"] for a in st.list_alerts()] == ["watchlist"]


def test_video_time_base(env):
    st, alerts, settings, make = env
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="video", job_id=5, time_base=1_000_000.0)
    w = Watcher("v", rec, gate=False, min_frames=2, on_confirm=vr.confirm)
    for i in range(3):
        w.process_frame(img(), now=float(i))
    e = st.get_event(vr.created[0])
    assert e["source"] == "video" and e["job_id"] == 5 and e["video_ts"] == 0.0 and e["first_seen"] == 1_000_000.0


def write_video(path, n=30, size=(320, 240)):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, size)
    for i in range(n):
        vw.write(np.full((size[1], size[0], 3), (i * 7) % 255, np.uint8))
    vw.release()


def test_probe_source(tmp_path):
    write_video(tmp_path / "v.mp4")
    ok = probe_source(str(tmp_path / "v.mp4"))
    assert ok["ok"] and ok["width"] == 320 and ok["height"] == 240
    bad = probe_source(str(tmp_path / "missing.mp4"), timeout=2.0)
    assert not bad["ok"] and bad["error"]


def test_probe_says_when_a_link_is_a_web_page():
    """People paste the page they watch a camera on; the error should say that, not 'cannot open'."""
    import http.server
    from platescan.watcher import WEB_PAGE, open_problem

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<!doctype html><title>A camera</title><img src='/video'>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        out = probe_source(url, timeout=5.0)
        assert not out["ok"] and out["error"] == WEB_PAGE
        assert open_problem("rtsp://127.0.0.1:1/nothing") == "cannot open 'rtsp://127.0.0.1:1/nothing'"
        assert open_problem("http://127.0.0.1:1/refused", timeout=1.0).startswith("cannot open")
    finally:
        server.shutdown()


def test_camera_manager_lifecycle(env, tmp_path):
    st, alerts, settings, make = env
    write_video(tmp_path / "v.mp4")
    cm = CameraManager(st, make, alerts, lambda: settings)
    cam = cm.add("Gate", str(tmp_path / "v.mp4"), loop=True, config={"max_fps": 20, "zone": [0, 0, 1, 1]})
    deadline = time.time() + 5
    while time.time() < deadline and not (cm.watcher(cam["id"]) and cm.watcher(cam["id"]).frames_seen > 3):
        time.sleep(0.05)
    [s] = cm.states()
    assert s["name"] == "Gate" and s["running"] and s["frames"] > 3 and s["config"]["zone"] == [0, 0, 1, 1]
    cm.update(cam["id"], name="Front gate", enabled=False)
    assert not cm.states()[0]["running"] and cm.states()[0]["name"] == "Front gate"
    assert cm.remove(cam["id"]) and cm.states() == []
    cm.shutdown()


def test_live_sessions(env):
    st, alerts, settings, make = env
    ls = LiveSessions(make, st, alerts, lambda: settings, ttl=10.0)
    new = []
    for i in range(4):
        out = ls.frame("tab1", img(), now=100.0 + i * 0.2)
        new += out["new_events"]
    assert [e["plate"] for e in new] == ["AXJL595"] and new[0]["source"] == "live"
    assert out["in_view"][0]["confirmed"] is True
    assert ls.expire(now=200.0) == 1


# -- fix round 1 -------------------------------------------------------------------------


def test_visit_recorder_revisit_merge_preserves_running_frame_total(env):
    # confirm() merges a revisit's frames onto the earlier event's total (prev["frames"] +
    # track.frames), but update()/leave() must keep adding to that same running total instead of
    # overwriting it with just the current track's own frame count.
    st, alerts, settings, make = env
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    result = rec.resolve(rd(), img())

    a = Track(id=9001, box=(100, 150, 180, 175), first_seen=1000.0, last_seen=1000.0)
    a.frames = 3
    eid = vr.confirm(a, result, img(), 1000.0)
    a.event_id = eid
    assert st.get_event(eid)["frames"] == 3
    a.last_seen = 1002.0
    vr.leave(a, 1002.0)
    assert st.get_event(eid)["frames"] == 3                       # visit 1 ends at 3 frames

    b = Track(id=9002, box=(100, 150, 180, 175), first_seen=1100.0, last_seen=1100.0)
    b.frames = 2
    eid2 = vr.confirm(b, result, img(), 1100.0)                   # within the 600 s gap: merges
    b.event_id = eid2
    assert eid2 == eid and st.get_event(eid)["frames"] == 5       # 3 + 2

    b.frames, b.last_seen = 4, 1101.0                             # a periodic on_update mid-revisit
    vr.update(b, 1101.0)
    assert st.get_event(eid)["frames"] == 7                       # 3 + 4, not just 4

    b.frames, b.last_seen = 5, 1102.0
    vr.leave(b, 1102.0)
    assert st.get_event(eid)["frames"] == 8                       # 3 + 5, not just 5


def test_probe_source_guards_against_concurrent_pileup(monkeypatch):
    # A hanging source must not let a second probe of it pile up its own thread and capture.
    gate = threading.Event()

    class SlowCap:
        def isOpened(self):
            gate.wait(5)
            return True
        def read(self):
            return True, img()
        def release(self):
            pass

    monkeypatch.setattr(cameras_module.cv2, "VideoCapture", lambda *a, **k: SlowCap())
    t = threading.Thread(target=probe_source, args=("slow-source",), kwargs={"timeout": 5.0})
    t.start()
    time.sleep(0.2)                                # let the first probe register as in flight
    t0 = time.time()
    second = probe_source("slow-source", timeout=5.0)
    elapsed = time.time() - t0
    assert not second["ok"] and "try again" in second["error"]
    assert elapsed < 1.0                            # failed fast, didn't wait on the slow source
    gate.set()
    t.join(5)


def test_camera_manager_start_is_race_safe(env, monkeypatch):
    # Five threads racing CameraManager.start() on the same camera must never leave more than one
    # Watcher running, and every superseded one must have been stopped (no orphan).
    st, alerts, settings, make = env
    instances = []

    class FakeWatcher:
        def __init__(self, *a, **kw):
            self.started = self.stopped = False
            instances.append(self)
        def start(self):
            time.sleep(0.02)                        # widen the window a real race would need
            self.started = True
            return self
        def stop(self):
            self.stopped = True
        def jpeg(self):
            return None
        def state(self):
            return {"running": self.started and not self.stopped}

    monkeypatch.setattr(cameras_module, "Watcher", FakeWatcher)
    cm = CameraManager(st, make, alerts, lambda: settings)
    cam_id = st.add_camera("Gate", "x", loop=False, enabled=True, config=None)

    threads = [threading.Thread(target=cm.start, args=(cam_id,)) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    cm.join_stopping()  # replaced watchers stop in the background

    assert len(instances) == 5
    running = [w for w in instances if w.started and not w.stopped]
    assert len(running) == 1
    assert cm.watcher(cam_id) is running[0]
    assert sum(1 for w in instances if w.started and w.stopped) == 4


class RecordingBus:
    def __init__(self):
        self.events = []
    def publish(self, kind, data):
        self.events.append((kind, data))


def test_live_sessions_expire_flushes_confirmed_tracks(env):
    st, _alerts, settings, make = env
    bus = RecordingBus()
    alerts = AlertService(st, bus, [], lambda: settings)
    ls = LiveSessions(make, st, alerts, lambda: settings, ttl=10.0)
    new = []
    last_now = 100.0
    for i in range(4):
        last_now = 100.0 + i * 0.2
        out = ls.frame("tab1", img(), now=last_now)
        new += out["new_events"]
    assert new and new[0]["plate"] == "AXJL595"
    eid = new[0]["id"]

    assert ls.expire(now=200.0) == 1                 # past the ttl: the session is flushed and dropped
    e = st.get_event(eid)
    assert e["last_seen"] == last_now                # last_seen = the session's own last frame time
    assert any(kind == "event.update" for kind, _ in bus.events)


# -- server batch ---------------------------------------------------------------------------

class StillWatcher:
    """A camera watcher that has published `pic` (None: no frame yet)."""
    pic: bytes | None = b"\xff\xd8first"

    def __init__(self, source, *a, **kw):
        self.source, self._jpeg, self.stopped = source, StillWatcher.pic, False

    def start(self):
        return self

    def stop(self):
        self.stopped = True

    def jpeg(self):
        return self._jpeg

    def state(self):
        return {"running": not self.stopped}


def test_stopped_camera_keeps_its_last_still_until_deleted(env, monkeypatch):
    st, alerts, settings, make = env
    monkeypatch.setattr(cameras_module, "Watcher", StillWatcher)
    cm = CameraManager(st, make, alerts, lambda: settings)
    off = cm.add("Never on", "rtsp://off", enabled=False)
    assert cm.still(off["id"]) is None                            # never ran: no still (404 as before)
    cam = cm.add("Gate", "rtsp://gate")
    cm.watcher(cam["id"])._jpeg = b"\xff\xd8latest"
    assert cm.still(cam["id"]) == b"\xff\xd8latest"
    cm.update(cam["id"], enabled=False)
    assert cm.watcher(cam["id"]) is None and cm.still(cam["id"]) == b"\xff\xd8latest"
    monkeypatch.setattr(StillWatcher, "pic", None)
    cm.update(cam["id"], enabled=True)                            # restarted, no new frame yet: the old still
    assert cm.still(cam["id"]) == b"\xff\xd8latest"
    cm.watcher(cam["id"])._jpeg = b"\xff\xd8new"
    assert cm.still(cam["id"]) == b"\xff\xd8new"
    cm.shutdown()                                                 # shutting down keeps stills too
    assert cm.still(cam["id"]) == b"\xff\xd8new"
    cm.start(cam["id"])
    cm.update(cam["id"], source="rtsp://elsewhere", enabled=False)  # another source: the old picture goes
    assert cm.still(cam["id"]) is None
    cm.update(cam["id"], enabled=True)
    cm.watcher(cam["id"])._jpeg = b"\xff\xd8x"
    cm.update(cam["id"], enabled=False)
    assert cm.remove(cam["id"]) and cm.still(cam["id"]) is None


def test_states_say_whether_a_picture_is_kept_and_the_server_time(env, monkeypatch):
    st, alerts, settings, make = env
    monkeypatch.setattr(cameras_module, "Watcher", StillWatcher)
    cm = CameraManager(st, make, alerts, lambda: settings)
    off = cm.add("Never on", "rtsp://off", enabled=False)
    cam = cm.add("Gate", "rtsp://gate")
    has = lambda: {c["id"]: c["has_still"] for c in cm.states()}  # noqa: E731
    assert has() == {off["id"]: False, cam["id"]: True}          # a running watcher with a picture
    cm.update(cam["id"], enabled=False)
    assert has()[cam["id"]] is True                               # stopped: the kept still
    cm.forget_stills()
    assert has()[cam["id"]] is False                              # delete-all-data dropped it
    monkeypatch.setattr(StillWatcher, "pic", None)
    cm.update(cam["id"], enabled=True)
    assert has()[cam["id"]] is False                              # running, no frame yet
    before = time.time()
    [a, b] = cm.states()
    assert before - 1 <= a["now"] == b["now"] <= time.time()


def test_live_frame_reports_revisits_as_updated_events(env):
    st, alerts, settings, make = env
    ls = LiveSessions(make, st, alerts, lambda: settings, ttl=60.0)
    first = []
    for i in range(4):
        out = ls.frame("tab", img(), now=100.0 + i * 0.2)
        first += out["new_events"]
        assert out["updated_events"] == []
    [ev] = first
    ls._rec.reader.reads = []
    for i in range(6):                                            # the car leaves (forget_after is 2 s)
        ls.frame("tab", img(), now=101.0 + i)
    ls._rec.reader.reads = [rd()]
    new, updated = [], []
    for i in range(4):                                            # back within revisit_gap_s: the same visit
        out = ls.frame("tab", img(), now=110.0 + i * 0.2)
        new += out["new_events"]
        updated += out["updated_events"]
    assert new == [] and [e["id"] for e in updated] == [ev["id"]]
    assert updated[0]["plate"] == "AXJL595" and updated[0]["last_seen"] >= 110.0
    assert st.search()[1] == 1


def test_editing_a_camera_does_not_wait_for_the_old_watcher_to_stop(env, monkeypatch):
    # R15: a watcher still building its model takes seconds to stop; an edit must not hold the
    # manager's lock (and the request) for that long.
    st, alerts, settings, make = env
    instances = []

    class SlowStop:
        def __init__(self, *a, **kw):
            self.stopped = False
            instances.append(self)
        def start(self):
            return self
        def stop(self):
            time.sleep(1.0)
            self.stopped = True
        def jpeg(self):
            return None
        def state(self):
            return {"running": not self.stopped}

    monkeypatch.setattr(cameras_module, "Watcher", SlowStop)
    cm = CameraManager(st, make, alerts, lambda: settings)
    cam_id = st.add_camera("Gate", "x", loop=False, enabled=True, config=None)
    cm.start(cam_id)
    t0 = time.monotonic()
    cm.update(cam_id, name="Gate 2")
    assert time.monotonic() - t0 < 0.5
    assert cm.watcher(cam_id) is instances[1]
    cm.join_stopping()
    assert instances[0].stopped and not instances[1].stopped
