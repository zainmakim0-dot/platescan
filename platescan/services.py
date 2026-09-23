"""Everything the app runs, built once and shared by the web server and the CLI."""
from __future__ import annotations

import logging
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path

from .alerts import AlertService, MacNotifier, valid_webhook
from .bus import Bus
from .cameras import CameraManager, LiveSessions
from .formats import REGIONS
from .pipeline import Recognizer
from .registry import CsvRegistry
from .security import canonical_code
from .store import Store
from .videojobs import VideoJobs

log = logging.getLogger("platescan")
DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Paths:
    root: Path = DATA

    @property
    def db(self) -> Path:
        return self.root / "platescan.db"

    @property
    def media(self) -> Path:
        return self.root / "media"

    @property
    def uploads(self) -> Path:
        return self.root / "uploads"

    @property
    def plates_csv(self) -> Path:
        return self.root / "plates.csv"

    @property
    def tls(self) -> Path:
        return self.root / "tls"


# Settings whose value must be a real bool (not 0/1, not "true"/"false"), with the name
# people see for each in the app (validation messages never show internal key names).
BOOL_KEYS = {"save_images": "Save photos with each read", "vehicle_attrs": "Estimate vehicle type and colour",
             "notify_macos": "Mac notifications", "notify_sound": "Alert sound",
             "notify_browser": "Browser notifications", "alert_unlisted": "Alert on plates not on your list"}


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _is_intlike(x) -> bool:
    """int, or a float with no fractional part (bool excluded from both)."""
    if isinstance(x, bool):
        return False
    if isinstance(x, int):
        return True
    return isinstance(x, float) and x.is_integer()


def validate_settings(patch: dict) -> dict:
    """Validate a settings patch, raising ValueError (never TypeError/AttributeError) for
    both out-of-range values and wrong-typed ones (None, a dict, a list, a bool where a
    number is expected, ...)."""
    p = dict(patch)
    if "home_regions" in p:
        regions = p["home_regions"]
        if not isinstance(regions, list) or not all(isinstance(r, str) for r in regions) or \
                any(r not in REGIONS for r in regions):
            raise ValueError("Choose home regions from the list.")
    if "min_confidence" in p:
        v = p["min_confidence"]
        if not _is_number(v) or not (0.0 <= float(v) <= 1.0):
            raise ValueError("Minimum confidence must be between 0% and 100%.")
    if "retention_days" in p:
        v = p["retention_days"]
        if not _is_intlike(v) or not (0 <= int(v) <= 3650):
            raise ValueError("Keep history for a whole number of days, from 0 to 3650.")
    if "revisit_gap_s" in p:
        v = p["revisit_gap_s"]
        if not _is_intlike(v) or not (10 <= int(v) <= 86400):
            raise ValueError("Visit gap must be between 10 seconds and 24 hours.")
    if "webhook_url" in p:
        wu = p["webhook_url"]
        if not isinstance(wu, str) or (wu and not valid_webhook(wu)):
            raise ValueError("The webhook address must start with http:// or https://.")
    if "webhook_events" in p and p["webhook_events"] not in ("alerts", "all"):
        raise ValueError("Send the webhook only alerts or every read.")
    if "access_code" in p:
        code = canonical_code(p["access_code"])  # None for anything but a well-formed code string
        if code is None:
            raise ValueError("The access code must be 8 letters and digits, without 0, O, 1, I or L.")
        p["access_code"] = code
    for k, label in BOOL_KEYS.items():
        if k in p and not isinstance(p[k], bool):
            raise ValueError(f"{label} must be on or off.")
    return p


class Services:
    def __init__(self, paths: Paths | None = None, photo_reader=None, frame_reader_factory=None,
                 vehicles=None, notifiers=None, start_threads: bool = True) -> None:
        self.paths = paths or Paths()
        self.paths.root.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.paths.db, self.paths.media)
        self._settings = self.store.settings()
        self._settings_lock = threading.Lock()
        self.bus = Bus()
        self.alerts = AlertService(self.store, self.bus,
                                   notifiers if notifiers is not None else [MacNotifier(self.settings)],
                                   self.settings)
        self.registry = self._load_registry()
        self.vehicles = vehicles
        self._frame_reader_factory = frame_reader_factory
        self.photo = Recognizer(photo_reader, self.registry, vehicles, self.settings)
        # A weak set: a camera restart or a session/job that finishes drops its Recognizer
        # (and the ONNX session behind its reader) instead of pinning it here forever.
        self._recognizers: weakref.WeakSet = weakref.WeakSet({self.photo})
        self._registry_lock = threading.Lock()
        self.cameras = CameraManager(self.store, self.make_frame_recognizer, self.alerts, self.settings)
        self.live = LiveSessions(self.make_frame_recognizer, self.store, self.alerts, self.settings)
        self.jobs = VideoJobs(self.store, self.make_frame_recognizer, self.alerts, self.settings, self.paths.uploads)
        self.vehicle_lookup = None
        # Why vehicle lookups stopped (the provider refused the key or plan), for Settings.
        self.vehicle_lookup_error: str | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._start_threads = start_threads
        self._started = False
        self._lifecycle_lock = threading.Lock()

    # -- settings --------------------------------------------------------------
    def settings(self) -> dict:
        # A copy: callers (routes, recognizers) must not be able to mutate the cache by
        # editing the dict they were handed.
        with self._settings_lock:
            return dict(self._settings)

    def update_settings(self, patch: dict) -> dict:
        patch = validate_settings(patch)
        with self._settings_lock:
            self._settings = self.store.update_settings(patch)
            return dict(self._settings)

    # -- registry & recognizers ---------------------------------------------------
    def _load_registry(self):
        return CsvRegistry(self.paths.plates_csv) if self.paths.plates_csv.exists() else None

    def reload_registry(self) -> None:
        with self._registry_lock:
            self.registry = self._load_registry()
            for r in list(self._recognizers):
                r.registry = self.registry

    def make_frame_recognizer(self) -> Recognizer:
        with self._registry_lock:
            reader = self._frame_reader_factory() if self._frame_reader_factory else self.photo.reader
            rec = Recognizer(reader, self.registry, self.vehicles, self.settings)
            self._recognizers.add(rec)
        return rec

    # -- background ------------------------------------------------------------------
    def janitor_once(self, now: float | None = None) -> int:
        days = int(self.settings().get("retention_days", 30))
        if days <= 0:
            return 0
        now = time.time() if now is None else now
        return self.store.prune(before=now - days * 86400)

    def _loop(self, every: float, fn) -> None:
        while not self._stop.wait(every):
            try:
                fn()
            except Exception:
                log.exception("background task failed")

    def start(self) -> None:
        if not self._start_threads:
            return
        with self._lifecycle_lock:
            if self._started:
                return
            self._started = True
            self.jobs.recover_stale()
            if self.vehicles is not None and self.settings().get("vehicle_attrs") and hasattr(self.vehicles, "warm"):
                self.vehicles.warm()  # its first run downloads 115 MB: now, in the background
            self.cameras.start_all()
            for every, fn in ((3600.0, self.janitor_once), (30.0, self.live.expire)):
                t = threading.Thread(target=self._loop, args=(every, fn), daemon=True)
                t.start()
                self._threads.append(t)
        try:
            self.janitor_once()
        except Exception:
            log.exception("janitor failed")

    def stop(self) -> None:
        self._stop.set()
        with self._lifecycle_lock:
            threads, self._threads = self._threads, []
        for t in threads:
            t.join(timeout=2.0)
        self.jobs.shutdown()  # first: a video being read stops at its next frame
        self.cameras.shutdown()


def default_services(paths: Paths | None = None) -> Services:
    from .attrs import VehicleDetector
    from .engine import make_reader
    from .vehicle import default_vehicle_lookup

    s = Services(paths, photo_reader=make_reader("photo", min_confidence=0.0, threads=4),
                 frame_reader_factory=lambda: make_reader("frame", min_confidence=0.3, threads=2),
                 vehicles=VehicleDetector())
    s.vehicle_lookup = default_vehicle_lookup()
    return s
