"""Disk use: the storage cap (max_storage_gb) and the free-disk floor.

The cap counts the photos in media/ plus the live pages of the database (freed pages are
reused, so the file itself rarely shrinks). Past it, the janitor deletes the oldest events
that are not on hold, with their photos and alerts, until the total fits.

Below the floor (2 GB free on the data folder's disk), reads are still saved but without
photos, and a warning is logged at most once an hour.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("platescan")

GB = 1024 ** 3
FREE_FLOOR_BYTES = 2 * GB
CHECK_EVERY_S = 10.0   # disk_usage is cheap, but every read of a busy camera need not ask
WARN_EVERY_S = 3600.0


def dir_bytes(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class DiskGuard:
    """Whether there is room for photos. `usage(path)` is shutil.disk_usage's shape."""

    def __init__(self, folder: Path, floor_bytes: int = FREE_FLOOR_BYTES,
                 usage: Callable = shutil.disk_usage, clock: Callable[[], float] = time.monotonic) -> None:
        self.folder, self.floor_bytes, self.usage, self.clock = Path(folder), floor_bytes, usage, clock
        self._lock = threading.Lock()
        self._checked: float | None = None
        self._free: int | None = None
        self._warned: float | None = None

    def free_bytes(self, fresh: bool = False) -> int | None:
        now = self.clock()
        with self._lock:
            if fresh or self._checked is None or now - self._checked >= CHECK_EVERY_S:
                try:
                    self._free = int(self.usage(self.folder).free)
                except OSError:
                    self._free = None  # unknown: never stop saving over a failed check
                self._checked = now
            return self._free

    def low(self, fresh: bool = False) -> bool:
        free = self.free_bytes(fresh)
        is_low = free is not None and free < self.floor_bytes
        if is_low:
            now = self.clock()
            with self._lock:
                warn = self._warned is None or now - self._warned >= WARN_EVERY_S
                if warn:
                    self._warned = now
            if warn:
                log.warning("Low disk space: %.1f GB free on the data folder's disk (under %.1f GB). "
                            "New reads are saved without photos until there is room.",
                            free / GB, self.floor_bytes / GB)
        return is_low

    def photos_allowed(self) -> bool:
        return not self.low()

    def status(self) -> dict:
        return {"low_disk": self.low(), "free_bytes": self.free_bytes()}


def enforce_cap(store, cap_bytes: int) -> int:
    """Delete the oldest events not on hold until photos + database fit in `cap_bytes`
    (0 = no cap). Returns how many events went."""
    if cap_bytes <= 0:
        return 0
    media = dir_bytes(store.media_dir)
    removed = 0
    while (over := media + store.db_live_bytes() - cap_bytes) > 0:
        n, freed = store.delete_oldest_unheld(over)
        if not n:
            log.warning("Storage is over its cap, but every remaining event is on hold.")
            break
        removed += n
        media -= freed
    if removed:
        log.info("storage cap: removed the %d oldest events", removed)
    return removed
