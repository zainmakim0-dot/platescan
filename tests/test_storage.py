"""The storage cap, holds, and the free-disk floor: thresholds injected, nothing real filled."""
import logging
import time
from types import SimpleNamespace

import numpy as np
import pytest

from platescan.services import Paths, Services
from platescan.storage import GB, DiskGuard, dir_bytes, enforce_cap
from platescan.store import Store

IMG = np.random.default_rng(0).integers(0, 255, (400, 600, 3), dtype=np.uint8)  # noise: big JPEGs


def add(st, n, t, photo=True):
    eid = st.add_event(plate=f"AB{n:04d}", display=f"AB-{n:04d}", source="upload", first_seen=t, last_seen=t)
    if photo:
        st.save_media(eid, frame=IMG, when=t)
    st.add_alert(eid, None, "unlisted")
    return eid


def test_the_cap_removes_the_oldest_unheld_events_with_photos_and_alerts(tmp_path):
    st = Store(tmp_path / "s.db")
    ids = [add(st, i, 1000.0 + i) for i in range(6)]
    st.set_hold(ids[0], True)
    each = dir_bytes(st.media_dir) // 6
    cap = st.db_live_bytes() + dir_bytes(st.media_dir) - 2 * each - 10   # room for all but ~2.x photos
    removed = enforce_cap(st, cap)
    left = [e["id"] for e in st.search(limit=10)[0]]
    assert removed == 3 and sorted(left) == [ids[0], *ids[4:]]            # the held one stays, though oldest
    assert st.get_event(ids[1]) is None and st._q("SELECT COUNT(*) FROM alerts")[0][0] == 3
    assert dir_bytes(st.media_dir) + st.db_live_bytes() <= cap
    assert len(list(st.media_dir.rglob("*.jpg"))) == 3
    assert enforce_cap(st, 0) == 0                                        # 0: no cap


def test_the_cap_stops_when_only_held_events_are_left(tmp_path, caplog):
    st = Store(tmp_path / "s.db")
    st.set_hold(add(st, 1, 1000.0), True)
    with caplog.at_level(logging.WARNING, "platescan"):
        assert enforce_cap(st, 1) == 0
    assert st.search()[1] == 1 and "on hold" in caplog.text


def test_retention_skips_held_events(tmp_path):
    st = Store(tmp_path / "s.db")
    old, held, new = add(st, 1, 100.0), add(st, 2, 100.0), add(st, 3, 5000.0)
    st.set_hold(held, True)
    assert st.prune(before=1000.0) == 1
    assert st.get_event(old) is None and st.get_event(held)["hold"] is True and st.get_event(new)


def services(tmp_path, free):
    usage = lambda path: SimpleNamespace(total=100 * GB, used=0, free=free[0])
    return Services(Paths(tmp_path), notifiers=[], start_threads=False, disk_floor_bytes=2 * GB, disk_usage=usage)


def test_janitor_applies_the_cap_setting(tmp_path):
    free = [50 * GB]
    s = services(tmp_path, free)
    for i in range(4):
        add(s.store, i, time.time())
    s.update_settings({"max_storage_gb": 0})
    assert s.janitor_once() == 0
    s.update_settings({"max_storage_gb": (s.store.db_live_bytes() + 1000) / GB})
    assert s.janitor_once() == 4 and s.store.search()[1] == 0


@pytest.mark.parametrize("bad", [-1, 10001, "5", None, True])
def test_max_storage_gb_is_validated(tmp_path, bad):
    s = services(tmp_path, [50 * GB])
    with pytest.raises(ValueError):
        s.update_settings({"max_storage_gb": bad})
    assert s.settings()["max_storage_gb"] == 20
    assert s.update_settings({"max_storage_gb": 10000})["max_storage_gb"] == 10000


def test_low_disk_saves_reads_without_photos_and_warns_hourly(tmp_path, caplog):
    free = [1 * GB]
    s = services(tmp_path, free)
    with caplog.at_level(logging.WARNING, "platescan"):
        eid = add(s.store, 1, 1000.0)
        add(s.store, 2, 1001.0)
    assert s.store.get_event(eid)["frame_path"] is None and not list(s.store.media_dir.rglob("*.jpg"))
    assert caplog.text.count("Low disk space") == 1
    assert s.disk.status() == {"low_disk": True, "free_bytes": 1 * GB}
    free[0] = 5 * GB
    assert s.disk.low(fresh=True) is False
    assert s.store.save_media(eid, frame=IMG, when=1000.0)["frame_path"]


def test_disk_guard_warning_repeats_after_an_hour_and_survives_a_failed_check(caplog):
    clock = [0.0]
    g = DiskGuard("/nowhere", floor_bytes=10, usage=lambda p: SimpleNamespace(free=1), clock=lambda: clock[0])
    with caplog.at_level(logging.WARNING, "platescan"):
        g.low(); clock[0] += 1800; g.low(fresh=True); clock[0] += 1800; g.low(fresh=True)
    assert caplog.text.count("Low disk space") == 2

    def broken(path):
        raise OSError("gone")
    assert DiskGuard("/nowhere", usage=broken).status() == {"low_disk": False, "free_bytes": None}


def test_settings_payload_shows_disk_state(tmp_path):
    from platescan.server import create_app

    from .conftest import signed_in
    from .test_api import LOCAL, THIS_MAC
    s = services(tmp_path, [1 * GB])
    with signed_in(create_app(s, static_dir=tmp_path / "nostatic"), base_url=LOCAL, client=THIS_MAC) as c:
        st = c.get("/api/settings").json()["storage"]
    assert st["low_disk"] is True and st["free_bytes"] == GB and st["events"] == 0


def test_a_hold_set_while_the_cap_chooses_its_victims_wins(tmp_path):
    """The cap picks candidates, then deletes: a hold set in between keeps the event and its photo."""
    st = Store(tmp_path / "s.db")
    ids = [add(st, i, 1000.0 + i) for i in range(3)]
    photo = st.media_dir / st.get_event(ids[0])["frame_path"]
    real_q = st._q

    def q(sql, args=()):
        rows = real_q(sql, args)
        if sql.startswith("SELECT id, frame_path, crop_path FROM events WHERE hold=0"):
            st.set_hold(ids[0], True)           # someone holds the oldest read right now
        return rows

    st._q = q
    n, freed = st.delete_oldest_unheld(need_bytes=10**12)
    assert n == 2 and freed > 0
    assert st.get_event(ids[0])["hold"] is True and photo.exists()
    assert st._q("SELECT COUNT(*) FROM alerts WHERE event_id=?", (ids[0],))[0][0] == 1
    assert st.get_event(ids[1]) is None and st.get_event(ids[2]) is None


def test_retention_and_plate_deletion_keep_held_photos(tmp_path):
    st = Store(tmp_path / "s.db")
    held = add(st, 1, 100.0)
    st.set_hold(held, True)
    photo = st.media_dir / st.get_event(held)["frame_path"]
    assert st.prune(before=1000.0) == 0 and photo.exists()
    assert st.delete_plate("AB0001") == (0, 1) and photo.exists()
    assert st.delete_event(held) is False and photo.exists() and st.get_event(held)


def test_delete_all_keeps_held_reads_and_their_photos(tmp_path):
    st = Store(tmp_path / "s.db")
    held, other = add(st, 1, 100.0), add(st, 2, 200.0)
    st.set_hold(held, True)
    held_photo = st.media_dir / st.get_event(held)["frame_path"]
    other_photo = st.media_dir / st.get_event(other)["frame_path"]
    assert st.delete_all() == 1
    assert st.get_event(held) and held_photo.exists() and not other_photo.exists() and st.get_event(other) is None
    assert st._q("SELECT COUNT(*) FROM alerts")[0][0] == 1
    st.set_hold(held, False)
    assert st.delete_all() == 0 and not held_photo.exists() and st.media_dir.is_dir()


def test_the_api_refuses_to_delete_a_held_read(tmp_path):
    from platescan.server import create_app
    from .conftest import signed_in
    from .test_api import LOCAL
    s = Services(Paths(tmp_path), notifiers=[], start_threads=False)
    try:
        held, other = add(s.store, 1, 100.0), add(s.store, 2, 100.0)
        s.store.set_hold(held, True)
        admin = signed_in(create_app(s, static_dir=tmp_path / "nostatic"), base_url=LOCAL)
        r = admin.delete(f"/api/events/{held}")
        assert r.status_code == 409 and r.json()["detail"] == "This read is on legal hold. Release the hold first."
        assert admin.delete("/api/data").json() == {"ok": True, "held_kept": 1}
        assert s.store.get_event(held) and s.store.get_event(other) is None
    finally:
        s.stop()
