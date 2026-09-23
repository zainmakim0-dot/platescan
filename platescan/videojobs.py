"""Uploaded video files, read in the background one at a time with the camera tracker, so a
clip produces one event per vehicle with its time offset in the clip."""
from __future__ import annotations

import logging
import math
import queue
import threading
import time
from pathlib import Path

import cv2

from .cameras import VisitRecorder
from .watcher import Watcher

log = logging.getLogger("platescan")
MAX_SAMPLE_FPS = 10.0
DEFAULT_FPS = 30.0  # assumed when a container fails to report a frame rate but frames still decode
RESTART_ERROR = "platescan restarted before this video was read; upload it again"
_MAX_DONE_ENTRIES = 200  # bound on how many finished jobs' wait() events we keep around


def sample_step(fps: float) -> int:
    """Frame stride so sampling never exceeds MAX_SAMPLE_FPS of video time.

    round() can land under the cap's reciprocal (round(25/10) == 2 -> 12.5 fps of sampling for a
    25 fps clip), so this rounds up instead.
    """
    return max(1, math.ceil(fps / MAX_SAMPLE_FPS)) if fps > 0 else 1


class VideoJobs:
    def __init__(self, store, make_recognizer, alerts, settings, upload_dir) -> None:
        self.store, self.make_recognizer, self.alerts, self.settings = store, make_recognizer, alerts, settings
        self.upload_dir = Path(upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._q: queue.Queue = queue.Queue()
        self._cancel: set[int] = set()
        self._done: dict[int, threading.Event] = {}
        self._stop = threading.Event()
        self._recover_stale_jobs()
        self._thread = threading.Thread(target=self._worker, name="platescan-videojobs", daemon=True)
        self._thread.start()

    def _recover_stale_jobs(self) -> None:
        # A process restart drops anything mid-flight: the worker thread that would have advanced
        # these is gone, so a "queued" or "running" row would otherwise sit stalled forever. The
        # upload's on-disk path isn't persisted anywhere (a job row only remembers a display
        # name), so there is no way to re-queue it cleanly; fail it instead so the UI stops
        # showing a progress bar that will never move.
        for job in self.store.list_jobs(limit=500):
            if job["status"] in ("queued", "running"):
                self.store.update_job(job["id"], status="failed", error=RESTART_ERROR, finished_at=time.time())

    def submit(self, path, name: str) -> int:
        jid = self.store.add_job(name)
        self._done[jid] = threading.Event()
        while len(self._done) > _MAX_DONE_ENTRIES:  # bound growth for callers that never wait()
            self._done.pop(next(iter(self._done)), None)
        self._q.put((jid, Path(path)))
        return jid

    def cancel(self, job_id: int) -> bool:
        job = self.store.get_job(job_id)
        if job is None or job["status"] in ("done", "failed", "cancelled"):
            return False
        self._cancel.add(job_id)
        return True

    def wait(self, job_id: int, timeout: float = 30.0) -> dict | None:
        ev = self._done.get(job_id)
        if ev is not None and ev.wait(timeout):
            self._done.pop(job_id, None)  # the job is finished; no one needs to wait on it again
        return self.store.get_job(job_id)

    def shutdown(self) -> None:
        self._stop.set()
        self._q.put(None)
        self._thread.join(timeout=5)

    def _worker(self) -> None:
        while not self._stop.is_set():
            item = self._q.get()
            if item is None:
                break
            jid, path = item
            try:
                self._handle(jid, path)
            except Exception:
                # _handle already wraps _run and its own cleanup; this is a last-resort net so one
                # freak failure (e.g. the store itself erroring) can't take the whole background
                # worker thread down with it and silently stall every job queued after it.
                log.exception("video job %s crashed the worker loop; continuing", jid)

    def _handle(self, jid: int, path: Path) -> None:
        try:
            self._run(jid, path)
        except Exception as e:
            log.exception("video job %s failed", jid)
            self.store.update_job(jid, status="failed", error=str(e), finished_at=time.time())
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:  # e.g. permission denied, file locked: log and move on
                log.warning("could not delete upload for video job %s: %s", jid, e)
            self._cancel.discard(jid)
            if jid in self._done:
                self._done[jid].set()

    def _run(self, jid: int, path: Path) -> None:
        if jid in self._cancel:
            self.store.update_job(jid, status="cancelled", finished_at=time.time())
            return
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            raise ValueError("could not open the video (unsupported or damaged file)")
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)  # some containers report 0 or garbage here
        if fps <= 0:
            if not cap.grab():  # no frame rate AND not even one frame decodes: genuinely unreadable
                cap.release()
                raise ValueError("the file has no readable video frames")
            fps = DEFAULT_FPS
        running_fields = {"status": "running"}
        if total > 0:
            running_fields["duration"] = round(total / fps, 2)
        self.store.update_job(jid, **running_fields)
        rec = self.make_recognizer()
        vr = VisitRecorder(self.store, rec, self.alerts, self.settings, "video", None, job_id=jid,
                           time_base=time.time())
        w = Watcher(str(path), rec, name=f"job-{jid}", gate=False, min_frames=3, forget_after=1.5,
                    publish=False, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave)
        step = sample_step(fps)
        i, n_processed, last_progress, cancelled = 0, 0, 0.0, False
        try:
            while True:
                if jid in self._cancel:
                    cancelled = True
                    break
                ok = cap.grab()
                if not ok:
                    break
                if i % step == 0:
                    ok, frame = cap.retrieve()
                    if ok and frame is not None:
                        w.process_frame(frame, now=i / fps)
                        n_processed += 1
                i += 1
                if total > 0:
                    p = min(0.99, i / total)
                    if p - last_progress >= 0.02:
                        last_progress = p
                        self.store.update_job(jid, progress=round(p, 3), plates=len(vr.created))
                elif last_progress == 0.0:
                    # total is unknown: nudge progress off zero once so the UI shows movement, and
                    # let it jump to 1.0 when the pass actually finishes rather than faking a curve.
                    last_progress = 0.05
                    self.store.update_job(jid, progress=0.05, plates=len(vr.created))
                elif i % (step * 50) == 0:
                    self.store.update_job(jid, plates=len(vr.created))
        finally:
            cap.release()
            w.stop()  # flushes on_leave for tracks still open, closing out their last_seen
        if cancelled:
            self.store.update_job(jid, status="cancelled", finished_at=time.time(), plates=len(vr.created))
            return
        if n_processed == 0:
            raise ValueError("no frames could be read from the file")
        duration = total / fps if total > 0 else i / fps
        self.store.update_job(jid, status="done", progress=1.0, plates=len(vr.created),
                              duration=round(duration, 2), finished_at=time.time())
