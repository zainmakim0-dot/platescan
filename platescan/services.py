"""Everything the app runs, built once and shared by the web server and the CLI."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .alerts import AlertService, MacNotifier, valid_webhook
from .bus import Bus
from .cameras import CameraManager, LiveSessions
from .formats import REGIONS
from .pipeline import Recognizer
from .registry import CsvRegistry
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


def validate_settings(patch: dict) -> dict:
    p = dict(patch)
    if "home_regions" in p:
        regions = p["home_regions"]
        if not isinstance(regions, list) or any(r not in REGIONS for r in regions):
            raise ValueError("home_regions must be a list of known region codes")
    if "min_confidence" in p and not (0.0 <= float(p["min_confidence"]) <= 1.0):
        raise ValueError("min_confidence must be between 0 and 1")
    if "retention_days" in p and not (0 <= int(p["retention_days"]) <= 3650):
        raise ValueError("retention_days must be between 0 and 3650")
    if "revisit_gap_s" in p and not (10 <= int(p["revisit_gap_s"]) <= 86400):
        raise ValueError("revisit_gap_s must be between 10 and 86400")
    if p.get("webhook_url") and not valid_webhook(p["webhook_url"]):
        raise ValueError("webhook URL must start with http:// or https://")
    if "webhook_events" in p and p["webhook_events"] not in ("alerts", "all"):
        raise ValueError("webhook_events must be 'alerts' or 'all'")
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
        self._recognizers: list[Recognizer] = [self.photo]
        self.cameras = CameraManager(self.store, self.make_frame_recognizer, self.alerts, self.settings)
        self.live = LiveSessions(self.make_frame_recognizer, self.store, self.alerts, self.settings)
        self.jobs = VideoJobs(self.store, self.make_frame_recognizer, self.alerts, self.settings, self.paths.uploads)
        self.vehicle_lookup = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._start_threads = start_threads

    # -- settings --------------------------------------------------------------
    def settings(self) -> dict:
        return self._settings

    def update_settings(self, patch: dict) -> dict:
        patch = validate_settings(patch)
        with self._settings_lock:
            self._settings = self.store.update_settings(patch)
        return self._settings

    # -- registry & recognizers ---------------------------------------------------
    def _load_registry(self):
        return CsvRegistry(self.paths.plates_csv) if self.paths.plates_csv.exists() else None

    def reload_registry(self) -> None:
        self.registry = self._load_registry()
        for r in self._recognizers:
            r.registry = self.registry

    def make_frame_recognizer(self) -> Recognizer:
        reader = self._frame_reader_factory() if self._frame_reader_factory else self.photo.reader
        rec = Recognizer(reader, self.registry, self.vehicles, self.settings)
        self._recognizers.append(rec)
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
        self.cameras.shutdown()
        self.jobs.shutdown()


def default_services(paths: Paths | None = None) -> Services:
    from .attrs import VehicleDetector
    from .engine import make_reader
    from .vehicle import default_vehicle_lookup

    s = Services(paths, photo_reader=make_reader("photo", min_confidence=0.0, threads=4),
                 frame_reader_factory=lambda: make_reader("frame", min_confidence=0.3, threads=2),
                 vehicles=VehicleDetector())
    s.vehicle_lookup = default_vehicle_lookup()
    return s
