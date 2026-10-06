"""The audit log: who looked at or changed what, when, from where, and why.

California Civ. Code 1798.90.52 asks an ALPR operator to keep a record of every access to its
data; it is also how a site answers "who searched for this plate?". Each row's hash covers the
previous row's hash and the row itself (canonical JSON), so editing, deleting or reordering a
row breaks the chain from there on and verify() finds it. Retention removes the oldest rows as
a prefix and keeps the last removed hash as the anchor (store.prune_audit), so a pruned log
still verifies.

The chain makes tampering evident, not impossible: someone who can write the database file can
rewrite every hash after the change. Keep the data folder private and back the log up.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time

from .store import GENESIS

# Every action recorded, with the words people see for it.
ACTIONS = {
    "setup": "Created the first administrator",
    "sign_in": "Signed in",
    "sign_in_failed": "Sign-in failed",
    "sign_out": "Signed out",
    "purpose_change": "Changed reason for access",
    "password_change": "Changed own password",
    "search": "Searched plates",
    "browse": "Browsed history",
    "plate_view": "Viewed a plate",
    "event_view": "Viewed a read",
    "event_edit": "Corrected or noted a read",
    "event_delete": "Deleted a read",
    "hold_on": "Put a read on legal hold",
    "hold_off": "Took a read off legal hold",
    "export": "Exported reads",
    "subject_export": "Exported everything about a plate (access request)",
    "subject_delete": "Deleted everything about a plate (deletion request)",
    "watchlist_add": "Added a watchlist rule",
    "watchlist_change": "Changed a watchlist rule",
    "watchlist_delete": "Deleted a watchlist rule",
    "alert_ack": "Acknowledged alerts",
    "settings_change": "Changed settings",
    "override_on": "Turned on cameras despite a local ban (attested legal advice)",
    "override_off": "Turned off the camera ban override",
    "camera_add": "Added a camera",
    "camera_edit": "Changed a camera",
    "camera_remove": "Removed a camera",
    "user_add": "Added a user",
    "user_change": "Changed a user",
    "user_delete": "Removed a user",
    "list_import": "Replaced the plate list",
    "delete_all": "Deleted all history",
    "webhook_test": "Sent a test alert",
    "audit_export": "Exported the audit log",
    "stats_view": "Viewed read statistics",
    "alerts_view": "Viewed alerts",
    "stream_open": "Opened the live feed of reads",
    "media_view": "Viewed a read's photo",
    "video_view": "Viewed a video's reads",
    "camera_view": "Watched a camera",
}
DEBOUNCE_S = 10.0  # the same read action, by the same person, with the same query: one row
# Views that poll or open often (stats, alerts, photos, streams, a camera's picture): one row per
# person and target per 10 minutes, so the log records every view without a row per request.
VIEW_DEBOUNCE_S = 600.0
MAX_RECENT = 2048
HASHED = ("id", "at", "username", "role", "ip", "action", "target", "query", "purpose", "detail")
clock = time.time  # tests replace this


def canonical(row: dict) -> str:
    return json.dumps({k: row.get(k) for k in HASHED}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def row_hash(prev_hash: str, row: dict) -> str:
    return hashlib.sha256((prev_hash + canonical(row)).encode("utf-8")).hexdigest()


def _text(v, limit: int) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        v = json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return v[:limit]


class AuditLog:
    def __init__(self, store) -> None:
        self.store = store
        self._recent: dict[tuple, float] = {}  # debounce key -> last written
        self._lock = threading.Lock()

    def write(self, action: str, username: str, role: str = "", ip: str = "", target="", query="",
              purpose: str = "", detail=None, debounce: bool | float = False, now: float | None = None) -> int | None:
        """Append one row; its id, or None when debounced. `target`, `query` and `detail` may be
        text or anything JSON can hold (stored as canonical JSON). `debounce`: True for one row
        per DEBOUNCE_S, or a number of seconds."""
        now = clock() if now is None else now
        row = {"at": float(now), "username": _text(username, 100), "role": _text(role, 20), "ip": _text(ip, 64),
               "action": action, "target": _text(target, 500), "query": _text(query, 2000),
               "purpose": _text(purpose, 300), "detail": _text(detail, 4000)}
        if debounce:
            window = DEBOUNCE_S if debounce is True else float(debounce)
            key = (row["username"], action, row["target"], row["query"], row["detail"])
            with self._lock:
                until = self._recent.get(key)  # when this key's quiet period ends
                if until is not None and now < until:
                    return None
                if len(self._recent) >= MAX_RECENT:
                    self._recent = {k: t for k, t in self._recent.items() if now < t}
                    if len(self._recent) >= MAX_RECENT:
                        self._recent.clear()
                self._recent[key] = now + window
        return self.store.append_audit(row, row_hash)

    def verify(self) -> dict:
        """Walk the chain: {"ok", "checked", "broken_at"} where broken_at is the id of the first
        row whose link or contents don't match (None when the whole log checks out)."""
        prev = self.store.get_meta(self.store.AUDIT_ANCHOR) or GENESIS
        checked = 0
        for row in self.store.audit_chain():
            if row["prev_hash"] != prev or row_hash(prev, row) != row["hash"]:
                return {"ok": False, "checked": checked, "broken_at": row["id"]}
            prev = row["hash"]
            checked += 1
        return {"ok": True, "checked": checked, "broken_at": None}

    def prune(self, days: int, now: float | None = None) -> int:
        now = clock() if now is None else now
        return self.store.prune_audit(before=now - int(days) * 86400)


def shown(row: dict) -> dict:
    """An audit row as the API returns it: detail parsed back into JSON, and the action's words."""
    out = {k: row[k] for k in HASHED}
    try:
        out["detail"] = json.loads(row["detail"]) if row["detail"] else None
    except ValueError:
        pass  # plain text stays as it was written
    out["action_label"] = ACTIONS.get(row["action"], row["action"])
    return out


def record(request, action: str, target="", query="", detail=None, debounce: bool | float = False,
           username: str | None = None, role: str | None = None) -> int | None:
    """Audit an action made through the web app by the signed-in user (request.state.user), with
    their address and reason for access. `username` names someone else, as a failed sign-in does."""
    user = getattr(request.state, "user", None) or {}
    log = request.app.state.services.audit
    return log.write(action, username if username is not None else user.get("username", ""),
                     role=role if role is not None else user.get("role", ""),
                     ip=request.client.host if request.client else "", target=target, query=query,
                     purpose=user.get("purpose", ""), detail=detail, debounce=debounce)
