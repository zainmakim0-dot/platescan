import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from platescan.alerts import AlertService
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.videojobs import RESTART_ERROR, VideoJobs, sample_step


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
    t0 = time.time()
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


# -- Fix round 1 (review findings) -------------------------------------------------------


@pytest.mark.parametrize("fps, expected_step", [(10, 1), (14, 2), (24, 3), (25, 3), (30, 3), (60, 6)])
def test_sample_step_never_exceeds_the_fps_cap(fps, expected_step):
    # round(25 / 10) == 2 would sample at 12.5 fps, over the 10 fps cap; ceil must be used instead.
    assert sample_step(fps) == expected_step
    assert fps / sample_step(fps) <= 10.0 + 1e-9


class _FrameCountZeroCapture:
    """Wraps a real VideoCapture but always reports FRAME_COUNT 0, the way some containers do,
    to exercise the path where the frame count can't be trusted but frames still decode fine."""
    _real_video_capture = cv2.VideoCapture  # captured before any monkeypatch replaces cv2.VideoCapture

    def __init__(self, path):
        self._cap = self._real_video_capture(path)

    def isOpened(self):
        return self._cap.isOpened()

    def get(self, prop):
        return 0.0 if prop == cv2.CAP_PROP_FRAME_COUNT else self._cap.get(prop)

    def set(self, prop, value):
        return self._cap.set(prop, value)

    def grab(self):
        return self._cap.grab()

    def retrieve(self):
        return self._cap.retrieve()

    def release(self):
        return self._cap.release()


def test_unreliable_frame_count_still_completes(tmp_path, monkeypatch):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    clip(tmp_path / "c.mp4")
    monkeypatch.setattr(cv2, "VideoCapture", lambda path: _FrameCountZeroCapture(path))
    jid = jobs.submit(tmp_path / "c.mp4", "c.mp4")
    job = jobs.wait(jid, timeout=20)
    assert job["status"] == "done" and job["progress"] == 1.0 and job["plates"] == 1
    # duration wasn't knowable up front (FRAME_COUNT lied); it's derived at the end from how many
    # frames were actually grabbed / fps, which should still land close to the real 3s clip.
    assert abs(job["duration"] - 3.0) < 0.2
    jobs.shutdown()


def test_worker_survives_a_failed_upload_cleanup(tmp_path, monkeypatch):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    real_unlink = Path.unlink
    calls = {"n": 0}

    def flaky_unlink(self, missing_ok=False):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("file is locked")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    clip(tmp_path / "c1.mp4")
    job1 = jobs.wait(jobs.submit(tmp_path / "c1.mp4", "c1.mp4"), timeout=20)
    assert job1["status"] == "done"  # the job's own outcome isn't affected by a cleanup failure
    clip(tmp_path / "c2.mp4")
    job2 = jobs.wait(jobs.submit(tmp_path / "c2.mp4", "c2.mp4"), timeout=20)
    assert job2["status"] == "done"  # and the worker thread is still alive to run the next job
    jobs.shutdown()


def test_stale_jobs_from_a_previous_process_are_marked_failed(tmp_path):
    st = Store(tmp_path / "v.db")
    queued_id = st.add_job("queued.mp4")
    running_id = st.add_job("running.mp4")
    st.update_job(running_id, status="running", progress=0.4)
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    # Constructing VideoJobs alone must NOT recover stale jobs: every Services instance builds
    # one, including a one-shot CLI command, so recovering here would fail a job the *running*
    # web server is actively processing whenever someone runs an unrelated CLI command.
    assert st.get_job(queued_id)["status"] == "queued"
    assert st.get_job(running_id)["status"] == "running"
    jobs.recover_stale()  # only the owner of the worker loop (Services.start()) calls this
    queued_job, running_job = st.get_job(queued_id), st.get_job(running_id)
    assert queued_job["status"] == "failed" and queued_job["error"] == RESTART_ERROR
    assert running_job["status"] == "failed" and running_job["error"] == RESTART_ERROR
    jobs.shutdown()


# -- Fix round 1 (CLI review findings) ---------------------------------------------------


def test_running_status_set_before_frame_loop(tmp_path, monkeypatch):
    # Finding 5: the refactor to scan_video() must not lose the early "running" (+ duration
    # estimate, when the frame count is known) update the web UI relies on to distinguish
    # queued from running -- it has to land before any per-frame progress update.
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    calls: list[dict] = []
    real_update = st.update_job

    def spy(job_id, **fields):
        calls.append(dict(fields))
        return real_update(job_id, **fields)

    monkeypatch.setattr(st, "update_job", spy)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    clip(tmp_path / "c.mp4")
    jid = jobs.submit(tmp_path / "c.mp4", "c.mp4")
    job = jobs.wait(jid, timeout=20)
    assert job["status"] == "done"
    assert calls, "expected at least one update_job call while the job ran"
    assert calls[0]["status"] == "running"
    assert calls[0]["duration"] > 0  # frame count is known for this synthetic clip
    jobs.shutdown()


# -- final review ---------------------------------------------------------------------------

def test_recovery_deletes_the_uploads_stale_jobs_left_behind(tmp_path):
    st = Store(tmp_path / "v.db")
    st.add_job("left.mp4")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    for name in ("1700000000000-a.mp4", "1700000000001-b.mov"):
        (uploads / name).write_bytes(b"\x00" * 16)
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, uploads)
    assert len(list(uploads.iterdir())) == 2                  # building VideoJobs alone touches nothing
    jobs.recover_stale()
    assert list(uploads.iterdir()) == []
    jobs.shutdown()


class SlowReader(FrameIndexReader):
    def read(self, image, tiled=False, robust=False, video=False):
        time.sleep(0.05)
        return super().read(image, tiled, robust, video)


def test_shutdown_stops_a_video_being_read_at_its_next_frame(tmp_path):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(SlowReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    upload = tmp_path / "uploads" / "1700000000000-c.mp4"
    clip(upload, n=200, fps=10)                                # 200 sampled frames: 10 s of reading
    jid = jobs.submit(upload, "c.mp4")
    deadline = time.time() + 10
    while st.get_job(jid)["status"] != "running" and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.2)
    t0 = time.perf_counter()
    jobs.shutdown()
    took = time.perf_counter() - t0
    job = st.get_job(jid)
    assert took < 1.0, took
    assert job["status"] == "failed" and job["error"] == RESTART_ERROR and job["finished_at"]
    assert not upload.exists()
