import time

import cv2
import numpy as np
import pytest

from platescan.alerts import AlertService
from platescan.cameras import CameraManager, LiveSessions, VisitRecorder, probe_source
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.watcher import Watcher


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
