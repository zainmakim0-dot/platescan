import numpy as np
import pytest

from platescan.store import DEFAULT_SETTINGS, SCHEMA_VERSION, Store


@pytest.fixture
def st(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def ev(st, plate="AXJL595", t=1000.0, **kw):
    kw.setdefault("display", plate[:4] + "-" + plate[4:])
    kw.setdefault("source", "photo")
    return st.add_event(plate=plate, first_seen=t, **kw)


def test_add_get_update_event(st):
    i = ev(st, confidence=0.93, chars=[0.9] * 7, box=[1, 2, 3, 4], record_id="00440", special_code="84CRO")
    e = st.get_event(i)
    assert e["plate"] == "AXJL595" and e["chars"] == [0.9] * 7 and e["box"] == [1, 2, 3, 4]
    assert e["last_seen"] == 1000.0 and e["dwell"] == 0 and e["frame_url"] is None
    st.update_event(i, last_seen=1060.0, frames=12)
    assert st.get_event(i)["dwell"] == 60 and st.get_event(i)["frames"] == 12


def test_search_wildcards_lookalikes_filters_and_paging(st):
    for n, p in enumerate(["AXJL595", "AXJL555", "RCKW386", "BEPC330"]):
        ev(st, p, t=1000.0 + n, source="camera" if n % 2 else "photo", record_id="x" if p != "AXJL555" else None)
    assert {r["plate"] for r in st.search("AXJL")[0]} == {"AXJL595", "AXJL555"}
    assert {r["plate"] for r in st.search("AXJL5?5")[0]} == {"AXJL595", "AXJL555"}
    assert {r["plate"] for r in st.search("*386")[0]} == {"RCKW386"}
    assert st.search("RCKVV386")[1] == 0
    assert {r["plate"] for r in st.search("8EPC330", lookalike=True)[0]} == {"BEPC330"}
    assert {r["plate"] for r in st.search(source="camera")[0]} == {"AXJL555", "BEPC330"}
    assert {r["plate"] for r in st.search(listed=False)[0]} == {"AXJL555"}
    rows, total = st.search(limit=2, offset=0)
    assert total == 4 and [r["plate"] for r in rows] == ["BEPC330", "RCKW386"]  # newest first
    assert st.search(since=1002.0)[1] == 2


def test_recent_visit_for_merging(st):
    i = ev(st, "AXJL595", t=1000.0, source="camera", camera_id=1)
    st.update_event(i, last_seen=1100.0)
    assert st.recent_visit("AXJL595", "camera", 1, since=1050.0)["id"] == i
    assert st.recent_visit("AXJL595", "camera", 2, since=1050.0) is None
    assert st.recent_visit("AXJL595", "camera", 1, since=1200.0) is None


def test_media_saved_and_pruned(st, tmp_path):
    i = ev(st, t=1_700_000_000.0)
    frame = np.full((900, 1600, 3), 120, np.uint8)
    crop = np.full((20, 60, 3), 200, np.uint8)
    paths = st.save_media(i, frame=frame, crop=crop, when=1_700_000_000.0)
    e = st.get_event(i)
    assert e["frame_url"].startswith("/media/2023-11-14/") and e["crop_url"].endswith("-plate.jpg")
    assert (st.media_dir / paths["frame_path"]).exists()
    import cv2
    assert cv2.imread(str(st.media_dir / paths["frame_path"])).shape[1] == 1280
    assert cv2.imread(str(st.media_dir / paths["crop_path"])).shape[1] >= 240
    st.add_alert(i, None, "unlisted")
    assert st.prune(before=1_800_000_000.0) == 1
    assert st.get_event(i) is None and not (st.media_dir / paths["frame_path"]).exists()
    assert st.list_alerts() == []


def test_plate_summary_and_stats(st):
    a = ev(st, "AXJL595", t=1000.0, source="camera", camera_id=1)
    st.update_event(a, last_seen=1300.0)
    ev(st, "AXJL595", t=5000.0, source="photo")
    ev(st, "RCKW386", t=5000.0, record_id="1")
    s = st.plate_summary("AXJL595")
    assert s["visits"] == 2 and s["first_seen"] == 1000.0 and s["last_seen"] == 5000.0
    assert s["avg_dwell"] == 300.0 and len(s["events"]) == 2
    assert st.plate_summary("NOPE123") is None
    stt = st.stats(since=0.0, until=6000.0, buckets=6)
    assert stt["total"] == 3 and stt["unique"] == 2 and stt["listed"] == 1
    assert len(stt["series"]) == 6 and sum(b["n"] for b in stt["series"]) == 3
    assert stt["by_source"] == {"camera": 1, "photo": 2}
    assert stt["top"][0]["plate"] == "AXJL595" and stt["top"][0]["n"] == 2


def test_watchlist_and_alerts(st):
    w = st.add_watch("AXJL*", "Stolen", fuzzy=True)
    i = ev(st)
    st.add_alert(i, w, "watchlist")
    rows = st.list_watch()
    assert rows[0]["pattern"] == "AXJL*" and rows[0]["hits"] == 1 and rows[0]["last_hit"] == 1000.0
    al = st.list_alerts(unacked_only=True)
    assert al[0]["plate"] == "AXJL595" and al[0]["label"] == "Stolen" and al[0]["display"] == "AXJL-595"
    assert st.dismiss_alerts([al[0]["id"]]) == [al[0]["id"]] and st.list_alerts(unacked_only=True) == []
    st.update_watch(w, active=False)
    assert st.list_watch()[0]["active"] is False
    assert st.delete_watch(w) and st.list_watch() == []


def test_alert_exists(st):
    i = ev(st)
    assert st.alert_exists(i, 5) is False
    st.add_alert(i, 5, "watchlist")
    assert st.alert_exists(i, 5) is True
    assert st.alert_exists(i, 6) is False          # different watch_id: not a match
    assert st.alert_exists(i, None) is False        # the "unlisted" rule uses watch_id None
    st.add_alert(i, None, "unlisted")
    assert st.alert_exists(i, None) is True


def test_cameras_jobs_settings(st):
    c = st.add_camera("Gate", "rtsp://x", config={"zone": [0, 0, 1, 1]})
    assert st.get_camera(c)["config"]["zone"] == [0, 0, 1, 1] and st.get_camera(c)["enabled"] is True
    st.update_camera(c, enabled=False, config={"min_plate_px": 40})
    assert st.list_cameras()[0]["enabled"] is False and st.get_camera(c)["config"] == {"min_plate_px": 40}
    assert st.delete_camera(c) and st.list_cameras() == []
    j = st.add_job("clip.mp4")
    st.update_job(j, status="done", progress=1.0)
    assert st.get_job(j)["status"] == "done" and st.list_jobs()[0]["id"] == j
    s = st.settings()
    assert s == DEFAULT_SETTINGS
    s2 = st.update_settings({"retention_days": 7, "bogus": 1})
    assert s2["retention_days"] == 7 and "bogus" not in s2
    assert Store(st.path).settings()["retention_days"] == 7


def test_delete_all(st):
    i = ev(st)
    st.save_media(i, crop=np.zeros((10, 30, 3), np.uint8), when=1000.0)
    st.delete_all()
    assert st.search()[1] == 0 and not any(st.media_dir.rglob("*.jpg"))


# -- server batch (schema v2) -------------------------------------------------------------

# The schema exactly as v1 shipped it (SCHEMA_VERSION = 1): the migration test builds a real v1
# database from it rather than trusting today's SCHEMA to describe the past.
V1_SCHEMA = """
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
  corrected INTEGER NOT NULL DEFAULT 0, original TEXT, note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ev_plate ON events(plate);
CREATE INDEX IF NOT EXISTS ev_first ON events(first_seen);
CREATE INDEX IF NOT EXISTS ev_visit ON events(plate, source, camera_id, last_seen);
CREATE INDEX IF NOT EXISTS ev_job ON events(job_id);
CREATE TABLE IF NOT EXISTS cameras (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL,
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


def _v1_db(path):
    import sqlite3
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(V1_SCHEMA)
    db.execute("PRAGMA user_version=1")
    db.execute("INSERT INTO cameras (id, name, source, enabled, loop, config, created_at) VALUES "
               "(1, 'Gate', 'rtsp://gate', 1, 0, '{\"zone\": [0, 0, 1, 1]}', 10.0), "
               "(2, 'Drive', '0', 0, 1, '{}', 11.0)")
    # camera 3 was deleted in v1; its visit is still stored and must never move to a new camera
    db.execute("INSERT INTO events (id, plate, display, chars, source, camera_id, first_seen, last_seen, box, "
               "frame_path, note) VALUES (7, 'AXJL595', 'AXJL-595', '[0.9, 0.8]', 'camera', 3, 100.0, 160.0, "
               "'[1, 2, 3, 4]', '1970-01-01/7-frame.jpg', 'kept')")
    db.execute("INSERT INTO events (id, plate, display, source, camera_id, first_seen, last_seen) VALUES "
               "(8, 'RCKW386', 'RCKW-386', 'camera', 1, 200.0, 200.0)")
    db.execute("INSERT INTO alerts (id, event_id, watch_id, reason, created_at) VALUES (1, 7, 1, 'watchlist', 101.0)")
    db.execute("INSERT INTO watchlist (id, pattern, label, created_at) VALUES (1, 'AXJL*', 'Stolen', 5.0)")
    db.execute("INSERT INTO jobs (id, name, created_at) VALUES (1, 'clip.mp4', 50.0)")
    db.execute("INSERT INTO settings (key, value) VALUES ('retention_days', '7')")
    db.close()


def test_migration_from_v1_keeps_data_and_adds_v2_columns(tmp_path):
    import sqlite3
    path = tmp_path / "v1.db"
    _v1_db(path)
    st = Store(path)
    try:
        assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION
        cols = {r["name"] for r in st._q("PRAGMA table_info(events)")}
        assert {"image_w", "image_h", "vehicle_rgb"} <= cols
        cams = st.list_cameras()
        assert [(c["id"], c["name"], c["source"], c["enabled"], c["loop"]) for c in cams] == \
            [(1, "Gate", "rtsp://gate", True, False), (2, "Drive", "0", False, True)]
        assert cams[0]["config"] == {"zone": [0, 0, 1, 1]} and cams[0]["created_at"] == 10.0
        e = st.get_event(7)
        assert e["plate"] == "AXJL595" and e["chars"] == [0.9, 0.8] and e["box"] == [1, 2, 3, 4]
        assert e["note"] == "kept" and e["dwell"] == 60.0 and e["frame_url"] == "/media/1970-01-01/7-frame.jpg"
        assert e["image_w"] is None and e["image_h"] is None and e["vehicle_rgb"] is None
        assert e["alert_count"] == 1 and e["alert_reasons"] == ["watchlist"]
        assert st.list_watch()[0]["hits"] == 1 and st.get_job(1)["name"] == "clip.mp4"
        assert st.settings()["retention_days"] == 7
        # AUTOINCREMENT, seeded past every id a stored visit uses (the deleted camera 3 too)
        assert "AUTOINCREMENT" in st._q("SELECT sql FROM sqlite_master WHERE name='cameras'")[0][0].upper()
        assert st.add_camera("New", "rtsp://new") == 4
        assert st.search(camera_id=4)[1] == 0
    finally:
        st.close()
    again = Store(path)                                   # idempotent: a second open changes nothing
    try:
        assert again._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION
        assert [c["id"] for c in again.list_cameras()] == [1, 2, 4] and again.search()[1] == 2
        assert again.add_camera("Newer", "1") == 5
    finally:
        again.close()
    raw = sqlite3.connect(str(path))
    assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='cameras_v2'").fetchone()[0] == 0
    raw.close()


def test_migration_failure_leaves_v1_untouched(tmp_path, monkeypatch):
    import sqlite3

    from platescan import store as storemod
    path = tmp_path / "v1.db"
    _v1_db(path)
    monkeypatch.setattr(storemod, "CAMERAS_V2", "CREATE TABLE cameras_v2 (this is not sql")
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    raw = sqlite3.connect(str(path))
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "image_w" not in {r[1] for r in raw.execute("PRAGMA table_info(events)")}
    assert raw.execute("SELECT COUNT(*) FROM cameras").fetchone()[0] == 2
    raw.close()


def _downgrade(path, to: int):
    """A real database as an earlier version left it: built now, then v4 (and, for v2, v3) taken out."""
    import sqlite3
    st = Store(path)
    ev = st.add_event(plate="AXJL595", display="AXJL-595", source="upload", first_seen=100.0, last_seen=100.0)
    st.add_alert(ev, None, "unlisted")
    st.close()
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("DROP TABLE outbox")
    for table, col in (("events", "hold"), ("alerts", "outcome"), ("alerts", "acked_by"), ("alerts", "acked_at")):
        db.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    if to <= 2:
        for t in ("sessions", "audit", "users", "meta"):
            db.execute(f"DROP TABLE {t}")
        db.execute("INSERT INTO settings (key, value) VALUES ('access_code', '\"1234\"')")
    db.execute(f"PRAGMA user_version={to}")
    db.close()
    return ev


@pytest.mark.parametrize("version", [3, 2])
def test_migration_to_v5(tmp_path, version):
    import sqlite3
    path = tmp_path / f"v{version}.db"
    ev = _downgrade(path, version)
    for _ in range(2):                                     # idempotent: the second open changes nothing
        st = Store(path)
        try:
            assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 7
            assert st.get_event(ev)["hold"] is False and st.get_event(ev)["alert_count"] == 1
            assert {"outcome", "acked_by", "acked_at"} <= {r["name"] for r in st._q("PRAGMA table_info(alerts)")}
            assert st._q("SELECT COUNT(*) FROM outbox")[0][0] == 0
            assert {"event_id", "plate"} <= {r["name"] for r in st._q("PRAGMA table_info(outbox)")}
            assert "access_code" not in st.settings() and st._q("SELECT COUNT(*) FROM users")[0][0] == 0
        finally:
            st.close()
    raw = sqlite3.connect(str(path))
    assert raw.execute("SELECT hold FROM events").fetchone() == (0,)
    raw.close()


def test_secure_delete_is_on(st):
    assert st._q("PRAGMA secure_delete")[0][0] == 1


def test_camera_ids_are_never_reused(st):
    a = st.add_camera("A", "0")
    b = st.add_camera("B", "1")
    assert st.delete_camera(b)
    assert st.add_camera("C", "2") == b + 1               # not b again: b's visits stay b's
    assert st.delete_camera(a) and st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION


def test_events_carry_image_size_rgb_region_name_and_alerts(st):
    i = ev(st, region="CA-ON", image_w=1920, image_h=1080, vehicle_rgb=(200, 30, 40), chars=[0.9, 0.5])
    j = ev(st, "ZZZZ999", t=2000.0, region="XX-NONE")
    w = st.add_watch("AXJL*", "Stolen")
    st.add_alert(i, w, "watchlist")
    st.add_alert(i, None, "unlisted")
    st.add_alert(i, w + 1, "watchlist")
    e = st.get_event(i)
    assert e["image_w"] == 1920 and e["image_h"] == 1080 and e["vehicle_rgb"] == [200, 30, 40]
    assert e["region_name"] == "Ontario" and st.get_event(j)["region_name"] is None
    assert e["alert_count"] == 3 and e["alert_reasons"] == ["unlisted", "watchlist"]
    other = st.get_event(j)
    assert other["alert_count"] == 0 and other["alert_reasons"] == []
    rows = {r["id"]: r for r in st.search()[0]}
    assert rows[i]["alert_count"] == 3 and rows[j]["alert_count"] == 0
    assert st.search(alerts_only=True)[0][0]["alert_reasons"] == ["unlisted", "watchlist"]
    s = st.plate_summary("AXJL595")
    assert s["alerts"] == 3 and s["events"][0]["alert_count"] == 3
    assert st.recent_visit("AXJL595", "photo", None, since=0)["alert_count"] == 3
    al = st.list_alerts()
    assert all(a["chars"] == [0.9, 0.5] for a in al) and len(al) == 3


def test_event_reads_are_one_query_each(st, monkeypatch):
    for n in range(20):
        i = ev(st, f"AB{n:03d}CD", t=1000.0 + n)
        st.add_alert(i, None, "unlisted")
    calls = []
    real = st._q
    monkeypatch.setattr(st, "_q", lambda sql, args=(), con=None: calls.append(sql) or real(sql, args, con))
    rows, total = st.search(limit=50)
    assert total == 20 and all(r["alert_count"] == 1 for r in rows)
    assert len(calls) == 2                                # the count and the page, not one per event
    calls.clear()
    st.plate_summary("AB001CD")
    assert len(calls) == 2                                # the events and the plate's alert total


def test_stats_with_clock_aligned_edges(st):
    for t in (100.0, 159.9, 160.0, 299.0, 300.0, 50.0):
        ev(st, t=t)
    s = st.stats(edges=[100.0, 160.0, 220.0, 300.0])
    assert s["since"] == 100.0 and s["until"] == 300.0 and s["total"] == 4
    assert [(b["t"], b["n"]) for b in s["series"]] == [(100.0, 2), (160.0, 1), (220.0, 1)]
    assert len(st.stats(since=0.0, until=600.0, buckets=6)["series"]) == 6   # equal slices still work


def test_migration_error_after_sqlite_ended_the_transaction_is_reported_as_itself(tmp_path, monkeypatch):
    # SQLite rolls a transaction back by itself on some errors (disk full, I/O). The migration
    # must then re-raise that error, not "cannot rollback - no transaction is active".
    import sqlite3

    from platescan import store as storemod
    path = tmp_path / "v1.db"
    _v1_db(path)
    monkeypatch.setattr(storemod, "CAMERAS_V2", "ROLLBACK")      # the transaction ends mid-migration...
    with pytest.raises(sqlite3.OperationalError, match="no such table: cameras_v2"):   # ...then a step fails
        Store(path)
    raw = sqlite3.connect(str(path))
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "image_w" not in {r[1] for r in raw.execute("PRAGMA table_info(events)")}
    raw.close()


# -- final review ---------------------------------------------------------------------------

def test_a_picture_opencv_cannot_write_is_logged_not_silent(st, monkeypatch, caplog):
    import logging

    import platescan.store as store_mod
    monkeypatch.setattr(store_mod.cv2, "imwrite", lambda *a, **k: False)   # a full disk, say
    i = ev(st)
    with caplog.at_level(logging.WARNING, logger="platescan"):
        out = st.save_media(i, frame=np.zeros((20, 40, 3), np.uint8), crop=np.zeros((10, 30, 3), np.uint8),
                            when=1000.0)
    assert out == {} and st.get_event(i)["crop_path"] is None
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(msgs) == 2 and all(f"event {i}" in m for m in msgs), msgs


# -- ship readiness (schema v3) -------------------------------------------------------------

# v2 as it shipped: v1 plus the image size and colour columns, and AUTOINCREMENT camera ids.
V2_SCHEMA = V1_SCHEMA.replace(
    "note TEXT NOT NULL DEFAULT ''\n);",
    "note TEXT NOT NULL DEFAULT '',\n  image_w INTEGER, image_h INTEGER, vehicle_rgb TEXT\n);").replace(
    "CREATE TABLE IF NOT EXISTS cameras (\n  id INTEGER PRIMARY KEY,",
    "CREATE TABLE IF NOT EXISTS cameras (\n  id INTEGER PRIMARY KEY AUTOINCREMENT,")


def test_migration_from_v2_adds_accounts_and_audit_and_drops_the_access_code(tmp_path):
    import sqlite3
    assert V2_SCHEMA.count("AUTOINCREMENT") == 1 and "vehicle_rgb" in V2_SCHEMA
    path = tmp_path / "v2.db"
    db = sqlite3.connect(str(path), isolation_level=None)
    db.executescript(V2_SCHEMA)
    db.execute("PRAGMA user_version=2")
    db.execute("INSERT INTO events (id, plate, display, source, first_seen, last_seen, image_w) VALUES "
               "(4, 'AXJL595', 'AXJL-595', 'photo', 100.0, 100.0, 1920)")
    db.execute("INSERT INTO settings (key, value) VALUES ('access_code', '\"ABCD2345\"'), ('retention_days', '7')")
    db.close()
    for _ in range(2):                                     # idempotent: a second open changes nothing
        st = Store(path)
        assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 7
        assert st.get_event(4)["hold"] is False and st._q("SELECT COUNT(*) FROM outbox")[0][0] == 0
        tables = {r[0] for r in st._q("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"users", "sessions", "audit", "meta"} <= tables
        assert st.get_event(4)["image_w"] == 1920 and st.settings()["retention_days"] == 7
        assert st._q("SELECT COUNT(*) FROM settings WHERE key='access_code'")[0][0] == 0
        assert st.settings()["purposes"] and st.settings()["require_purpose"] is True
        assert st.settings()["audit_retention_days"] == 730
        st.close()
    st = Store(path)
    uid = st.add_user("admin", "scrypt$x", "admin")
    assert st.get_user(username="ADMIN")["id"] == uid     # usernames are case-insensitive
    st.close()


def test_a_v1_database_goes_all_the_way_to_the_current_schema(tmp_path):
    path = tmp_path / "v1.db"
    _v1_db(path)
    st = Store(path)
    assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 7 and st.user_count() == 0
    st.close()


def test_a_slow_read_never_holds_up_a_camera_write(tmp_path, monkeypatch):
    """Reads run on their own connections: a search stuck mid-fetch (a slow GLOB scan over a
    big history) must not make a camera's add_event wait for it."""
    import sqlite3
    import threading
    import time
    from platescan import store as store_mod

    gate, inside = threading.Event(), threading.Event()
    reader_thread = []

    class SlowRow(sqlite3.Row):
        def __new__(cls, cursor, row):
            if threading.current_thread() in reader_thread:
                inside.set()
                gate.wait(5)
            return super().__new__(cls, cursor, row)

    monkeypatch.setattr(store_mod.sqlite3, "Row", SlowRow)
    st = Store(tmp_path / "p.db", tmp_path / "media")
    ev(st, "AXJL595")
    th = threading.Thread(target=lambda: st.search(q="AXJL"))
    reader_thread.append(th)
    th.start()
    assert inside.wait(5)
    t0 = time.monotonic()
    done = threading.Event()
    w = threading.Thread(target=lambda: (ev(st, "BBBB222", t=2000.0), done.set()))
    w.start()
    finished = done.wait(2)
    gate.set()
    th.join(5)
    w.join(5)
    assert finished, "the write waited for the read"
    assert time.monotonic() - t0 < 2


def test_reads_see_committed_writes_and_a_locked_writer_sees_its_own(st):
    a = ev(st, "AXJL595")
    assert st.get_event(a)["plate"] == "AXJL595"          # committed: the read connection sees it
    st.update_event(a, note="seen")
    assert st.get_event(a)["note"] == "seen"
    with st._lock:                                          # inside a write transaction...
        st._db.execute("BEGIN IMMEDIATE")
        try:
            st._db.execute("UPDATE events SET note='pending' WHERE id=?", (a,))
            assert st.get_event(a)["note"] == "pending"    # ...the writer's own change is visible
        finally:
            st._db.execute("ROLLBACK")
    assert st.get_event(a)["note"] == "seen"


def test_stats_counts_in_sql_match_python_bucketing(st):
    import bisect
    import random
    rnd = random.Random(3)
    times = [1000.0 + rnd.random() * 1000 for _ in range(300)]
    for i, t in enumerate(times):
        ev(st, f"AB{i % 37:03d}CD", t=t)
    edges = [1000.0, 1100.0, 1350.0, 1351.0, 1700.0, 2000.0]
    s = st.stats(edges=edges)
    want = [0] * (len(edges) - 1)
    for t in times:
        want[bisect.bisect_right(edges, t) - 1] += 1
    assert [b["n"] for b in s["series"]] == want and s["total"] == 300 and s["unique"] == 37


def test_export_pages_walk_the_first_seen_index_without_a_temp_sort(st, monkeypatch):
    for n in range(30):
        ev(st, f"AB{n:03d}CD", t=1000.0 + n // 3)            # ties on first_seen too
    sqls = []
    real = st._q
    monkeypatch.setattr(st, "_q", lambda sql, args=(), *c: sqls.append((sql, args)) or real(sql, args, *c))
    top, total = st.export_snapshot()
    got = [e["id"] for e in st.iter_events(top, page=7)]
    want = [e["id"] for e in st.search(limit=100)[0]]
    assert got == want and total == 30
    pages = [(q, a) for q, a in sqls if "LIMIT ?" in q and "ORDER BY first_seen DESC" in q and "OFFSET" not in q]
    assert len(pages) >= 2
    for i, (q, a) in enumerate(pages):
        a = (*a[:-1], 1000)                                  # plan a full-size page
        plan = " ".join(r[3] for r in st._db.execute("EXPLAIN QUERY PLAN " + q, a))
        assert "TEMP B-TREE" not in plan and "ev_first" in plan, plan
        if i:                                                # later pages: a range, not a scan from the top
            assert "SEARCH events USING INDEX ev_first" in plan, plan


def test_alerts_keep_a_deleted_rule_and_sightings_a_removed_camera(st):
    w = st.add_watch("AXJL*", "Stolen")
    cam = st.add_camera("North gate", "rtsp://cam")
    i = st.add_event(plate="AXJL595", display="AXJL-595", source="camera", camera_id=cam, first_seen=1000.0)
    a = st.add_alert(i, w, "On your watchlist")
    assert st.delete_watch(w) and st.delete_camera(cam)
    [al] = st.list_alerts()
    assert al["id"] == a and al["label"] == "Stolen" and al["pattern"] == "AXJL*"
    assert st.alerts_for_events([i])[i][0]["label"] == "Stolen"
    assert st.get_event(i)["camera_name"] == "North gate"
    w2 = st.add_watch("BBB*", "New rule")                                 # a live rule still wins
    st.add_alert(i, w2, "x")
    assert {x["label"] for x in st.list_alerts()} == {"Stolen", "New rule"}


def test_v6_database_gains_the_v7_snapshot_columns(tmp_path):
    import sqlite3
    st = Store(tmp_path / "p.db", tmp_path / "media")
    st.close()
    db = sqlite3.connect(tmp_path / "p.db")
    db.execute("ALTER TABLE alerts DROP COLUMN rule_pattern")
    db.execute("ALTER TABLE events DROP COLUMN camera_name")
    db.execute("CREATE TABLE w6 (id INTEGER PRIMARY KEY, pattern TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', "
               "fuzzy INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL)")
    db.execute("INSERT INTO w6 VALUES (1, 'AAA*', 'a', 1, 1, 0), (2, 'BBB*', 'b', 1, 1, 0)")
    db.execute("DROP TABLE watchlist"); db.execute("ALTER TABLE w6 RENAME TO watchlist")
    db.execute("INSERT INTO alerts (event_id, watch_id, reason, created_at) VALUES (1, 5, 'x', 0)")  # rule 5 deleted
    db.execute("PRAGMA user_version=6")
    db.commit(); db.close()
    st = Store(tmp_path / "p.db", tmp_path / "media")
    assert st._q("PRAGMA user_version")[0][0] == 7
    assert "rule_pattern" in {r["name"] for r in st._q("PRAGMA table_info(alerts)")}
    assert "camera_name" in {r["name"] for r in st._q("PRAGMA table_info(events)")}
    assert [w["pattern"] for w in st.list_watch()] == ["BBB*", "AAA*"]
    assert st.add_watch("CCC*") == 6                                       # past every id an alert names
    Store(tmp_path / "p.db", tmp_path / "media")                           # idempotent
