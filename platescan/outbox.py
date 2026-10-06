"""The webhook outbox: every webhook goes into the database first, and one worker thread
delivers it, retrying with exponential backoff (10 s, 20 s, ... up to an hour apart) for a day
before giving up and marking it dead. A webhook that is down while platescan restarts loses
nothing; one that is down for long cannot grow the queue past MAX_PENDING (the oldest go, and
are counted). Delivery goes to the webhook address set at the time of each attempt.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Callable

log = logging.getLogger("platescan")

MAX_PENDING = 10_000
FIRST_RETRY_S = 10.0
MAX_RETRY_S = 3600.0
GIVE_UP_S = 24 * 3600.0
KEEP_DEAD_S = 7 * 86400.0  # dead rows stay a week (or less: see keep_dead), for the count in Settings
IDLE_WAIT_S = 30.0


def fingerprint(url: str) -> str:
    """What an outbox row stores about its destination: a hash, not the address (which can
    carry a token)."""
    return hashlib.sha256((url or "").encode("utf-8")).hexdigest()


def backoff(attempts: int, first: float = FIRST_RETRY_S, cap: float = MAX_RETRY_S) -> float:
    """Seconds before the next try, after `attempts` failed ones (1, 2, ...)."""
    return min(cap, first * 2 ** max(0, attempts - 1))


class WebhookOutbox:
    """`deliver(body_json) -> (ok, plain_error)` makes one attempt; `clock` gives the time.
    Both are injectable, so tests run without a network or a real clock."""

    def __init__(self, store, deliver: Callable[[str], tuple[bool, str]], clock: Callable[[], float] = time.time,
                 max_pending: int = MAX_PENDING, first_retry: float = FIRST_RETRY_S,
                 max_retry: float = MAX_RETRY_S, give_up: float = GIVE_UP_S,
                 keep_dead: Callable[[], float] = lambda: KEEP_DEAD_S,
                 destination: Callable[[], str] = lambda: "") -> None:
        """`keep_dead()` gives how long, in seconds, rows that gave up are kept: they hold the
        whole event, so never longer than the plate history itself.

        `destination()` is the webhook address now. Each row records a fingerprint of the
        address it was queued for; right before each attempt the worker compares it with the
        current one and drops the row on a mismatch, then posts to exactly the address it
        checked (`deliver(body, url)`). So a row queued for one party never reaches another,
        whatever the timing of an address change."""
        self.store, self.deliver, self.clock, self.keep_dead = store, deliver, clock, keep_dead
        self.destination = destination
        self.max_pending, self.first_retry, self.max_retry, self.give_up = max_pending, first_retry, max_retry, give_up
        self._last_error: str | None = store.outbox_last_error()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._run_lock = threading.Lock()

    def enqueue(self, title: str, body: str, payload: dict) -> None:
        text = json.dumps({"title": title, "body": body, **payload}, default=str)
        event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        event_id = event.get("id") if isinstance(event.get("id"), int) else None
        dropped = self.store.outbox_add(text, self.clock(), self.max_pending, event_id, event.get("plate"),
                                        fingerprint(self.destination()))
        if dropped:
            log.warning("webhook queue full: dropped the %d oldest undelivered", dropped)
        self._wake.set()

    def run_once(self) -> int:
        """One pass over everything due now. Returns how many were delivered."""
        sent = 0
        with self._run_lock:
            while not self._stop.is_set():
                rows = self.store.outbox_due(self.clock())
                if not rows:
                    break
                for row in rows:
                    url = self.destination()
                    if row["dest"] != fingerprint(url):
                        # queued for another address (changed since): never sent anywhere
                        self.store.outbox_done(row["id"])
                        continue
                    try:
                        ok, error = self.deliver(row["body"], url)
                    except Exception as e:  # a bug in delivery must not spin the worker
                        ok, error = False, f"Delivery failed ({type(e).__name__})."
                    now = self.clock()
                    if ok:
                        self.store.outbox_done(row["id"])
                        self._last_error = None
                        sent += 1
                        continue
                    attempts = row["attempts"] + 1
                    self._last_error = error
                    if now - row["created_at"] >= self.give_up:
                        self.store.outbox_failed(row["id"], attempts, None, error)
                        log.warning("webhook gave up after %d tries over a day: %s", attempts, error)
                    else:
                        self.store.outbox_failed(row["id"], attempts,
                                                 now + backoff(attempts, self.first_retry, self.max_retry), error)
                        log.warning("webhook failed (try %d), will retry: %s", attempts, error)
            self.store.outbox_prune_dead(self.clock() - min(KEEP_DEAD_S, self.keep_dead()), self.max_pending)
        return sent

    def status(self) -> dict:
        return {**self.store.outbox_status(), "last_error": self._last_error}

    # -- the worker ------------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()  # before the pass: a webhook queued during it wakes the next one
            try:
                self.run_once()
                nxt = self.store.outbox_next_at()
            except Exception:
                log.exception("webhook outbox failed")
                nxt = None
            wait = IDLE_WAIT_S if nxt is None else min(IDLE_WAIT_S, max(0.05, nxt - self.clock()))
            self._wake.wait(wait)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="platescan-webhooks", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        t, self._thread = self._thread, None
        if t is not None:
            t.join(timeout=timeout)
