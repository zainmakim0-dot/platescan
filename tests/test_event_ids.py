"""R10: event ids are never reused (schema v6, AUTOINCREMENT), and a visit update lands only on
its own event."""
import sqlite3

import pytest

from platescan.store import SCHEMA_VERSION, Store

from .test_store import _downgrade, _v1_db


def _strip_autoincrement(path, version):
    """Rebuild events as v5 and earlier had it (INTEGER PRIMARY KEY, no AUTOINCREMENT)."""
    db = sqlite3.connect(str(path), isolation_level=None)
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name='events'").fetchone()[0]
    idx = [r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='events' AND sql IS NOT NULL")]
    db.execute("BEGIN")
    db.execute(sql.replace("CREATE TABLE events", "CREATE TABLE ev_old").replace(" AUTOINCREMENT", ""))
    db.execute("INSERT INTO ev_old SELECT * FROM events")
    db.execute("DROP TABLE events")
    db.execute("ALTER TABLE ev_old RENAME TO events")
    for i in idx:
        db.execute(i)
    db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
    db.execute(f"PRAGMA user_version={version}")
    db.execute("COMMIT")
    assert "AUTOINCREMENT" not in db.execute("SELECT sql FROM sqlite_master WHERE name='events'").fetchone()[0]
    db.close()


def _check_migrated(path, ev):
    for _ in range(2):  # idempotent
        st = Store(path)
        try:
            assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 7
            assert "AUTOINCREMENT" in st._q("SELECT sql FROM sqlite_master WHERE name='events'")[0][0].upper()
            assert st.get_event(ev)["plate"] == "AXJL595" and st.get_event(ev)["alert_count"] == 1
            names = {r[0] for r in st._q("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='events'")}
            assert {"ev_plate", "ev_first", "ev_visit", "ev_job"} <= names
            assert st._q("SELECT COUNT(*) FROM sqlite_master WHERE name='events_v6'")[0][0] == 0
        finally:
            st.close()
    st = Store(path)
    try:
        assert st.delete_event(ev)
        new = st.add_event(plate="BEPC330", display="BEPC-330", source="upload", first_seen=1.0)
        assert new > ev  # the deleted id is not handed out again
    finally:
        st.close()


@pytest.mark.parametrize("version", [5, 2])
def test_migration_to_v6_gives_events_autoincrement(tmp_path, version):
    path = tmp_path / f"v{version}.db"
    if version == 5:
        st = Store(path)
        ev = st.add_event(plate="AXJL595", display="AXJL-595", source="upload", first_seen=100.0, last_seen=100.0)
        st.add_alert(ev, None, "unlisted")
        st.close()
    else:
        ev = _downgrade(path, 2)
    _strip_autoincrement(path, version)
    _check_migrated(path, ev)


def test_migration_from_v1_gives_events_autoincrement(tmp_path):
    path = tmp_path / "v1.db"
    _v1_db(path)
    st = Store(path)
    try:
        assert "AUTOINCREMENT" in st._q("SELECT sql FROM sqlite_master WHERE name='events'")[0][0].upper()
        top = st._q("SELECT MAX(id) FROM events")[0][0] or 0
        assert st.add_event(plate="X1", display="X1", source="upload", first_seen=1.0) > top
    finally:
        st.close()


def test_ids_not_reused_after_delete_all(tmp_path):
    st = Store(tmp_path / "e.db")
    a = st.add_event(plate="AXJL595", display="AXJL-595", source="camera", camera_id=1, first_seen=1.0)
    st.delete_all()
    b = st.add_event(plate="BEPC330", display="BEPC-330", source="upload", first_seen=2.0)
    assert b != a
    # a camera track still holding the old id updates nothing
    assert st.update_visit(a, "AXJL595", "camera", 1, last_seen=50.0, frames=9) is False
    assert st.get_event(b)["last_seen"] == 2.0


def test_update_visit_checks_plate_source_and_camera(tmp_path):
    st = Store(tmp_path / "e.db")
    a = st.add_event(plate="AXJL595", display="AXJL-595", source="camera", camera_id=1, first_seen=10.0)
    assert st.update_visit(a, "BEPC330", "camera", 1, last_seen=20.0) is False
    assert st.update_visit(a, "AXJL595", "upload", 1, last_seen=20.0) is False
    assert st.update_visit(a, "AXJL595", "camera", 2, last_seen=20.0) is False
    assert st.get_event(a)["last_seen"] == 10.0
    assert st.update_visit(a, "AXJL595", "camera", 1, last_seen=20.0, frames=3) is True
    assert st.get_event(a)["last_seen"] == 20.0 and st.get_event(a)["frames"] == 3
    # a wall clock set back never gives a negative dwell
    assert st.update_visit(a, "AXJL595", "camera", 1, last_seen=5.0)
    assert st.get_event(a)["last_seen"] == 10.0 and st.get_event(a)["dwell"] == 0
