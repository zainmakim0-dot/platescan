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
from .compliance import blocked_message, is_blocked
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


def scan_video(path, recognizer, recorder, on_progress=None, cancelled=lambda: False,
               min_confidence=None, on_open=None) -> dict:
    """Run `recognizer` over every sampled frame of the video at `path`, feeding a Watcher
    whose confirm/update/leave callbacks are `recorder`'s (a VisitRecorder). Shared by
    `VideoJobs._run` (background, async) and the CLI's `scan` (foreground, synchronous) so
    the frame loop -- sampling, progress accounting, cancellation, cleanup -- lives in one place.

    `min_confidence`, when given, replaces the Watcher's default confirmation threshold, so a
    read below it never confirms (and so never reaches `recorder` at all) -- the CLI's
    `--min-confidence` needs this to gate *before* a visit is recorded, not just filter the
    display afterwards. `on_open(fps, total)` fires once, right after the capture opens and
    before the frame loop starts, so a caller (VideoJobs) can flip a job to "running" (with an
    early duration estimate when the frame count is known) the way it always could before this
    function existed.

    `on_progress(progress, plates)` is polled during the run when given: `progress` is a
    fraction in [0, 1] once/if the total frame count is known, else None once the running
    `plates` count (visits confirmed so far) is the only thing that changed.
    `cancelled()` is polled once per frame; when it turns True the loop stops early.

    Returns {"processed": <frames actually decoded>, "cancelled": bool, "duration": seconds}.
    Raises ValueError if the file can't be opened or has no readable frames.
    """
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
    if on_open is not None:
        on_open(fps, total)
    watcher_kwargs = {} if min_confidence is None else {"min_conf": min_confidence}
    step = sample_step(fps)
    # A plate is forgotten after 1.5 s of clip time unseen, or three sampled frames when those
    # are further apart (a 0.5 fps time-lapse): else every frame starts every plate over.
    forget_after = max(1.5, 3.0 * step / fps)
    w = Watcher(str(path), recognizer, name=Path(path).name, gate=False, min_frames=3, forget_after=forget_after,
               publish=False, on_confirm=recorder.confirm, on_update=recorder.update, on_leave=recorder.leave,
               **watcher_kwargs)
    i, n_processed, last_progress, was_cancelled = 0, 0, 0.0, False
    try:
        while True:
            if cancelled():
                was_cancelled = True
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
            if on_progress is not None:
                if total > 0:
                    p = min(0.99, i / total)
                    if p - last_progress >= 0.02:
                        last_progress = p
                        on_progress(p, len(recorder.created))
                elif last_progress == 0.0:
                    # total is unknown: nudge progress off zero once so a caller shows movement,
                    # and let it jump to 1.0 when the pass actually finishes rather than faking a curve.
                    last_progress = 0.05
                    on_progress(0.05, len(recorder.created))
                elif i % (step * 50) == 0:
                    on_progress(None, len(recorder.created))
    finally:
        cap.release()
        w.stop()  # flushes on_leave for tracks still open, closing out their last_seen
    if was_cancelled:
        duration = (total if total > 0 else i) / fps
        return {"processed": n_processed, "cancelled": True, "duration": round(duration, 2)}
    if n_processed == 0:
        raise ValueError("no frames could be read from the file")
    duration = total / fps if total > 0 else i / fps
    return {"processed": n_processed, "cancelled": False, "duration": round(duration, 2)}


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

    def recover_stale(self) -> None:
        """Fail any job left "queued"/"running" by a previous process's crash or restart.

        This must NOT run from __init__: every Services instance builds a VideoJobs, including
        one for each one-shot CLI command, so recovering here would mark a job the *running* web
        server is actively processing as failed the moment someone runs an unrelated CLI command
        against the same data dir. Callers that actually own the worker loop (the web server, via
        Services.start()) call this once, explicitly, before anything can be queued.

        A process restart drops anything mid-flight: the worker thread that would have advanced
        these rows is gone, so a "queued" or "running" row would otherwise sit stalled forever.
        The upload's on-disk path isn't persisted anywhere (a job row only remembers a display
        name), so there is no way to re-queue it cleanly; fail it instead so the UI stops showing
        a progress bar that will never move. For the same reason nothing will ever read the
        uploads those jobs left behind, so they are deleted.
        """
        for job in self.store.list_jobs(limit=500):
            if job["status"] in ("queued", "running"):
                self.store.update_job(job["id"], status="failed", error=RESTART_ERROR, finished_at=time.time())
        for f in self.upload_dir.iterdir():
            try:
                if f.is_file():
                    f.unlink()
            except OSError as e:
                log.warning("could not delete a leftover upload %s: %s", f.name, e)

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

    def _settings(self) -> dict:
        return self.settings() if callable(self.settings) else self.settings

    def _blocked(self) -> bool:
        try:
            return is_blocked(self._settings())
        except Exception:
            log.exception("could not check the jurisdiction for video jobs")
            return False

    def _run(self, jid: int, path: Path) -> None:
        if jid in self._cancel:
            self.store.update_job(jid, status="cancelled", finished_at=time.time())
            return
        if self._blocked():  # queued before the ban, or the ban came on while it waited
            self.store.update_job(jid, status="failed", error=blocked_message(self._settings(), video=True),
                                  finished_at=time.time())
            return
        rec = self.make_recognizer()
        vr = VisitRecorder(self.store, rec, self.alerts, self.settings, "video", None, job_id=jid,
                           time_base=time.time())

        def on_open(fps: float, total: int) -> None:
            fields = {"status": "running"}
            if total > 0:
                fields["duration"] = round(total / fps, 2)
            self.store.update_job(jid, **fields)

        def on_progress(progress: float | None, plates: int) -> None:
            fields = {"plates": plates}
            if progress is not None:
                fields["progress"] = round(progress, 3)
            self.store.update_job(jid, status="running", **fields)

        ban = {"on": False}

        def cancelled() -> bool:
            if jid in self._cancel or self._stop.is_set():
                return True
            ban["on"] = self._blocked()  # the ban turned on mid-job: stop reading (a dict lookup)
            return ban["on"]

        result = scan_video(path, rec, vr, on_progress=on_progress, on_open=on_open, cancelled=cancelled)
        if result["cancelled"]:
            if ban["on"] and jid not in self._cancel:
                self.store.update_job(jid, status="failed", error=blocked_message(self._settings(), video=True),
                                      finished_at=time.time(), plates=len(vr.created))
            elif jid in self._cancel:
                self.store.update_job(jid, status="cancelled", finished_at=time.time(), plates=len(vr.created))
            else:  # platescan is shutting down; the upload goes with it
                self.store.update_job(jid, status="failed", error=RESTART_ERROR, finished_at=time.time(),
                                      plates=len(vr.created))
            return
        self.store.update_job(jid, status="done", progress=1.0, plates=len(vr.created),
                              duration=result["duration"], finished_at=time.time())
