"""Cameras and sessions: turn watcher tracks into stored visits, run many cameras, and
serve browser-webcam frames through the same tracker."""
from __future__ import annotations

import logging
import threading
import time

import cv2

from .camhosts import connect_problem
from .compliance import is_blocked
from .redact import mask_text
from .watcher import Watcher, open_problem

log = logging.getLogger("platescan")


class VisitRecorder:
    """Watcher callbacks -> events. One event per visit: a plate that comes back to the same
    camera within `revisit_gap_s` of its last sighting extends the earlier event.

    A visit's event is only ever updated as that event (id, plate, source and camera). When it
    has been deleted (one sighting, a plate's history, Delete all), the track starts over
    (Track.restart): nothing seen before the deletion goes into a new event; a plate still in
    view confirms again from reads taken after it."""

    def __init__(self, store, recognizer, alerts, settings, source: str = "camera", camera_id=None,
                 job_id=None, time_base: float | None = None) -> None:
        self.store, self.recognizer, self.alerts, self.settings = store, recognizer, alerts, settings
        self.source, self.camera_id, self.job_id, self.time_base = source, camera_id, job_id, time_base
        self.created: list[int] = []
        self.updated: list[int] = []  # events a revisit merged into, in confirm order (ids repeat)
        # Per-track frame count established at confirm time (0 for a brand-new visit, the merged
        # event's prior total for a revisit). update()/leave() add the *current* track.frames on
        # top of this instead of overwriting the event's total with just the current track's count.
        self._base: dict[int, int] = {}
        self._plates: dict[int, str] = {}  # event id -> its plate, for guarded updates
        self._job_visits: dict[str, int] = {}  # video: plate -> its event in this job (one per vehicle)
        # Track times -> stored (wall-clock) times. A Watcher on its own clock (monotonic, so a
        # wall clock set back cannot freeze its tracks) sets this to its wall().
        self.wall = lambda t: t

    def _t(self, now: float) -> float:
        return self.time_base + now if self.time_base is not None else self.wall(now)

    def _restart(self, track, now) -> None:
        restart = getattr(track, "restart", None)
        if restart is not None:
            restart(now)
        else:
            track.event_id = None

    def _check(self, ev: dict, result) -> None:
        self.alerts.check(ev, result.read.chars, [c["plate"] for c in result.candidates])

    def confirm(self, track, result, frame, now) -> int | None:
        when = self._t(now)
        first = min(self._t(track.first_seen), when)
        gap = float(self.settings().get("revisit_gap_s", 600))
        if self.source == "video":
            # one event per vehicle per job: a car hidden for a while (passing traffic, the camera
            # covered) or a clip sampled sparsely comes back as the same visit
            eid = self._job_visits.get(result.key)
            prev = self.store.get_event(eid) if eid is not None else None
            if eid is not None and prev is None:  # its event was deleted: start over
                self._job_visits.pop(result.key, None)
                self._restart(track, now)
                return None
        else:
            prev = self.store.recent_visit(result.key, self.source, self.camera_id, since=when - gap)
        if prev is not None:
            if self.store.update_visit(prev["id"], prev["plate"], self.source, self.camera_id,
                                       last_seen=max(when, prev["last_seen"]), frames=prev["frames"] + track.frames):
                ev = self.store.get_event(prev["id"])
                if ev is not None:
                    self._base[track.id] = prev["frames"]
                    self._plates[prev["id"]] = prev["plate"]
                    self.updated.append(prev["id"])
                    self.alerts.event(ev, "update")
                    # a watchlist rule added since the first sighting fires now (once per rule)
                    self._check(ev, result)
                    return prev["id"]
            # deleted in the meantime (perhaps this very plate, on request): nothing read
            # before the deletion may make a new event; the track starts over
            self._restart(track, now)
            return None
        video_ts = track.first_seen if self.time_base is not None else None
        [eid] = self.recognizer.save(self.store, [result], frame, self.source, when=first,
                                     camera_id=self.camera_id, job_id=self.job_id, video_ts=video_ts)
        self._base[track.id] = 0
        self._plates[eid] = result.key
        if self.source == "video":
            self._job_visits[result.key] = eid
        self.store.update_visit(eid, result.key, self.source, self.camera_id, last_seen=when, frames=track.frames,
                                direction=track.direction(frame.shape[1]))
        ev = self.store.get_event(eid)
        if ev is None:  # deleted before it could be announced: start over
            self._plates.pop(eid, None)
            self._restart(track, now)
            return None
        self.created.append(eid)
        self.alerts.event(ev, "new")
        self._check(ev, result)
        return eid

    def _extend(self, track, now) -> bool:
        """Write the track's latest sighting into its event; False (and the track starts over)
        when the event is gone."""
        eid = track.event_id
        plate = self._plates.get(eid) or (track.result.key if track.result is not None else None)
        base = self._base.get(track.id, 0)
        fields = dict(last_seen=self._t(track.last_seen), frames=base + track.frames)
        direction = track.direction(track.frame_w or 1)
        if direction is not None:  # a track that can't tell (yet) keeps what the visit has
            fields["direction"] = direction
        ok = plate is not None and self.store.update_visit(eid, plate, self.source, self.camera_id, **fields)
        if not ok:
            self._plates.pop(eid, None)
            self._restart(track, now)
        return ok

    def update(self, track, now) -> None:
        # last_seen is when the plate was last actually seen, not when this callback fired
        # (on_leave fires forget_after seconds later, and stop() fires on wall-clock time).
        if track.event_id is None:
            return
        self._extend(track, now)

    def leave(self, track, now) -> None:
        if track.event_id is None:
            return
        eid = track.event_id
        ok = self._extend(track, now)
        self._base.pop(track.id, None)
        if ok:
            ev = self.store.get_event(eid)
            if ev:
                self.alerts.event(ev, "update")


# Sources with a probe thread currently in flight. A worker that never returns (a build of
# OpenCV that ignores the timeout properties below) still holds its capture and its slot here
# until it does, so a second probe of the same source fails fast instead of piling up its own
# hung thread and capture on top.
_probing: set[str] = set()
_probing_lock = threading.Lock()


def _probe_capture(source, timeout: float):
    src = int(source) if str(source).isdigit() else source
    if isinstance(src, str):
        try:  # ask OpenCV itself to give up on a hanging open/read, when this build supports it
            return cv2.VideoCapture(src, cv2.CAP_ANY, [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(timeout * 1000),
                cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(timeout * 1000),
            ])
        except TypeError:
            pass
    return cv2.VideoCapture(src)


def probe_source(source: str, timeout: float = 5.0) -> dict:
    key = str(source)
    with _probing_lock:
        if key in _probing:
            return {"ok": False, "width": 0, "height": 0,
                    "error": "still testing the previous attempt; try again in a few seconds"}
        _probing.add(key)
    out = {"ok": False, "width": 0, "height": 0, "error": "timed out"}

    def run():
        try:
            if problem := connect_problem(source):  # the same host check as every camera open
                out["error"] = problem
                return
            cap = _probe_capture(source, timeout)
            try:
                if not cap.isOpened():
                    out["error"] = open_problem(source, timeout=min(2.0, timeout / 2), checked=True)
                    return
                ok, frame = cap.read()
                if not ok or frame is None:
                    out["error"] = "opened, but no frame arrived"
                    return
                out.update(ok=True, width=int(frame.shape[1]), height=int(frame.shape[0]), error=None)
            finally:
                cap.release()
        finally:
            with _probing_lock:
                _probing.discard(key)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return out


class CameraManager:
    def __init__(self, store, make_recognizer, alerts, settings) -> None:
        self.store, self.make_recognizer, self.alerts, self.settings = store, make_recognizer, alerts, settings
        self._watchers: dict[int, Watcher] = {}
        # The last picture of each camera whose watcher stopped, so a turned-off camera still
        # shows where it points. Replaced by the next watcher's frames; dropped on delete.
        self._stills: dict[int, bytes] = {}
        # One re-entrant lock serializes every lifecycle transition (start/stop/restart/update/
        # remove/start_all/shutdown) *and* guards `_watchers`, so a stop-old -> build -> insert ->
        # start sequence for one camera can never interleave with another such sequence for the
        # same camera_id and orphan a running Watcher that nothing in `_watchers` points to.
        self._lock = threading.RLock()
        # Superseded watchers finishing in the background (a restart must not hold _lock while
        # the old one stops, which can take seconds while its model builds).
        self._stopping: list[threading.Thread] = []

    def _build(self, cam: dict) -> Watcher:
        cfg = cam.get("config") or {}
        rec = self.make_recognizer()
        vr = VisitRecorder(self.store, rec, self.alerts, self.settings, "camera", cam["id"])
        w = Watcher(cam["source"], rec, name=cam["name"], loop=cam["loop"],
                    max_fps=float(cfg.get("max_fps", 8.0)), zone=cfg.get("zone"),
                    min_plate_px=int(cfg.get("min_plate_px", 0)),
                    on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave)
        vr.wall = getattr(w, "wall", vr.wall)  # the watcher's frames run on the monotonic clock
        return w

    def blocked(self) -> bool:
        """True when the jurisdiction bans private plate readers and no override is set: no
        camera watcher starts (photo scans still work)."""
        return is_blocked(self.settings() if callable(self.settings) else self.settings)

    def start(self, camera_id: int) -> None:
        with self._lock:
            cam = self.store.get_camera(camera_id)
            if cam is None:
                return
            if self.blocked():
                self._stop_locked(camera_id)
                log.warning("camera %s not started: private plate readers are not allowed in the chosen "
                            "jurisdiction", cam["name"])
                return
            self._stop_locked(camera_id, wait=False)
            w = self._build(cam)
            self._watchers[camera_id] = w
            w.start()

    def _stop_locked(self, camera_id: int, wait: bool = True) -> None:
        w = self._watchers.pop(camera_id, None)
        if w is None:
            return
        self._keep_still(camera_id, w)  # now, so stills don't blink out during a slow stop()
        if wait:
            w.stop()
            self._keep_still(camera_id, w)
            return
        # replaced by a new watcher: the old one stops (and flushes its visits) in the background
        t = threading.Thread(target=self._finish_stop, args=(camera_id, w), name="platescan-camera-stop", daemon=True)
        self._stopping = [x for x in self._stopping if x.is_alive()] + [t]
        t.start()

    def _finish_stop(self, camera_id: int, w: Watcher) -> None:
        try:
            w.stop()
        except Exception:
            log.exception("stopping a replaced camera watcher failed")
        with self._lock:
            if camera_id not in self._watchers:
                self._keep_still(camera_id, w)

    def join_stopping(self, timeout: float = 6.0) -> None:
        """Wait for replaced watchers still stopping in the background."""
        end = time.monotonic() + timeout
        for t in list(self._stopping):
            t.join(max(0.0, end - time.monotonic()))

    def _keep_still(self, camera_id: int, w: Watcher) -> None:
        jpg = w.jpeg()
        if jpg is not None:
            self._stills[camera_id] = jpg

    def forget_stills(self) -> None:
        """Drop every stopped camera's kept picture (delete-all-data). Running cameras keep
        showing what they see now."""
        self._stills.clear()

    def still(self, camera_id: int) -> bytes | None:
        """The camera's current picture: the running watcher's latest frame, else the last one
        a stopped watcher published (a restart shows it until the new watcher's first frame)."""
        w = self._watchers.get(camera_id)
        jpg = w.jpeg() if w is not None else None
        return jpg if jpg is not None else self._stills.get(camera_id)

    def stop(self, camera_id: int) -> None:
        with self._lock:
            self._stop_locked(camera_id)

    def restart(self, camera_id: int) -> None:
        with self._lock:
            self.start(camera_id)

    def start_all(self) -> None:
        with self._lock:
            for cam in self.store.list_cameras():
                if cam["enabled"]:
                    try:
                        self.start(cam["id"])
                    except Exception as e:  # its message may hold the source: logged masked
                        log.error("camera %s failed to start: %s", cam["name"], mask_text(repr(e), cam["source"]))

    def stop_all(self) -> None:
        """Stop every watcher (cameras stay enabled, to start again with start_all)."""
        with self._lock:
            for camera_id in list(self._watchers):
                self._stop_locked(camera_id)

    def shutdown(self) -> None:
        with self._lock:
            for camera_id, w in self._watchers.items():
                self._keep_still(camera_id, w)
            watchers = list(self._watchers.values())
            self._watchers.clear()
        # Signal every watcher to stop and join them concurrently, so the total wait is bounded by
        # Watcher.stop()'s own ~5 s join once, not 5 s per camera.
        stoppers = [threading.Thread(target=w.stop, daemon=True) for w in watchers]
        for t in stoppers:
            t.start()
        for t in stoppers:
            t.join(6.0)
        self.join_stopping()

    def add(self, name: str, source: str, loop: bool = False, enabled: bool = True, config=None) -> dict:
        cid = self.store.add_camera(name, source, loop=loop, enabled=enabled, config=config)
        if enabled:
            self.start(cid)
        return self.store.get_camera(cid)

    def update(self, camera_id: int, **fields) -> dict | None:
        with self._lock:
            before = self.store.get_camera(camera_id)
            self.store.update_camera(camera_id, **fields)
            cam = self.store.get_camera(camera_id)
            if cam is None:
                return None
            if cam["enabled"]:
                self.restart(camera_id)
            else:
                self.stop(camera_id)
            if before is not None and before["source"] != cam["source"]:
                self._stills.pop(camera_id, None)  # a picture of the old source would mislead
            return cam

    def remove(self, camera_id: int) -> bool:
        with self._lock:
            self.stop(camera_id)
            self._stills.pop(camera_id, None)
            return self.store.delete_camera(camera_id)

    def watcher(self, camera_id: int) -> Watcher | None:
        # Lock-free on purpose: update/remove hold _lock across Watcher.stop() (seconds), and
        # readers (stills, MJPEG, states) must not wait on that. A dict read is atomic under the GIL.
        return self._watchers.get(camera_id)

    def states(self) -> list[dict]:
        """Each camera with its watcher's state. `has_still`: frame.jpg has a picture (the
        running watcher's, or a stopped camera's kept one), so a view never asks for a 404.
        `now`: the server's clock, for counting a plate's time in view on another device."""
        out = []
        now = time.time()
        for cam in self.store.list_cameras():
            w = self.watcher(cam["id"])
            st = w.state() if w else {"running": False, "connected": False, "frames": 0, "skipped": 0, "fps": 0.0,
                                      "frame_ms": 0.0, "error": None, "width": 0, "height": 0, "in_view": []}
            out.append({**cam, **st, "name": cam["name"], "source": cam["source"],
                        "has_still": self.still(cam["id"]) is not None, "now": now})
        return out


class LiveSessions:
    """Browser webcam frames, one tracker per tab, same confirmation rules as a camera."""

    def __init__(self, make_recognizer, store, alerts, settings, ttl: float = 60.0) -> None:
        self.make_recognizer, self.store, self.alerts, self.settings, self.ttl = make_recognizer, store, alerts, settings, ttl
        self._sessions: dict[str, tuple[Watcher, VisitRecorder, list[float], threading.Lock]] = {}
        self._lock = threading.Lock()
        self._rec = None

    def _get(self, sid: str, now: float):
        with self._lock:
            s = self._sessions.get(sid)
            if s is None:
                if self._rec is None:
                    self._rec = self.make_recognizer()
                vr = VisitRecorder(self.store, self._rec, self.alerts, self.settings, "live", None)
                w = Watcher(f"live-{sid}", self._rec, gate=False, min_frames=3, forget_after=2.0,
                            publish=False, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave)
                vr.wall = w.wall
                s = (w, vr, [now], threading.Lock())
                self._sessions[sid] = s
            s[2][0] = now
            return s

    def frame(self, session_id: str, image, now: float | None = None) -> dict:
        # without a caller's time the tracker runs on the monotonic clock (see Watcher.wall)
        w, vr, _, lock = self._get(session_id, time.time() if now is None else now)
        with lock:  # process_frame is single-caller; a tab can have two requests in flight
            before, before_updated = len(vr.created), len(vr.updated)
            t0 = time.perf_counter()
            w.process_frame(image, now=now)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            created, merged = vr.created[before:], list(dict.fromkeys(vr.updated[before_updated:]))
        new = [self.store.get_event(i) for i in created]
        updated = [self.store.get_event(i) for i in merged]
        return {"in_view": w.state()["in_view"], "new_events": [e for e in new if e],
                "updated_events": [e for e in updated if e], "ms": ms}

    def expire(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            dead = [k for k, (_, _, seen, _) in self._sessions.items() if now - seen[0] > self.ttl]
            removed = [self._sessions.pop(k) for k in dead]
        for w, _vr, _seen, _lock in removed:
            w.stop()  # flush on_leave (last_seen = the session's own last frame time) for any confirmed track
        return len(dead)
