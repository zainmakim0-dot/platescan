"""Camera health and the heartbeat.

A camera that has been failing (not connected, or reporting an error) for OFFLINE_AFTER_S raises
one "camera offline" notification per outage (Mac notifications, the webhook outbox and the
app's live stream) and one "back online" when it recovers. These are system events, not a
person's actions, so they are logged, not audited.

The optional heartbeat (`heartbeat_minutes`, 0 = off) posts {"type": "heartbeat", ...} to the
webhook so a remote monitor notices when a site goes quiet.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("platescan")

OFFLINE_AFTER_S = 120.0
CHECK_EVERY_S = 10.0


def _camera(st: dict) -> dict:
    """What a notification says about a camera: never its source address."""
    return {"id": st["id"], "name": st["name"], "enabled": bool(st.get("enabled")),
            "running": bool(st.get("running")), "connected": bool(st.get("connected")), "error": st.get("error")}


class CameraHealth:
    def __init__(self, cameras, alerts, settings, clock=time.time, offline_after: float = OFFLINE_AFTER_S) -> None:
        self.cameras, self.alerts, self.settings = cameras, alerts, settings
        self.clock, self.offline_after = clock, offline_after
        self._failing_since: dict[int, float] = {}
        self._down: set[int] = set()
        self._last_heartbeat: float | None = None
        self._lock = threading.Lock()

    def check(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        states = self.cameras.states()
        with self._lock:
            seen = set()
            for st in states:
                cid = st["id"]
                if not (st.get("enabled") and st.get("running")):
                    continue  # turned off (or not allowed to run): not an outage
                seen.add(cid)
                failing = not st.get("connected") or bool(st.get("error"))
                if failing:
                    since = self._failing_since.setdefault(cid, now)
                    if cid not in self._down and now - since >= self.offline_after:
                        self._down.add(cid)
                        self._notify("camera_offline", f"Camera offline: {st['name']}",
                                     f"{st['name']} has not worked for {int((now - since) // 60)} minutes.",
                                     _camera(st), since)
                else:
                    self._failing_since.pop(cid, None)
                    if cid in self._down:
                        self._down.discard(cid)
                        self._notify("camera_online", f"Camera back online: {st['name']}",
                                     f"{st['name']} is working again.", _camera(st), now)
            for cid in set(self._failing_since) - seen:  # removed or switched off: forget quietly
                self._failing_since.pop(cid, None)
                self._down.discard(cid)
        self.heartbeat(now, states)

    def _notify(self, kind: str, title: str, body: str, camera: dict, since: float) -> None:
        log.warning("%s", title) if kind == "camera_offline" else log.info("%s", title)
        self.alerts.system(kind, title, body, {"type": kind, "camera": camera, "since": since})

    def heartbeat(self, now: float, states: list[dict] | None = None) -> bool:
        """Post a heartbeat to the webhook when one is due. True when one was queued."""
        settings = self.settings()
        minutes = int(settings.get("heartbeat_minutes") or 0)
        if minutes <= 0 or not self.alerts.webhook.enabled():
            return False
        if self._last_heartbeat is not None and now - self._last_heartbeat < minutes * 60:
            return False
        self._last_heartbeat = now
        states = self.cameras.states() if states is None else states
        site = settings.get("operator_name") or ""
        self.alerts.webhook.send("Heartbeat", site or "platescan",
                                 {"type": "heartbeat", "site": site, "at": now,
                                  "cameras": [_camera(st) for st in states]})
        return True
