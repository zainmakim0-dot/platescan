# Plan 2: Cameras, alerts, video jobs, and the API

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the always-on half of platescan on top of Plan 1's `Recognizer` and
`Store`:
- A camera watcher that idles when nothing moves.
- Many cameras, managed at runtime.
- One event per vehicle visit, with evidence images, direction, and dwell.
- Watchlist alerts pushed to the browser, macOS, and webhooks.
- Uploaded video files processed in the background.
- A browser-webcam "live session" path.
- A clean JSON API that Plan 3's web app and Plan 4's CLI consume.

**Architecture:**
- `bus.py` fans events out to Server-Sent Events clients.
- `alerts.py` matches the watchlist and notifies.
- `watcher.py` holds the new capture/track/confirm loop. It is pure logic plus callbacks,
  with no DB. It replaces `watch.py` once the API switches over in Task 8.
- `cameras.py` covers `VisitRecorder` (tracks to events, visit merge, alerts),
  `CameraManager` (many watchers), and `LiveSessions` (browser webcam frames).
- `videojobs.py` runs the background video queue.
- `services.py` wires everything, including the settings cache and retention janitor.
- `server.py` plus `api/*.py` expose it all.

**Tech stack:** Python 3.12, FastAPI + Starlette `StreamingResponse` (SSE, MJPEG),
sqlite3 (Plan 1 `Store`), OpenCV `VideoCapture`, httpx (webhooks), pytest + FastAPI
`TestClient`.

**Spec:** `docs/superpowers/specs/2026-09-22-platescan-overhaul-design.md`

## Global constraints

- Everything runs locally. The only outbound traffic is the webhook URL the user sets and
  the optional vehicle lookup provider.
- Run tests with `uv run pytest -q` from `~/platescan`. The suite must be green after
  every task.
- Match the existing style: `from __future__ import annotations`, dataclasses, short "why"
  docstrings.
- Background threads must never die on a callback, notifier, or network error. Log with
  `logging.getLogger("platescan")` and continue.
- Watcher defaults, all values from the spec:
  - 8 fps per camera.
  - Motion-gated: skip OCR when nothing moved and every track is confirmed; re-verify with
    a full read every 5 s.
  - `revisit_gap_s` setting (default 600) merges visits.
  - Direction: `approaching` / `leaving` / `left-to-right` / `right-to-left` / `parked`
    (stationary for over 30 s).
  - ONNX threads are capped at 2 per camera reader.
- Uploads: images at most 25 MB, videos at most 500 MB, and 400 on undecodable input.
  Webhook URLs must be `http://` or `https://`.
- Commit after each task, ending the message with
  `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`.
- Plan 1 interfaces this plan consumes:
  - `PlateRead` has `(text, confidence, box, chars, country, country_conf, alts)`.
  - `Recognizer(reader, registry, vehicles, settings)` has `.reader`, `.registry`,
    `.analyze(image, mode)`, `.resolve(read, image=None, detections=(), attrs=False)`,
    `.vehicle_detections(image)`,
    `.save(store, results, image, source, when=None, camera_id=None, job_id=None, video_ts=None)`,
    and `.event_fields(...)`.
  - `PlateResult` has `.key .display .read .match .vehicle .candidates .crop .event_id .alerts`
    and `.to_dict()`.
  - `Store` provides:
    - Events: `add_event`, `update_event`, `get_event`, `recent_visit`, `search`,
      `plate_summary`, `stats`, `delete_event`, `delete_all`, `prune`, `save_media`.
    - Watchlist and alerts: `add_watch`, `list_watch`, `update_watch`, `delete_watch`,
      `add_alert`, `list_alerts`, `ack_alert`.
    - Cameras: `add_camera`, `list_cameras`, `get_camera`, `update_camera`,
      `delete_camera`.
    - Jobs: `add_job`, `update_job`, `get_job`, `list_jobs`.
    - Settings: `settings`, `update_settings`, and `DEFAULT_SETTINGS`.
  - `engine.make_reader(kind="photo"|"frame", min_confidence=0.0, threads=2)`.
  - `formats.resolve`, `formats.lookalike_class`, `formats.region_choices`.

---

### Task 1: Event bus for Server-Sent Events

**Files:**
- Create: `platescan/bus.py`
- Test: `tests/test_bus.py`

**Interfaces:**
- Produces: `Bus()` with:
  - `.publish(kind: str, data: dict) -> None`, callable from any thread.
  - `async .subscribe(maxsize=200)`, an async context manager that yields an
    `asyncio.Queue` of messages `{"type": kind, "data": data, "t": float}`.
  - `.subscribers -> int`.
  - A full queue drops its oldest message.

- [ ] **Step 1: Write the failing tests** in `tests/test_bus.py`:

```python
import asyncio
import threading

from platescan.bus import Bus


def test_publish_from_thread_reaches_async_subscriber():
    bus = Bus()

    async def main():
        async with bus.subscribe() as q:
            assert bus.subscribers == 1
            threading.Thread(target=lambda: bus.publish("alert", {"plate": "AXJL595"})).start()
            msg = await asyncio.wait_for(q.get(), 2)
            assert msg["type"] == "alert" and msg["data"] == {"plate": "AXJL595"} and msg["t"] > 0
        assert bus.subscribers == 0

    asyncio.run(main())


def test_slow_subscriber_drops_oldest():
    bus = Bus()

    async def main():
        async with bus.subscribe(maxsize=3) as q:
            for i in range(5):
                bus.publish("n", {"i": i})
            await asyncio.sleep(0.05)
            got = [q.get_nowait()["data"]["i"] for _ in range(q.qsize())]
            assert got == [2, 3, 4]

    asyncio.run(main())


def test_publish_without_subscribers_is_a_no_op():
    Bus().publish("x", {})
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_bus.py -q`
Expected: FAIL (`No module named 'platescan.bus'`)

- [ ] **Step 3: Implement `platescan/bus.py`**

```python
"""In-process fan-out of small JSON events to Server-Sent Events clients.

Camera threads publish; each browser tab's SSE handler owns an asyncio queue on the server's
event loop. Publishing hops onto that loop with call_soon_threadsafe, so no lock is held
while a client is slow, and a slow client only loses its own oldest messages.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
import time


def _put_drop_oldest(q: asyncio.Queue, msg: dict) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    q.put_nowait(msg)


class Bus:
    def __init__(self) -> None:
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, kind: str, data: dict) -> None:
        msg = {"type": kind, "data": data, "t": time.time()}
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, msg)
            except RuntimeError:  # loop already closed; the handler's finally will unsubscribe
                pass

    @contextlib.asynccontextmanager
    async def subscribe(self, maxsize: int = 200):
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        token = (asyncio.get_running_loop(), q)
        with self._lock:
            self._subs.add(token)
        try:
            yield q
        finally:
            with self._lock:
                self._subs.discard(token)
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_bus.py -q`
Expected: 3 passed

- [ ] **Step 5: Commit**

```bash
git add platescan/bus.py tests/test_bus.py
git commit -m "Event bus: thread-safe fan-out to SSE subscribers"
```

---

### Task 2: Watchlist matching, the alert service, and notifiers

**Files:**
- Create: `platescan/alerts.py`
- Test: `tests/test_alerts.py`

**Interfaces:**
- Produces:
  - `pattern_matches(pattern: str, plate: str) -> bool`: `*` and `?` wildcards, compared on
    cleaned plate keys, case-insensitive.
  - `fuzzy_matches(pattern: str, plate: str, chars=()) -> bool`. True when the pattern has
    no wildcards, has the same length as the plate, and differs in exactly one position
    where the plate's character is a lookalike of the pattern's (`formats.lookalike_class`)
    or its confidence is below 0.9.
  - `AlertService(store, bus=None, notifiers=None, settings=None)` with:
    - `.check(event: dict, chars=(), candidates=()) -> list[dict]`. It creates alert rows
      at most once per `(event_id, watch_id)` and publishes `bus "alert"` with
      `{"alert": id, "event": event, "reason", "label", "watch_id"}`. It calls each
      notifier's `.send(title, body, payload)` when that notifier is enabled, and returns
      the created alerts as dicts.
    - `.event(event: dict, kind: str)`, where kind is `"new"` or `"update"`. It publishes
      `bus "event.<kind>"` and, when `webhook_events == "all"`, posts the webhook.
  - `MacNotifier(settings)`: `.enabled()` means `notify_macos` is set and the platform is
    darwin. `.send(title, body, payload)` spawns `osascript` without waiting for it.
  - `WebhookNotifier(settings, client=None)`: `.enabled()` means `webhook_url` is an
    http(s) URL. `.send(title, body, payload)` POSTs `{"title", "body", **payload}` on a
    daemon thread with a 5 s timeout. `.send_sync(...)` returns
    `(ok: bool, detail: str)` and is used by "send test".
  - `valid_webhook(url) -> bool`.
  - The alert reasons are `"watchlist"` (exact or wildcard), `"watchlist-possible"`
    (fuzzy, or matched through a candidate reading), and `"unlisted"` (the
    `alert_unlisted` setting is on and the event has no `record_id`).

- [ ] **Step 1: Write the failing tests** in `tests/test_alerts.py`:

```python
import httpx

from platescan.alerts import AlertService, MacNotifier, WebhookNotifier, fuzzy_matches, pattern_matches, valid_webhook
from platescan.bus import Bus
from platescan.store import DEFAULT_SETTINGS, Store


def test_pattern_matches_wildcards_and_cleaning():
    assert pattern_matches("AXJL*", "AXJL595")
    assert pattern_matches("axjl-5?5", "AXJL595")
    assert pattern_matches("*595", "AXJL595")
    assert not pattern_matches("AXJL5", "AXJL595")
    assert not pattern_matches("BXJL*", "AXJL595")


def test_fuzzy_matches_one_lookalike_or_unsure_char():
    assert fuzzy_matches("AXJL595", "AXJL5S5")                      # S looks like 5
    assert fuzzy_matches("AXJL595", "AXJL545", (0.99,) * 5 + (0.6, 0.99))  # unsure char
    assert not fuzzy_matches("AXJL595", "AXJL545", (0.99,) * 7)     # sure and not a lookalike
    assert not fuzzy_matches("AXJL595", "AXJL5S6")                   # two differences
    assert not fuzzy_matches("AXJL*", "AXJL5S5")                     # wildcards: exact rules only


class FakeNotifier:
    def __init__(self, on=True):
        self.on, self.sent = on, []
    def enabled(self):
        return self.on
    def send(self, title, body, payload):
        self.sent.append((title, body, payload))


def setup(tmp_path, **settings):
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, **settings)
    bus = Bus()
    published = []
    bus.publish = lambda kind, data: published.append((kind, data))
    n = FakeNotifier()
    svc = AlertService(st, bus, [n, FakeNotifier(on=False)], lambda: s)
    return st, svc, n, published


def event(st, plate="AXJL595", record_id=None):
    i = st.add_event(plate=plate, display=plate, source="camera", first_seen=1000.0, record_id=record_id)
    return st.get_event(i)


def test_check_creates_one_alert_per_event_and_watch(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    w = st.add_watch("AXJL*", "Stolen")
    e = event(st)
    got = svc.check(e)
    assert [a["reason"] for a in got] == ["watchlist"] and got[0]["label"] == "Stolen"
    assert svc.check(e) == []                                  # same event again: no duplicate
    assert len(st.list_alerts()) == 1 and len(n.sent) == 1
    assert "AXJL595" in n.sent[0][0] + n.sent[0][1] and n.sent[0][2]["watch_id"] == w
    assert pub[0][0] == "alert" and pub[0][1]["event"]["plate"] == "AXJL595"


def test_inactive_and_fuzzy_rules(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    w1 = st.add_watch("AXJL595", "exact", fuzzy=True)
    st.add_watch("AXJL5S5", "off")
    st.update_watch(st.list_watch()[0]["id"], active=False)   # newest first: the "off" rule
    e = event(st, "AXJL5S5")
    got = svc.check(e, chars=(0.99,) * 7)
    assert [(a["watch_id"], a["reason"]) for a in got] == [(w1, "watchlist-possible")]


def test_candidate_reading_matches(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    st.add_watch("AXJL595", "cand", fuzzy=False)
    got = svc.check(event(st, "AXJL555"), candidates=["AXJL595"])
    assert got and got[0]["reason"] == "watchlist-possible"


def test_unlisted_rule(tmp_path):
    st, svc, n, pub = setup(tmp_path, alert_unlisted=True)
    assert [a["reason"] for a in svc.check(event(st, "ZZZZ999"))] == ["unlisted"]
    assert svc.check(event(st, "AXJL595", record_id="00440")) == []


def test_event_publishes_and_webhook_all(tmp_path):
    st, svc, n, pub = setup(tmp_path, webhook_events="all")
    sent = []
    svc.webhook = type("W", (), {"enabled": lambda self: True, "send": lambda self, t, b, p: sent.append(p)})()
    e = event(st)
    svc.event(e, "new")
    assert pub[-1][0] == "event.new" and sent and sent[0]["event"]["plate"] == "AXJL595"


def test_valid_webhook():
    assert valid_webhook("https://hooks.example.com/x") and valid_webhook("http://192.168.1.5:8123/api/webhook/p")
    assert not valid_webhook("file:///etc/passwd") and not valid_webhook("") and not valid_webhook("javascript:x")


def test_webhook_notifier_posts_json():
    seen = {}
    def handler(req):
        seen["url"] = str(req.url)
        seen["json"] = req.read().decode()
        return httpx.Response(200)
    s = dict(DEFAULT_SETTINGS, webhook_url="https://hooks.example.com/p")
    w = WebhookNotifier(lambda: s, client=httpx.Client(transport=httpx.MockTransport(handler)))
    ok, detail = w.send_sync("Watchlist: AXJL-595", "Stolen", {"plate": "AXJL595"})
    assert ok and seen["url"] == "https://hooks.example.com/p" and '"plate": "AXJL595"' in seen["json"]


def test_mac_notifier_command(monkeypatch):
    calls = []
    monkeypatch.setattr("platescan.alerts.subprocess.Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setattr("platescan.alerts.sys.platform", "darwin")
    s = dict(DEFAULT_SETTINGS, notify_macos=True)
    m = MacNotifier(lambda: s)
    assert m.enabled()
    m.send('Plate "AXJL-595"', "Stolen \\ car", {})
    assert calls[0][0] == "osascript" and 'display notification' in calls[0][2]
    assert '\\"AXJL-595\\"' in calls[0][2]
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_alerts.py -q`
Expected: FAIL (`No module named 'platescan.alerts'`)

- [ ] **Step 3: Implement `platescan/alerts.py`**

```python
"""Watchlist matching and notifications.

Rules are plate patterns with * and ? wildcards. A rule marked fuzzy also fires, as a
"possible" hit, on a read one lookalike character away (or one character the scanner was
unsure of), because a missed stolen car costs more than a second look at a near-miss.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import subprocess
import sys
import threading
from urllib.parse import urlparse

import httpx

from .formats import lookalike_class
from .normalize import clean_plate
from .store import DEFAULT_SETTINGS

log = logging.getLogger("platescan")


def _pattern_key(pattern: str) -> str:
    return "".join(ch for ch in (pattern or "").upper() if ch.isalnum() or ch in "*?")


def pattern_matches(pattern: str, plate: str) -> bool:
    pat = _pattern_key(pattern)
    return bool(pat) and fnmatch.fnmatchcase(clean_plate(plate), pat)


def fuzzy_matches(pattern: str, plate: str, chars=()) -> bool:
    pat, key = _pattern_key(pattern), clean_plate(plate)
    if not pat or "*" in pat or "?" in pat or len(pat) != len(key):
        return False
    diffs = [i for i, (a, b) in enumerate(zip(pat, key)) if a != b]
    if len(diffs) != 1:
        return False
    i = diffs[0]
    unsure = i < len(chars) and chars[i] < 0.9
    return key[i] in lookalike_class(pat[i]) or unsure


def valid_webhook(url: str) -> bool:
    try:
        u = urlparse(url or "")
    except ValueError:
        return False
    return u.scheme in ("http", "https") and bool(u.netloc)


def _osa(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


class MacNotifier:
    def __init__(self, settings) -> None:
        self.settings = settings

    def enabled(self) -> bool:
        return bool(self.settings().get("notify_macos")) and sys.platform == "darwin"

    def send(self, title: str, body: str, payload: dict) -> None:
        script = f'display notification "{_osa(body)}" with title "{_osa(title)}" sound name "Glass"'
        try:
            subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            log.warning("macOS notification failed: %s", e)


class WebhookNotifier:
    def __init__(self, settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.Client(timeout=5.0)

    def enabled(self) -> bool:
        return valid_webhook(self.settings().get("webhook_url", ""))

    def send_sync(self, title: str, body: str, payload: dict) -> tuple[bool, str]:
        url = self.settings().get("webhook_url", "")
        if not valid_webhook(url):
            return False, "webhook URL must start with http:// or https://"
        try:
            r = self._client.post(url, content=json.dumps({"title": title, "body": body, **payload}, default=str),
                                  headers={"Content-Type": "application/json"})
            return r.status_code < 400, f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            return False, str(e)

    def send(self, title: str, body: str, payload: dict) -> None:
        def run():
            ok, detail = self.send_sync(title, body, payload)
            if not ok:
                log.warning("webhook failed: %s", detail)
        threading.Thread(target=run, name="platescan-webhook", daemon=True).start()


class AlertService:
    def __init__(self, store, bus=None, notifiers=None, settings=None) -> None:
        self.store = store
        self.bus = bus
        self.settings = settings or (lambda: DEFAULT_SETTINGS)
        self.notifiers = notifiers if notifiers is not None else [MacNotifier(self.settings)]
        self.webhook = WebhookNotifier(self.settings)
        self._lock = threading.Lock()
        self._fired: set[tuple[int, int | None]] = set()

    def _publish(self, kind: str, data: dict) -> None:
        if self.bus is not None:
            try:
                self.bus.publish(kind, data)
            except Exception as e:  # never break the caller over a UI push
                log.warning("bus publish failed: %s", e)

    def _rules(self, event: dict, chars, candidates) -> list[tuple[int | None, str, str]]:
        plate = event["plate"]
        hits = []
        for w in self.store.list_watch():
            if not w["active"]:
                continue
            if pattern_matches(w["pattern"], plate):
                hits.append((w["id"], "watchlist", w["label"]))
            elif (w["fuzzy"] and fuzzy_matches(w["pattern"], plate, chars)) or \
                    any(pattern_matches(w["pattern"], c) for c in candidates):
                hits.append((w["id"], "watchlist-possible", w["label"]))
        if self.settings().get("alert_unlisted") and not event.get("record_id"):
            hits.append((None, "unlisted", "Not on your list"))
        return hits

    def check(self, event: dict, chars=(), candidates=()) -> list[dict]:
        created = []
        for watch_id, reason, label in self._rules(event, chars, candidates):
            key = (event["id"], watch_id)
            with self._lock:
                if key in self._fired:
                    continue
                self._fired.add(key)
            alert_id = self.store.add_alert(event["id"], watch_id, reason)
            alert = {"id": alert_id, "event_id": event["id"], "watch_id": watch_id, "reason": reason,
                     "label": label, "plate": event["plate"], "display": event.get("display", event["plate"])}
            created.append(alert)
            self._publish("alert", {"alert": alert_id, "event": event, "reason": reason, "label": label,
                                    "watch_id": watch_id})
            title = ("Possible match: " if reason == "watchlist-possible" else "Plate alert: ") + alert["display"]
            body = label or reason
            payload = {"alert": alert, "event": event, "watch_id": watch_id}
            for n in [*self.notifiers, self.webhook]:
                try:
                    if n.enabled():
                        n.send(title, body, payload)
                except Exception as e:
                    log.warning("notifier %s failed: %s", type(n).__name__, e)
        return created

    def event(self, event: dict, kind: str) -> None:
        self._publish(f"event.{kind}", {"event": event})
        if self.settings().get("webhook_events") == "all":
            try:
                if self.webhook.enabled():
                    self.webhook.send(f"Plate {kind}: {event.get('display', event['plate'])}", event.get("source", ""),
                                      {"event": event, "kind": kind})
            except Exception as e:
                log.warning("webhook failed: %s", e)
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_alerts.py -q`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add platescan/alerts.py tests/test_alerts.py
git commit -m "Watchlist alerts: wildcard, lookalike and candidate matching; macOS and webhook notifiers"
```

---

### Task 3: New camera watcher: motion gate, tracks, direction, zone, and callbacks

**Files:**
- Create: `platescan/watcher.py`. The old `platescan/watch.py` stays untouched until Task 8.
- Test: `tests/test_watcher.py`

**Interfaces:**
- Produces:
  - `MotionGate(threshold=0.004, size=160, alpha=0.05)` with `.moved(frame) -> bool`. The
    first frame is always True.
  - `Track` dataclass with:
    - Fields: `id`, `box`, `first_seen`, `last_seen`, `reads`, `frames`, `history`,
      `best`, `best_frame`, `result`, `event_id`, `last_sync`, `frame_w`.
    - `.confirmed`, `.vote() -> PlateRead`, `.agreement() -> (text, n)`,
      `.direction(frame_w) -> str | None`.
  - `Watcher(source, recognizer, *, name="camera", loop=False, max_fps=8.0, min_frames=3, min_conf=0.6, forget_after=3.0, upscale_below=900, zone=None, min_plate_px=0, reverify_s=5.0, motion_threshold=0.004, gate=True, on_confirm=None, on_update=None, on_leave=None, sync_every=2.0)`.
    - `zone` is `[x1, y1, x2, y2]` as fractions of the frame, or None.
    - `on_confirm(track, result, frame, now) -> int | None` returns an event id.
    - `on_update(track, now)` is called at most every `sync_every` seconds per confirmed
      track.
    - `on_leave(track, now)` is called once when a confirmed track is forgotten.
  - `Watcher.process_frame(frame, now=None) -> list[PlateRead]`, `.start()`, `.stop()`,
    `.state() -> dict`, `.jpeg() -> bytes | None`, and
    `.wait_frame(after_seq, timeout) -> tuple[int, bytes | None]`.
  - `Watcher.reads_run` and `Watcher.frames_skipped` counters, for tests and stats.
  - `state()` returns:
    - `name`, `source`, `running`, `connected`, `frames`, `skipped`, `fps`, `frame_ms`,
      `error`, `width`, `height`.
    - `in_view`: a list of `{"track", "plate", "display", "confirmed", "confidence",
      "box", "frames", "first_seen", "dwell", "direction", "event_id", "special_code",
      "match"}`.

- [ ] **Step 1: Write the failing tests** in `tests/test_watcher.py`:

```python
import numpy as np

from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import MockRegistry
from platescan.watcher import MotionGate, Watcher


class ScriptedReader:
    """Returns a scripted sequence of reads, one list per call, and records the flags."""
    def __init__(self, script, repeat_last=False):
        self.script, self.repeat_last, self.calls = list(script), repeat_last, []
    def read(self, image, tiled=False, robust=False, video=False):
        self.calls.append({"robust": robust, "video": video, "shape": image.shape})
        if self.script:
            out = self.script.pop(0)
            if not self.script and self.repeat_last:
                self.script.append(out)
            return out
        return []


def r(text, conf=0.9, box=(10, 10, 90, 34)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


def frame(v=0):
    return np.full((720, 1280, 3), v, np.uint8)


def watcher(script, **kw):
    kw.setdefault("gate", False)
    rec = Recognizer(ScriptedReader(script, kw.pop("repeat_last", False)), MockRegistry())
    return Watcher("test", rec, **kw)


def test_confirms_after_agreeing_frames_and_survives_a_bad_frame():
    seen = []
    w = watcher([[r("ABC1234")], [r("ABC1234")], [r("ABC1Z34", 0.4)], [r("ABC1234")], [r("ABC1234")]],
                min_frames=3, on_confirm=lambda t, res, f, now: seen.append((res.key, now)) or 7)
    for i in range(5):
        w.process_frame(frame(), now=float(i))
    assert seen == [("ABC1234", 3.0)]
    st = w.state()
    assert st["in_view"][0]["confirmed"] is True and st["in_view"][0]["event_id"] == 7 and st["frames"] == 5


def test_does_not_confirm_a_flickering_read():
    seen = []
    w = watcher([[r("AAAA111", 0.5)], [r("BBBB222", 0.5)], [r("CCCC333", 0.5)], [r("AAAA111", 0.5)]],
                on_confirm=lambda *a: seen.append(a))
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    assert seen == []


def test_low_res_frames_are_upscaled_and_boxes_mapped_back():
    w = watcher([[r("ABC1234", box=(20, 20, 180, 68))]], min_frames=1)
    reads = w.process_frame(np.zeros((360, 640, 3), np.uint8), now=0.0)
    assert w.recognizer.reader.calls[0]["shape"][:2] == (720, 1280)
    assert reads[0].box == (10, 10, 90, 34)


def test_zone_and_min_plate_width_filter_reads():
    w = watcher([[r("ABC1234", box=(10, 10, 90, 34)), r("XYZ9876", box=(900, 500, 1000, 530)),
                  r("SMALL12", box=(900, 400, 920, 410))]],
                min_frames=1, zone=[0.5, 0.5, 1.0, 1.0], min_plate_px=40)
    reads = w.process_frame(frame(), now=0.0)
    assert [x.text for x in reads] == ["XYZ9876"]


def test_motion_gate_skips_ocr_on_a_static_confirmed_scene():
    w = watcher([[r("ABC1234")]], repeat_last=True, min_frames=3, gate=True, reverify_s=5.0)
    for i in range(3):                                # three reads confirm the plate
        w.process_frame(frame(), now=float(i) * 0.1)
    runs = w.reads_run
    for i in range(3, 30):                            # static frames for 2.7 s: no OCR
        w.process_frame(frame(), now=float(i) * 0.1)
    assert w.reads_run == runs and w.frames_skipped >= 20
    assert w.state()["in_view"][0]["dwell"] >= 2.6    # last_seen kept fresh while idle
    w.process_frame(frame(), now=6.0)                 # re-verify after reverify_s
    assert w.reads_run == runs + 1


def test_confirmed_tracks_use_the_cheap_read():
    w = watcher([[r("ABC1234")]], repeat_last=True, min_frames=2)
    for i in range(4):
        w.process_frame(frame(), now=float(i))
    flags = [c["robust"] for c in w.recognizer.reader.calls]
    assert flags[:2] == [True, True] and flags[-1] is False


def test_direction_from_track_history():
    growing = [[r("ABC1234", box=(600, 300, 600 + 40 + 10 * i, 320 + 3 * i))] for i in range(8)]
    w = watcher(growing, min_frames=3)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert w.state()["in_view"][0]["direction"] == "approaching"
    moving = [[r("XYZ9876", box=(100 + 60 * i, 300, 180 + 60 * i, 330))] for i in range(8)]
    w = watcher(moving, min_frames=3)
    for i in range(8):
        w.process_frame(frame(), now=float(i))
    assert w.state()["in_view"][0]["direction"] == "left-to-right"


def test_update_is_throttled_and_leave_fires_once():
    updates, leaves = [], []
    w = watcher([[r("ABC1234")]] * 6 + [[]] * 10, min_frames=2, sync_every=2.0, forget_after=1.0,
                on_confirm=lambda *a: 1, on_update=lambda t, now: updates.append(now),
                on_leave=lambda t, now: leaves.append(now))
    for i in range(16):
        w.process_frame(frame(), now=i * 0.5)
    assert len(updates) >= 1 and all(b - a >= 2.0 for a, b in zip(updates, updates[1:]))
    assert len(leaves) == 1 and w.state()["in_view"] == []


def test_motion_gate_unit():
    g = MotionGate()
    a = np.zeros((360, 640, 3), np.uint8)
    assert g.moved(a) is True          # first frame
    assert g.moved(a) is False
    b = a.copy()
    b[100:260, 200:440] = 255
    assert g.moved(b) is True


def test_jpeg_and_wait_frame():
    w = watcher([[r("ABC1234")]], min_frames=1)
    w.process_frame(frame(), now=0.0)
    seq, jpg = w.wait_frame(0, timeout=0.1)
    assert seq >= 1 and jpg[:2] == b"\xff\xd8" and w.jpeg() == jpg
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_watcher.py -q`
Expected: FAIL (`No module named 'platescan.watcher'`)

- [ ] **Step 3: Implement `platescan/watcher.py`**

```python
"""Continuous plate watcher for a fixed camera, a dashcam, a video file, or browser frames.

Per frame: a cheap motion check first. When nothing moved and every plate in view is already
confirmed, OCR is skipped and the parked cars just stay "in view" (re-verified every few
seconds). Otherwise plates are read, matched to tracks, voted across frames, and confirmed
once enough frames agree. Confirmation, periodic updates and departures are reported through
callbacks, so this class knows nothing about the database or the UI.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from pathlib import Path

import cv2
import numpy as np

from .engine import PlateRead, _iou, _overlap_of_smaller, vote_text

log = logging.getLogger("platescan")
_ids = itertools.count(1)


class MotionGate:
    """Fraction of a small blurred grayscale frame that differs from a running background."""

    def __init__(self, threshold: float = 0.004, size: int = 160, alpha: float = 0.05) -> None:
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

    @property
    def confirmed(self) -> bool:
        return self.result is not None

    def vote(self) -> PlateRead:
        return vote_text(self.reads[-25:])

    def agreement(self) -> tuple[str, int]:
        recent = [x.text for x in self.reads[-12:]]
        if not recent:
            return "", 0
        return Counter(recent).most_common(1)[0]

    def direction(self, frame_w: int) -> str | None:
        if len(self.history) < 3:
            return None
        t0, x0, _, a0 = self.history[0]
        t1, x1, _, a1 = self.history[-1]
        ratio = a1 / max(1.0, a0)
        dx = (x1 - x0) / max(1, frame_w)
        if ratio >= 1.35:
            return "approaching"
        if ratio <= 0.75:
            return "leaving"
        if dx >= 0.08:
            return "left-to-right"
        if dx <= -0.08:
            return "right-to-left"
        if t1 - t0 >= 30:
            return "parked"
        return None


class Watcher:
    def __init__(self, source, recognizer, *, name: str = "camera", loop: bool = False, max_fps: float = 8.0,
                 min_frames: int = 3, min_conf: float = 0.6, forget_after: float = 3.0, upscale_below: int = 900,
                 zone=None, min_plate_px: int = 0, reverify_s: float = 5.0, motion_threshold: float = 0.004,
                 gate: bool = True, on_confirm=None, on_update=None, on_leave=None, sync_every: float = 2.0) -> None:
        self.source, self.recognizer, self.name, self.loop = source, recognizer, name, loop
        self.max_fps, self.min_frames, self.min_conf = max_fps, min_frames, min_conf
        self.forget_after, self.upscale_below = forget_after, upscale_below
        self.zone, self.min_plate_px, self.reverify_s = zone, min_plate_px, reverify_s
        self.gate = MotionGate(motion_threshold) if gate else None
        self.on_confirm, self.on_update, self.on_leave, self.sync_every = on_confirm, on_update, on_leave, sync_every
        self._tracks: list[Track] = []
        self._lock = threading.RLock()
        self._frame_cv = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0
        self._jpeg: bytes | None = None
        self._last_full = -1e9
        self._last_encode = -1e9
        self._times: deque[float] = deque(maxlen=40)
        self.frames_seen = self.frames_skipped = self.reads_run = 0
        self.frame_ms = 0.0
        self.error: str | None = None
        self.connected = False
        self.size = (0, 0)

    # -- lifecycle ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> "Watcher":
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"platescan-{self.name}", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        with self._lock:
            now = time.time()
            for t in self._tracks:
                self._leave(t, now)
            self._tracks = []
        self.connected = False

    def _open(self):
        src = self.source
        if isinstance(src, str) and src.isdigit():
            src = int(src)
        cap = cv2.VideoCapture(src)
        return cap if cap.isOpened() else None

    def _is_file(self) -> bool:
        return isinstance(self.source, str) and Path(self.source).exists()

    def _run(self) -> None:
        cap, backoff = None, 1.0
        while not self._stop.is_set():
            if cap is None:
                cap = self._open()
                self.connected = cap is not None
                if cap is None:
                    self.error = f"cannot open {self.source!r}; retrying in {backoff:.0f}s"
                    self._stop.wait(backoff)
                    backoff = min(30.0, backoff * 2)
                    continue
                self.error, backoff = None, 1.0
            ok, frame = cap.read()
            if not ok or frame is None:
                if self._is_file():
                    if self.loop:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    break
                cap.release()
                cap, self.connected = None, False
                self.error = "stream dropped; reconnecting"
                continue
            t0 = time.perf_counter()
            try:
                self.process_frame(frame)
            except Exception as e:  # one bad frame must not stop the camera
                log.exception("frame failed on %s", self.name)
                self.error = f"frame failed: {e}"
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
        now = time.time() if now is None else now
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        self.size = (w, h)
        self.frames_seen += 1
        self._times.append(now)
        moved = self.gate.moved(frame) if self.gate is not None else True
        with self._lock:
            all_confirmed = all(t.confirmed for t in self._tracks)
        if not moved and all_confirmed and now - self._last_full < self.reverify_s:
            self.frames_skipped += 1
            with self._lock:
                for t in self._tracks:
                    t.last_seen = now
                self._sync(now)
                self._publish(frame, now, force=False)
            self.frame_ms = (time.perf_counter() - t0) * 1000
            return []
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
            self._update_tracks(reads, frame, now)
            self._publish(frame, now, force=True)
        self.frame_ms = (time.perf_counter() - t0) * 1000
        return reads

    def _match(self, r: PlateRead) -> Track | None:
        for t in self._tracks:
            if _iou(r.box, t.box) > 0.3 or _overlap_of_smaller(r.box, t.box) > 0.6:
                return t
        # a fast mover can jump further than its own width between frames: same text, nearby
        for t in self._tracks:
            if t.reads and t.reads[-1].text == r.text:
                bw = max(1, t.box[2] - t.box[0])
                if abs((r.box[0] + r.box[2]) / 2 - (t.box[0] + t.box[2]) / 2) < 3 * bw:
                    return t
        return None

    def _update_tracks(self, reads: list[PlateRead], frame: np.ndarray, now: float) -> None:
        keep = []
        for t in self._tracks:
            if now - t.last_seen <= self.forget_after:
                keep.append(t)
            else:
                self._leave(t, now)
        self._tracks = keep
        for r in reads:
            t = self._match(r)
            if t is None:
                t = Track(next(_ids), r.box, now, now)
                self._tracks.append(t)
            t.reads = (t.reads + [r])[-40:]
            t.box, t.last_seen = r.box, now
            t.frame_w = frame.shape[1]
            t.frames += 1
            cx, cy = (r.box[0] + r.box[2]) / 2, (r.box[1] + r.box[3]) / 2
            t.history.append((now, cx, cy, float((r.box[2] - r.box[0]) * (r.box[3] - r.box[1]))))
            if len(t.history) > 60:
                t.history = t.history[:1] + t.history[-59:]
            if not t.confirmed and (t.best is None or r.confidence > t.best.confidence):
                t.best, t.best_frame = r, frame.copy()
            self._maybe_confirm(t, frame, now)
        self._sync(now)

    def _maybe_confirm(self, t: Track, frame: np.ndarray, now: float) -> None:
        if t.confirmed:
            return
        voted = t.vote()
        _, agree = t.agreement()
        if agree < self.min_frames:
            return
        quick = self.recognizer.resolve(voted)
        strong = quick.match is not None and quick.match.kind in ("exact", "corrected")
        if voted.confidence < self.min_conf and not strong:
            return
        evidence = t.best_frame if t.best_frame is not None else frame
        box = t.best.box if t.best is not None else voted.box
        dets = self.recognizer.vehicle_detections(evidence)
        t.result = self.recognizer.resolve(replace(voted, box=box), evidence, dets, attrs=True)
        t.best_frame = None
        t.last_sync = now
        if self.on_confirm:
            try:
                t.event_id = self.on_confirm(t, t.result, evidence, now)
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
        for t in self._tracks:
            x1, y1, x2, y2 = t.box
            color = (61, 179, 242) if t.confirmed else (166, 151, 141)
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
            label = t.result.display if t.confirmed else t.vote().text
            fs = max(0.35, min(0.9, (y2 - y1) / 40.0))
            cv2.putText(out, label, (x1, max(10, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, fs, color,
                        1 if fs < 0.6 else 2, cv2.LINE_AA)
        return out

    def _publish(self, frame: np.ndarray, now: float, force: bool) -> None:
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
            now = self._times[-1] if self._times else time.time()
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
                    "confidence": v.confidence, "box": list(t.box), "frames": t.frames,
                    "first_seen": t.first_seen, "dwell": round(t.last_seen - t.first_seen, 1),
                    "direction": t.direction(self.size[0]), "event_id": t.event_id,
                    "special_code": rec.special_code if rec else None,
                    "match": res.match.kind if res is not None and res.match is not None else None,
                })
            return {"name": self.name, "source": str(self.source), "running": self.running,
                    "connected": self.connected, "frames": self.frames_seen, "skipped": self.frames_skipped,
                    "fps": round(fps, 1), "frame_ms": round(self.frame_ms, 1), "error": self.error,
                    "width": self.size[0], "height": self.size[1], "in_view": in_view}
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_watcher.py -q`
Expected: 10 passed. If `test_motion_gate_skips_ocr_on_a_static_confirmed_scene` fails
because the first static frames count as motion, note that the gate's first call returns
True, and the three confirming frames happen before the static run. Debug with
`w.frames_skipped` and `w.reads_run`. Do not loosen the assertions.

- [ ] **Step 5: Commit**

```bash
git add platescan/watcher.py tests/test_watcher.py
git commit -m "Watcher: motion-gated reads, cheap reads for confirmed scenes, zones, direction, visit callbacks"
```

---

### Task 4: Visit recorder, camera manager, and live sessions

**Files:**
- Create: `platescan/cameras.py`
- Test: `tests/test_cameras.py`

**Interfaces:**
- Consumes: `Watcher`, `Track` (Task 3), `AlertService` (Task 2), `Store` and
  `Recognizer` (Plan 1).
- Produces:
  - `VisitRecorder(store, recognizer, alerts, settings, source="camera", camera_id=None, job_id=None, time_base=None)`
    with:
    - `.confirm(track, result, frame, now) -> int`, which returns the event id. When the
      same plate has a visit at this source and camera within `revisit_gap_s`, that event
      is extended instead of a new one being created. For video sources (`time_base` set),
      event times are `time_base + now` and `video_ts = now`.
    - `.update(track, now)` and `.leave(track, now)`.
    - `.created: list[int]`, the events created by this recorder, in order (for
      live-session responses).
  - `CameraManager(store, make_recognizer, alerts, settings)`, where `make_recognizer()`
    returns a fresh frame-mode `Recognizer`. It provides:
    - Lifecycle: `.start_all()`, `.start(camera_id)`, `.stop(camera_id)`,
      `.restart(camera_id)`, `.shutdown()`.
    - Changes: `.add(name, source, loop=False, enabled=True, config=None) -> dict` (starts
      the camera if enabled), `.update(camera_id, **fields) -> dict` (restarts if running),
      and `.remove(camera_id) -> bool`.
    - Views: `.states() -> list[dict]` (the camera row merged with watcher state and
      `running`), `.watcher(camera_id) -> Watcher | None`.
  - `probe_source(source, timeout=5.0) -> dict` returns
    `{"ok", "width", "height", "error"}`. It opens the source, grabs one frame, and closes
    it, all on a worker thread bounded by `timeout`.
  - `LiveSessions(make_recognizer, store, alerts, settings, ttl=60.0)` with:
    - `.frame(session_id, image, now=None) -> dict` returns
      `{"in_view": [...], "new_events": [event dicts], "ms": float}`.
    - `.expire(now=None) -> int`.
  - Camera `config` keys the manager reads are `zone` (list of 4 fractions),
    `min_plate_px` (int), and `max_fps` (float).

- [ ] **Step 1: Write the failing tests** in `tests/test_cameras.py`:

```python
import time

import cv2
import numpy as np
import pytest

from platescan.alerts import AlertService
from platescan.cameras import CameraManager, LiveSessions, VisitRecorder, probe_source
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.watcher import Watcher


class LoopReader:
    def __init__(self, reads):
        self.reads = reads
    def read(self, image, tiled=False, robust=False, video=False):
        return list(self.reads)


def rd(text="AXJL595", conf=0.95, box=(100, 150, 180, 175)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


@pytest.fixture
def env(tmp_path):
    st = Store(tmp_path / "c.db")
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    reg = CsvRegistry(tmp_path / "plates.csv")
    settings = dict(DEFAULT_SETTINGS, notify_macos=False)
    alerts = AlertService(st, None, [], lambda: settings)
    make = lambda reads=(rd(),): Recognizer(LoopReader(list(reads)), reg, None, lambda: settings)
    return st, alerts, settings, make


def img():
    return np.full((360, 640, 3), 90, np.uint8)


def test_visit_recorder_merges_revisits_within_gap(env):
    st, alerts, settings, make = env
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    w = Watcher("x", rec, gate=False, min_frames=2, on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave,
                forget_after=1.0)
    for i in range(4):
        w.process_frame(img(), now=1000.0 + i)
    [eid] = vr.created
    e = st.get_event(eid)
    assert e["plate"] == "AXJL595" and e["special_code"] == "84CRO" and e["source"] == "camera"
    assert e["camera_id"] == 1 and e["crop_url"] and e["frame_url"]
    w.recognizer.reader.reads = []
    for i in range(4, 8):                                   # car leaves
        w.process_frame(img(), now=1000.0 + i)
    assert st.get_event(eid)["last_seen"] >= 1003.0
    w.recognizer.reader.reads = [rd()]
    for i in range(100, 104):                               # back within 600 s: same visit
        w.process_frame(img(), now=1000.0 + i)
    assert vr.created == [eid] and st.search()[1] == 1
    assert st.get_event(eid)["last_seen"] >= 1102.0
    w.recognizer.reader.reads = []
    for i in range(104, 108):
        w.process_frame(img(), now=1000.0 + i)
    w.recognizer.reader.reads = [rd()]
    for i in range(1000, 1004):                             # back after the gap: a new visit
        w.process_frame(img(), now=1000.0 + i)
    assert len(vr.created) == 2 and st.search()[1] == 2


def test_visit_recorder_raises_alerts(env):
    st, alerts, settings, make = env
    st.add_watch("AXJL*", "Watch me")
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="camera", camera_id=1)
    w = Watcher("x", rec, gate=False, min_frames=2, on_confirm=vr.confirm)
    for i in range(3):
        w.process_frame(img(), now=1000.0 + i)
    assert [a["reason"] for a in st.list_alerts()] == ["watchlist"]


def test_video_time_base(env):
    st, alerts, settings, make = env
    rec = make()
    vr = VisitRecorder(st, rec, alerts, lambda: settings, source="video", job_id=5, time_base=1_000_000.0)
    w = Watcher("v", rec, gate=False, min_frames=2, on_confirm=vr.confirm)
    for i in range(3):
        w.process_frame(img(), now=float(i))
    e = st.get_event(vr.created[0])
    assert e["source"] == "video" and e["job_id"] == 5 and e["video_ts"] == 0.0 and e["first_seen"] == 1_000_000.0


def write_video(path, n=30, size=(320, 240)):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, size)
    for i in range(n):
        vw.write(np.full((size[1], size[0], 3), (i * 7) % 255, np.uint8))
    vw.release()


def test_probe_source(tmp_path):
    write_video(tmp_path / "v.mp4")
    ok = probe_source(str(tmp_path / "v.mp4"))
    assert ok["ok"] and ok["width"] == 320 and ok["height"] == 240
    bad = probe_source(str(tmp_path / "missing.mp4"), timeout=2.0)
    assert not bad["ok"] and bad["error"]


def test_camera_manager_lifecycle(env, tmp_path):
    st, alerts, settings, make = env
    write_video(tmp_path / "v.mp4")
    cm = CameraManager(st, make, alerts, lambda: settings)
    cam = cm.add("Gate", str(tmp_path / "v.mp4"), loop=True, config={"max_fps": 20, "zone": [0, 0, 1, 1]})
    deadline = time.time() + 5
    while time.time() < deadline and not (cm.watcher(cam["id"]) and cm.watcher(cam["id"]).frames_seen > 3):
        time.sleep(0.05)
    [s] = cm.states()
    assert s["name"] == "Gate" and s["running"] and s["frames"] > 3 and s["config"]["zone"] == [0, 0, 1, 1]
    cm.update(cam["id"], name="Front gate", enabled=False)
    assert not cm.states()[0]["running"] and cm.states()[0]["name"] == "Front gate"
    assert cm.remove(cam["id"]) and cm.states() == []
    cm.shutdown()


def test_live_sessions(env):
    st, alerts, settings, make = env
    ls = LiveSessions(make, st, alerts, lambda: settings, ttl=10.0)
    new = []
    for i in range(4):
        out = ls.frame("tab1", img(), now=100.0 + i * 0.2)
        new += out["new_events"]
    assert [e["plate"] for e in new] == ["AXJL595"] and new[0]["source"] == "live"
    assert out["in_view"][0]["confirmed"] is True
    assert ls.expire(now=200.0) == 1
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_cameras.py -q`
Expected: FAIL (`No module named 'platescan.cameras'`)

- [ ] **Step 3: Implement `platescan/cameras.py`**

```python
"""Cameras and sessions: turn watcher tracks into stored visits, run many cameras, and
serve browser-webcam frames through the same tracker."""
from __future__ import annotations

import logging
import threading
import time

import cv2

from .watcher import Watcher

log = logging.getLogger("platescan")


class VisitRecorder:
    """Watcher callbacks -> events. One event per visit: a plate that comes back to the same
    camera within `revisit_gap_s` of its last sighting extends the earlier event."""

    def __init__(self, store, recognizer, alerts, settings, source: str = "camera", camera_id=None,
                 job_id=None, time_base: float | None = None) -> None:
        self.store, self.recognizer, self.alerts, self.settings = store, recognizer, alerts, settings
        self.source, self.camera_id, self.job_id, self.time_base = source, camera_id, job_id, time_base
        self.created: list[int] = []

    def _t(self, now: float) -> float:
        return self.time_base + now if self.time_base is not None else now

    def confirm(self, track, result, frame, now) -> int:
        when = self._t(now)
        first = self._t(track.first_seen)
        gap = float(self.settings().get("revisit_gap_s", 600))
        prev = self.store.recent_visit(result.key, self.source, self.camera_id, since=when - gap)
        if prev is not None and self.source != "video":
            self.store.update_event(prev["id"], last_seen=when, frames=prev["frames"] + track.frames)
            ev = self.store.get_event(prev["id"])
            self.alerts.event(ev, "update")
            return prev["id"]
        video_ts = now if self.time_base is not None else None
        [eid] = self.recognizer.save(self.store, [result], frame, self.source, when=first,
                                     camera_id=self.camera_id, job_id=self.job_id, video_ts=video_ts)
        self.store.update_event(eid, last_seen=when, frames=track.frames,
                                direction=track.direction(frame.shape[1]))
        self.created.append(eid)
        ev = self.store.get_event(eid)
        self.alerts.event(ev, "new")
        self.alerts.check(ev, result.read.chars, [c["plate"] for c in result.candidates])
        return eid

    def update(self, track, now) -> None:
        # last_seen is when the plate was last actually seen, not when this callback fired
        # (on_leave fires forget_after seconds later, and stop() fires on wall-clock time).
        if track.event_id is None:
            return
        self.store.update_event(track.event_id, last_seen=self._t(track.last_seen), frames=track.frames,
                                direction=track.direction(track.frame_w or 1))

    def leave(self, track, now) -> None:
        if track.event_id is None:
            return
        self.update(track, track.last_seen)
        ev = self.store.get_event(track.event_id)
        if ev:
            self.alerts.event(ev, "update")


def probe_source(source: str, timeout: float = 5.0) -> dict:
    out = {"ok": False, "width": 0, "height": 0, "error": "timed out"}

    def run():
        src = int(source) if str(source).isdigit() else source
        cap = cv2.VideoCapture(src)
        try:
            if not cap.isOpened():
                out["error"] = f"cannot open {source!r}"
                return
            ok, frame = cap.read()
            if not ok or frame is None:
                out["error"] = "opened, but no frame arrived"
                return
            out.update(ok=True, width=int(frame.shape[1]), height=int(frame.shape[0]), error=None)
        finally:
            cap.release()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return out


class CameraManager:
    def __init__(self, store, make_recognizer, alerts, settings) -> None:
        self.store, self.make_recognizer, self.alerts, self.settings = store, make_recognizer, alerts, settings
        self._watchers: dict[int, Watcher] = {}
        self._lock = threading.Lock()

    def _build(self, cam: dict) -> Watcher:
        cfg = cam.get("config") or {}
        rec = self.make_recognizer()
        vr = VisitRecorder(self.store, rec, self.alerts, self.settings, "camera", cam["id"])
        return Watcher(cam["source"], rec, name=cam["name"], loop=cam["loop"],
                       max_fps=float(cfg.get("max_fps", 8.0)), zone=cfg.get("zone"),
                       min_plate_px=int(cfg.get("min_plate_px", 0)),
                       on_confirm=vr.confirm, on_update=vr.update, on_leave=vr.leave)

    def start(self, camera_id: int) -> None:
        cam = self.store.get_camera(camera_id)
        if cam is None:
            return
        self.stop(camera_id)
        w = self._build(cam)
        with self._lock:
            self._watchers[camera_id] = w
        w.start()

    def stop(self, camera_id: int) -> None:
        with self._lock:
            w = self._watchers.pop(camera_id, None)
        if w is not None:
            w.stop()

    def restart(self, camera_id: int) -> None:
        self.start(camera_id)

    def start_all(self) -> None:
        for cam in self.store.list_cameras():
            if cam["enabled"]:
                try:
                    self.start(cam["id"])
                except Exception:
                    log.exception("camera %s failed to start", cam["name"])

    def shutdown(self) -> None:
        for cid in list(self._watchers):
            self.stop(cid)

    def add(self, name: str, source: str, loop: bool = False, enabled: bool = True, config=None) -> dict:
        cid = self.store.add_camera(name, source, loop=loop, enabled=enabled, config=config)
        if enabled:
            self.start(cid)
        return self.store.get_camera(cid)

    def update(self, camera_id: int, **fields) -> dict | None:
        self.store.update_camera(camera_id, **fields)
        cam = self.store.get_camera(camera_id)
        if cam is None:
            return None
        if cam["enabled"]:
            self.restart(camera_id)
        else:
            self.stop(camera_id)
        return cam

    def remove(self, camera_id: int) -> bool:
        self.stop(camera_id)
        return self.store.delete_camera(camera_id)

    def watcher(self, camera_id: int) -> Watcher | None:
        with self._lock:
            return self._watchers.get(camera_id)

    def states(self) -> list[dict]:
        out = []
        for cam in self.store.list_cameras():
            w = self.watcher(cam["id"])
            st = w.state() if w else {"running": False, "connected": False, "frames": 0, "skipped": 0, "fps": 0.0,
                                      "frame_ms": 0.0, "error": None, "width": 0, "height": 0, "in_view": []}
            out.append({**cam, **st, "name": cam["name"], "source": cam["source"]})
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
                s = (w, vr, [now], threading.Lock())
                self._sessions[sid] = s
            s[2][0] = now
            return s

    def frame(self, session_id: str, image, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        w, vr, _, lock = self._get(session_id, now)
        with lock:  # process_frame is single-caller; a tab can have two requests in flight
            before = len(vr.created)
            t0 = time.perf_counter()
            w.process_frame(image, now=now)
            ms = round((time.perf_counter() - t0) * 1000, 1)
        new = [self.store.get_event(i) for i in vr.created[before:]]
        return {"in_view": w.state()["in_view"], "new_events": [e for e in new if e], "ms": ms}

    def expire(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            dead = [k for k, (_, _, seen, _) in self._sessions.items() if now - seen[0] > self.ttl]
            for k in dead:
                self._sessions.pop(k)
        return len(dead)
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_cameras.py -q`
Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add platescan/cameras.py tests/test_cameras.py
git commit -m "Visit recorder, multi-camera manager, source probe, and browser live sessions"
```

---

### Task 5: Background video jobs

**Files:**
- Create: `platescan/videojobs.py`
- Test: `tests/test_videojobs.py`

**Interfaces:**
- Consumes: `Watcher`, `VisitRecorder`, and `Store` jobs.
- Produces: `VideoJobs(store, make_recognizer, alerts, settings, upload_dir)` with:
  - `.submit(path, name) -> int`, which returns the job id.
  - `.cancel(job_id) -> bool`.
  - `.wait(job_id, timeout) -> dict`, for tests.
  - `.shutdown()`.
- Jobs run one at a time on a single worker thread. Job rows go through
  `queued → running → done | failed | cancelled`, with `progress` 0..1, `plates`
  (the confirmed count), `duration` (the video's length in seconds), and `finished_at`.
- The uploaded file is deleted when the job ends.
- Frames are sampled at a maximum of 10 fps of video time. Watcher time is the video
  timestamp, and `VisitRecorder(time_base=job start wall time)` gives event times.

- [ ] **Step 1: Write the failing tests** in `tests/test_videojobs.py`:

```python
import cv2
import numpy as np

from platescan.alerts import AlertService
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store
from platescan.videojobs import VideoJobs


class FrameIndexReader:
    """Sees a plate in the middle third of the clip only."""
    def __init__(self):
        self.n = 0
    def read(self, image, tiled=False, robust=False, video=False):
        self.n += 1
        v = int(image[0, 0, 0])
        return [PlateRead("AXJL595", 0.95, (10, 10, 90, 34), (0.95,) * 7)] if 80 <= v < 160 else []


def clip(path, n=60, fps=20):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for i in range(n):
        vw.write(np.full((240, 320, 3), int(i * 240 / n), np.uint8))
    vw.release()


def test_video_job_end_to_end(tmp_path):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    clip(tmp_path / "c.mp4")
    jid = jobs.submit(tmp_path / "c.mp4", "c.mp4")
    job = jobs.wait(jid, timeout=20)
    assert job["status"] == "done" and job["progress"] == 1.0 and job["plates"] == 1
    assert abs(job["duration"] - 3.0) < 0.2
    rows, total = st.search(source="video")
    assert total == 1 and rows[0]["job_id"] == jid and 0.9 <= rows[0]["video_ts"] <= 2.1
    assert not (tmp_path / "c.mp4").exists()
    jobs.shutdown()


def test_bad_video_fails_cleanly(tmp_path):
    st = Store(tmp_path / "v.db")
    s = dict(DEFAULT_SETTINGS)
    jobs = VideoJobs(st, lambda: Recognizer(FrameIndexReader(), None, None, lambda: s),
                     AlertService(st, None, [], lambda: s), lambda: s, tmp_path / "uploads")
    (tmp_path / "bad.mp4").write_bytes(b"not a video")
    job = jobs.wait(jobs.submit(tmp_path / "bad.mp4", "bad.mp4"), timeout=10)
    assert job["status"] == "failed" and job["error"]
    jobs.shutdown()
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_videojobs.py -q`
Expected: FAIL (`No module named 'platescan.videojobs'`)

- [ ] **Step 3: Implement `platescan/videojobs.py`**

```python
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
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_videojobs.py -q`
Expected: 2 passed. `Watcher.stop()` fires `on_leave` for the tracks still open, which
closes each event's `last_seen`.

- [ ] **Step 5: Commit**

```bash
git add platescan/videojobs.py tests/test_videojobs.py
git commit -m "Background video jobs: one event per vehicle with its offset in the clip"
```

---

### Task 6: Services wiring (settings cache, registry, readers, and the retention janitor)

**Files:**
- Create: `platescan/services.py`
- Test: `tests/test_services.py`

**Interfaces:**
- Produces:
  - `Paths(root: Path)` with `.db`, `.media`, `.uploads`, `.plates_csv`, and `.tls`.
    `root` defaults to the project `data/` folder.
  - `Services(paths, photo_reader=None, frame_reader_factory=None, vehicles=None, notifiers=None, start_threads=True)`
    with attributes `.store .bus .alerts .registry .photo .cameras .live .jobs .paths`,
    plus:
    - `.settings() -> dict` (cached) and `.update_settings(patch) -> dict` (writes, then
      refreshes the cache). The patch is validated: `home_regions` must be known codes,
      `min_confidence` must be 0..1, `retention_days` 0..3650 (0 means keep forever),
      `revisit_gap_s` 10..86400, and `webhook_url` empty or http(s). Invalid input raises
      `ValueError`.
    - `.make_frame_recognizer() -> Recognizer`.
    - `.reload_registry()` rebuilds `CsvRegistry` from `paths.plates_csv` (or None when the
      file is missing) and sets it on every recognizer.
    - `.start()`, which starts cameras, the janitor, and live-session expiry, and
      `.stop()`.
    - `.janitor_once(now=None) -> int` prunes events older than `retention_days`.
    - `.vehicle_lookup`: the optional online provider from `vehicle.default_vehicle_lookup()`.
  - `default_services() -> Services`, with real readers:
    `make_reader("photo", min_confidence=0.0, threads=4)` for photos, and
    `make_reader("frame", min_confidence=0.3, threads=2)` per camera.

- [ ] **Step 1: Write the failing tests** in `tests/test_services.py`:

```python
import pytest

from platescan.engine import PlateRead
from platescan.services import Paths, Services


class R:
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead("AXJL595", 0.95, (1, 1, 50, 20), (0.95,) * 7)]


def svc(tmp_path, plates=True):
    if plates:
        (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    return Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                    start_threads=False)


def test_wiring_and_registry_reload(tmp_path):
    s = svc(tmp_path)
    assert s.registry is not None and s.photo.registry is s.registry
    assert s.store.path == tmp_path / "platescan.db"
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n1,ZZZZ-999,CODE1\n")
    s.reload_registry()
    assert s.photo.registry.lookup("ZZZZ999").special_code == "CODE1"
    assert s.make_frame_recognizer().registry is s.registry


def test_no_plate_list_means_no_registry(tmp_path):
    s = svc(tmp_path, plates=False)
    assert s.registry is None and s.photo.registry is None


def test_settings_cache_and_validation(tmp_path):
    s = svc(tmp_path)
    assert s.settings()["retention_days"] == 30
    assert s.update_settings({"retention_days": 7})["retention_days"] == 7
    assert s.settings()["retention_days"] == 7
    for bad in ({"home_regions": ["XX-YY"]}, {"min_confidence": 2}, {"webhook_url": "ftp://x"},
                {"retention_days": -1}, {"revisit_gap_s": 1}):
        with pytest.raises(ValueError):
            s.update_settings(bad)


def test_janitor_prunes_by_retention(tmp_path):
    s = svc(tmp_path)
    s.store.add_event(plate="OLD1234", display="OLD1234", source="photo", first_seen=1000.0)
    s.store.add_event(plate="NEW1234", display="NEW1234", source="photo", first_seen=10 * 86400.0)
    s.update_settings({"retention_days": 5})
    assert s.janitor_once(now=11 * 86400.0) == 1
    s.update_settings({"retention_days": 0})
    assert s.janitor_once(now=1e12) == 0
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_services.py -q`
Expected: FAIL (`No module named 'platescan.services'`)

- [ ] **Step 3: Implement `platescan/services.py`**

```python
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
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_services.py -q`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add platescan/services.py tests/test_services.py
git commit -m "Services: one wiring for store, recognizers, cameras, jobs, alerts, settings and retention"
```

---

### Task 7: JSON API (scan, live, events, plates, stats, watchlist, alerts, cameras, videos, settings, list, exports, SSE)

**Files:**
- Create: `platescan/api/__init__.py`, `platescan/api/deps.py`, `platescan/api/scan.py`,
  `platescan/api/events.py`, `platescan/api/manage.py`, `platescan/api/cameras.py`,
  `platescan/api/stream.py`
- Modify: `platescan/server.py`, which is replaced wholesale (see Step 3)
- Delete: `platescan/watch.py`, `tests/test_watch.py`, `tests/test_server.py`,
  `tests/test_server_lookup.py`. The last two cover the old `/scan`, `/history`, and
  `/lookup` endpoints; `tests/test_api.py` replaces them.
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Services` (Task 6).
- Produces:
  - `create_app(services, static_dir=STATIC, start=False) -> FastAPI`. It stores
    `app.state.services` and, when `start` is true, calls `services.start()` on startup
    and `services.stop()` on shutdown.
  - Endpoints (all JSON unless noted):
    - `GET /api/health` → `{"ok": true, "version", "models": {"photo": [...], "frame": [...]}, "plates_on_list": int|null}`
    - `POST /api/scan` (multipart `image`; query `save=true`) → `{"plates": [PlateResult.to_dict()], "ms", "width", "height", "lookup_error": str|null}`. It saves events with `source="photo"` when `save` is set, and adds `plates[i].lookup` (the online provider's `VehicleInfo.to_dict()`) when a provider is configured, with errors collected in `lookup_error`.
    - `POST /api/live/{session}` (multipart `image`) → `LiveSessions.frame` output.
    - `GET /api/events` (query `q, lookalike, since, until, source, camera_id, listed, alerts_only, limit≤500, offset`) → `{"items", "total"}`.
    - `GET /api/events.csv` and `GET /api/events.jsonl`, with the same filters and up to 100,000 rows.
    - `GET|PATCH|DELETE /api/events/{id}`. `PATCH` takes `{"plate"?, "note"?}`. A plate change keeps the first `original`, sets `corrected`, and re-resolves display, region, and record through `formats.resolve` plus the registry.
    - `GET /api/plates/{plate}` → `store.plate_summary` plus `"watch": [matching watch rules]` and `"record"`. It returns 404 when the plate has never been seen and is not on the list.
    - `GET /api/stats?range=24h|7d|30d` → `store.stats` with 24, 28, or 30 buckets.
    - `GET|POST /api/watchlist`, `PATCH|DELETE /api/watchlist/{id}`.
    - `GET /api/alerts?open=true`, `POST /api/alerts/ack` (`{"id"?}`).
    - `GET|POST /api/cameras`, `GET|PATCH|DELETE /api/cameras/{id}`, `POST /api/cameras/probe` (`{"source"}`), `GET /api/cameras/{id}/frame.jpg`, `GET /api/cameras/{id}/stream.mjpg`.
    - `GET|POST /api/videos` (multipart `video`), `GET|DELETE /api/videos/{id}`. `GET` returns the job plus its events.
    - `GET|PATCH /api/settings` → `{"settings", "regions": region_choices(), "vehicle_lookup": {"provider": str|null}, "storage": {"db_bytes", "media_bytes", "events"}}`. `PATCH` returns 400 on `ValueError`.
    - `DELETE /api/data` deletes all events, alerts, jobs, and media.
    - `GET /api/list` → `{"count", "sample": [first 5 records]}`. `POST /api/list` (multipart `file`, a CSV with `id,plate,special_code` headers) replaces `data/plates.csv` atomically and reloads it; it returns 400 on bad headers.
    - `POST /api/notify/test` → `{"webhook": [ok, detail] | null, "macos": bool}`.
    - `GET /api/export/corrections.zip` returns `labels.csv` (`file,plate,original`) plus each corrected event's crop JPEG.
    - `GET /api/stream` is SSE. It sends `event: <type>\ndata: <json>\n\n` per bus message and a `: ping` comment every 15 s.
    - `GET /media/{path}` serves `paths.media`.
    - `GET /` and the SPA routes `/scan`, `/live`, `/cameras`, `/plates`, `/plates/{p}`, `/watchlist`, `/settings` serve `static/index.html`. `/static/*` is mounted from `static_dir`.
    - `/scan` also has a POST compatibility alias for `/api/scan` without saving, for old scripts.
  - `main()` keeps the `platescan-web` entry point, with `--host`, `--port`, `--camera`, and `--loop`. `--camera` upserts a camera row named after the source (enabled, loop per the flag).

- [ ] **Step 1: Write the failing API tests** in `tests/test_api.py`:

```python
import io
import json
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from platescan.engine import PlateRead
from platescan.server import create_app
from platescan.services import Paths, Services


class R:
    def __init__(self, text="AXJL595", conf=0.95):
        self.text, self.conf = text, conf
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead(self.text, self.conf, (100, 150, 180, 175), (self.conf,) * len(self.text),
                          "Canada", 0.97)]


def jpg(w=320, h=240):
    ok, buf = cv2.imencode(".jpg", np.full((h, w, 3), 90, np.uint8))
    return buf.tobytes()


@pytest.fixture
def app_svc(tmp_path):
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>platescan</title>")
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    app = create_app(s, static_dir=static)
    with TestClient(app) as c:
        yield c, s
    s.stop()


def test_health_and_spa_routes(app_svc):
    c, s = app_svc
    h = c.get("/api/health").json()
    assert h["ok"] is True and h["plates_on_list"] == 1
    for path in ("/", "/scan", "/plates/AXJL595", "/settings"):
        assert c.get(path).status_code == 200 and "platescan" in c.get(path).text


def test_real_static_shell_is_served(tmp_path):
    from platescan.server import STATIC
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    with TestClient(create_app(s)) as c:
        html = c.get("/cameras").text
        assert '<script type="module" src="/static/js/app.js"' in html
        for path in ("/static/app.css", "/static/js/app.js", "/static/js/api.js", "/static/js/ui.js"):
            assert c.get(path).status_code == 200, path
    s.stop()


def test_scan_saves_event_with_media(app_svc):
    c, s = app_svc
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    [p] = r["plates"]
    assert p["plate"] == "AXJL595" and p["display"] == "AXJL-595" and p["record"]["special_code"] == "84CRO"
    assert p["event_id"] and r["width"] == 320
    e = c.get(f"/api/events/{p['event_id']}").json()
    assert e["source"] == "photo" and e["crop_url"]
    assert c.get(e["crop_url"]).status_code == 200


def test_scan_rejects_garbage_and_huge(app_svc):
    c, _ = app_svc
    assert c.post("/api/scan", files={"image": ("a.jpg", b"nope", "image/jpeg")}).status_code == 400
    big = b"\xff\xd8" + b"0" * (25 * 1024 * 1024 + 10)
    assert c.post("/api/scan", files={"image": ("a.jpg", big, "image/jpeg")}).status_code == 413


def test_events_search_export_patch_delete(app_svc):
    c, s = app_svc
    for _ in range(2):
        c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    got = c.get("/api/events", params={"q": "AXJL"}).json()
    assert got["total"] == 2
    csv_text = c.get("/api/events.csv", params={"q": "AXJL"}).text
    assert csv_text.splitlines()[0].startswith("id,plate,display") and len(csv_text.splitlines()) == 3
    lines = c.get("/api/events.jsonl").text.strip().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["plate"] == "AXJL595"
    eid = got["items"][0]["id"]
    e = c.patch(f"/api/events/{eid}", json={"plate": "axjl-596", "note": "fixed"}).json()
    assert e["plate"] == "AXJL596" and e["display"] == "AXJL-596" and e["original"] == "AXJL595"
    assert e["corrected"] is True and e["note"] == "fixed" and e["record_id"] is None
    z = c.get("/api/export/corrections.zip")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    assert c.delete(f"/api/events/{eid}").json() == {"ok": True}
    assert c.get(f"/api/events/{eid}").status_code == 404


def test_plate_summary_and_stats(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    s.store.add_watch("AXJL*", "watched")
    p = c.get("/api/plates/AXJL-595").json()
    assert p["visits"] == 1 and p["record"]["special_code"] == "84CRO" and p["watch"][0]["label"] == "watched"
    assert c.get("/api/plates/ZZZZ999").status_code == 404
    st = c.get("/api/stats", params={"range": "7d"}).json()
    assert st["total"] == 1 and len(st["series"]) == 28


def test_watchlist_and_alert_flow(app_svc):
    c, s = app_svc
    w = c.post("/api/watchlist", json={"pattern": "AXJL*", "label": "Stolen", "fuzzy": True}).json()
    assert w["id"] and c.get("/api/watchlist").json()[0]["pattern"] == "AXJL*"
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["plates"][0]["alerts"][0]["label"] == "Stolen"
    assert len(c.get("/api/alerts", params={"open": True}).json()) == 1
    assert c.post("/api/alerts/ack", json={}).json()["acked"] == 1
    assert c.get("/api/alerts", params={"open": True}).json() == []
    assert c.patch(f"/api/watchlist/{w['id']}", json={"active": False}).json()["active"] is False
    assert c.delete(f"/api/watchlist/{w['id']}").json() == {"ok": True}
    assert c.post("/api/watchlist", json={"pattern": ""}).status_code == 400


def test_live_session_confirms(app_svc):
    c, s = app_svc
    new = []
    for _ in range(4):
        new += c.post("/api/live/tab1", files={"image": ("f.jpg", jpg(), "image/jpeg")}).json()["new_events"]
    assert [e["plate"] for e in new] == ["AXJL595"] and new[0]["source"] == "live"


def test_settings_roundtrip_and_validation(app_svc):
    c, s = app_svc
    g = c.get("/api/settings").json()
    assert g["settings"]["home_regions"] == ["CA-ON"] and any(r["code"] == "US-CA" for r in g["regions"])
    assert "db_bytes" in g["storage"]
    assert c.patch("/api/settings", json={"retention_days": 9}).json()["settings"]["retention_days"] == 9
    assert c.patch("/api/settings", json={"webhook_url": "ftp://x"}).status_code == 400


def test_plate_list_replace(app_svc):
    c, s = app_svc
    assert c.get("/api/list").json()["count"] == 1
    body = b"id,plate,special_code\n1,ZZZZ-999,C1\n2,YYYY-888,C2\n"
    assert c.post("/api/list", files={"file": ("p.csv", body, "text/csv")}).json()["count"] == 2
    assert c.post("/api/list", files={"file": ("p.csv", b"a,b\n1,2\n", "text/csv")}).status_code == 400
    r = c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["plates"][0]["record"] is None                       # AXJL-595 is no longer on the list


def test_cameras_crud_probe_and_frame(app_svc, tmp_path):
    c, s = app_svc
    vid = tmp_path / "v.mp4"
    vw = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for i in range(20):
        vw.write(np.full((240, 320, 3), i * 10, np.uint8))
    vw.release()
    assert c.post("/api/cameras/probe", json={"source": str(vid)}).json()["ok"] is True
    cam = c.post("/api/cameras", json={"name": "Gate", "source": str(vid), "loop": True}).json()
    deadline = time.time() + 5
    while time.time() < deadline and c.get(f"/api/cameras/{cam['id']}/frame.jpg").status_code != 200:
        time.sleep(0.1)
    assert c.get(f"/api/cameras/{cam['id']}/frame.jpg").content[:2] == b"\xff\xd8"
    assert c.get("/api/cameras").json()[0]["running"] is True
    assert c.patch(f"/api/cameras/{cam['id']}", json={"enabled": False}).json()["enabled"] is False
    assert c.delete(f"/api/cameras/{cam['id']}").json() == {"ok": True}
    assert c.post("/api/cameras", json={"name": "", "source": ""}).status_code == 400


def test_video_upload_job(app_svc, tmp_path):
    c, s = app_svc
    vid = tmp_path / "clip.mp4"
    vw = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for i in range(30):
        vw.write(np.full((240, 320, 3), 90, np.uint8))
    vw.release()
    j = c.post("/api/videos", files={"video": ("clip.mp4", vid.read_bytes(), "video/mp4")}).json()
    s.jobs.wait(j["id"], timeout=20)
    got = c.get(f"/api/videos/{j['id']}").json()
    assert got["status"] == "done" and got["events"][0]["plate"] == "AXJL595"
    assert c.get("/api/videos").json()[0]["id"] == j["id"]


def test_sse_stream_delivers_published_events(app_svc):
    c, s = app_svc
    import threading
    def later():
        time.sleep(0.3)
        s.bus.publish("alert", {"plate": "AXJL595"})
    threading.Thread(target=later).start()
    with c.stream("GET", "/api/stream") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("data:"):
                assert json.loads(line[5:])["plate"] == "AXJL595"
                break


def test_delete_all_data(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert c.delete("/api/data").json() == {"ok": True}
    assert c.get("/api/events").json()["total"] == 0
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_api.py -q`
Expected: FAIL (import errors: `create_app` has the wrong signature and `platescan.services`
is not wired to the server)

- [ ] **Step 3: Implement the API.** Replace `platescan/server.py` and create the `api`
  package as follows.

`platescan/api/__init__.py`:

```python
"""JSON API routers. Each module exposes `router`; handlers reach the app's Services
through `deps.services(request)`."""
```

`platescan/api/deps.py`:

```python
from __future__ import annotations

import cv2
import numpy as np
from fastapi import HTTPException, Request, UploadFile

MAX_IMAGE = 25 * 1024 * 1024
MAX_VIDEO = 500 * 1024 * 1024


def services(request: Request):
    return request.app.state.services


async def read_limited(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    return data


def decode_image(data: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Could not decode image. Send a JPEG, PNG, or WebP.")
    return img


def bool_q(v: str | None) -> bool | None:
    if v is None or v == "":
        return None
    return v.lower() in ("1", "true", "yes", "on")
```

`platescan/api/scan.py`:

```python
"""Photo scans and browser-webcam frames."""
from __future__ import annotations

import time

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from .deps import MAX_IMAGE, decode_image, read_limited, services

router = APIRouter()


def _scan(svc, img, save: bool) -> dict:
    t0 = time.perf_counter()
    results = svc.photo.analyze(img, "photo")
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if save and results:
        svc.photo.save(svc.store, results, img, "photo")
        for r in results:
            ev = svc.store.get_event(r.event_id)
            svc.alerts.event(ev, "new")
            r.alerts = svc.alerts.check(ev, r.read.chars, [c["plate"] for c in r.candidates])
    plates = [r.to_dict() for r in results]
    lookup_error = None
    if svc.vehicle_lookup is not None:
        for p in plates:
            try:
                info = svc.vehicle_lookup.lookup(p["plate"])
                p["lookup"] = info.to_dict() if info else None
            except PermissionError as e:
                lookup_error = str(e)
                svc.vehicle_lookup = None  # the key or plan is refused: stop asking this session
                break
    h, w = img.shape[:2]
    return {"plates": plates, "ms": ms, "width": w, "height": h, "lookup_error": lookup_error}


@router.post("/api/scan")
async def scan(request: Request, image: UploadFile = File(...), save: bool = False):
    svc = services(request)
    img = decode_image(await read_limited(image, MAX_IMAGE))
    return await run_in_threadpool(_scan, svc, img, save)


@router.post("/scan")
async def scan_compat(request: Request, image: UploadFile = File(...)):
    """Old endpoint kept for scripts: same as /api/scan without saving."""
    svc = services(request)
    img = decode_image(await read_limited(image, MAX_IMAGE))
    return await run_in_threadpool(_scan, svc, img, False)


@router.post("/api/live/{session}")
async def live(request: Request, session: str, image: UploadFile = File(...)):
    svc = services(request)
    img = decode_image(await read_limited(image, MAX_IMAGE))
    return await run_in_threadpool(svc.live.frame, session[:64], img)
```

`platescan/api/events.py`:

```python
"""History: search, export, per-plate summary, corrections, stats."""
from __future__ import annotations

import csv
import io
import json
import time
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

from .. import formats
from ..alerts import pattern_matches
from ..normalize import clean_plate
from .deps import bool_q, services

router = APIRouter()
EXPORT_COLS = ["id", "plate", "display", "read", "confidence", "region", "country", "source", "camera_id",
               "first_seen", "last_seen", "dwell", "frames", "direction", "match_kind", "record_id", "special_code",
               "vehicle_type", "vehicle_color", "corrected", "original", "note", "crop_url", "frame_url"]
RANGES = {"24h": (86400, 24), "7d": (7 * 86400, 28), "30d": (30 * 86400, 30)}


def _filters(request: Request) -> dict:
    q = request.query_params
    f = {"q": q.get("q", ""), "lookalike": bool(bool_q(q.get("lookalike"))), "source": q.get("source") or None,
         "listed": bool_q(q.get("listed")), "alerts_only": bool(bool_q(q.get("alerts_only")))}
    for k in ("since", "until"):
        if q.get(k):
            f[k] = float(q[k])
    if q.get("camera_id"):
        f["camera_id"] = int(q["camera_id"])
    return f


@router.get("/api/events")
def list_events(request: Request, limit: int = 50, offset: int = 0):
    items, total = services(request).store.search(**_filters(request), limit=min(500, max(1, limit)),
                                                  offset=max(0, offset))
    return {"items": items, "total": total}


@router.get("/api/events.csv", response_class=PlainTextResponse)
def export_csv(request: Request):
    items, _ = services(request).store.search(**_filters(request), limit=100_000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLS)
    for e in items:
        w.writerow(["" if e.get(k) is None else e.get(k) for k in EXPORT_COLS])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="platescan-events.csv"'})


@router.get("/api/events.jsonl")
def export_jsonl(request: Request):
    items, _ = services(request).store.search(**_filters(request), limit=100_000)
    body = "".join(json.dumps(e, default=str) + "\n" for e in items)
    return Response(body, media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="platescan-events.jsonl"'})


@router.get("/api/events/{event_id}")
def get_event(request: Request, event_id: int):
    e = services(request).store.get_event(event_id)
    if e is None:
        raise HTTPException(404, "No such event.")
    return e


@router.patch("/api/events/{event_id}")
async def patch_event(request: Request, event_id: int):
    svc = services(request)
    e = svc.store.get_event(event_id)
    if e is None:
        raise HTTPException(404, "No such event.")
    body = await request.json()
    fields: dict = {}
    if "note" in body:
        fields["note"] = str(body["note"])[:2000]
    if body.get("plate"):
        key = clean_plate(str(body["plate"]))
        if not key or len(key) > 10:
            raise HTTPException(400, "A plate is 1 to 10 letters or digits.")
        if key != e["plate"]:
            res = formats.resolve(key, (1.0,) * len(key), svc.settings()["home_regions"])
            rec = svc.registry.lookup(key) if svc.registry is not None else None
            fields.update(plate=key, display=rec.plate if rec else res.display, region=res.region, corrected=True,
                          original=e["original"] or e["plate"], record_id=rec.record_id if rec else None,
                          special_code=rec.special_code if rec else None, match_kind="exact" if rec else None)
    svc.store.update_event(event_id, **fields)
    ev = svc.store.get_event(event_id)
    svc.alerts.event(ev, "update")
    if "plate" in fields:
        svc.alerts.check(ev)
    return ev


@router.delete("/api/events/{event_id}")
def delete_event(request: Request, event_id: int):
    if not services(request).store.delete_event(event_id):
        raise HTTPException(404, "No such event.")
    return {"ok": True}


@router.get("/api/plates/{plate}")
def plate(request: Request, plate: str):
    svc = services(request)
    key = clean_plate(plate)
    summary = svc.store.plate_summary(key)
    rec = svc.registry.lookup(key) if svc.registry is not None else None
    if summary is None and rec is None:
        raise HTTPException(404, "Never seen, and not on your list.")
    if summary is None:
        summary = {"plate": key, "display": rec.plate, "visits": 0, "events": [], "first_seen": None,
                   "last_seen": None, "avg_dwell": None, "cameras": [], "alerts": 0}
    summary["record"] = rec.to_dict() if rec else None
    summary["watch"] = [w for w in svc.store.list_watch() if w["active"] and pattern_matches(w["pattern"], key)]
    return summary


@router.get("/api/stats")
def stats(request: Request, range: str = "24h"):
    span, buckets = RANGES.get(range, RANGES["24h"])
    now = time.time()
    return services(request).store.stats(since=now - span, until=now, buckets=buckets)


@router.get("/api/export/corrections.zip")
def corrections(request: Request):
    svc = services(request)
    buf = io.BytesIO()
    labels = io.StringIO()
    w = csv.writer(labels)
    w.writerow(["file", "plate", "original"])
    offset = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        while True:
            items, total = svc.store.search(limit=500, offset=offset)
            for e in items:
                if e["corrected"] and e["crop_path"]:
                    p = svc.store.media_dir / e["crop_path"]
                    if p.exists():
                        name = f"crops/{e['id']}.jpg"
                        z.write(p, name)
                        w.writerow([name, e["plate"], e["original"] or ""])
            offset += 500
            if offset >= total:
                break
        z.writestr("labels.csv", labels.getvalue())
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="platescan-corrections.zip"'})
```

`platescan/api/manage.py`:

```python
"""Watchlist, alerts, settings, the plate list, notifications, and data deletion."""
from __future__ import annotations

import csv
import io
import os
import tempfile
import time

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from ..formats import region_choices
from .deps import read_limited, services

router = APIRouter()


@router.get("/api/watchlist")
def watchlist(request: Request):
    return services(request).store.list_watch()


@router.post("/api/watchlist")
async def add_watch(request: Request):
    svc = services(request)
    body = await request.json()
    pattern = "".join(ch for ch in str(body.get("pattern", "")).upper() if ch.isalnum() or ch in "*?")
    if not pattern or pattern.strip("*?") == "":
        raise HTTPException(400, "Enter a plate or a pattern with at least one letter or digit.")
    wid = svc.store.add_watch(pattern, str(body.get("label", ""))[:80], bool(body.get("fuzzy", True)))
    return next(w for w in svc.store.list_watch() if w["id"] == wid)


@router.patch("/api/watchlist/{watch_id}")
async def patch_watch(request: Request, watch_id: int):
    svc = services(request)
    body = await request.json()
    svc.store.update_watch(watch_id, **{k: body[k] for k in ("label", "fuzzy", "active") if k in body})
    w = next((w for w in svc.store.list_watch() if w["id"] == watch_id), None)
    if w is None:
        raise HTTPException(404, "No such rule.")
    return w


@router.delete("/api/watchlist/{watch_id}")
def delete_watch(request: Request, watch_id: int):
    if not services(request).store.delete_watch(watch_id):
        raise HTTPException(404, "No such rule.")
    return {"ok": True}


@router.get("/api/alerts")
def alerts(request: Request, open: bool = False, limit: int = 100):
    return services(request).store.list_alerts(unacked_only=open, limit=min(500, limit))


@router.post("/api/alerts/ack")
async def ack(request: Request):
    body = await request.json() if await request.body() else {}
    n = services(request).store.ack_alert(body.get("id"))
    services(request).bus.publish("alerts.ack", {"id": body.get("id")})
    return {"acked": n}


def _dir_bytes(path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _settings_payload(svc) -> dict:
    db = svc.store.path
    db_bytes = sum(p.stat().st_size for p in db.parent.glob(db.name + "*") if p.exists())
    return {"settings": svc.settings(), "regions": region_choices(),
            "vehicle_lookup": {"provider": type(svc.vehicle_lookup).__name__ if svc.vehicle_lookup else None},
            "storage": {"db_bytes": db_bytes, "media_bytes": _dir_bytes(svc.store.media_dir),
                        "events": svc.store.search(limit=1)[1]}}


@router.get("/api/settings")
def get_settings(request: Request):
    return _settings_payload(services(request))


@router.patch("/api/settings")
async def patch_settings(request: Request):
    svc = services(request)
    try:
        svc.update_settings(await request.json())
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    svc.bus.publish("settings", {})
    return _settings_payload(svc)


@router.delete("/api/data")
def delete_data(request: Request):
    services(request).store.delete_all()
    services(request).bus.publish("data.cleared", {})
    return {"ok": True}


@router.get("/api/list")
def plate_list(request: Request):
    reg = services(request).registry
    if reg is None:
        return {"count": 0, "sample": []}
    return {"count": len(reg), "sample": [r.to_dict() for r in list(reg.records())[:5]]}


@router.post("/api/list")
async def replace_list(request: Request, file: UploadFile = File(...)):
    svc = services(request)
    data = await read_limited(file, 20 * 1024 * 1024)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The list must be a UTF-8 CSV file.")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or not {"id", "plate", "special_code"} <= set(rows[0].keys()):
        raise HTTPException(400, "The CSV needs the columns id, plate, special_code.")
    target = svc.paths.plates_csv
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".csv")
    with os.fdopen(fd, "w", newline="") as f:
        f.write(text)
    os.replace(tmp, target)
    svc.reload_registry()
    svc.bus.publish("list", {"count": len(svc.registry)})
    return {"count": len(svc.registry), "sample": [r.to_dict() for r in list(svc.registry.records())[:5]]}


@router.post("/api/notify/test")
def notify_test(request: Request):
    svc = services(request)
    payload = {"test": True, "time": time.time()}
    web = svc.alerts.webhook.send_sync("platescan test", "If you can read this, alerts reach you.", payload) \
        if svc.alerts.webhook.enabled() else None
    mac = False
    for n in svc.alerts.notifiers:
        if n.enabled():
            n.send("platescan test", "If you can read this, alerts reach you.", payload)
            mac = True
    svc.bus.publish("alert", {"test": True, "label": "Test alert", "event": {"display": "TEST-123", "plate": "TEST123"}})
    return {"webhook": list(web) if web else None, "macos": mac}
```

`platescan/api/cameras.py`:

```python
"""Cameras (CRUD, probe, stills, MJPEG) and uploaded video jobs."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse

from ..cameras import probe_source
from .deps import MAX_VIDEO, services

router = APIRouter()


def _clean_config(cfg) -> dict:
    cfg = dict(cfg or {})
    out = {}
    if cfg.get("zone"):
        z = [float(v) for v in cfg["zone"]]
        if len(z) != 4 or not (0 <= z[0] < z[2] <= 1 and 0 <= z[1] < z[3] <= 1):
            raise HTTPException(400, "zone must be [x1, y1, x2, y2] fractions with x1<x2 and y1<y2.")
        out["zone"] = z
    if cfg.get("min_plate_px") not in (None, ""):
        out["min_plate_px"] = max(0, int(cfg["min_plate_px"]))
    if cfg.get("max_fps") not in (None, ""):
        out["max_fps"] = min(30.0, max(1.0, float(cfg["max_fps"])))
    return out


@router.get("/api/cameras")
def cameras(request: Request):
    return services(request).cameras.states()


@router.post("/api/cameras")
async def add_camera(request: Request):
    svc = services(request)
    body = await request.json()
    name, source = str(body.get("name", "")).strip(), str(body.get("source", "")).strip()
    if not name or not source:
        raise HTTPException(400, "A camera needs a name and a source.")
    cam = await run_in_threadpool(svc.cameras.add, name[:60], source, bool(body.get("loop")),
                                  bool(body.get("enabled", True)), _clean_config(body.get("config")))
    return cam


@router.get("/api/cameras/{camera_id}")
def get_camera(request: Request, camera_id: int):
    s = next((c for c in services(request).cameras.states() if c["id"] == camera_id), None)
    if s is None:
        raise HTTPException(404, "No such camera.")
    return s


@router.patch("/api/cameras/{camera_id}")
async def patch_camera(request: Request, camera_id: int):
    svc = services(request)
    body = await request.json()
    fields = {k: body[k] for k in ("name", "source", "enabled", "loop") if k in body}
    if "config" in body:
        fields["config"] = _clean_config(body["config"])
    cam = await run_in_threadpool(lambda: svc.cameras.update(camera_id, **fields))
    if cam is None:
        raise HTTPException(404, "No such camera.")
    return cam


@router.delete("/api/cameras/{camera_id}")
async def delete_camera(request: Request, camera_id: int):
    if not await run_in_threadpool(services(request).cameras.remove, camera_id):
        raise HTTPException(404, "No such camera.")
    return {"ok": True}


@router.post("/api/cameras/probe")
async def probe(request: Request):
    body = await request.json()
    source = str(body.get("source", "")).strip()
    if not source:
        raise HTTPException(400, "Enter a camera index, a stream URL, or a video file path.")
    return await run_in_threadpool(probe_source, source)


@router.get("/api/cameras/{camera_id}/frame.jpg")
def frame(request: Request, camera_id: int):
    w = services(request).cameras.watcher(camera_id)
    if w is None or w.jpeg() is None:
        raise HTTPException(404, "No frame yet.")
    return Response(w.jpeg(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/api/cameras/{camera_id}/stream.mjpg")
async def mjpeg(request: Request, camera_id: int):
    svc = services(request)
    if svc.cameras.watcher(camera_id) is None:
        raise HTTPException(404, "Camera is not running.")

    async def gen():
        seq = 0
        while not await request.is_disconnected():
            w = svc.cameras.watcher(camera_id)
            if w is None:
                break
            seq, jpg = await run_in_threadpool(w.wait_frame, seq, 1.0)
            if jpg:
                yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode() + \
                      b"\r\n\r\n" + jpg + b"\r\n"
            await asyncio.sleep(0)

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@router.get("/api/videos")
def videos(request: Request):
    return services(request).store.list_jobs(limit=50)


@router.post("/api/videos")
async def upload_video(request: Request, video: UploadFile = File(...)):
    svc = services(request)
    svc.paths.uploads.mkdir(parents=True, exist_ok=True)
    name = (video.filename or "video").replace("/", "_")[:120]
    dest = svc.paths.uploads / f"{int(time.time() * 1000)}-{name}"
    size = 0
    with dest.open("wb") as f:
        while chunk := await video.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_VIDEO:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "Videos are limited to 500 MB.")
            f.write(chunk)
    jid = svc.jobs.submit(dest, name)
    return svc.store.get_job(jid)


@router.get("/api/videos/{job_id}")
def get_video(request: Request, job_id: int):
    svc = services(request)
    job = svc.store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "No such video job.")
    events = [e for e in svc.store.search(source="video", limit=500)[0] if e["job_id"] == job_id]
    events.sort(key=lambda e: e["video_ts"] or 0)
    return {**job, "events": events}


@router.delete("/api/videos/{job_id}")
def cancel_video(request: Request, job_id: int):
    return {"ok": services(request).jobs.cancel(job_id)}
```

`platescan/api/stream.py`:

```python
"""Server-Sent Events: every bus message, plus a keep-alive comment every 15 s."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .deps import services

router = APIRouter()


@router.get("/api/stream")
async def stream(request: Request):
    bus = services(request).bus

    async def gen():
        async with bus.subscribe() as q:
            yield ": connected\n\n"
            while not await request.is_disconnected():
                try:
                    msg = await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'], default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
```

`platescan/server.py` (full replacement):

```python
"""Web app: JSON API under /api, media under /media, and the single-page UI."""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import cameras, events, manage, scan, stream

STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/", "/scan", "/live", "/cameras", "/plates", "/watchlist", "/settings"]


def create_app(services, static_dir: Path = STATIC, start: bool = False) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app):
        if start:
            services.start()
        try:
            yield
        finally:
            if start:
                services.stop()

    app = FastAPI(title="platescan", version=__version__, lifespan=lifespan)
    app.state.services = services
    for r in (scan.router, events.router, manage.router, cameras.router, stream.router):
        app.include_router(r)

    @app.get("/api/health")
    def health():
        from . import engine
        return {"ok": True, "version": __version__,
                "models": {"photo": list(getattr(engine, "PHOTO_MODELS", (engine.DETECTOR, engine.OCR))),
                           "frame": list(getattr(engine, "FRAME_MODELS", (engine.DETECTOR, engine.OCR)))},
                "plates_on_list": len(services.registry) if services.registry is not None else None}

    services.paths.media.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=services.paths.media), name="media")
    if (static_dir / "assets").exists():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")
    elif static_dir.exists():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

    def index():
        f = static_dir / "index.html"
        if not f.exists():
            raise HTTPException(404, "UI not built")
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    for path in SPA_ROUTES:
        app.add_api_route(path, index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/plates/{plate}", lambda plate: index(), methods=["GET"], include_in_schema=False)
    return app


def main() -> None:
    import argparse

    import uvicorn

    from .services import default_services

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--camera", help="add (or update) a camera: USB index (0), RTSP/HTTP URL, or a video file")
    ap.add_argument("--loop", action="store_true", help="loop a video file camera (demo)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    svc = default_services()
    if args.camera:
        existing = next((c for c in svc.store.list_cameras() if c["source"] == args.camera), None)
        if existing:
            svc.store.update_camera(existing["id"], enabled=True, loop=args.loop)
        else:
            svc.store.add_camera(Path(args.camera).name if not args.camera.isdigit() else f"Camera {args.camera}",
                                 args.camera, loop=args.loop)
    app = create_app(svc, start=True)
    print(f"platescan running at http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
```

Also set `__version__ = "0.2.0"` in `platescan/__init__.py` (keeping its docstring) and
bump `version = "0.2.0"` in `pyproject.toml`. Add `python-dotenv>=1.0` to
`pyproject.toml`'s dependencies, because `vehicle.py` imports it (spec problem #11), and
run `uv sync`.

Delete `platescan/watch.py`, `tests/test_watch.py`, `tests/test_server.py`, and
`tests/test_server_lookup.py`. Their behaviours are covered by `tests/test_watcher.py`,
`tests/test_cameras.py`, and `tests/test_api.py`. Update `scripts/bench_video.py` to drive
`platescan.watcher.Watcher` with a
`Recognizer(make_reader("frame", min_confidence=0.3), CsvRegistry("data/plates.csv"))`
and an `on_confirm` that collects `result.key`. Also add a `--cpu` column that reports
process CPU seconds per video-second (`time.process_time()`) and the fraction of frames
skipped.

- [ ] **Step 4: Run all the tests**

Run: `uv run pytest -q`
Expected: all pass. The camera test in `test_api.py` starts a real watcher thread on a tiny
generated video. It uses the fake reader, so it takes about 1 s.

- [ ] **Step 5: Commit**

```bash
git add -A platescan tests scripts pyproject.toml uv.lock
git commit -m "JSON API over Services: scan, live, events, plates, stats, watchlist, alerts, cameras, videos, settings, list, exports, SSE"
```

---

### Task 8: Verify the CPU fix and camera accuracy on the demo videos

**Files:**
- Modify: `scripts/bench_video.py` (from Task 7), if needed
- Create: `docs/superpowers/plans/cpu-and-video-results.md`

- [ ] **Step 1: Measure the new watcher.** Run
  `uv run python scripts/bench_video.py samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4`
  and record, per video: confirmed/10, wrong reads, ms per processed frame, CPU seconds
  per video-second, and the skipped-frame fraction.

- [ ] **Step 2: Measure the old watcher for comparison.** Check out the pre-overhaul
  watcher into a temporary directory, without touching the working tree:

```bash
mkdir -p /tmp/platescan-old && git archive main platescan | tar -x -C /tmp/platescan-old
```

  Then run a small script that times `process_frame` over `samples/lot.mp4` looped three
  times, using `time.process_time()` around each call. Run it with
  `sys.path.insert(0, "/tmp/platescan-old")` and
  `Watcher(path, PlateReader(min_confidence=0.3), CsvRegistry("data/plates.csv"))`.
  Record CPU seconds per video-second.

- [ ] **Step 3: Acceptance.**
  - On the looped static lot scene, CPU per video-second is at least 80% lower than the
    old watcher's.
  - Each video still confirms at least 9/10 plates, with no wrong confirmed plates beyond
    the known `AXJL555` → `AXJL595` list snap.
  - If the CPU target is missed, raise `MotionGate.threshold` in steps (0.004 → 0.006 →
    0.01) until it is met, while keeping 9/10 on `lot.mp4`. Record every value tried.

- [ ] **Step 4: Commit the results file.**

```bash
git add docs/superpowers/plans/cpu-and-video-results.md scripts/bench_video.py platescan/watcher.py
git commit -m "Measure watcher CPU and video accuracy before/after the overhaul"
```

---

## Self-review

- **Spec coverage.**
  - **Camera watcher section:** motion gate (Task 3), frame rate and threads (Tasks 3 and
    6), visit merge (Task 4), direction (Task 3), dwell (Tasks 3 and 4: `in_view.dwell`
    and event `last_seen`), evidence (Tasks 3 and 4: best frame, `save_media`), streaming
    (Task 7: MJPEG and SSE), CameraManager (Task 4), `--camera` upsert (Task 7).
  - **Alerts section:** rules, fuzzy matching, and the unlisted rule (Task 2); notifiers:
    SSE via bus, macOS, webhook, and test send (Tasks 2 and 7).
  - **Error handling:** camera backoff (Task 3); media failure keeps the event (Plan 1);
    the vehicle lookup provider is disabled after a plan error (Task 7); video job failure
    states (Task 5).
  - **Problem list:** item 1, CPU (Tasks 3 and 8); item 4, duplicate rows (Task 4);
    item 8, cameras (Tasks 4 and 7); item 9, alerts (Task 2); item 11, dotenv (Task 7).
  - **Additions:** zone and minimum plate size (Tasks 3, 4, and 7), occupancy (`in_view`
    per camera), the corrections dataset and JSONL export (Task 7).
  - **Not in this plan:** the UI (Plan 3), and the CLI and LAN security (Plan 4).
- **Types.**
  - Watcher callbacks: `on_confirm(track, result, frame, now) -> event_id`. VisitRecorder
    implements exactly `confirm/update/leave` with those arities.
  - `Services.make_frame_recognizer` feeds `CameraManager`, `LiveSessions`, and
    `VideoJobs`.
  - `AlertService.check(event, chars, candidates)` is called with the same arguments in
    `VisitRecorder.confirm`, `api/scan._scan`, and `api/events.patch_event`.
