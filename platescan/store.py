"""Everything platescan remembers: plate events with their images, cameras, the watchlist,
alerts, video jobs, and settings. One SQLite file (WAL) plus a media folder of JPEGs.

One connection guarded by a lock: writes are tiny and infrequent (a few per second at most),
so this is simpler than a pool and safe across the camera threads.
"""
from __future__ import annotations

import bisect
import json
import logging
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .formats import REGIONS, lookalike_class

log = logging.getLogger("platescan")
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  plate TEXT NOT NULL, display TEXT NOT NULL, read TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0, chars TEXT NOT NULL DEFAULT '[]',
  region TEXT, country TEXT,
  source TEXT NOT NULL, camera_id INTEGER, job_id INTEGER, video_ts REAL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL, frames INTEGER NOT NULL DEFAULT 1,
  match_kind TEXT, record_id TEXT, special_code TEXT,
  vehicle_type TEXT, vehicle_color TEXT, make TEXT, model TEXT, direction TEXT,
  box TEXT, frame_path TEXT, crop_path TEXT,
  corrected INTEGER NOT NULL DEFAULT 0, original TEXT, note TEXT NOT NULL DEFAULT '',
  image_w INTEGER, image_h INTEGER, vehicle_rgb TEXT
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
  id INTEGER PRIMARY KEY, pattern TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  fuzzy INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, watch_id INTEGER, reason TEXT NOT NULL,
  created_at REAL NOT NULL, acked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS al_event ON alerts(event_id);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
  progress REAL NOT NULL DEFAULT 0, error TEXT, plates INTEGER NOT NULL DEFAULT 0,
  duration REAL, created_at REAL NOT NULL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
    "access_code": "",
}

EVENT_COLS = {"plate", "display", "read", "confidence", "chars", "region", "country", "source",
              "camera_id", "job_id", "video_ts", "first_seen", "last_seen", "frames", "match_kind",
              "record_id", "special_code", "vehicle_type", "vehicle_color", "make", "model",
              "direction", "box", "frame_path", "crop_path", "corrected", "original", "note",
              "image_w", "image_h", "vehicle_rgb"}
JSON_COLS = {"chars", "box", "vehicle_rgb"}
# Columns schema v2 added to events (v1 databases get them, NULL for existing rows).
V2_EVENT_COLS = (("image_w", "INTEGER"), ("image_h", "INTEGER"), ("vehicle_rgb", "TEXT"))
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
    key = re.sub(r"[^A-Z0-9*?]", "", (q or "").upper())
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


class Store:
    def __init__(self, path: str | Path, media_dir: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.media_dir = Path(media_dir) if media_dir else self.path.parent / "media"
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        # SCHEMA runs first, on v1 databases too (its CREATE ... IF NOT EXISTS leave old tables
        # as they are), then _migrate. So an index or anything else that names a v2 column
        # must go in _migrate, not in SCHEMA, or opening a v1 database fails before migrating.
        self._db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Bring a v1 database to v2. Idempotent: each step checks the schema itself, and the
        whole upgrade is one transaction, so a crash half-way leaves the v1 database as it was.

        v2: events gain image_w/image_h (the box's coordinate space) and vehicle_rgb; cameras
        get AUTOINCREMENT ids, so a new camera never takes a deleted one's id (and its visits)."""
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
                if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:  # SQLite may already have rolled back (disk full, I/O error)
                    db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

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
               listed=None, alerts_only=False, plate=None) -> tuple[str, list]:
        w, a = [], []
        if plate:
            w.append("plate=?"); a.append(plate)
        elif q:
            w.append("plate GLOB ?"); a.append(plate_glob(q, lookalike))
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
        return (" WHERE " + " AND ".join(w)) if w else "", a

    def search(self, q: str = "", lookalike: bool = False, since=None, until=None, source=None,
               camera_id=None, listed=None, alerts_only=False, limit: int = 50, offset: int = 0):
        where, args = self._where(q, lookalike, since, until, source, camera_id, listed, alerts_only)
        total = self._q(f"SELECT COUNT(*) FROM events{where}", args)[0][0]
        rows = self._q(f"{EVENT_SELECT}{where} ORDER BY first_seen DESC, events.id DESC LIMIT ? OFFSET ?",
                       (*args, int(limit), int(offset)))
        return [self._event(r) for r in rows], total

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
        one = lambda sql, a=args: self._q(sql, a)[0][0]
        total = one(f"SELECT COUNT(*) FROM events{where}")
        unique = one(f"SELECT COUNT(DISTINCT plate) FROM events{where}")
        listed = one(f"SELECT COUNT(*) FROM events{where}{' AND' if where else ' WHERE'} record_id IS NOT NULL")
        series = [{"t": t, "n": 0} for t in edges[:-1]]
        for (t,) in self._q(f"SELECT first_seen FROM events{where}", args):
            i = min(len(series) - 1, max(0, bisect.bisect_right(edges, t) - 1))
            series[i]["n"] += 1
        by_source = {r[0]: r[1] for r in self._q(f"SELECT source, COUNT(*) FROM events{where} GROUP BY source ORDER BY source", args)}
        top = [{"plate": r[0], "display": r[1], "n": r[2]} for r in self._q(
            f"SELECT plate, MAX(display), COUNT(*) AS n FROM events{where} GROUP BY plate ORDER BY n DESC, plate LIMIT 5", args)]
        alerts = one("SELECT COUNT(*) FROM alerts WHERE created_at>=? AND created_at<?", (since, until))
        open_alerts = one("SELECT COUNT(*) FROM alerts WHERE acked=0", ())
        return {"since": since, "until": until, "total": total, "unique": unique, "listed": listed,
                "alerts": alerts, "open_alerts": open_alerts, "series": series, "by_source": by_source, "top": top}

    def _unlink_media(self, rows) -> None:
        for r in rows:
            for c in ("frame_path", "crop_path"):
                if r[c]:
                    (self.media_dir / r[c]).unlink(missing_ok=True)

    def delete_event(self, event_id: int) -> bool:
        rows = self._q("SELECT frame_path, crop_path FROM events WHERE id=?", (event_id,))
        if not rows:
            return False
        self._unlink_media(rows)
        with self._lock:
            self._db.execute("DELETE FROM alerts WHERE event_id=?", (event_id,))
            self._db.execute("DELETE FROM events WHERE id=?", (event_id,))
        return True

    def prune(self, before: float) -> int:
        rows = self._q("SELECT id, frame_path, crop_path FROM events WHERE last_seen<?", (before,))
        self._unlink_media(rows)
        with self._lock:
            self._db.execute("DELETE FROM alerts WHERE event_id IN (SELECT id FROM events WHERE last_seen<?)", (before,))
            self._db.execute("DELETE FROM events WHERE last_seen<?", (before,))
        return len(rows)

    def delete_all(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM alerts")
            self._db.execute("DELETE FROM events")
            self._db.execute("DELETE FROM jobs")
        # A file another process holds open must not make "delete everything" fail half-way:
        # the rows are already gone, so remove what can be removed and keep the folder.
        shutil.rmtree(self.media_dir, ignore_errors=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)

    # -- media ---------------------------------------------------------------
    def save_media(self, event_id: int, frame: np.ndarray | None = None, crop: np.ndarray | None = None,
                   when: float | None = None) -> dict:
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
        return self._x("DELETE FROM watchlist WHERE id=?", (watch_id,)).rowcount > 0

    def add_alert(self, event_id: int, watch_id: int | None, reason: str) -> int:
        return self._x("INSERT INTO alerts (event_id, watch_id, reason, created_at) VALUES (?,?,?,?)",
                       (event_id, watch_id, reason, time.time())).lastrowid

    def alert_exists(self, event_id: int, watch_id: int | None) -> bool:
        return bool(self._q("SELECT 1 FROM alerts WHERE event_id=? AND watch_id IS ? LIMIT 1",
                            (event_id, watch_id)))

    def list_alerts(self, unacked_only: bool = False, limit: int = 100) -> list[dict]:
        rows = self._q(f"""SELECT a.*, e.plate, e.display, e.crop_path, e.camera_id, e.source, e.first_seen,
                                  e.chars, e.read, e.corrected, e.match_kind, w.label, w.pattern
                           FROM alerts a JOIN events e ON e.id=a.event_id LEFT JOIN watchlist w ON w.id=a.watch_id
                           {'WHERE a.acked=0' if unacked_only else ''}
                           ORDER BY a.created_at DESC, a.id DESC LIMIT ?""", (limit,))
        return [{**dict(r), "acked": bool(r["acked"]), "corrected": bool(r["corrected"]),
                 "chars": json.loads(r["chars"]) if r["chars"] else [],
                 "crop_url": f"/media/{r['crop_path']}" if r["crop_path"] else None} for r in rows]

    def ack_alert(self, alert_id: int | None = None) -> int:
        if alert_id is None:
            return self._x("UPDATE alerts SET acked=1 WHERE acked=0").rowcount
        return self._x("UPDATE alerts SET acked=1 WHERE id=?", (alert_id,)).rowcount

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
        return self._x("DELETE FROM cameras WHERE id=?", (camera_id,)).rowcount > 0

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
