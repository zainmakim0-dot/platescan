"""Everything platescan remembers: plate events with their images, cameras, the watchlist,
alerts, video jobs, settings, user accounts with their sign-in sessions, and the audit log. One SQLite file (WAL) plus a media folder of JPEGs.

Writes go through one connection guarded by a lock: they are tiny and infrequent (a few per
second at most). Reads (searches, stats, exports) run on their own read-only connections without
that lock, so a slow search never holds up a camera's write; WAL lets them read the last committed
state while the writer works. A thread that holds the write lock (inside a transaction, or a
check-then-change step) reads on the writer, so it sees its own uncommitted changes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .formats import REGIONS, lookalike_class
from .normalize import plate_key

log = logging.getLogger("platescan")
SCHEMA_VERSION = 7
BUSY_TIMEOUT_MS = 5000
AUDIT_RETRIES = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plate TEXT NOT NULL, display TEXT NOT NULL, read TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0, chars TEXT NOT NULL DEFAULT '[]',
  region TEXT, country TEXT,
  source TEXT NOT NULL, camera_id INTEGER, job_id INTEGER, video_ts REAL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL, frames INTEGER NOT NULL DEFAULT 1,
  match_kind TEXT, record_id TEXT, special_code TEXT,
  vehicle_type TEXT, vehicle_color TEXT, make TEXT, model TEXT, direction TEXT,
  box TEXT, frame_path TEXT, crop_path TEXT,
  corrected INTEGER NOT NULL DEFAULT 0, original TEXT, note TEXT NOT NULL DEFAULT '',
  image_w INTEGER, image_h INTEGER, vehicle_rgb TEXT, hold INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ev_plate ON events(plate);
CREATE INDEX IF NOT EXISTS ev_first ON events(first_seen);
CREATE INDEX IF NOT EXISTS ev_visit ON events(plate, source, camera_id, last_seen);
CREATE INDEX IF NOT EXISTS ev_job ON events(job_id);
CREATE TABLE IF NOT EXISTS cameras (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, source TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, loop INTEGER NOT NULL DEFAULT 0,
  config TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
  id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  fuzzy INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, watch_id INTEGER, reason TEXT NOT NULL,
  created_at REAL NOT NULL, acked INTEGER NOT NULL DEFAULT 0,
  outcome TEXT, acked_by TEXT, acked_at REAL
);
CREATE INDEX IF NOT EXISTS al_event ON alerts(event_id);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
  progress REAL NOT NULL DEFAULT 0, error TEXT, plates INTEGER NOT NULL DEFAULT 0,
  duration REAL, created_at REAL NOT NULL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, last_login REAL, must_change INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, last_seen REAL NOT NULL,
  ip TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '', purpose TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS se_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, username TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '', action TEXT NOT NULL, target TEXT NOT NULL DEFAULT '',
  query TEXT NOT NULL DEFAULT '', purpose TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS au_at ON audit(at);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL, next_at REAL NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
  body TEXT NOT NULL, last_error TEXT
);
CREATE INDEX IF NOT EXISTS ob_due ON outbox(status, next_at);
"""

DEFAULT_SETTINGS: dict = {
    "home_regions": ["CA-ON"],
    "min_confidence": 0.5,
    "save_images": True,
    "retention_days": 30,
    "revisit_gap_s": 600,
    "vehicle_attrs": True,
    "notify_macos": True,
    "notify_sound": True,
    "notify_browser": False,
    "webhook_url": "",
    "webhook_events": "alerts",   # "alerts" | "all"
    "alert_unlisted": False,
    # Who may see plate history, and why: the sign-in page asks for one of these purposes (or
    # "Other" with words) and every audit row carries it.
    "purposes": ["Parking enforcement", "Access control", "Security incident investigation"],
    "require_purpose": True,
    "audit_retention_days": 730,
    "max_storage_gb": 20,          # photos + database; 0 = no cap. Held events are never deleted to meet it.
    # Compliance (compliance.py, the public /privacy page and /signage): who runs the cameras,
    # where, and what they promise.
    "operator_name": "",
    "operator_contact": "",
    "operator_website": "",
    "jurisdiction": "",            # a compliance.JURISDICTIONS code; "" = not chosen
    "sharing_statement": "",
    "signage_confirmed": False,
    "blocked_override": False,     # an administrator attests to legal advice that use is lawful here
    "blocked_override_for": "",    # ... for this jurisdiction code only (set with the override, never directly)
    "heartbeat_minutes": 0,        # post {"type": "heartbeat"} to the webhook this often; 0 = off
}
ALERT_NOTICE = "Unverified machine read — compare the photo with the plate before acting."  # = alerts.NOTICE
# Keys earlier versions stored that mean nothing now; the v3 migration deletes them.
RETIRED_SETTINGS = ("access_code",)
USER_COLS = "id, username, role, active, created_at, last_login, must_change"
ROW_BYTES = 512  # roughly what one event and its alerts take in the database
GENESIS = "0" * 64  # prev_hash of the first audit row ever written

EVENT_COLS = {"plate", "display", "read", "confidence", "chars", "region", "country", "source",
              "camera_id", "job_id", "video_ts", "first_seen", "last_seen", "frames", "match_kind",
              "record_id", "special_code", "vehicle_type", "vehicle_color", "make", "model",
              "direction", "box", "frame_path", "crop_path", "corrected", "original", "note",
              "image_w", "image_h", "vehicle_rgb"}
JSON_COLS = {"chars", "box", "vehicle_rgb"}
# Columns schema v2 added to events (v1 databases get them, NULL for existing rows).
V2_EVENT_COLS = (("image_w", "INTEGER"), ("image_h", "INTEGER"), ("vehicle_rgb", "TEXT"))
# Columns schema v4 added: a hold keeps an event from retention and the storage cap; alerts
# gain an outcome and who acknowledged them, when.
V4_COLS = (("events", "hold", "INTEGER NOT NULL DEFAULT 0"), ("alerts", "outcome", "TEXT"),
           ("alerts", "acked_by", "TEXT"), ("alerts", "acked_at", "REAL"))
# Columns schema v5 added to the outbox: the event (and plate) a queued webhook carries, so
# deleting a read, a plate's history or old history also deletes the copies waiting to be sent.
# `dest` is a fingerprint of the webhook address a row was queued for (outbox.fingerprint): it
# is only ever delivered to that address.
V5_OUTBOX_COLS = (("event_id", "INTEGER"), ("plate", "TEXT"), ("dest", "TEXT"))
# v7: what history needs once a rule or camera is gone. An alert keeps its rule's pattern and
# label when the rule is deleted; a sighting keeps its camera's name when the camera is removed.
V7_COLS = (("alerts", "rule_pattern", "TEXT"), ("alerts", "rule_label", "TEXT"), ("events", "camera_name", "TEXT"))
CAMERAS_V2 = """CREATE TABLE cameras_v2 (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, source TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, loop INTEGER NOT NULL DEFAULT 0,
  config TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
)"""
# Every event read carries its alerts: one correlated aggregate per row, answered from the
# al_event index inside the same query (no query per event, no scan of every alert). The
# reasons come back joined by \x1f; _event turns them into alert_count and alert_reasons.
ALERT_SEP = "\x1f"
EVENT_SELECT = ("SELECT events.*, (SELECT GROUP_CONCAT(a.reason, char(31)) FROM alerts a "
                "WHERE a.event_id = events.id) AS alert_reasons FROM events")


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(v):
    """An exported CSV cell (web and CLI): blank for None; text that a spreadsheet would run as
    a formula (a note, a camera name) gets a leading quote."""
    if v is None:
        return ""
    if isinstance(v, str) and v.startswith(FORMULA_START):
        return "'" + v
    return v


def plate_glob(q: str, lookalike: bool = False) -> str:
    """User pattern -> SQLite GLOB on the plate key. Plain text matches anywhere."""
    key = plate_key(q or "", wildcards=True)[0]  # the shared normaliser (normalize.plate_key)
    if not key:
        return "*"
    if "*" not in key and "?" not in key:
        key = f"*{key}*"
    out = []
    for ch in key:
        if ch in "*?" or not lookalike:
            out.append(ch)
        else:
            cls = lookalike_class(ch)
            out.append(f"[{cls}]" if len(cls) > 1 else ch)
    return "".join(out)


# A data subject's sightings: the plate shown, what it was before a person corrected it, or what
# the camera read (a read of AXJL555 corrected to "123", or snapped to a listed plate, is still
# that car's sighting). plate_key() in SQL normalises the stored raw read.
SUBJECT_COND = "(plate=? OR original=? OR (read IS NOT NULL AND plate_key(read)=?))"


def _add_functions(con: sqlite3.Connection) -> None:
    con.create_function("plate_key", 1, lambda t: plate_key(t)[0] if isinstance(t, str) else None,
                        deterministic=True)


class Store:
    def __init__(self, path: str | Path, media_dir: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.media_dir = Path(media_dir) if media_dir else self.path.parent / "media"
        self.photos_allowed = lambda: True  # Services points this at its DiskGuard
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        # The CLI and the server can write the same file: wait up to 5 s for the other's write
        # lock instead of failing at once with "database is locked".
        self._db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        # Deleted rows (plates, sessions, audit rows past retention) are overwritten with zeros,
        # not left readable in free pages of the file.
        self._db.execute("PRAGMA secure_delete=ON")
        _add_functions(self._db)
        # SCHEMA runs first, on v1 databases too (its CREATE ... IF NOT EXISTS leave old tables
        # as they are), then _migrate. So an index or anything else that names a v2 column
        # must go in _migrate, not in SCHEMA, or opening a v1 database fails before migrating.
        self._db.executescript(SCHEMA)
        self._migrate()
        # Read-only connections for reads, kept in a small pool. None for an in-memory database
        # (a second connection would see another, empty database): reads then use the writer.
        memory = str(path) == ":memory:" or str(path).startswith("file:")
        self._read_uri = None if memory else self.path.resolve().as_uri() + "?mode=ro"
        self._readers: list[sqlite3.Connection] = []
        self._readers_lock = threading.Lock()
        self._closed = False

    READ_POOL = 8

    def _open_reader(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._read_uri, uri=True, check_same_thread=False, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        con.execute("PRAGMA secure_delete=ON")  # never deletes, but reports the file's setting
        _add_functions(con)
        return con

    @contextmanager
    def _reading(self, snapshot: bool = False):
        """A connection to read on. snapshot=True: one read transaction, so several queries
        (a count and its page) see the same committed state."""
        if self._read_uri is None or self._lock._is_owned():
            with self._lock:
                yield self._db
            return
        with self._readers_lock:
            con = self._readers.pop() if self._readers else None
        if con is None:
            con = self._open_reader()
        try:
            if snapshot:
                con.execute("BEGIN")
            yield con
        finally:
            try:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                keep = False
                with self._readers_lock:
                    if not self._closed and len(self._readers) < self.READ_POOL:
                        self._readers.append(con)
                        keep = True
                if not keep:
                    con.close()
            except sqlite3.Error:
                con.close()

    def _migrate(self) -> None:
        """Bring a v1 database to v2. Idempotent: each step checks the schema itself, and the
        whole upgrade is one transaction, so a crash half-way leaves the v1 database as it was.

        v2: events gain image_w/image_h (the box's coordinate space) and vehicle_rgb; cameras
        get AUTOINCREMENT ids, so a new camera never takes a deleted one's id (and its visits).
        v3: users, sessions, audit and meta tables (made by SCHEMA, since they are new); the
        shared access code that accounts replaced is deleted from settings.
        v4: events.hold; alerts.outcome, acked_by, acked_at; the webhook outbox (made by SCHEMA).
        v5: outbox.event_id and plate (filled in from queued bodies), indexed by event.
        v6: events get AUTOINCREMENT ids, so a deleted event's id is never handed out again (a
        camera still tracking the old visit, an alert or a queued webhook would point at
        another sighting).
        v7: alerts.rule_pattern/rule_label and events.camera_name, filled when a rule or a
        camera is deleted, so history still says which; the watchlist gets AUTOINCREMENT ids,
        so a new rule never inherits a deleted rule's alerts."""
        with self._lock:
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            try:
                have = {r["name"] for r in db.execute("PRAGMA table_info(events)")}
                for col, kind in V2_EVENT_COLS:
                    if col not in have:
                        db.execute(f"ALTER TABLE events ADD COLUMN {col} {kind}")
                sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='cameras'").fetchone()[0]
                if "AUTOINCREMENT" not in sql.upper():
                    db.execute("DROP TABLE IF EXISTS cameras_v2")
                    db.execute(CAMERAS_V2)
                    db.execute("INSERT INTO cameras_v2 (id, name, source, enabled, loop, config, created_at) "
                               "SELECT id, name, source, enabled, loop, config, created_at FROM cameras")
                    db.execute("DROP TABLE cameras")
                    db.execute("ALTER TABLE cameras_v2 RENAME TO cameras")
                    # v1 may already have reused or dropped ids: never hand out one that a
                    # stored visit still points at.
                    top = db.execute("SELECT MAX(m) FROM (SELECT MAX(id) AS m FROM cameras "
                                     "UNION ALL SELECT MAX(camera_id) FROM events)").fetchone()[0] or 0
                    db.execute("DELETE FROM sqlite_sequence WHERE name='cameras'")
                    db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('cameras', ?)", (top,))
                for table, col, kind in V4_COLS + V7_COLS:
                    if col not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
                have = {r["name"] for r in db.execute("PRAGMA table_info(outbox)")}
                for col, kind in V5_OUTBOX_COLS:
                    if col not in have:
                        db.execute(f"ALTER TABLE outbox ADD COLUMN {col} {kind}")
                if "event_id" not in have:  # rows queued before v5: their event, from the body
                    db.execute("UPDATE outbox SET event_id=json_extract(body, '$.event.id'), "
                               "plate=json_extract(body, '$.event.plate') WHERE json_valid(body)")
                if "dest" not in have:  # before v5 a row went to whatever address was set: this one
                    url = db.execute("SELECT value FROM settings WHERE key='webhook_url'").fetchone()
                    url = json.loads(url[0]) if url else ""
                    db.execute("UPDATE outbox SET dest=?",
                               (hashlib.sha256((url if isinstance(url, str) else "").encode("utf-8")).hexdigest(),))
                db.execute("CREATE INDEX IF NOT EXISTS ob_event ON outbox(event_id)")
                self._migrate_events_autoincrement(db)
                self._migrate_autoincrement(db, "watchlist", "SELECT MAX(watch_id) FROM alerts")
                for key in RETIRED_SETTINGS:
                    db.execute("DELETE FROM settings WHERE key=?", (key,))
                if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:  # SQLite may already have rolled back (disk full, I/O error)
                    db.execute("ROLLBACK")
                raise

    @staticmethod
    def _migrate_autoincrement(db, table: str, also_used: str) -> None:
        """Rebuild `table` with an AUTOINCREMENT id (a no-op once it has one): same columns,
        same rows; the sequence starts past every id still stored (`also_used` names the
        highest id kept elsewhere). v7 does this to the watchlist, so a new rule never takes
        a deleted rule's id (and its alerts)."""
        sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        if "AUTOINCREMENT" in sql.upper():
            return
        new, n = re.subn(r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b", "id INTEGER PRIMARY KEY AUTOINCREMENT", sql,
                         count=1, flags=re.IGNORECASE)
        if not n:
            raise sqlite3.DatabaseError(f"{table} table has an unexpected id column")
        new = re.sub(rf"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?[\"`\[]?{table}[\"`\]]?",
                     f"CREATE TABLE {table}_ai", new, count=1, flags=re.IGNORECASE)
        indexes = [r[0] for r in db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
        db.execute(f"DROP TABLE IF EXISTS {table}_ai")
        db.execute(new)
        db.execute(f"INSERT INTO {table}_ai SELECT * FROM {table}")
        db.execute(f"DROP TABLE {table}")
        db.execute(f"ALTER TABLE {table}_ai RENAME TO {table}")
        for ix in indexes:
            db.execute(ix)
        top = db.execute(f"SELECT MAX(m) FROM (SELECT MAX(id) AS m FROM {table} UNION ALL {also_used})").fetchone()[0] or 0
        db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, top))

    @staticmethod
    def _migrate_events_autoincrement(db) -> None:
        """v6: rebuild events with AUTOINCREMENT (a no-op once it has it). Same columns in the
        same order (SQLite keeps ALTER-added columns in the stored CREATE statement), same
        indexes; the sequence starts past every id still stored anywhere."""
        sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='events'").fetchone()[0]
        if "AUTOINCREMENT" in sql.upper():
            return
        new, n = re.subn(r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b", "id INTEGER PRIMARY KEY AUTOINCREMENT", sql,
                         count=1, flags=re.IGNORECASE)
        if not n:
            raise sqlite3.DatabaseError("events table has an unexpected id column")
        new = re.sub(r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?[\"`\[]?events[\"`\]]?",
                     "CREATE TABLE events_v6", new, count=1, flags=re.IGNORECASE)
        indexes = [r[0] for r in db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='events' AND sql IS NOT NULL")]
        db.execute("DROP TABLE IF EXISTS events_v6")
        db.execute(new)
        db.execute("INSERT INTO events_v6 SELECT * FROM events")
        db.execute("DROP TABLE events")
        db.execute("ALTER TABLE events_v6 RENAME TO events")
        for ix in indexes:
            db.execute(ix)
        top = db.execute("SELECT MAX(m) FROM (SELECT MAX(id) AS m FROM events UNION ALL "
                         "SELECT MAX(event_id) FROM alerts UNION ALL SELECT MAX(event_id) FROM outbox)").fetchone()[0] or 0
        db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
        db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('events', ?)", (top,))

    def close(self) -> None:
        with self._readers_lock:
            self._closed = True
            readers, self._readers = self._readers, []
        for con in readers:
            con.close()
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=(), con: sqlite3.Connection | None = None) -> list[sqlite3.Row]:
        if con is not None:
            return con.execute(sql, args).fetchall()
        with self._reading() as con:
            return con.execute(sql, args).fetchall()

    def _x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    # -- events --------------------------------------------------------------
    def _event(self, row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        for c in JSON_COLS:
            d[c] = json.loads(d[c]) if d.get(c) else ([] if c == "chars" else None)
        d["corrected"] = bool(d["corrected"])
        d["hold"] = bool(d.get("hold"))
        d["frame_url"] = f"/media/{d['frame_path']}" if d.get("frame_path") else None
        d["crop_url"] = f"/media/{d['crop_path']}" if d.get("crop_path") else None
        d["dwell"] = round(d["last_seen"] - d["first_seen"], 1)
        region = REGIONS.get(d.get("region") or "")
        d["region_name"] = region.name if region else None
        reasons = d["alert_reasons"].split(ALERT_SEP) if d.get("alert_reasons") else []
        d["alert_count"], d["alert_reasons"] = len(reasons), sorted(set(reasons))
        return d

    @staticmethod
    def _enc(fields: dict) -> dict:
        bad = set(fields) - EVENT_COLS
        if bad:
            raise ValueError(f"unknown event fields: {sorted(bad)}")
        out = {}
        for k, v in fields.items():
            if k in JSON_COLS and v is not None:
                v = json.dumps(list(v))
            elif k == "corrected":
                v = int(bool(v))
            out[k] = v
        return out

    def add_event(self, **fields) -> int:
        fields.setdefault("last_seen", fields.get("first_seen"))
        f = self._enc(fields)
        cols = ", ".join(f)
        marks = ", ".join("?" for _ in f)
        return self._x(f"INSERT INTO events ({cols}) VALUES ({marks})", tuple(f.values())).lastrowid

    def update_event(self, event_id: int, **fields) -> None:
        if not fields:
            return
        f = self._enc(fields)
        sets = ", ".join(f"{k}=?" for k in f)
        self._x(f"UPDATE events SET {sets} WHERE id=?", (*f.values(), event_id))

    def update_visit(self, event_id: int, plate: str, source: str, camera_id=None, **fields) -> bool:
        """Extend a visit: the update lands only on that event (id, plate, source and camera),
        never on whatever else holds the id now. last_seen never goes before first_seen (a wall
        clock set back). False when the event is gone (deleted): the caller drops it."""
        f = self._enc(fields)
        sets = [f"{k}=?" if k != "last_seen" else "last_seen=MAX(?, first_seen)" for k in f]
        if not sets:
            sets, f = ["id=id"], {}
        cur = self._x(f"UPDATE events SET {', '.join(sets)} WHERE id=? AND plate=? AND source=? AND camera_id IS ?",
                      (*f.values(), event_id, plate, source, camera_id))
        return cur.rowcount > 0

    def get_event(self, event_id: int) -> dict | None:
        rows = self._q(f"{EVENT_SELECT} WHERE events.id=?", (event_id,))
        return self._event(rows[0] if rows else None)

    def events_for_job(self, job_id: int, limit: int = 10_000) -> list[dict]:
        """A video job's events in clip order."""
        rows = self._q(f"{EVENT_SELECT} WHERE job_id=? ORDER BY video_ts IS NULL, video_ts, events.id LIMIT ?",
                       (job_id, int(limit)))
        return [self._event(r) for r in rows]

    def recent_visit(self, plate: str, source: str, camera_id: int | None, since: float) -> dict | None:
        rows = self._q(f"{EVENT_SELECT} WHERE plate=? AND source=? AND camera_id IS ? AND last_seen>=? "
                       "ORDER BY last_seen DESC LIMIT 1", (plate, source, camera_id, since))
        return self._event(rows[0] if rows else None)

    def _where(self, q="", lookalike=False, since=None, until=None, source=None, camera_id=None,
               listed=None, alerts_only=False, plate=None, hold=None, subject=None) -> tuple[str, list]:
        w, a = [], []
        if subject:
            w.append(SUBJECT_COND); a += [subject] * 3
        elif plate:
            w.append("plate=?"); a.append(plate)
        elif q:
            # the plate shown, or the reading the camera produced when the list snapped it
            g = plate_glob(q, lookalike)
            w.append("(plate GLOB ? OR (read != plate AND read GLOB ?))"); a += [g, g]
        if since is not None:
            w.append("first_seen>=?"); a.append(since)
        if until is not None:
            w.append("first_seen<?"); a.append(until)
        if source:
            w.append("source=?"); a.append(source)
        if camera_id is not None:
            w.append("camera_id=?"); a.append(camera_id)
        if listed is True:
            w.append("record_id IS NOT NULL")
        elif listed is False:
            w.append("record_id IS NULL")
        if alerts_only:
            w.append("EXISTS (SELECT 1 FROM alerts a WHERE a.event_id=events.id)")
        if hold is True:
            w.append("hold=1")
        elif hold is False:
            w.append("hold=0")
        return (" WHERE " + " AND ".join(w)) if w else "", a

    def search(self, q: str = "", lookalike: bool = False, since=None, until=None, source=None,
               camera_id=None, listed=None, alerts_only=False, hold=None, limit: int = 50, offset: int = 0):
        where, args = self._where(q, lookalike, since, until, source, camera_id, listed, alerts_only, hold=hold)
        with self._reading(snapshot=True) as con:
            total = self._q(f"SELECT COUNT(*) FROM events{where}", args, con)[0][0]
            rows = self._q(f"{EVENT_SELECT}{where} ORDER BY first_seen DESC, events.id DESC LIMIT ? OFFSET ?",
                           (*args, int(limit), int(offset)), con)
        return [self._event(r) for r in rows], total

    EXPORT_PAGE = 1000

    def export_snapshot(self, **filters) -> tuple[int, int]:
        """(newest event id now, how many events match up to it): what iter_events will give."""
        where, args = self._where(**filters)
        with self._reading(snapshot=True) as con:
            top = self._q("SELECT COALESCE(MAX(id), 0) FROM events", (), con)[0][0]
            cond = f"{where}{' AND' if where else ' WHERE'} events.id<=?"
            return top, self._q(f"SELECT COUNT(*) FROM events{cond}", (*args, top), con)[0][0]

    def iter_events(self, upto_id: int, page: int | None = None, **filters):
        """Every matching event with id <= upto_id, newest first like search(), read a page at a
        time (keyset, so events added or deleted meanwhile never shift or repeat a row)."""
        page = page or self.EXPORT_PAGE
        where, args = self._where(**filters)
        # +events.id keeps SQLite off a rowid range (and a temp sort of everything in it); the
        # row-value keyset is a range on ev_first, whose entries are (first_seen, id) in order.
        base = f"{where}{' AND' if where else ' WHERE'} +events.id<=?"
        after: tuple | None = None
        while True:
            cond, a = base, [*args, upto_id]
            if after is not None:
                cond += " AND (first_seen, events.id) < (?, ?)"
                a += [after[0], after[1]]
            rows = self._q(f"{EVENT_SELECT}{cond} ORDER BY first_seen DESC, events.id DESC LIMIT ?", (*a, page))
            for r in rows:
                yield self._event(r)
            if len(rows) < page:
                return
            after = (rows[-1]["first_seen"], rows[-1]["id"])

    def plate_summary(self, plate: str) -> dict | None:
        rows = self._q(f"{EVENT_SELECT} WHERE plate=? ORDER BY first_seen DESC", (plate,))
        if not rows:
            return None
        events = [self._event(r) for r in rows]
        dwells = [e["dwell"] for e in events if e["source"] in ("camera", "live", "video") and e["dwell"] > 0]
        latest = events[0]
        return {
            "plate": plate, "display": latest["display"], "visits": len(events),
            "first_seen": min(e["first_seen"] for e in events), "last_seen": max(e["last_seen"] for e in events),
            "avg_dwell": round(sum(dwells) / len(dwells), 1) if dwells else None,
            "cameras": sorted({e["camera_id"] for e in events if e["camera_id"] is not None}),
            "record_id": next((e["record_id"] for e in events if e["record_id"]), None),
            "special_code": next((e["special_code"] for e in events if e["special_code"]), None),
            "vehicle_type": next((e["vehicle_type"] for e in events if e["vehicle_type"]), None),
            "vehicle_color": next((e["vehicle_color"] for e in events if e["vehicle_color"]), None),
            "alerts": self._q("SELECT COUNT(*) FROM alerts WHERE event_id IN (SELECT id FROM events WHERE plate=?)",
                              (plate,))[0][0],
            "events": events,
        }

    def stats(self, since: float | None = None, until: float | None = None, buckets: int = 24,
              edges: list[float] | None = None) -> dict:
        """Totals for [since, until) and a series of counts per bucket: `buckets` equal slices,
        or, with `edges` (ascending bucket boundaries), [edges[i], edges[i+1]) each, so the
        caller can align them to the clock. `edges` sets since and until."""
        if edges is not None:
            if len(edges) < 2:
                raise ValueError("stats needs at least two bucket edges")
            since, until = edges[0], edges[-1]
        else:
            until = time.time() if until is None else until
            width = (until - since) / max(1, buckets)
            edges = [since + i * width for i in range(max(1, buckets))] + [until]
        where, args = self._where(since=since, until=until)
        # Everything is counted in SQL on one read snapshot: per-bucket counts are index range
        # counts on first_seen, not every first_seen pulled into Python.
        bounds = list(zip(edges[:-1], edges[1:]))
        with self._reading(snapshot=True) as con:
            one = lambda sql, a=args: self._q(sql, a, con)[0]
            # one pass over the period's rows (a table lookup each) for every per-plate figure
            total = unique = listed = 0
            by_source, top = {}, []
            for kind, key, n, extra, l in self._q(
                    f"""WITH g AS (SELECT plate, source, COUNT(*) AS n, COUNT(record_id) AS l, MAX(display) AS d
                                   FROM events{where} GROUP BY plate, source)
                        SELECT 'all', NULL, SUM(n), COUNT(DISTINCT plate), SUM(l) FROM g
                        UNION ALL SELECT 'source', source, SUM(n), NULL, NULL FROM g GROUP BY source
                        UNION ALL SELECT * FROM (SELECT 'top', plate, SUM(n) AS m, MAX(d), NULL FROM g
                                                 GROUP BY plate ORDER BY m DESC, plate LIMIT 5)""", args, con):
                if kind == "all":
                    total, unique, listed = n or 0, extra or 0, l or 0
                elif kind == "source":
                    by_source[key] = n
                else:
                    top.append({"plate": key, "display": extra, "n": n})
            by_source = dict(sorted(by_source.items()))
            series = [{"t": t, "n": 0} for t in edges[:-1]]
            for start in range(0, len(bounds), 300):  # SQLite's limit on bound parameters
                chunk = bounds[start:start + 300]
                values = ", ".join("(?, ?, ?)" for _ in chunk)
                flat = [x for i, (lo, hi) in enumerate(chunk, start) for x in (i, lo, hi)]
                for i, n in self._q(f"WITH b(i, lo, hi) AS (VALUES {values}) SELECT b.i, "
                                    "(SELECT COUNT(*) FROM events WHERE first_seen>=b.lo AND first_seen<b.hi) "
                                    "FROM b", flat, con):
                    series[i]["n"] = n
            alerts = one("SELECT COUNT(*) FROM alerts WHERE created_at>=? AND created_at<?", (since, until))[0]
            open_alerts = one("SELECT COUNT(*) FROM alerts WHERE acked=0", ())[0]
        return {"since": since, "until": until, "total": total, "unique": unique, "listed": listed,
                "alerts": alerts, "open_alerts": open_alerts, "series": series, "by_source": by_source, "top": top}

    def _unlink_media(self, rows) -> None:
        for r in rows:
            for c in ("frame_path", "crop_path"):
                if r[c]:
                    (self.media_dir / r[c]).unlink(missing_ok=True)

    # Deleting reads and a legal hold race: a hold set while a deletion runs must win. So the
    # hold=0 test, the event rows, their alerts and queued webhooks go in one locked BEGIN IMMEDIATE transaction,
    # and photos are unlinked only after it commits, only for the rows it actually deleted.
    _RETURNING = sqlite3.sqlite_version_info >= (3, 35, 0)

    def _delete_unheld(self, where: str, args=()) -> list[tuple]:
        """Delete the events matching `where` that are not on hold, with their alerts, then their
        photos. Returns the deleted rows as (id, frame_path, crop_path)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cond = f"({where}) AND hold=0"
                if self._RETURNING:
                    rows = self._db.execute(f"DELETE FROM events WHERE {cond} RETURNING id, frame_path, crop_path",
                                            args).fetchall()
                else:  # older SQLite: select and delete inside the same write transaction
                    rows = self._db.execute(f"SELECT id, frame_path, crop_path FROM events WHERE {cond}",
                                            args).fetchall()
                    self._db.execute(f"DELETE FROM events WHERE {cond}", args)
                ids = [r[0] for r in rows]
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    marks = ','.join('?' * len(chunk))
                    self._db.execute(f"DELETE FROM alerts WHERE event_id IN ({marks})", chunk)
                    # webhooks still waiting to carry these reads go with them
                    self._db.execute(f"DELETE FROM outbox WHERE event_id IN ({marks})", chunk)
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        self._unlink_media({"frame_path": r[1], "crop_path": r[2]} for r in rows)
        return rows

    def delete_event(self, event_id: int) -> bool:
        """One event, with its photos and alerts; False when it does not exist or is on hold."""
        return bool(self._delete_unheld("id=?", (event_id,)))

    def prune(self, before: float) -> int:
        """Events last seen before `before` go, with their photos and alerts; held ones stay."""
        return len(self._delete_unheld("last_seen<?", (before,)))

    def delete_oldest_unheld(self, need_bytes: int, limit: int = 500) -> tuple[int, int]:
        """The oldest events not on hold go, with their photos and alerts, until their photos
        (plus ROW_BYTES each for the row) add up to `need_bytes`, or `limit` went. Returns
        (events removed, photo bytes freed)."""
        rows = self._q("SELECT id, frame_path, crop_path FROM events WHERE hold=0 ORDER BY last_seen, id LIMIT ?",
                       (limit,))
        sizes: dict[int, int] = {}
        for r in rows:
            sizes[r["id"]] = 0
            for c in ("frame_path", "crop_path"):
                if r[c]:
                    try:
                        sizes[r["id"]] += (self.media_dir / r[c]).stat().st_size
                    except OSError:
                        pass
            if sum(sizes.values()) + ROW_BYTES * len(sizes) >= need_bytes:
                break
        if not sizes:
            return 0, 0
        ids = list(sizes)
        gone = self._delete_unheld(f"id IN ({','.join('?' * len(ids))})", ids)  # a hold set meanwhile wins
        return len(gone), sum(sizes[r[0]] for r in gone)

    def delete_plate(self, plate: str, batch: int = 500) -> tuple[int, int]:
        """Every unheld event of this plate goes, with its photos and alerts (a data-subject
        deletion): the plate shown, or what it was before a correction, or what the camera read
        (SUBJECT_COND). Returns (deleted, held back)."""
        deleted = 0
        while True:
            gone = self._delete_unheld(f"id IN (SELECT id FROM events WHERE {SUBJECT_COND} AND hold=0 LIMIT ?)",
                                       (plate, plate, plate, batch))
            deleted += len(gone)
            if len(gone) < batch:
                break
        held = self._q(f"SELECT COUNT(*) FROM events WHERE {SUBJECT_COND} AND hold=1", (plate,) * 3)[0][0]
        return deleted, held

    def alerts_for_events(self, event_ids: list[int]) -> dict[int, list[dict]]:
        """{event id: its alerts (with the rule's pattern and label), oldest first}."""
        out: dict[int, list[dict]] = {i: [] for i in event_ids}
        for start in range(0, len(event_ids), 500):
            ids = event_ids[start:start + 500]
            marks = ",".join("?" * len(ids))
            for r in self._q(f"""SELECT a.id, a.event_id, a.watch_id, a.reason, a.created_at, a.acked, a.outcome,
                                        a.acked_by, a.acked_at, COALESCE(w.pattern, a.rule_pattern) AS pattern,
                                        COALESCE(w.label, a.rule_label) AS label
                                 FROM alerts a LEFT JOIN watchlist w ON w.id=a.watch_id
                                 WHERE a.event_id IN ({marks}) ORDER BY a.created_at, a.id""", ids):
                out[r["event_id"]].append({**dict(r), "acked": bool(r["acked"])})
        return out

    def set_hold(self, event_id: int, hold: bool) -> bool:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                n = self._db.execute("UPDATE events SET hold=? WHERE id=?", (int(bool(hold)), event_id)).rowcount
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        return n > 0

    def db_live_bytes(self) -> int:
        """The database's pages in use (freed pages are reused, so the file rarely shrinks)."""
        with self._lock:
            pages = self._db.execute("PRAGMA page_count").fetchone()[0]
            free = self._db.execute("PRAGMA freelist_count").fetchone()[0]
            size = self._db.execute("PRAGMA page_size").fetchone()[0]
        return (pages - free) * size

    def delete_all(self) -> int:
        """All history except reads on legal hold (and their photos and alerts). Returns how many
        held reads were kept."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM alerts WHERE event_id NOT IN (SELECT id FROM events WHERE hold=1)")
                self._db.execute("DELETE FROM events WHERE hold=0")
                self._db.execute("DELETE FROM jobs")
                self._db.execute("DELETE FROM outbox")  # queued webhooks carry the deleted reads
                kept = self._db.execute("SELECT frame_path, crop_path FROM events").fetchall()
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        keep = {(self.media_dir / p).resolve() for r in kept for p in r if p}
        if not keep:
            # A file another process holds open must not make "delete everything" fail half-way:
            # the rows are already gone, so remove what can be removed and keep the folder.
            shutil.rmtree(self.media_dir, ignore_errors=True)
        else:  # every photo but the held reads' own
            for root, dirs, files in os.walk(self.media_dir, topdown=False):
                for f in files:
                    p = Path(root) / f
                    if p.resolve() not in keep:
                        try:
                            p.unlink()
                        except OSError:
                            pass
                for d in dirs:
                    try:
                        (Path(root) / d).rmdir()  # only when empty
                    except OSError:
                        pass
        self.media_dir.mkdir(parents=True, exist_ok=True)
        return len(kept)

    # -- media ---------------------------------------------------------------
    def save_media(self, event_id: int, frame: np.ndarray | None = None, crop: np.ndarray | None = None,
                   when: float | None = None) -> dict:
        if not self.photos_allowed():  # the disk is nearly full: the read is kept, its photos not
            return {}
        day = datetime.fromtimestamp(time.time() if when is None else when).strftime("%Y-%m-%d")
        folder = self.media_dir / day
        folder.mkdir(parents=True, exist_ok=True)
        out: dict = {}
        if frame is not None and frame.size:
            h, w = frame.shape[:2]
            if w > 1280:
                frame = cv2.resize(frame, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA)
            rel = f"{day}/{event_id}-frame.jpg"
            if cv2.imwrite(str(self.media_dir / rel), frame, [cv2.IMWRITE_JPEG_QUALITY, 80]):
                out["frame_path"] = rel
            else:  # OpenCV says only "no": a full disk, a folder it can't write to
                log.warning("could not save the photo for event %s to %s", event_id, self.media_dir / rel)
        if crop is not None and crop.size:
            h, w = crop.shape[:2]
            if w < 240:
                crop = cv2.resize(crop, (240, max(1, int(h * 240 / w))), interpolation=cv2.INTER_CUBIC)
            rel = f"{day}/{event_id}-plate.jpg"
            if cv2.imwrite(str(self.media_dir / rel), crop, [cv2.IMWRITE_JPEG_QUALITY, 90]):
                out["crop_path"] = rel
            else:
                log.warning("could not save the plate picture for event %s to %s", event_id, self.media_dir / rel)
        if out:
            self.update_event(event_id, **out)
        return out

    # -- watchlist & alerts --------------------------------------------------
    def add_watch(self, pattern: str, label: str = "", fuzzy: bool = True) -> int:
        return self._x("INSERT INTO watchlist (pattern, label, fuzzy, active, created_at) VALUES (?,?,?,1,?)",
                       (pattern.upper().strip(), label.strip(), int(fuzzy), time.time())).lastrowid

    def add_or_reuse_watch(self, pattern: str, label: str | None = None, fuzzy: bool | None = None) -> int:
        """The rule with exactly this pattern, turned back on with the label and fuzzy flag
        given (None keeps its own), or a new rule when there is none. Two rules for one
        pattern would send every alert twice."""
        pattern = pattern.upper().strip()
        with self._lock:
            rows = self._q("SELECT id FROM watchlist WHERE pattern=? ORDER BY id LIMIT 1", (pattern,))
            if not rows:
                return self.add_watch(pattern, label or "", True if fuzzy is None else fuzzy)
            fields: dict = {"active": True}
            if label is not None:
                fields["label"] = label.strip()
            if fuzzy is not None:
                fields["fuzzy"] = fuzzy
            self.update_watch(rows[0]["id"], **fields)
            return rows[0]["id"]

    def list_watch(self) -> list[dict]:
        rows = self._q("""SELECT w.*, COUNT(a.id) AS hits, MAX(e.first_seen) AS last_hit
                          FROM watchlist w LEFT JOIN alerts a ON a.watch_id=w.id LEFT JOIN events e ON e.id=a.event_id
                          GROUP BY w.id ORDER BY w.created_at DESC, w.id DESC""")
        return [{**dict(r), "fuzzy": bool(r["fuzzy"]), "active": bool(r["active"])} for r in rows]

    def update_watch(self, watch_id: int, **fields) -> None:
        allowed = {"pattern", "label", "fuzzy", "active"}
        f = {k: (int(v) if k in ("fuzzy", "active") else v) for k, v in fields.items() if k in allowed}
        if f:
            self._x(f"UPDATE watchlist SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), watch_id))

    def delete_watch(self, watch_id: int) -> bool:
        """Delete a rule; its alerts keep its pattern and label (rule_pattern, rule_label)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("UPDATE alerts SET rule_pattern=(SELECT pattern FROM watchlist WHERE id=?), "
                                 "rule_label=(SELECT label FROM watchlist WHERE id=?) WHERE watch_id=?",
                                 (watch_id, watch_id, watch_id))
                n = self._db.execute("DELETE FROM watchlist WHERE id=?", (watch_id,)).rowcount
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        return n > 0

    def add_alert(self, event_id: int, watch_id: int | None, reason: str) -> int:
        return self._x("INSERT INTO alerts (event_id, watch_id, reason, created_at) VALUES (?,?,?,?)",
                       (event_id, watch_id, reason, time.time())).lastrowid

    def alert_exists(self, event_id: int, watch_id: int | None) -> bool:
        return bool(self._q("SELECT 1 FROM alerts WHERE event_id=? AND watch_id IS ? LIMIT 1",
                            (event_id, watch_id)))

    def list_alerts(self, unacked_only: bool = False, limit: int = 100, plate: str | None = None) -> list[dict]:
        """Newest first; `plate` (a plate key) narrows them to that plate's alerts."""
        w, a = [], []
        if unacked_only:
            w.append("a.acked=0")
        if plate:
            w.append("e.plate=?"); a.append(plate)
        rows = self._q(f"""SELECT a.*, e.plate, e.display, e.crop_path, e.camera_id, e.source, e.first_seen,
                                  e.chars, e.read, e.corrected, e.match_kind,
                                  COALESCE(w.label, a.rule_label) AS label, COALESCE(w.pattern, a.rule_pattern) AS pattern
                           FROM alerts a JOIN events e ON e.id=a.event_id LEFT JOIN watchlist w ON w.id=a.watch_id
                           {('WHERE ' + ' AND '.join(w)) if w else ''}
                           ORDER BY a.created_at DESC, a.id DESC LIMIT ?""", (*a, limit))
        return [{**dict(r), "acked": bool(r["acked"]), "corrected": bool(r["corrected"]),
                 "chars": json.loads(r["chars"]) if r["chars"] else [],
                 "crop_url": f"/media/{r['crop_path']}" if r["crop_path"] else None,
                 "verified": r["outcome"] == "confirmed", "notice": ALERT_NOTICE} for r in rows]

    def ack_alert(self, alert_id: int, outcome: str = "dismissed", by: str = "",
                  at: float | None = None) -> int:
        """Answer one alert (any, again if need be): acked, with the outcome ("confirmed" |
        "misread" | "dismissed"), who answered and when."""
        at = time.time() if at is None else at
        return self._x("UPDATE alerts SET acked=1, outcome=?, acked_by=?, acked_at=? WHERE id=?",
                       (outcome, by, at, alert_id)).rowcount

    def dismiss_alerts(self, ids: list[int], by: str = "", at: float | None = None) -> list[int]:
        """Dismiss these alerts, the ones still open among them (an alert already answered keeps
        its answer). Returns the ids it dismissed. Alerts not named stay open, however new."""
        at = time.time() if at is None else at
        done: list[int] = []
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for start in range(0, len(ids), 500):
                    chunk = list(ids[start:start + 500])
                    marks = ",".join("?" * len(chunk))
                    cond = f"acked=0 AND id IN ({marks})"
                    done += [r[0] for r in self._db.execute(f"SELECT id FROM alerts WHERE {cond}", chunk)]
                    self._db.execute(f"UPDATE alerts SET acked=1, outcome='dismissed', acked_by=?, acked_at=? "
                                     f"WHERE {cond}", (by, at, *chunk))
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        return sorted(done)

    # -- cameras ---------------------------------------------------------------
    @staticmethod
    def _camera(r) -> dict:
        return {**dict(r), "enabled": bool(r["enabled"]), "loop": bool(r["loop"]), "config": json.loads(r["config"] or "{}")}

    def add_camera(self, name: str, source: str, loop: bool = False, enabled: bool = True,
                   config: dict | None = None) -> int:
        return self._x("INSERT INTO cameras (name, source, enabled, loop, config, created_at) VALUES (?,?,?,?,?,?)",
                       (name, str(source), int(enabled), int(loop), json.dumps(config or {}), time.time())).lastrowid

    def list_cameras(self) -> list[dict]:
        return [self._camera(r) for r in self._q("SELECT * FROM cameras ORDER BY id")]

    def get_camera(self, camera_id: int) -> dict | None:
        rows = self._q("SELECT * FROM cameras WHERE id=?", (camera_id,))
        return self._camera(rows[0]) if rows else None

    def update_camera(self, camera_id: int, **fields) -> None:
        f = {}
        for k, v in fields.items():
            if k in ("name", "source"):
                f[k] = str(v)
            elif k in ("enabled", "loop"):
                f[k] = int(bool(v))
            elif k == "config":
                f[k] = json.dumps(v or {})
        if f:
            self._x(f"UPDATE cameras SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), camera_id))

    def delete_camera(self, camera_id: int) -> bool:
        """Remove a camera; its sightings keep its name (events.camera_name)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("UPDATE events SET camera_name=(SELECT name FROM cameras WHERE id=?) "
                                 "WHERE camera_id=? AND camera_name IS NULL", (camera_id, camera_id))
                n = self._db.execute("DELETE FROM cameras WHERE id=?", (camera_id,)).rowcount
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        return n > 0

    # -- jobs ------------------------------------------------------------------
    def add_job(self, name: str) -> int:
        return self._x("INSERT INTO jobs (name, created_at) VALUES (?, ?)", (name, time.time())).lastrowid

    def update_job(self, job_id: int, **fields) -> None:
        allowed = {"status", "progress", "error", "plates", "duration", "finished_at"}
        f = {k: v for k, v in fields.items() if k in allowed}
        if f:
            self._x(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), job_id))

    def get_job(self, job_id: int) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return dict(rows[0]) if rows else None

    def count_jobs(self, statuses=("queued", "running")) -> int:
        marks = ",".join("?" * len(statuses))
        return self._q(f"SELECT COUNT(*) AS n FROM jobs WHERE status IN ({marks})", tuple(statuses))[0]["n"]

    def list_jobs(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    # -- settings ----------------------------------------------------------------
    def settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        for r in self._q("SELECT key, value FROM settings"):
            if r["key"] in s:
                s[r["key"]] = json.loads(r["value"])
        return s

    def update_settings(self, patch: dict) -> dict:
        with self._lock:
            for k, v in patch.items():
                if k in DEFAULT_SETTINGS:
                    self._db.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, json.dumps(v)))
        return self.settings()

    # -- users & sessions ------------------------------------------------------------
    # The rules (password strength, roles, the last administrator) live in accounts.py; these
    # are the rows. A user dict never carries the password hash except from user_login().
    @staticmethod
    def _user(r) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        d.pop("pw_hash", None)
        d["active"], d["must_change"] = bool(d["active"]), bool(d["must_change"])
        return d

    def user_count(self) -> int:
        return self._q("SELECT COUNT(*) FROM users")[0][0]

    def add_user(self, username: str, pw_hash: str, role: str, must_change: bool = False,
                 only_if_none: bool = False) -> int | None:
        """A new user's id. sqlite3.IntegrityError if the name is taken (any case). With
        only_if_none, None instead when any user exists: the first administrator is made
        once, even when two setup forms are sent at the same moment."""
        with self._lock:
            if only_if_none and self.user_count():
                return None
            return self._x("INSERT INTO users (username, pw_hash, role, active, created_at, must_change) "
                           "VALUES (?,?,?,1,?,?)",
                           (username, pw_hash, role, time.time(), int(must_change))).lastrowid

    def get_user(self, user_id: int | None = None, username: str | None = None) -> dict | None:
        if user_id is not None:
            rows = self._q(f"SELECT {USER_COLS} FROM users WHERE id=?", (user_id,))
        else:
            rows = self._q(f"SELECT {USER_COLS} FROM users WHERE username=?", (username,))
        return self._user(rows[0] if rows else None)

    def user_login(self, username: str) -> tuple[dict, str] | None:
        """(user, password hash) for a sign-in check; None for an unknown name."""
        rows = self._q(f"SELECT {USER_COLS}, pw_hash FROM users WHERE username=?", (username,))
        return (self._user(rows[0]), rows[0]["pw_hash"]) if rows else None

    def user_pw_hash(self, user_id: int) -> str | None:
        rows = self._q("SELECT pw_hash FROM users WHERE id=?", (user_id,))
        return rows[0][0] if rows else None

    def list_users(self) -> list[dict]:
        return [self._user(r) for r in self._q(f"SELECT {USER_COLS} FROM users ORDER BY username")]

    def active_admins(self) -> int:
        return self._q("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1")[0][0]

    def update_user(self, user_id: int, **fields) -> None:
        f = {}
        for k, v in fields.items():
            if k in ("role", "pw_hash"):
                f[k] = str(v)
            elif k in ("active", "must_change"):
                f[k] = int(bool(v))
            elif k == "last_login":
                f[k] = float(v)
        if f:
            self._x(f"UPDATE users SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), user_id))

    def delete_user(self, user_id: int) -> bool:
        with self._lock:
            self._db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            return self._db.execute("DELETE FROM users WHERE id=?", (user_id,)).rowcount > 0

    def add_session(self, token_hash: str, user_id: int, now: float, expires_at: float, ip: str = "",
                    user_agent: str = "", purpose: str = "") -> None:
        self._x("INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen, ip, user_agent, "
                "purpose) VALUES (?,?,?,?,?,?,?,?)",
                (token_hash, user_id, now, expires_at, now, ip, user_agent, purpose))

    def get_session(self, token_hash: str) -> dict | None:
        """The session with its user's name, role and active flag."""
        rows = self._q("SELECT s.*, u.username, u.role, u.active, u.must_change FROM sessions s "
                       "JOIN users u ON u.id=s.user_id WHERE s.token_hash=?", (token_hash,))
        if not rows:
            return None
        d = dict(rows[0])
        d["active"], d["must_change"] = bool(d["active"]), bool(d["must_change"])
        return d

    def update_session(self, token_hash: str, **fields) -> None:
        f = {k: v for k, v in fields.items() if k in ("last_seen", "purpose")}
        if f:
            self._x(f"UPDATE sessions SET {', '.join(f'{k}=?' for k in f)} WHERE token_hash=?",
                    (*f.values(), token_hash))

    def delete_session(self, token_hash: str) -> None:
        self._x("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int, keep: str | None = None) -> int:
        return self._x("DELETE FROM sessions WHERE user_id=? AND token_hash IS NOT ?", (user_id, keep)).rowcount

    def prune_sessions(self, now: float, idle_s: float) -> int:
        return self._x("DELETE FROM sessions WHERE expires_at<=? OR last_seen<?", (now, now - idle_s)).rowcount

    # -- webhook outbox (the delivery itself is outbox.py's) --------------------------------
    OUTBOX_DROPPED = "outbox_dropped"  # meta key: pending rows dropped over the bound, ever

    def outbox_add(self, body: str, now: float, max_pending: int, event_id: int | None = None,
                   plate: str | None = None, dest: str | None = None) -> int:
        """Queue one webhook body (with the event and plate it carries, if any, so deleting
        them deletes it); past `max_pending` pending rows the oldest go. Returns how many were
        dropped (also added to the running count in meta)."""
        with self._lock:
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("INSERT INTO outbox (created_at, next_at, body, event_id, plate, dest) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (now, now, body, event_id, plate, dest))
                over = db.execute("SELECT COUNT(*) FROM outbox WHERE status='pending'").fetchone()[0] - max_pending
                if over > 0:
                    db.execute("DELETE FROM outbox WHERE id IN (SELECT id FROM outbox WHERE status='pending' "
                               "ORDER BY id LIMIT ?)", (over,))
                    db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                               "value=CAST(CAST(value AS INTEGER) + ? AS TEXT)", (self.OUTBOX_DROPPED, str(over), over))
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return max(0, over)

    def outbox_clear(self) -> int:
        """Every undelivered and dead row (the webhook address changed: a backlog must never go
        to a new party)."""
        return self._x("DELETE FROM outbox WHERE status IN ('pending', 'dead')").rowcount

    def outbox_due(self, now: float, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM outbox WHERE status='pending' AND next_at<=? "
                                          "ORDER BY id LIMIT ?", (now, limit))]

    def outbox_next_at(self) -> float | None:
        return self._q("SELECT MIN(next_at) FROM outbox WHERE status='pending'")[0][0]

    def outbox_done(self, row_id: int) -> None:
        self._x("DELETE FROM outbox WHERE id=?", (row_id,))

    def outbox_failed(self, row_id: int, attempts: int, next_at: float | None, error: str) -> None:
        """A failed attempt: retry at `next_at`, or (None) give up and mark the row dead."""
        if next_at is None:
            self._x("UPDATE outbox SET status='dead', attempts=?, last_error=? WHERE id=?", (attempts, error, row_id))
        else:
            self._x("UPDATE outbox SET attempts=?, next_at=?, last_error=? WHERE id=?",
                    (attempts, next_at, error, row_id))

    def outbox_prune_dead(self, before: float, keep: int) -> int:
        """Dead rows older than `before`, and any past the newest `keep`, go."""
        with self._lock:
            n = self._db.execute("DELETE FROM outbox WHERE status='dead' AND created_at<?", (before,)).rowcount
            n += self._db.execute("DELETE FROM outbox WHERE status='dead' AND id NOT IN (SELECT id FROM outbox "
                                  "WHERE status='dead' ORDER BY id DESC LIMIT ?)", (keep,)).rowcount
        return n

    def outbox_status(self) -> dict:
        counts = dict(self._q("SELECT status, COUNT(*) FROM outbox GROUP BY status"))
        return {"pending": counts.get("pending", 0), "dead": counts.get("dead", 0),
                "dropped": int(self.get_meta(self.OUTBOX_DROPPED) or 0)}

    def outbox_last_error(self) -> str | None:
        rows = self._q("SELECT last_error FROM outbox WHERE last_error IS NOT NULL ORDER BY id DESC LIMIT 1")
        return rows[0][0] if rows else None

    # -- meta: small values that are not settings people change ----------------------------
    def get_meta(self, key: str) -> str | None:
        rows = self._q("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0][0] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        self._x("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))

    # -- audit log (the chain itself is audit.py's) -----------------------------------------
    AUDIT_ANCHOR = "audit_anchor"  # meta key: the hash of the last row retention removed

    def audit_last_hash(self) -> str:
        rows = self._q("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
        return rows[0][0] if rows else (self.get_meta(self.AUDIT_ANCHOR) or GENESIS)

    def append_audit(self, row: dict, chain) -> int:
        """Insert one audit row. `chain(prev_hash, row_with_id)` returns its hash. The last hash,
        the next id and the insert are one BEGIN IMMEDIATE transaction, so another process (the
        CLI beside the server) can neither take the same id nor fork the chain; a write lock it
        holds past busy_timeout is retried a few times before giving up."""
        for attempt in range(AUDIT_RETRIES):
            try:
                return self._append_audit_once(row, chain)
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) and "busy" not in str(e) or attempt == AUDIT_RETRIES - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
        raise AssertionError("unreachable")

    def _append_audit_once(self, row: dict, chain) -> int:
        with self._lock:
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            try:
                prev = self.audit_last_hash()
                seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='audit'").fetchall()
                top = db.execute("SELECT MAX(id) FROM audit").fetchone()[0] or 0
                rid = max(top, seq[0][0] if seq else 0) + 1
                digest = chain(prev, {**row, "id": rid})
                cols = ["id", *row.keys(), "prev_hash", "hash"]
                db.execute(f"INSERT INTO audit ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                           (rid, *row.values(), prev, digest))
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            return rid

    @staticmethod
    def _audit_where(username=None, action=None, since=None, until=None, q=None) -> tuple[str, list]:
        w, a = [], []
        if username:
            w.append("username=? COLLATE NOCASE"); a.append(username)
        if action:
            w.append("action=?"); a.append(action)
        if since is not None:
            w.append("at>=?"); a.append(since)
        if until is not None:
            w.append("at<?"); a.append(until)
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            w.append("(target LIKE ? ESCAPE '\\' OR query LIKE ? ESCAPE '\\' OR detail LIKE ? ESCAPE '\\' "
                     "OR purpose LIKE ? ESCAPE '\\')")
            a += [like] * 4
        return (" WHERE " + " AND ".join(w)) if w else "", a

    def audit_rows(self, limit: int = 100, offset: int = 0, **filters) -> tuple[list[dict], int]:
        """Newest first, with the total that match."""
        where, args = self._audit_where(**filters)
        total = self._q(f"SELECT COUNT(*) FROM audit{where}", args)[0][0]
        rows = self._q(f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                       (*args, int(limit), int(offset)))
        return [dict(r) for r in rows], total

    def audit_snapshot(self, **filters) -> tuple[int, int]:
        """(the newest id now, how many rows up to it match): what an export will hold."""
        with self._lock:
            upto = self._q("SELECT MAX(id) FROM audit")[0][0] or 0
            where, args = self._audit_where(**filters)
            where = f"{where} AND id<=?" if where else " WHERE id<=?"
            return upto, self._q(f"SELECT COUNT(*) FROM audit{where}", (*args, upto))[0][0]

    def iter_audit(self, upto: int, batch: int = 1000, **filters):
        """The matching rows with id <= `upto`, newest first, read a batch at a time (keyset
        paging: memory stays bounded however large the log)."""
        where, args = self._audit_where(**filters)
        where = f"{where} AND id<?" if where else " WHERE id<?"
        before = upto + 1
        while True:
            rows = self._q(f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?", (*args, before, batch))
            if not rows:
                return
            for r in rows:
                yield dict(r)
            before = rows[-1]["id"]

    def audit_chain(self, batch: int = 1000):
        """Every audit row oldest first, read a batch at a time (the log can be large)."""
        after = 0
        while True:
            rows = self._q("SELECT * FROM audit WHERE id>? ORDER BY id LIMIT ?", (after, batch))
            if not rows:
                return
            for r in rows:
                yield dict(r)
            after = rows[-1]["id"]

    def prune_audit(self, before: float) -> int:
        """Delete the oldest rows written before `before`, as an unbroken prefix of the chain
        (a clock set back never punches a hole in the middle), and keep the last deleted row's
        hash as the anchor the first remaining row must point at."""
        with self._lock:
            first_kept = self._q("SELECT MIN(id) FROM audit WHERE at>=?", (before,))[0][0]
            cond, args = ("id<?", (first_kept,)) if first_kept is not None else ("1", ())
            last = self._q(f"SELECT hash FROM audit WHERE {cond} ORDER BY id DESC LIMIT 1", args)
            if not last:
                return 0
            self._db.execute("BEGIN IMMEDIATE")
            try:
                n = self._db.execute(f"DELETE FROM audit WHERE {cond}", args).rowcount
                self._db.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (self.AUDIT_ANCHOR, last[0][0]))
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            return n
