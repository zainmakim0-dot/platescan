"""Every view of plate data is in the audit log (debounced), and /media is checked like the API."""
from __future__ import annotations

import numpy as np

from platescan import audit
from tests.conftest import make_user, signed_in
from tests.test_api import LOCAL, SlowStopWatcher, app_svc, live_server  # noqa: F401  (fixtures)


def _rows(s, action):
    return s.store.audit_rows(limit=50, action=action)[0]


def _event_with_photo(s):
    eid = s.store.add_event(plate="AXJL595", display="AXJL-595", source="camera", first_seen=1000.0)
    img = np.full((40, 80, 3), 120, np.uint8)
    s.store.save_media(eid, frame=img, crop=img[:20, :40])
    return eid, s.store.get_event(eid)


def test_stats_alerts_and_videos_are_audited_once_per_ten_minutes(app_svc, monkeypatch):  # noqa: F811
    c, s = app_svc
    now = [1_000_000.0]
    monkeypatch.setattr(audit, "clock", lambda: now[0])
    jid = s.store.add_job("clip.mp4")
    for _ in range(3):
        assert c.get("/api/stats").status_code == 200
        assert c.get("/api/alerts?open=true").status_code == 200
        assert c.get(f"/api/videos/{jid}").status_code == 200
    assert len(_rows(s, "stats_view")) == 1 and len(_rows(s, "alerts_view")) == 1
    assert [r["target"] for r in _rows(s, "video_view")] == [f"video {jid}"]
    now[0] += audit.VIEW_DEBOUNCE_S + 1
    c.get("/api/stats")
    assert len(_rows(s, "stats_view")) == 2
    assert audit.shown(_rows(s, "stats_view")[0])["action_label"] == "Viewed read statistics"


def test_photos_are_audited_per_read_and_stay_inside_the_media_folder(app_svc, monkeypatch):  # noqa: F811
    c, s = app_svc
    monkeypatch.setattr(audit, "clock", lambda: 2_000_000.0)
    eid, e = _event_with_photo(s)
    for url in (e["frame_url"], e["crop_url"], e["frame_url"]):
        r = c.get(url)
        assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
    assert [r["target"] for r in _rows(s, "media_view")] == [f"event {eid}"]   # frame and crop: one row
    (s.paths.media.parent / "secret.txt").write_text("no")
    for bad in ("/media/%2e%2e/secret.txt", "/media/..%2fsecret.txt", "/media/", "/media/2020-01-01",
                "/media/%2fetc%2fpasswd", "/media/x%5c..%5csecret.txt"):
        assert c.get(bad).status_code == 404, bad
    assert c.head(e["crop_url"]).status_code == 200


def test_photos_need_a_password_change_first_like_the_api(app_svc):  # noqa: F811
    c, s = app_svc
    eid, e = _event_with_photo(s)
    make_user(s, "kim", "viewer")
    kim = signed_in(c.app, "viewer", username="kim", base_url=LOCAL)
    assert kim.get(e["crop_url"]).status_code == 200
    s.store.update_user(s.store.get_user(username="kim")["id"], must_change=True)
    r = kim.get(e["crop_url"])
    assert r.status_code == 403 and r.headers.get("X-Platescan-Error") == "must-change"


def test_a_camera_picture_is_audited(app_svc, monkeypatch):  # noqa: F811
    c, s = app_svc
    monkeypatch.setattr(s.cameras, "still", lambda cid: b"\xff\xd8x")
    for _ in range(3):
        assert c.get("/api/cameras/4/frame.jpg").status_code == 200
    assert [r["target"] for r in _rows(s, "camera_view")] == ["camera 4"]


def test_opening_the_live_feed_and_a_camera_stream_is_audited(live_server, monkeypatch):  # noqa: F811
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    base, s = live_server
    with httpx.stream("GET", f"{base}/api/stream", timeout=10) as r:
        for line in r.iter_lines():
            if line == ": connected":
                break
    assert len(_rows(s, "stream_open")) == 1
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}, timeout=10).json()
    with httpx.stream("GET", f"{base}/api/cameras/{cam['id']}/stream.mjpg", timeout=10) as r:
        for _ in r.iter_bytes():
            break
    assert [r["target"] for r in _rows(s, "camera_view")] == [f"camera {cam['id']}"]
