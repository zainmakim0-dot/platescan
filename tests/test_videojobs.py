import cv2
import numpy as np

from platescan.alerts import AlertService
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.videojobs import VideoJobs


class FrameIndexReader:
    """Sees a plate in the middle third of the clip only."""
    def __init__(self):
        self.n = 0
    def read(self, image, tiled=False, robust=False, video=False):
        self.n += 1
        v = int(image[0, 0, 0])
        return [PlateRead("AXJL595", 0.95, (10, 10, 90, 34), (0.95,) * 7)] if 80 <= v < 160 else []


def clip(path, n=60, fps=20):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for i in range(n):
        vw.write(np.full((240, 320, 3), int(i * 240 / n), np.uint8))
    vw.release()


def test_video_job_end_to_end(tmp_path):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    clip(tmp_path / "c.mp4")
    t0 = __import__("time").time()
    jid = jobs.submit(tmp_path / "c.mp4", "c.mp4")
    job = jobs.wait(jid, timeout=20)
    assert job["status"] == "done" and job["progress"] == 1.0 and job["plates"] == 1
    assert abs(job["duration"] - 3.0) < 0.2
    rows, total = st.search(source="video")
    assert total == 1 and rows[0]["job_id"] == jid and 0.9 <= rows[0]["video_ts"] <= 2.1
    # last_seen is time_base (job start wall time) + the last video second the plate was seen
    # (~1.9-2.0s into a 3s clip). Bounded loosely against t0 rather than pinned exactly, so this
    # can't flake on a slow runner, but tight enough that neither a raw video-relative number
    # (time_base omitted -> huge negative offset from t0) nor a raw wall-clock number (video time
    # ignored -> offset far larger than the clip) would pass.
    assert 0.0 <= rows[0]["last_seen"] - t0 < 10.0
    assert not (tmp_path / "c.mp4").exists()
    jobs.shutdown()


def test_bad_video_fails_cleanly(tmp_path):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    (tmp_path / "bad.mp4").write_bytes(b"not a video")
    job = jobs.wait(jobs.submit(tmp_path / "bad.mp4", "bad.mp4"), timeout=10)
    assert job["status"] == "failed" and job["error"]
    jobs.shutdown()
