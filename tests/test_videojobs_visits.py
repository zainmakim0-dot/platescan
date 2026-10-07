"""Video jobs: one event per vehicle per job (R6), sparse clips (R7), a jurisdiction ban stops
queued and running jobs (R11)."""
import threading

import cv2
import numpy as np

from platescan.alerts import AlertService
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.videojobs import VideoJobs


class BrightReader:
    """Sees the plate whenever the frame is bright (the 'covered' frames are black)."""
    def __init__(self, gate=None):
        self.gate = gate
    def read(self, image, tiled=False, robust=False, video=False):
        if self.gate is not None:
            self.gate()
        if int(image[0, 0, 0]) > 50:
            return [PlateRead("AXJL595", 0.95, (10, 10, 90, 34), (0.95,) * 7)]
        return []


def write(path, levels, fps):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for v in levels:
        vw.write(np.full((240, 320, 3), v, np.uint8))
    vw.release()


def _jobs(tmp_path, settings, reader=None):
    st = Store(tmp_path / "v.db")
    alerts = AlertService(st, None, [], lambda: settings)
    jobs = VideoJobs(st, lambda: Recognizer(reader or BrightReader(), None, None, lambda: settings),
                     alerts, lambda: settings, tmp_path / "uploads")
    return st, jobs


def test_a_car_hidden_for_a_while_is_one_event_per_job(tmp_path):
    s = dict(DEFAULT_SETTINGS)
    st, jobs = _jobs(tmp_path, s)
    # 4 s seen, 3 s covered (black), 4 s seen again, at 10 fps
    write(tmp_path / "c.mp4", [200] * 40 + [0] * 30 + [200] * 40, 10)
    st.add_watch("AXJL595", "stolen", fuzzy=False)
    job = jobs.wait(jobs.submit(tmp_path / "c.mp4", "c.mp4"), timeout=30)
    assert job["status"] == "done" and job["plates"] == 1
    rows, total = st.search(source="video")
    assert total == 1 and rows[0]["frames"] >= 70
    assert len(st.list_alerts()) == 1
    # a second job of the same clip is its own visit
    write(tmp_path / "d.mp4", [200] * 20, 10)
    jobs.wait(jobs.submit(tmp_path / "d.mp4", "d.mp4"), timeout=30)
    assert st.search(source="video")[1] == 2
    jobs.shutdown()


def test_a_sparse_clip_does_not_make_an_event_per_frame(tmp_path):
    s = dict(DEFAULT_SETTINGS)
    st, jobs = _jobs(tmp_path, s)
    write(tmp_path / "slow.mp4", [200] * 12, 0.5)  # a time-lapse: one frame every 2 s
    job = jobs.wait(jobs.submit(tmp_path / "slow.mp4", "slow.mp4"), timeout=30)
    assert job["status"] == "done"
    assert st.search(source="video")[1] == 1
    jobs.shutdown()


def test_ban_fails_a_queued_job_before_it_starts(tmp_path):
    s = dict(DEFAULT_SETTINGS)
    gate = threading.Event()
    st, jobs = _jobs(tmp_path, s, BrightReader(gate=lambda: gate.wait(10)))
    write(tmp_path / "a.mp4", [200] * 20, 10)
    write(tmp_path / "b.mp4", [200] * 20, 10)
    first = jobs.submit(tmp_path / "a.mp4", "a.mp4")
    second = jobs.submit(tmp_path / "b.mp4", "b.mp4")
    s["jurisdiction"] = "US-NH"  # the ban turns on while the first runs and the second waits
    gate.set()
    a = jobs.wait(first, timeout=30)
    b = jobs.wait(second, timeout=30)
    assert a["status"] == "failed" and "not allowed" in a["error"]
    assert b["status"] == "failed" and "not allowed" in b["error"]
    assert st.search(source="video")[1] == 0
    jobs.shutdown()
