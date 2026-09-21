"""Continuous camera watcher for a fixed camera (parking lot, gate, driveway) or dashcam.

Reads frames from a USB camera index, an RTSP/HTTP stream, or a video file; runs the fast
read path on each frame; tracks plates across frames; and confirms a plate once enough
frames agree. Confirmed sightings are appended to a CSV and kept in memory for the web UI.
"""
from __future__ import annotations

import csv
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .engine import PlateRead, PlateReader, _iou, _overlap_of_smaller, vote_text
from .registry import Registry, match_any


@dataclass
class Track:
    box: tuple[int, int, int, int]
    reads: list[PlateRead] = field(default_factory=list)
    first_seen: float = 0.0
    last_seen: float = 0.0
    frames: int = 0
    confirmed_text: str | None = None
    match: object = None

    def vote(self) -> PlateRead:
        return vote_text(self.reads[-25:])

    def agreement(self) -> tuple[str, int]:
        """(most common recent text, how many of the last reads agree)."""
        from collections import Counter
        recent = [r.text for r in self.reads[-12:]]
        if not recent:
            return "", 0
        text, n = Counter(recent).most_common(1)[0]
        return text, n


@dataclass
class Sighting:
    plate: str
    read: str
    confidence: float
    first_seen: float
    last_seen: float
    frames: int
    match_kind: str
    special_code: str | None
    record_id: str | None

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["first_seen"] = _iso(self.first_seen)
        d["last_seen"] = _iso(self.last_seen)
        return d


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


class Watcher:
    """Runs the read loop in a background thread. Thread-safe snapshot via `state()`."""

    def __init__(self, source: str | int, reader: PlateReader, registry: Registry | None = None,
                 log_path: str | Path | None = None, min_frames: int = 3, min_conf: float = 0.6,
                 max_fps: float = 12.0, forget_after: float = 3.0, upscale_below: int = 900,
                 on_confirm: Callable[[Sighting], None] | None = None, loop: bool = False) -> None:
        self.source = source
        self.reader = reader
        self.registry = registry
        self.log_path = Path(log_path) if log_path else None
        self.min_frames = min_frames
        self.min_conf = min_conf
        self.max_fps = max_fps
        self.forget_after = forget_after
        self.upscale_below = upscale_below
        self.on_confirm = on_confirm
        self.loop = loop
        self._tracks: list[Track] = []
        self._sightings: list[Sighting] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.frames_seen = 0
        self.last_frame_ms = 0.0
        self.last_error: str | None = None
        self.last_jpeg: bytes | None = None
        self.connected = False

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> "Watcher":
        self._thread = threading.Thread(target=self._run, name="platescan-watch", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _open(self):
        src = self.source
        if isinstance(src, str) and src.isdigit():
            src = int(src)
        cap = cv2.VideoCapture(src)
        return cap if cap.isOpened() else None

    def _run(self) -> None:
        cap = None
        while not self._stop.is_set():
            if cap is None:
                cap = self._open()
                self.connected = cap is not None
                if cap is None:
                    self.last_error = f"cannot open camera source {self.source!r}; retrying"
                    time.sleep(2)
                    continue
            ok, frame = cap.read()
            if not ok or frame is None:
                if isinstance(self.source, str) and Path(self.source).exists():
                    if self.loop:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    break  # end of a video file
                cap.release(); cap = None; self.connected = False
                self.last_error = "camera stream dropped; reconnecting"
                time.sleep(1)
                continue
            t0 = time.perf_counter()
            self.process_frame(frame)
            self.last_frame_ms = (time.perf_counter() - t0) * 1000
            budget = 1.0 / self.max_fps - (time.perf_counter() - t0)
            if budget > 0:
                time.sleep(budget)
        if cap is not None:
            cap.release()
        self.connected = False

    # -- per frame -----------------------------------------------------------
    def process_frame(self, frame: np.ndarray, now: float | None = None) -> list[PlateRead]:
        """Read one frame and update tracks. Public so tests and offline video runs can drive it."""
        now = time.time() if now is None else now
        self.frames_seen += 1
        img = frame
        scale = 1.0
        if max(frame.shape[:2]) < self.upscale_below:  # low-res camera: give the OCR more pixels
            scale = 2.0
            img = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        reads = self.reader.read(img, robust=True, video=True)
        if scale != 1.0:
            reads = [PlateRead(r.text, r.confidence, tuple(int(v / scale) for v in r.box), r.chars) for r in reads]
        with self._lock:
            self._update_tracks(reads, now)
            ok, buf = cv2.imencode(".jpg", self._annotate(frame), [cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok:
                self.last_jpeg = buf.tobytes()
        return reads

    def _update_tracks(self, reads: list[PlateRead], now: float) -> None:
        self._tracks = [t for t in self._tracks if now - t.last_seen <= self.forget_after]
        for r in reads:
            track = next((t for t in self._tracks
                          if _iou(r.box, t.box) > 0.3 or _overlap_of_smaller(r.box, t.box) > 0.6), None)
            if track is None:
                track = Track(box=r.box, first_seen=now)
                self._tracks.append(track)
            track.reads.append(r)
            track.reads = track.reads[-40:]
            track.box = r.box
            track.last_seen = now
            track.frames += 1
            self._maybe_confirm(track, now)

    def _maybe_confirm(self, track: Track, now: float) -> None:
        voted = track.vote()
        text, agree = track.agreement()
        # Confirm when enough recent frames agree on the same text and it is reasonably confident,
        # or when the list can identify it with an exact/corrected match.
        m = match_any(self.registry, voted.text, voted.chars) if self.registry is not None else None
        strong_match = m is not None and m.kind in ("exact", "corrected")
        if agree >= self.min_frames and (voted.confidence >= self.min_conf or strong_match):
            final = m.record.plate if m else voted.text
            if track.confirmed_text != final:
                track.confirmed_text = final
                track.match = m
                s = Sighting(plate=final, read=voted.text, confidence=voted.confidence,
                             first_seen=track.first_seen, last_seen=now, frames=track.frames,
                             match_kind=m.kind if m else "none",
                             special_code=m.record.special_code if m else None,
                             record_id=m.record.record_id if m else None)
                self._record(s)
            else:
                # refresh last_seen/frames on the existing sighting
                for s in reversed(self._sightings):
                    if s.plate == final and now - s.last_seen <= self.forget_after + 1:
                        s.last_seen = now; s.frames = track.frames
                        s.confidence = max(s.confidence, voted.confidence)
                        break

    def _record(self, s: Sighting) -> None:
        # Merge with a very recent sighting of the same plate (car still in view).
        for prev in reversed(self._sightings[-20:]):
            if prev.plate == s.plate and s.first_seen - prev.last_seen <= self.forget_after * 2:
                prev.last_seen = s.last_seen; prev.frames += s.frames
                return
        self._sightings.append(s)
        if self.log_path:
            new = not self.log_path.exists()
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["plate", "read", "confidence", "first_seen", "last_seen", "frames", "match", "special_code", "record_id"])
                w.writerow([s.plate, s.read, s.confidence, _iso(s.first_seen), _iso(s.last_seen), s.frames, s.match_kind, s.special_code or "", s.record_id or ""])
        if self.on_confirm:
            try:
                self.on_confirm(s)
            except Exception:  # a callback must never kill the camera loop
                pass

    def _annotate(self, frame: np.ndarray) -> np.ndarray:
        out = frame.copy()
        for t in self._tracks:
            x1, y1, x2, y2 = t.box
            color = (61, 179, 242) if t.confirmed_text else (166, 151, 141)
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
            label = t.confirmed_text or t.vote().text
            fs = max(0.35, min(0.9, (y2 - y1) / 40.0))
            cv2.putText(out, label, (x1, max(10, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, fs, color, 1 if fs < 0.6 else 2, cv2.LINE_AA)
        return out

    # -- snapshot -----------------------------------------------------------
    def state(self) -> dict:
        with self._lock:
            now = time.time()
            live = []
            for t in self._tracks:
                v = t.vote()
                live.append({"text": t.confirmed_text or v.text, "confidence": v.confidence, "box": list(t.box),
                             "frames": t.frames, "confirmed": t.confirmed_text is not None,
                             "special_code": getattr(getattr(t.match, "record", None), "special_code", None),
                             "record_id": getattr(getattr(t.match, "record", None), "record_id", None),
                             "match": getattr(t.match, "kind", None)})
            return {"source": str(self.source), "connected": self.connected, "frames": self.frames_seen,
                    "frame_ms": round(self.last_frame_ms, 1), "error": self.last_error,
                    "live": live, "sightings": [s.to_dict() for s in reversed(self._sightings[-200:])],
                    "time": _iso(now)}

    def sightings(self) -> list[Sighting]:
        with self._lock:
            return list(self._sightings)
