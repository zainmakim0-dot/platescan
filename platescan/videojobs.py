"""Uploaded video files, read in the background one at a time with the camera tracker, so a
clip produces one event per vehicle with its time offset in the clip."""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

import cv2

from .cameras import VisitRecorder
from .watcher import Watcher

log = logging.getLogger("platescan")
MAX_SAMPLE_FPS = 10.0


class VideoJobs:
    def __init__(self, store, make_recognizer, alerts, settings, upload_dir) -> None:
        self.store, self.make_recognizer, self.alerts, self.settings = store, make_recognizer, alerts, settings
        self.upload_dir = Path(upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._q: queue.Queue = queue.Queue()
        self._cancel: set[int] = set()
        self._done: dict[int, threading.Event] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, name="platescan-videojobs", daemon=True)
        self._thread.start()

    def submit(self, path, name: str) -> int:
        jid = self.store.add_job(name)
        self._done[jid] = threading.Event()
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
        if ev is not None:
            ev.wait(timeout)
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
                self._run(jid, path)
            except Exception as e:
                log.exception("video job %s failed", jid)
                self.store.update_job(jid, status="failed", error=str(e), finished_at=time.time())
            finally:
                path.unlink(missing_ok=True)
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
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or total <= 0:
            cap.release()
            raise ValueError("the file has no readable video frames")
        duration = total / fps
        self.store.update_job(jid, status="running", duration=round(duration, 2))
        rec = self.make_recognizer()
        vr = VisitRecorder(self.store, rec, self.alerts, self.settings, "video", None, job_id=jid,
                           time_base=time.time())
        w = Watcher(str(path), rec, name=f"job-{jid}", gate=False, min_frames=3, forget_after=1.5,
                    publish=False, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave)
        step = max(1, round(fps / MAX_SAMPLE_FPS))
        i = 0
        last_progress = 0.0
        try:
            while True:
                if jid in self._cancel:
                    self.store.update_job(jid, status="cancelled", finished_at=time.time(), plates=len(vr.created))
                    return
                ok = cap.grab()
                if not ok:
                    break
                if i % step == 0:
                    ok, frame = cap.retrieve()
                    if ok and frame is not None:
                        w.process_frame(frame, now=i / fps)
                i += 1
                p = min(0.99, i / total)
                if p - last_progress >= 0.02:
                    last_progress = p
                    self.store.update_job(jid, progress=round(p, 3), plates=len(vr.created))
        finally:
            cap.release()
        w.stop()
        self.store.update_job(jid, status="done", progress=1.0, plates=len(vr.created), finished_at=time.time())
