"""Watchlist matching and notifications.

Rules are plate patterns with * and ? wildcards. A rule marked fuzzy also fires, as a
"possible" hit, on a read one lookalike character away (or one character the scanner was
unsure of), because a missed stolen car costs more than a second look at a near-miss.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import re
import subprocess
import sys
import threading
from urllib.parse import urlparse, urlsplit

import httpx

from .formats import lookalike_class
from .normalize import clean_plate
from .outbox import KEEP_DEAD_S, WebhookOutbox
from .store import ALERT_NOTICE, DEFAULT_SETTINGS

log = logging.getLogger("platescan")

# Every alert is a machine read until a person compares the photo with the plate: it says so
# wherever it goes (the API, the app's live stream, Mac notifications, the webhook).
NOTICE = ALERT_NOTICE  # "Unverified machine read — compare the photo with the plate before acting."
UNLISTED_LABEL = "Unlisted plate"  # the app's own word for it (static/js/ui.js REASONS)
OUTCOMES = ("confirmed", "misread", "dismissed")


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


def _redact(text: str, url: str) -> str:
    """`text` without the webhook address, as given or as httpx writes it, or its path and
    query on their own: a webhook URL often carries a token, and this text gets logged."""
    try:
        forms = [url, str(httpx.URL(url))]
    except Exception:
        forms = [url]
    for form in list(forms):
        u = urlsplit(form)
        forms += [u.path + (f"?{u.query}" if u.query else ""), u.query, u.path]
    for secret in sorted({f for f in forms if len(f) > 1}, key=len, reverse=True):
        text = text.replace(secret, "…")
    return text


def valid_webhook(url: str) -> bool:
    try:
        u = urlparse(url or "")
    except ValueError:
        return False
    return u.scheme in ("http", "https") and bool(u.netloc)


_CONTROL = re.compile(r"[\x00-\x1f]")


def _osa(s: str) -> str:
    # Control characters (newlines, carriage returns, ...) would otherwise break out of the
    # quoted AppleScript string literal, since they aren't neutralised by escaping quotes/backslashes.
    s = _CONTROL.sub(" ", s)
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
        self.outbox: WebhookOutbox | None = None  # AlertService gives it one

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
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            return False, _redact(str(e), url) or type(e).__name__

    def deliver(self, content: str, url: str | None = None) -> tuple[bool, str]:
        """One attempt to post an already-encoded body to `url` (the outbox passes the address
        it checked the row against; else the one set now): (ok, a plain sentence). Never the
        exception's text, which can name hosts, addresses and parts of the URL; and the
        sentence is redacted against the address anyway, since it is logged and shown."""
        url = self.settings().get("webhook_url", "") if url is None else url
        if not url:
            return False, "No webhook address is set."
        if not valid_webhook(url):
            return False, "The webhook address must start with http:// or https://."
        try:
            r = self._client.post(url, content=content, headers={"Content-Type": "application/json"})
        except httpx.TimeoutException:
            return False, "Timed out."
        except (httpx.HTTPError, httpx.InvalidURL):
            return False, "Couldn't connect."
        return r.status_code < 400, _redact(f"The webhook answered HTTP {r.status_code}.", url)

    def test_sync(self, title: str, body: str, payload: dict) -> tuple[bool, str]:
        """For a person pressing "Send a test": sent now, not queued."""
        return self.deliver(json.dumps({"title": title, "body": body, **payload}, default=str))

    def send(self, title: str, body: str, payload: dict) -> None:
        """Queued in the outbox; its worker delivers and retries. (Without one, a single try.)"""
        if self.outbox is not None:
            self.outbox.enqueue(title, body, payload)
            return
        ok, detail = self.test_sync(title, body, payload)
        if not ok:
            log.warning("webhook failed: %s", detail)


class AlertService:
    def __init__(self, store, bus=None, notifiers=None, settings=None) -> None:
        self.store = store
        self.bus = bus
        self.settings = settings or (lambda: DEFAULT_SETTINGS)
        self.notifiers = notifiers if notifiers is not None else [MacNotifier(self.settings)]
        self.webhook = WebhookNotifier(self.settings)
        self.webhook.outbox = self.outbox = WebhookOutbox(
            store, self.webhook.deliver, keep_dead=self._keep_dead,
            destination=lambda: self.settings().get("webhook_url", "") or "")
        self._lock = threading.Lock()

    def _keep_dead(self) -> float:
        """Seconds a webhook that gave up is kept: a week, or retention_days when that is less
        (it carries the read, which retention would have deleted by then)."""
        try:
            days = float(self.settings().get("retention_days", 30))
        except (TypeError, ValueError):
            days = 30.0
        return KEEP_DEAD_S if days <= 0 else min(KEEP_DEAD_S, days * 86400)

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
            hits.append((None, "unlisted", UNLISTED_LABEL))
        return hits

    def check(self, event: dict, chars=(), candidates=()) -> list[dict]:
        created = []
        try:
            rules = self._rules(event, chars, candidates)
        except Exception:
            log.exception("alert rule evaluation failed for event %s", event.get("id"))
            return created
        for watch_id, reason, label in rules:
            try:
                with self._lock:
                    # The store is the source of truth for "already alerted": only mark a rule
                    # fired once the insert actually lands, so a failed insert can be retried.
                    if self.store.alert_exists(event["id"], watch_id):
                        continue
                    alert_id = self.store.add_alert(event["id"], watch_id, reason)
            except Exception:
                log.exception("failed to record alert for event %s watch %s", event.get("id"), watch_id)
                continue
            alert = {"id": alert_id, "event_id": event["id"], "watch_id": watch_id, "reason": reason,
                     "label": label, "plate": event["plate"], "display": event.get("display", event["plate"]),
                     "verified": False, "notice": NOTICE}
            created.append(alert)
            self._publish("alert", {"alert": alert_id, "event": event, "reason": reason, "label": label,
                                    "watch_id": watch_id, "verified": False, "notice": NOTICE})
            title = ("Possible match: " if reason == "watchlist-possible" else "Plate alert: ") + alert["display"]
            body = f"{label or reason}. {NOTICE}"
            payload = {"alert": alert, "event": event, "watch_id": watch_id, "verified": False, "notice": NOTICE}
            for n in [*self.notifiers, self.webhook]:
                try:
                    if n.enabled():
                        n.send(title, body, payload)
                except Exception:
                    log.exception("notifier %s failed", type(n).__name__)
        return created

    def system(self, kind: str, title: str, body: str, payload: dict) -> None:
        """A system event (a camera offline or back online): the app's live stream, the Mac
        notifiers and the webhook outbox, like an alert, but nothing is stored as an alert."""
        self._publish(kind.replace("_", "."), {"title": title, "body": body, **payload})
        for n in [*self.notifiers, self.webhook]:
            try:
                if n.enabled():
                    n.send(title, body, payload)
            except Exception:
                log.exception("notifier %s failed", type(n).__name__)

    def event(self, event: dict, kind: str) -> None:
        self._publish(f"event.{kind}", {"event": event})
        try:
            if self.settings().get("webhook_events") == "all" and self.webhook.enabled():
                self.webhook.send(f"Plate {kind}: {event.get('display', event['plate'])}", event.get("source", ""),
                                  {"event": event, "kind": kind})
        except Exception:
            log.exception("event webhook failed for event %s", event.get("id"))
