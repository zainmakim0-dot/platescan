"""Continuous plate watcher for a fixed camera, a dashcam, a video file, or browser frames.

Per frame: a cheap motion check first. When nothing moved and every plate in view is settled
(confirmed, or given its settle passes without confirming, and read since the last motion),
OCR is skipped and the parked cars just stay "in view", re-verified every reverify_s; a car
missed by max_misses re-verifies in a row is let go. Otherwise plates are read, matched to
tracks, voted across frames, and confirmed once enough frames agree. Confirmation, periodic
updates and departures are reported through callbacks, so this class knows nothing about the
database or the UI.
"""
from __future__ import annotations

import itertools
import logging
import math
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median

import cv2
import numpy as np

from . import formats
from .engine import PlateRead, _iou, _overlap_of_smaller, vote_text
from .normalize import clean_plate
from .camhosts import connect_problem
from .redact import mask_source, mask_text
from .registry import _edit_distance

log = logging.getLogger("platescan")
_ids = itertools.count(1)

DIRECTION_WINDOW_S = 30.0  # direction is judged on this much recent history
PARKED_AFTER_S = 30.0      # in view this long without moving: parked
HISTORY_MAX = 240          # 30 s of reads at 8 fps
_ENDS = 16                 # max samples per end (and per chunk) in the medians direction compares
STILL_SIZE = 1.25          # an old track is still while its plate's linear size stays within this factor
SETTLE_EXTRA = 6           # more settle passes for a plate one agreeing read short of min_frames
CARRY_S = 30.0             # an expired unconfirmed track's reads pass to a new track at its box this long
LEAVING_SURE = 0.9         # a plate leaving unconfirmed still counts on one read this sure of a listed plate
_CARRY_MAX = 32            # cap on remembered expired tracks
MIN_PLATE_LEN = 4          # a read shorter than this is never a visit (a lone "E" is not a plate)
EDGE_FRAC = 0.01           # a box this close to the frame's side is cut off by it
_URL_OPEN_TIMEOUT_MS = 5000  # _open: cap how long a bad RTSP/HTTP reconnect can hang, when OpenCV honors it

WEB_PAGE = ("That address is a web page, not a video stream. Use the camera's stream address instead: "
            "it often ends in /video or .mjpg, or starts with rtsp://.")


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the 3xx code: open_problem reports it


_NO_REDIRECTS = urllib.request.build_opener(_RefuseRedirects)
REDIRECTED = "the camera redirected elsewhere"
# Limit: OpenCV's FFmpeg backend opens http(s) streams itself and follows redirects; OpenCV
# offers no way to turn that off. connect_problem checks the host before every open.


def open_problem(source: str, timeout: float = 2.0, checked: bool = False) -> str:
    """Why a camera source didn't open, in words: an http(s) address that answers with a web
    page gets WEB_PAGE (people paste the page they watch the camera on), anything else the plain
    'cannot open'. Only the response headers are read. The host is checked first
    (camhosts.connect_problem) unless the caller just did (`checked`)."""
    if not checked and (problem := connect_problem(source)):
        return problem
    if isinstance(source, str) and source.lower().startswith(("http://", "https://")):
        try:
            req = urllib.request.Request(source, headers={"Accept": "*/*", "User-Agent": "platescan"})
            with _NO_REDIRECTS.open(req, timeout=timeout) as r:
                if 300 <= r.status < 400:
                    # never followed: the checked host could send us anywhere (a metadata service)
                    return REDIRECTED
                if "text/html" in r.headers.get("Content-Type", "").lower():
                    return WEB_PAGE
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                return REDIRECTED
        except Exception:  # unreachable, refused, bad certificate...: the plain message says enough
            pass
    return f"cannot open {mask_source(source)!r}"


LABEL_PAD = 3                  # px of dark background around a server-drawn label's text
LABEL_BG = (24, 24, 24)


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _place_labels(boxes, sizes, bounds: tuple[int, int] | None = None,
                  first=None) -> list[tuple[int, int, int, int] | None]:
    """Where each box's label goes, as (x1, y1, x2, y2), in input order: just above the box;
    below it when that would overlap a label already placed (or leave the picture, with
    `bounds` = (width, height)); None, text skipped, when below would too. `sizes` are the
    labels' (width, height) with their background. Labels whose `first` flag is true (confirmed
    plates) are placed before the rest, so on a crowded row they keep their text."""
    order = sorted(range(len(boxes)), key=lambda i: not first[i]) if first is not None else range(len(boxes))
    placed, out = [], [None] * len(boxes)
    for i in order:
        (x1, y1, x2, y2), (tw, th) = boxes[i], sizes[i]
        x = max(0, min(int(x1), bounds[0] - tw)) if bounds else int(x1)
        for rect in ((x, int(y1) - th, x + tw, int(y1)), (x, int(y2), x + tw, int(y2) + th)):
            if bounds and (rect[1] < 0 or rect[3] > bounds[1]):
                continue
            if not any(_overlaps(rect, p) for p in placed):
                placed.append(rect)
                out[i] = rect
                break
    return out


def _same_spot(a, b) -> bool:
    return _iou(a, b) > 0.3 or _overlap_of_smaller(a, b) > 0.6


def _medians(samples) -> tuple[float, float, float]:
    return (median(e[1] for e in samples), median(e[2] for e in samples), median(e[3] for e in samples))


class MotionGate:
    """Fraction of a small blurred grayscale frame that differs from a running background.

    threshold 0.01 (1% of the 160 px frame): a car close enough to read covers well over that
    as it moves. 0.004 and 0.006 also woke on the demo lot's flicker and missed the CPU target
    (docs/superpowers/plans/cpu-and-video-results.md)."""

    def __init__(self, threshold: float = 0.01, size: int = 160, alpha: float = 0.05) -> None:
        self.threshold, self.size, self.alpha = threshold, size, alpha
        self._bg: np.ndarray | None = None

    def moved(self, frame: np.ndarray) -> bool:
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (self.size, max(1, int(h * self.size / w))), interpolation=cv2.INTER_AREA)
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0).astype(np.float32)
        if self._bg is None or self._bg.shape != gray.shape:
            self._bg = gray
            return True
        frac = float((cv2.absdiff(gray, self._bg) > 25).mean())
        cv2.accumulateWeighted(gray, self._bg, self.alpha)
        return frac > self.threshold


@dataclass
class Track:
    id: int
    box: tuple[int, int, int, int]
    first_seen: float
    last_seen: float
    reads: list[PlateRead] = field(default_factory=list)
    frames: int = 0
    history: list[tuple[float, float, float, float]] = field(default_factory=list)  # t, cx, cy, area
    best: PlateRead | None = None
    best_frame: np.ndarray | None = None
    result: object = None            # PlateResult once confirmed
    event_id: int | None = None
    last_sync: float = 0.0
    frame_w: int = 0                 # width of the frames this track lives in (for direction)
    misses: int = 0                  # consecutive re-verify reads that did not see this plate
    attempts: int = 0                # read passes run while this track was in view, seen or not
    carried: int = 0                 # how many of the oldest reads came from an expired track (_carry)
    carried_text: str = ""           # those reads' voted text

    @property
    def confirmed(self) -> bool:
        return self.result is not None

    def restart(self, now: float) -> None:
        """Forget everything seen so far, as if the plate had just come into view: its event
        was deleted, and nothing from before the deletion (reads, photo, frames, dwell,
        direction) may go into a new one. It confirms again from fresh reads."""
        self.result, self.event_id = None, None
        self.reads, self.carried, self.carried_text = [], 0, ""
        self.best, self.best_frame = None, None
        self.history, self.frames = [], 0
        self.first_seen = self.last_seen = now
        self.attempts = self.misses = 0

    def vote(self) -> PlateRead:
        if not self.reads:  # just restarted: nothing read since
            return PlateRead("", 0.0, self.box)
        return vote_text(self.reads[-25:])

    def agreement(self) -> tuple[str, int]:
        recent = [x.text for x in self.reads[-12:]]
        if not recent:
            return "", 0
        return Counter(recent).most_common(1)[0]

    def observe(self, now: float, box) -> None:
        """Add a sighting to the direction history, keeping only the recent window."""
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        self.history.append((now, cx, cy, float((box[2] - box[0]) * (box[3] - box[1]))))
        cut = now - DIRECTION_WINDOW_S
        drop = next((i for i, e in enumerate(self.history) if e[0] >= cut), len(self.history))
        drop = max(drop, len(self.history) - HISTORY_MAX)
        if drop > 0:
            del self.history[:drop]

    def _still(self, k: int) -> bool:
        """Medians of consecutive chunks of the window all agree: no drift, no size change."""
        h = self.history
        chunks = [_medians(h[i:i + k]) for i in range(len(h) - k, -1, -k)]
        xs, ys, areas = zip(*chunks)
        pw = max(1, self.box[2] - self.box[0])
        return (max(xs) - min(xs) < 0.5 * pw and max(ys) - min(ys) < 0.5 * pw
                and max(areas) <= STILL_SIZE ** 2 * max(1.0, min(areas)))

    def direction(self, frame_w: int) -> str | None:
        """Direction over the last DIRECTION_WINDOW_S of sightings. Compares medians of the first
        and last third of the window (2 to _ENDS samples each), so jittery boxes can't flip a
        parked car to approaching.

        A track in view PARKED_AFTER_S or longer is "parked" unless its plate clearly moved, and
        its size is judged linearly (the square root of the area ratio): on a still scene its
        window is mostly sparse re-verify reads, one per reverify_s, and a small plate's box
        jitters a few px per edge, which on a 36x20 px plate is +-30% of its area."""
        h = self.history
        old = self.last_seen - self.first_seen >= PARKED_AFTER_S
        if len(h) < 3:  # e.g. a long-parked plate that its re-verify reads mostly miss
            return "parked" if old else None
        k = max(2, min(_ENDS, len(h) // 3))
        if old and self._still(k):
            return "parked"
        x0, _, a0 = _medians(h[:k])
        x1, _, a1 = _medians(h[-k:])
        ratio = a1 / max(1.0, a0)
        if old:
            ratio = math.sqrt(ratio)
        dx = (x1 - x0) / max(1, frame_w)
        # a plate sliding out of (or in at) the frame's side shrinks because the edge cuts it,
        # not because it drives away: its size says nothing. Sideways when it moved toward the
        # edge it touches; otherwise unknown.
        edge = EDGE_FRAC * frame_w + 2
        if self.box[2] >= frame_w - edge or self.box[0] <= edge:
            toward_right = self.box[2] >= frame_w - edge
            if (dx > 0.005 and toward_right) or (dx < -0.005 and not toward_right):
                return "left-to-right" if toward_right else "right-to-left"
            if abs(dx) >= 0.08:
                return "left-to-right" if dx > 0 else "right-to-left"
            return "parked" if old else None
        if ratio >= 1.35:
            return "approaching"
        if ratio <= 0.75:
            return "leaving"
        if dx >= 0.08:
            return "left-to-right"
        if dx <= -0.08:
            return "right-to-left"
        return "parked" if old else None


class Watcher:
    def __init__(self, source, recognizer, *, name: str = "camera", loop: bool = False, max_fps: float = 8.0,
                 min_frames: int = 3, min_conf: float = 0.6, forget_after: float = 3.0, upscale_below: int = 900,
                 zone=None, min_plate_px: int = 0, reverify_s: float = 5.0, motion_threshold: float = 0.01,
                 gate: bool = True, on_confirm=None, on_update=None, on_leave=None, sync_every: float = 2.0,
                 settle_reads: int = 12, max_misses: int = 2, publish: bool = True) -> None:
        self.source, self.recognizer, self.name, self.loop = source, recognizer, name, loop
        self.settle_reads, self.max_misses, self.publish = settle_reads, max_misses, publish
        self.max_fps, self.min_frames, self.min_conf = max_fps, min_frames, min_conf
        self.forget_after, self.upscale_below = forget_after, upscale_below
        self.zone, self.min_plate_px, self.reverify_s = zone, min_plate_px, reverify_s
        self.gate = MotionGate(motion_threshold) if gate else None
        self.on_confirm, self.on_update, self.on_leave, self.sync_every = on_confirm, on_update, on_leave, sync_every
        self._tracks: list[Track] = []
        self._carried: list[tuple[float, tuple[int, int, int, int], list[PlateRead]]] = []  # expired, box, reads
        self._lock = threading.RLock()
        self._frame_cv = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0
        self._jpeg: bytes | None = None
        self._last_full = -1e9
        self._last_motion = -1e9
        self._last_encode = -1e9
        self._times: deque[float] = deque(maxlen=40)
        self.frames_seen = self.frames_skipped = self.reads_run = 0
        self.frame_ms = 0.0
        self.error: str | None = None
        self.connected = False
        self.size = (0, 0)
        # Frames without a caller's time run on the monotonic clock, so a wall clock set back
        # (NTP after wake) cannot freeze tracks; wall() turns those times into stored ones.
        self._own_clock = False

    # -- lifecycle ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> "Watcher":
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"platescan-{self.name}", daemon=True)
        self._thread.start()
        return self

    def wall(self, t: float) -> float:
        """A track time as wall-clock time: the same, unless the frames ran on the monotonic clock."""
        return time.time() - (time.monotonic() - t) if self._own_clock else t

    def _clock(self) -> float:
        return time.monotonic() if self._own_clock else time.time()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        with self._lock:
            now = self._times[-1] if self._times else self._clock()  # the frames' clock (video time for jobs)
            confirmed = [t.box for t in self._tracks if t.confirmed]
            for t in self._tracks:
                # a plate seen too briefly to confirm yet still counts on good evidence, as when
                # it leaves the view (a camera edit restarts the watcher)
                if not t.confirmed and t.reads and not any(_same_spot(t.box, b) for b in confirmed):
                    self._confirm_leaving(t, now)
                self._leave(t, now)
            self._tracks, self._carried = [], []
        self.connected = False

    def _open(self):
        src = self.source
        if isinstance(src, str) and src.isdigit():
            src = int(src)
        if isinstance(src, str) and not self._is_file():
            try:  # a URL (rtsp/http/...) source: don't let a bad reconnect hang forever
                cap = cv2.VideoCapture(src, cv2.CAP_ANY, [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, _URL_OPEN_TIMEOUT_MS,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC, _URL_OPEN_TIMEOUT_MS,
                ])
            except TypeError:  # this OpenCV build's VideoCapture doesn't take timeout params
                cap = cv2.VideoCapture(src)
        else:
            cap = cv2.VideoCapture(src)
        return cap if cap.isOpened() else None

    def _is_file(self) -> bool:
        return isinstance(self.source, str) and Path(self.source).exists()

    def _retry(self, problem: str, backoff: float) -> float:
        sep = " Retrying" if problem.endswith(".") else "; retrying"  # a sentence stays a sentence
        self.error = f"{problem}{sep} in {backoff:.0f}s"
        self._stop.wait(backoff)
        return min(30.0, backoff * 2)

    def _run(self) -> None:
        # backoff doubles (1 -> 30 s) over consecutive failures and resets only after a good frame;
        # `got` says whether this open (or rewind) has produced a frame yet. `bad` counts frames in
        # a row that failed to process; they back off the same way (bad_wait).
        cap, backoff, got, failing = None, 1.0, False, False
        bad, bad_wait = 0, 1.0
        while not self._stop.is_set():
            if cap is None:
                # the host check runs before every open, not only when the camera was saved:
                # a name may resolve somewhere else now (camhosts.connect_problem)
                problem = connect_problem(self.source)
                cap, got = (None if problem else self._open()), False
                self.connected = cap is not None
                if cap is None:
                    problem = problem or open_problem(self.source, checked=True)
                    backoff, failing = self._retry(problem, backoff), True
                    continue
            ok, frame = cap.read()
            if not ok or frame is None:
                if got and self._is_file():  # a normal end of file
                    if not self.loop:
                        break
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    got = False
                    continue
                # nothing readable: a dropped stream, a device that opens but yields no frames, or a
                # file that won't decode (even after a rewind); back off rather than spin
                cap.release()
                cap, self.connected = None, False
                if self._is_file() and not self.loop:
                    self.error = f"no frames from {mask_source(self.source)!r}"
                    break
                backoff, failing = self._retry(f"no frames from {mask_source(self.source)!r}", backoff), True
                continue
            got, backoff = True, 1.0
            if failing:
                self.error, failing = None, False
            t0 = time.perf_counter()
            try:
                self.process_frame(frame)
            except Exception as e:  # one bad frame must not stop the camera
                bad += 1
                if bad == 1:
                    log.exception("frame failed on %s", self.name)
                else:  # the traceback once, then a line with the count
                    log.warning("frame failed on %s (%d in a row): %s", self.name, bad, mask_text(str(e), self.source))
                self.error = f"frame failed: {mask_text(str(e), self.source)}; retrying in {bad_wait:.0f}s"
                self._stop.wait(bad_wait)
                bad_wait = min(30.0, bad_wait * 2)
                continue
            if bad:
                log.info("frames on %s work again after %d failed", self.name, bad)
                bad, bad_wait, self.error = 0, 1.0, None
            spent = time.perf_counter() - t0
            self._stop.wait(max(0.0, 1.0 / self.max_fps - spent))
        if cap is not None:
            cap.release()
        self.connected = False

    # -- per frame -----------------------------------------------------------------
    def _in_zone(self, box, w: int, h: int) -> bool:
        if (box[2] - box[0]) < self.min_plate_px:
            return False
        if not self.zone:
            return True
        cx, cy = (box[0] + box[2]) / 2 / w, (box[1] + box[3]) / 2 / h
        x1, y1, x2, y2 = self.zone
        return x1 <= cx <= x2 and y1 <= cy <= y2

    def process_frame(self, frame: np.ndarray, now: float | None = None) -> list[PlateRead]:
        if now is None:
            self._own_clock = True
            now = time.monotonic()
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        self.size = (w, h)
        self.frames_seen += 1
        self._times.append(now)
        moved = self.gate.moved(frame) if self.gate is not None else True
        if moved:
            self._last_motion = now
        with self._lock:
            all_confirmed = all(t.confirmed for t in self._tracks)
            settled = all(self._settled(t) for t in self._tracks)
        if not moved and settled and now - self._last_full < self.reverify_s:
            self.frames_skipped += 1
            with self._lock:
                for t in self._tracks:
                    if t.misses < self.max_misses:  # stillness vouches for it until re-reads keep missing
                        t.last_seen = now
                self._expire(now)
                self._sync(now)
                self._publish(frame, now, force=False)
            self.frame_ms = (time.perf_counter() - t0) * 1000
            return []
        reverify = not moved and settled  # read only because reverify_s ran out
        self._last_full = now
        img, scale = frame, 1.0
        if max(h, w) < self.upscale_below:
            scale = 2.0
            img = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        robust = not (self._tracks and all_confirmed)
        self.reads_run += 1
        reads = self.recognizer.reader.read(img, robust=robust, video=True) if robust else self.recognizer.reader.read(img)
        if scale != 1.0:
            reads = [replace(x, box=tuple(int(v / scale) for v in x.box)) for x in reads]
        reads = [x for x in reads if self._in_zone(x.box, w, h)]
        with self._lock:
            self._update_tracks(reads, frame, now, reverify)
            self._publish(frame, now, force=True)
        self.frame_ms = (time.perf_counter() - t0) * 1000
        return reads

    def _settled(self, t: Track) -> bool:
        # A track not read since the last motion may have left while the scene was moving, so
        # stillness can't vouch for it until it is read again. A plate that has had its settle
        # passes without confirming (not on the list, poor angle) re-reads at the reverify pace.
        # Read passes, not sightings: a plate the detector finds only now and then would
        # otherwise hold a still scene at the full frame rate for a long time. A plate one
        # agreeing read short of min_frames is close to confirming, so it gets SETTLE_EXTRA more.
        if t.last_seen < self._last_motion:
            return False
        if t.confirmed or t.attempts >= self.settle_reads + SETTLE_EXTRA:
            return True
        return t.attempts >= self.settle_reads and t.agreement()[1] != self.min_frames - 1

    @staticmethod
    def _same_plate(t: Track, text: str) -> bool:
        return min(_edit_distance(text, t.result.key), _edit_distance(text, t.agreement()[0])) <= 1

    def _match(self, r: PlateRead) -> tuple[Track | None, bool]:
        """(track, garbled): the track this read belongs to, or None for a new plate; garbled
        means the read is dropped as a misread of that (confirmed) track."""
        text, contradicted = clean_plate(r.text), None
        for t in self._tracks:
            if _iou(r.box, t.box) > 0.3 or _overlap_of_smaller(r.box, t.box) > 0.6:
                if t.confirmed and not self._same_plate(t, text):
                    if contradicted is None:  # another plate where a confirmed one sat (gate/barrier)...
                        contradicted = t
                    continue
                return t, False
        # a fast mover can jump further than its own width between frames: same text, nearby
        for t in self._tracks:
            if t.reads and t.reads[-1].text == r.text:
                bw = max(1, t.box[2] - t.box[0])
                if abs((r.box[0] + r.box[2]) / 2 - (t.box[0] + t.box[2]) / 2) < 3 * bw:
                    return t, False
        # ...or, when the read is weak, a garbled read of the confirmed plate. As a new track it
        # would hold the motion gate open with robust reads until it expired. A real newcomer
        # read only weakly still gets its own track once the old one expires.
        if contradicted is not None and r.confidence < self.min_conf:
            return contradicted, True
        return None, False

    def _expire(self, now: float) -> None:
        keep, confirmed = [], [t.box for t in self._tracks if t.confirmed]
        for t in self._tracks:
            if now - t.last_seen <= self.forget_after:
                keep.append(t)
            else:
                # not a track in a confirmed plate's box: most likely a misread of that plate
                if not t.confirmed and t.reads and not any(_same_spot(t.box, b) for b in confirmed):
                    if not self._confirm_leaving(t, now):
                        self._carried.append((now, t.box, t.reads))
                self._leave(t, now)
        self._tracks = keep
        if self._carried:
            self._carried = [c for c in self._carried if now - c[0] <= CARRY_S][-_CARRY_MAX:]

    def _carry(self, r: PlateRead) -> list[PlateRead]:
        """Reads of a recently expired unconfirmed track at this read's box, if the texts are
        compatible (within one edit). A plate the detector finds only now and then expires
        between sightings; its agreement then continues instead of starting over.

        Not in a confirmed plate's box: a read there that contradicts it (see _match) is
        usually a misread of it, e.g. the demo lot's MXR113 over MXHR133, and must not build
        up agreement across expiries. One edit apart may also be another car (a fleet at a
        depot gate): the new track then only confirms text its own reads state (_maybe_confirm)
        and drops the carried reads once its own agree on something else (_add_read)."""
        if any(t.confirmed and _same_spot(r.box, t.box) for t in self._tracks):
            return []
        text = clean_plate(r.text)
        for i in range(len(self._carried) - 1, -1, -1):
            _, box, reads = self._carried[i]
            if not _same_spot(r.box, box):
                continue
            common = Counter(x.text for x in reads[-12:]).most_common(1)[0][0]
            if min(_edit_distance(text, clean_plate(v)) for v in (common, vote_text(reads[-25:]).text)) <= 1:
                del self._carried[i]
                return list(reads)
        return []

    def _update_tracks(self, reads: list[PlateRead], frame: np.ndarray, now: float, reverify: bool = False) -> None:
        self._expire(now)
        seen = set()
        for r in reads:
            t, garbled = self._match(r)
            if garbled:
                # something plate-like is still in the confirmed plate's box: on a re-verify that
                # is not a miss. last_seen is left alone, so a real newcomer read only weakly
                # still gets its own track once the old one expires.
                seen.add(t.id)
                t.misses = 0
                continue
            if t is None:
                t = Track(next(_ids), r.box, now, now, reads=self._carry(r))
                if t.reads:
                    t.carried, t.carried_text = len(t.reads), clean_plate(vote_text(t.reads[-25:]).text)
                if reverify:
                    # nothing has moved since the last full read, so this plate was there and
                    # merely missed: min_frames passes to confirm, not the full settle_reads
                    t.attempts = max(0, self.settle_reads - self.min_frames)
                self._tracks.append(t)
            seen.add(t.id)
            self._add_read(t, r)
            t.box, t.last_seen, t.misses = r.box, now, 0
            t.frame_w = frame.shape[1]
            t.frames += 1
            t.observe(now, r.box)
            if not t.confirmed and (t.best is None or r.confidence > t.best.confidence):
                t.best, t.best_frame = r, frame.copy()
            self._maybe_confirm(t, frame, now)
        for t in self._tracks:
            t.attempts += 1
            if reverify and t.id not in seen:
                t.misses += 1
        self._sync(now)

    @staticmethod
    def _add_read(t: Track, r: PlateRead) -> None:
        over = max(0, len(t.reads) + 1 - 40)
        t.reads = (t.reads + [r])[over:]
        t.carried = max(0, t.carried - over)
        if t.carried and not t.confirmed:
            # its own reads agree on another plate: a different car one edit from the last one
            text, n = Counter(clean_plate(x.text) for x in t.reads[t.carried:]).most_common(1)[0]
            if n >= 2 and text != t.carried_text:
                t.reads, t.carried = t.reads[t.carried:], 0

    def _maybe_confirm(self, t: Track, frame: np.ndarray, now: float) -> None:
        if t.confirmed:
            return
        voted = t.vote()
        _, agree = t.agreement()
        if agree < self.min_frames:
            return
        if t.carried:  # carried reads may add agreement but never decide the text on their own
            v = clean_plate(voted.text)
            if not any(clean_plate(x.text) == v for x in t.reads[max(t.carried, len(t.reads) - 25):]):
                return
        quick = self.recognizer.resolve(voted)
        strong = quick.match is not None and quick.match.kind in ("exact", "corrected")
        if voted.confidence < self.min_conf and not strong:
            return
        if not self._plausible(clean_plate(voted.text), quick):
            return
        self._confirm(t, voted, t.best_frame if t.best_frame is not None else frame, now)

    def _confirm_leaving(self, t: Track, now: float) -> bool:
        """A plate that leaves before min_frames of its reads agree still counts when the
        evidence is good: two agreeing reads that are sure enough, or one very sure read of a
        plate on the list. A car that drives straight through, or a poor camera that reads it
        once or twice, was otherwise dropped without a trace. Called on expiry, only for tracks
        that aren't in a confirmed plate's box (those are misreads of that plate)."""
        if t.confirmed or not t.reads or t.best_frame is None:
            return False
        voted = t.vote()
        text = clean_plate(voted.text)
        own = t.reads[t.carried:]  # carried reads may add agreement but never decide the text
        if not any(clean_plate(x.text) == text for x in own):
            return False
        _, agree = t.agreement()
        quick = self.recognizer.resolve(voted)
        strong = quick.match is not None and quick.match.kind in ("exact", "corrected")
        if not ((agree >= 2 and voted.confidence >= self.min_conf and len(text) >= 5)
                or (strong and voted.confidence >= LEAVING_SURE)):
            return False
        if not self._plausible(text, quick):
            return False
        # one edit from a plate confirmed here right now: most likely a misread of that plate
        if any(o is not t and o.confirmed and _edit_distance(text, o.result.key) <= 1 for o in self._tracks):
            return False
        self._confirm(t, voted, t.best_frame, now)
        return True

    def _plausible(self, text: str, quick) -> bool:
        """Long enough to be a plate: MIN_PLATE_LEN, and as long as the shortest home-region
        format unless the plate list knows it (a clipped read of a listed plate)."""
        if len(text) < MIN_PLATE_LEN:
            return False
        if quick.match is not None:
            return True
        try:
            regions = self.recognizer.settings()["home_regions"]
            lengths = [len(f.pattern) for _, f in formats._formats(regions)]
        except Exception:
            lengths = []
        return not lengths or len(text) >= min(lengths)

    def _confirm(self, t: Track, voted: PlateRead, evidence: np.ndarray, now: float) -> None:
        box = t.best.box if t.best is not None else voted.box
        # Never wait on the vehicle model's first load (a 115 MB download) here, under self._lock:
        # state(), and so the camera pages, would hang on it. This plate goes without attributes.
        attrs = not self.recognizer.detector_loading()
        dets = self.recognizer.vehicle_detections(evidence) if attrs else []
        t.result = self.recognizer.resolve(replace(voted, box=box), evidence, dets, attrs=attrs)
        t.best_frame = None
        t.last_sync = now
        if self.on_confirm:
            try:
                t.event_id = self.on_confirm(t, t.result, evidence, now)
            except sqlite3.OperationalError as e:
                # the database is locked past its timeout, or the disk is full: the visit is
                # not dropped, the track stays pending and confirms again on its next read
                log.warning("could not save %s on %s yet (%s); trying again", t.result.key, self.name, e)
                t.result, t.event_id, t.best_frame = None, None, evidence
            except Exception:
                log.exception("on_confirm failed")

    def _sync(self, now: float) -> None:
        if not self.on_update:
            return
        for t in self._tracks:
            if t.confirmed and now - t.last_sync >= self.sync_every:
                t.last_sync = now
                try:
                    self.on_update(t, now)
                except Exception:
                    log.exception("on_update failed")

    def _leave(self, t: Track, now: float) -> None:
        if t.confirmed and self.on_leave:
            try:
                self.on_leave(t, now)
            except Exception:
                log.exception("on_leave failed")

    # -- output ------------------------------------------------------------------
    def _annotate(self, frame: np.ndarray) -> np.ndarray:
        out = frame.copy()
        h, w = out.shape[:2]
        if self.zone:
            x1, y1, x2, y2 = self.zone
            cv2.rectangle(out, (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h)), (200, 200, 200), 1)
        labels = []
        for t in self._tracks:
            x1, y1, x2, y2 = t.box
            color = (61, 179, 242) if t.confirmed else (166, 151, 141)
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
            fs = max(0.35, min(0.9, (y2 - y1) / 40.0))
            thick = 1 if fs < 0.6 else 2
            text = t.result.display if t.confirmed else t.vote().text
            (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, fs, thick)
            labels.append((t.box, text, color, fs, thick, base, (tw + 2 * LABEL_PAD, th + base + 2 * LABEL_PAD)))
        # labels after every box, so no box is drawn across a label; a crowded row moves labels
        # below their boxes, or leaves one out (never a confirmed plate's first), rather than
        # printing them over each other
        spots = _place_labels([lb[0] for lb in labels], [lb[6] for lb in labels], bounds=(w, h),
                              first=[t.confirmed for t in self._tracks])
        for (_, text, color, fs, thick, base, _), spot in zip(labels, spots):
            if spot is None or not text:
                continue
            lx1, ly1, lx2, ly2 = spot
            cv2.rectangle(out, (lx1, ly1), (lx2 - 1, ly2 - 1), LABEL_BG, cv2.FILLED)
            cv2.putText(out, text, (lx1 + LABEL_PAD, ly2 - LABEL_PAD - base), cv2.FONT_HERSHEY_SIMPLEX, fs, color,
                        thick, cv2.LINE_AA)
        return out

    def _publish(self, frame: np.ndarray, now: float, force: bool) -> None:
        if not self.publish:  # video jobs and live sessions have no one watching the picture
            return
        if not force and now - self._last_encode < 0.5:  # idle scenes: two stills a second is plenty
            return
        ok, buf = cv2.imencode(".jpg", self._annotate(frame), [cv2.IMWRITE_JPEG_QUALITY, 72])
        if not ok:
            return
        self._last_encode = now
        with self._frame_cv:
            self._jpeg = buf.tobytes()
            self._seq += 1
            self._frame_cv.notify_all()

    def jpeg(self) -> bytes | None:
        return self._jpeg

    def wait_frame(self, after_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        with self._frame_cv:
            if self._seq <= after_seq:
                self._frame_cv.wait(timeout)
            return self._seq, self._jpeg

    def state(self) -> dict:
        with self._lock:
            fps = 0.0
            if len(self._times) >= 2 and self._times[-1] > self._times[0]:
                fps = (len(self._times) - 1) / (self._times[-1] - self._times[0])
            in_view = []
            for t in self._tracks:
                res = t.result
                v = t.vote()
                rec = res.match.record if res is not None and res.match is not None else None
                in_view.append({
                    "track": t.id, "plate": res.key if res is not None else v.text,
                    "display": res.display if res is not None else v.text, "confirmed": t.confirmed,
                    "confidence": v.confidence, "read": v.text, "chars": list(v.chars),
                    "box": list(t.box), "frames": t.frames,
                    "first_seen": self.wall(t.first_seen), "dwell": round(t.last_seen - t.first_seen, 1),
                    "direction": t.direction(self.size[0]), "event_id": t.event_id,
                    "special_code": rec.special_code if rec else None,
                    "match": res.match.kind if res is not None and res.match is not None else None,
                })
            return {"name": self.name, "source": mask_source(self.source), "running": self.running,
                    "connected": self.connected, "frames": self.frames_seen, "skipped": self.frames_skipped,
                    "fps": round(fps, 1), "frame_ms": round(self.frame_ms, 1), "error": self.error,
                    "width": self.size[0], "height": self.size[1], "in_view": in_view}
