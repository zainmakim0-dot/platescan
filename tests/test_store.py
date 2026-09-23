import numpy as np
import pytest

from platescan.store import DEFAULT_SETTINGS, Store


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
    assert st.ack_alert() == 1 and st.list_alerts(unacked_only=True) == []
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
