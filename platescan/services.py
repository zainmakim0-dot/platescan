"""Everything the app runs, built once and shared by the web server and the CLI."""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .accounts import Accounts
from .alerts import AlertService, MacNotifier, valid_webhook, webhook_host_problem
from .audit import AuditLog
from .bus import Bus
from .cameras import CameraManager, LiveSessions
from .formats import REGIONS
from .health import CHECK_EVERY_S as HEALTH_EVERY_S, CameraHealth
from .pipeline import Recognizer
from .registry import CsvRegistry
from .storage import FREE_FLOOR_BYTES, GB, DiskGuard, enforce_cap
from .store import DEFAULT_SETTINGS, Store
from .videojobs import VideoJobs

log = logging.getLogger("platescan")
DATA_ENV = "PLATESCAN_DATA"
APP_SUPPORT = Path("~/Library/Application Support/platescan")


def default_data_dir() -> Path:
    """The checkout's data/ when running from a source checkout (pyproject.toml beside the
    package folder), otherwise ~/Library/Application Support/platescan."""
    checkout = Path(__file__).resolve().parent.parent
    if (checkout / "pyproject.toml").is_file():
        return checkout / "data"
    return APP_SUPPORT.expanduser()


def data_dir(flag: str | Path | None = None, environ=None) -> Path:
    """Where platescan keeps its data: --data, else $PLATESCAN_DATA, else default_data_dir()."""
    environ = os.environ if environ is None else environ
    chosen = flag or environ.get(DATA_ENV) or default_data_dir()
    return Path(chosen).expanduser().resolve()


@dataclass(frozen=True)
class Paths:
    root: Path = field(default_factory=data_dir)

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
             "notify_browser": "Browser notifications", "alert_unlisted": "Alert on plates not on your list",
             "require_purpose": "Ask for a reason for access at sign-in",
             "signage_confirmed": "Signs are posted", "blocked_override": "Use cameras despite the local ban"}
# Free-text compliance settings: (the name people see, the longest allowed).
TEXT_KEYS = {"operator_name": ("The operator's name", 100), "operator_contact": ("The contact for requests", 200),
             "operator_website": ("The website", 200), "sharing_statement": ("The sharing statement", 1000)}
MAX_PURPOSES, MAX_PURPOSE_LEN = 20, 100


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
            raise ValueError("The webhook address must start with http:// or https:// and can't be a "
                             "link-local, multicast or unspecified address.")
        if wu and webhook_host_problem(wu):
            raise ValueError("This webhook address isn't allowed.")
    if "webhook_events" in p and p["webhook_events"] not in ("alerts", "all"):
        raise ValueError("Send the webhook only alerts or every read.")
    if "access_code" in p:  # retired in schema v3: accounts replaced the shared code
        raise ValueError("There is no access code any more: everyone signs in with their own account.")
    if "purposes" in p:
        v = p["purposes"]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError("Reasons for access must be a list of short texts.")
        v = list(dict.fromkeys(" ".join(x.split()) for x in v if x.strip()))
        if not 1 <= len(v) <= MAX_PURPOSES or any(len(x) > MAX_PURPOSE_LEN for x in v):
            raise ValueError(f"Give 1 to {MAX_PURPOSES} reasons for access, each up to {MAX_PURPOSE_LEN} characters.")
        p["purposes"] = v
    if "max_storage_gb" in p:
        v = p["max_storage_gb"]
        if not _is_number(v) or not (0 <= float(v) <= 10000):
            raise ValueError("Keep at most 0 (no limit) to 10000 GB of photos and history.")
    if "audit_retention_days" in p:
        v = p["audit_retention_days"]
        if not _is_intlike(v) or not (365 <= int(v) <= 3650):
            raise ValueError("Keep the audit log for a whole number of days, from 365 to 3650.")
    for k, (label, limit) in TEXT_KEYS.items():
        if k in p:
            if not isinstance(p[k], str):
                raise ValueError(f"{label} must be text.")
            v = p[k].strip() if k == "sharing_statement" else " ".join(p[k].split())
            if len(v) > limit:
                raise ValueError(f"{label} can be up to {limit} characters.")
            p[k] = v
    if p.get("operator_website"):
        u = urlsplit(p["operator_website"])
        if u.scheme not in ("http", "https") or not u.hostname or " " in p["operator_website"]:
            raise ValueError("The website must be a full address starting with https:// (or leave it empty).")
    if "jurisdiction" in p:
        from .compliance import JURISDICTIONS
        if p["jurisdiction"] not in ("", *JURISDICTIONS):
            raise ValueError("Choose where the cameras are from the list.")
    if "heartbeat_minutes" in p:
        v = p["heartbeat_minutes"]
        if not _is_intlike(v) or not (0 <= int(v) <= 1440):
            raise ValueError("Send a heartbeat every 1 to 1440 minutes, or 0 for never.")
        p["heartbeat_minutes"] = int(v)
    for k, label in BOOL_KEYS.items():
        if k in p and not isinstance(p[k], bool):
            raise ValueError(f"{label} must be on or off.")
    return p


class Services:
    def __init__(self, paths: Paths | None = None, photo_reader=None, frame_reader_factory=None,
                 vehicles=None, notifiers=None, start_threads: bool = True,
                 disk_floor_bytes: int = FREE_FLOOR_BYTES, disk_usage=shutil.disk_usage) -> None:
        self.paths = paths or Paths()
        self.paths.root.mkdir(parents=True, exist_ok=True)
        # Plate history, photos and accounts live here: another account on this Mac must not be
        # able to read them. 0700 on the folder covers everything inside it, whatever each
        # file's own mode (an existing folder is tightened too; one we don't own is left alone).
        if self.paths.root.stat().st_uid == os.getuid():
            self.paths.root.chmod(0o700)
        self.store = Store(self.paths.db, self.paths.media)
        self.disk = DiskGuard(self.paths.root, disk_floor_bytes, disk_usage)
        self.store.photos_allowed = self.disk.photos_allowed
        self.accounts = Accounts(self.store)
        self.audit = AuditLog(self.store)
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
        self.health = CameraHealth(self.cameras, self.alerts, self.settings)
        self.jobs = VideoJobs(self.store, self.make_frame_recognizer, self.alerts, self.settings, self.paths.uploads)
        self.vehicle_lookup = None
        # Why vehicle lookups stopped (the provider refused the key or plan), for Settings.
        self.vehicle_lookup_error: str | None = None
        # The lookup that was configured, kept after a refusal stops it: the key is still set,
        # so the compliance checklist and the privacy page must still name the provider.
        self.vehicle_lookup_refused = None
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
        patch.pop("blocked_override_for", None)  # only ever set here, with the override itself
        with self._settings_lock:
            if "blocked_override" in patch:
                # the attestation covers the jurisdiction it was made for (compliance.override_applies)
                code = patch.get("jurisdiction", self._settings.get("jurisdiction")) or ""
                patch["blocked_override_for"] = code if patch["blocked_override"] else ""
            old_url = self._settings.get("webhook_url", "")
            self._settings = self.store.update_settings(patch)
            if self._settings.get("webhook_url", "") != old_url:
                # Undelivered (and dead) webhooks were meant for the old address: a backlog of
                # reads must never go to whoever the new address belongs to.
                self.store.outbox_clear()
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
        """Prune expired sessions, audit rows past their own retention, plate history past
        retention_days, then the oldest plate history past max_storage_gb (held events stay).
        Returns how many plate events were removed."""
        now = time.time() if now is None else now
        settings = self.settings()
        self.accounts.prune(now)
        self.audit.prune(int(settings.get("audit_retention_days", 730)), now)
        days = int(settings.get("retention_days", 30))
        removed = self.store.prune(before=now - days * 86400) if days > 0 else 0
        cap = float(settings.get("max_storage_gb", DEFAULT_SETTINGS["max_storage_gb"]))
        removed += enforce_cap(self.store, int(cap * GB))
        self.disk.low(fresh=True)  # logs (at most hourly) when the disk is nearly full
        return removed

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
            self.alerts.outbox.start()
            for every, fn in ((3600.0, self.janitor_once), (30.0, self.live.expire),
                              (HEALTH_EVERY_S, self.health.check)):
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
        self.alerts.outbox.stop()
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
