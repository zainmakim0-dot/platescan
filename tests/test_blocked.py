"""Blocked jurisdictions: cameras stay off, photo scans still work, the override is attested."""
import json

import pytest

from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import signed_in
from .test_api import LOCAL, THIS_MAC, R, jpg


class FakeWatcher:
    started = []

    def __init__(self, cam):
        self.cam = cam

    def start(self):
        FakeWatcher.started.append(self.cam["id"])

    def stop(self):
        pass

    def jpeg(self):
        return None

    def state(self):
        return {"running": True}


@pytest.fixture
def svc(tmp_path, monkeypatch):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    FakeWatcher.started = []
    monkeypatch.setattr(s.cameras, "_build", FakeWatcher)
    s.test_app = create_app(s, static_dir=tmp_path / "nostatic")
    yield s
    s.stop()


def test_cameras_do_not_start_in_a_blocked_jurisdiction(svc):
    cam = svc.store.add_camera("Gate", "rtsp://cam.local/stream")
    svc.update_settings({"jurisdiction": "US-VT"})
    svc.cameras.start_all()
    assert FakeWatcher.started == [] and svc.cameras.watcher(cam) is None
    admin = signed_in(svc.test_app, base_url=LOCAL, client=THIS_MAC)
    r = admin.post("/api/cameras", json={"name": "Lot", "source": "rtsp://cam.local/two"})
    assert r.status_code == 409 and "Vermont" in r.json()["detail"] and "Photo scans still work" in r.json()["detail"]
    assert admin.patch(f"/api/cameras/{cam}", json={"enabled": True}).status_code == 409
    assert admin.patch(f"/api/cameras/{cam}", json={"name": "Front gate"}).status_code == 200
    assert FakeWatcher.started == []
    # adding a camera switched off is fine; photo scans still work
    assert admin.post("/api/cameras", json={"name": "Off", "source": "rtsp://cam.local/3", "enabled": False}).status_code == 200
    assert admin.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).status_code == 200


def test_the_override_needs_a_reason_and_is_audited(svc):
    cam = svc.store.add_camera("Gate", "rtsp://cam.local/stream")
    admin = signed_in(svc.test_app, base_url=LOCAL, client=THIS_MAC)
    svc.cameras.start_all()
    assert FakeWatcher.started == [cam]
    assert admin.patch("/api/settings", json={"jurisdiction": "US-ME"}).status_code == 200
    assert svc.cameras.watcher(cam) is None                        # stopped when the ban applies
    r = admin.patch("/api/settings", json={"blocked_override": True})
    assert r.status_code == 400 and "Say why" in r.json()["detail"]
    assert svc.settings()["blocked_override"] is False
    assert signed_in(svc.test_app, "operator", base_url=LOCAL).patch(
        "/api/settings", json={"blocked_override": True, "blocked_override_reason": "x"}).status_code == 403
    r = admin.patch("/api/settings", json={"blocked_override": True,
                                           "blocked_override_reason": "Counsel letter 2026-10-01"})
    assert r.status_code == 200 and r.json()["settings"]["blocked_override"] is True
    assert svc.cameras.watcher(cam) is not None                    # started again
    row = svc.store.audit_rows(limit=5, action="override_on")[0][0]
    assert row["target"] == "US-ME" and json.loads(row["detail"]) == {"reason": "Counsel letter 2026-10-01"}
    assert "blocked_override_reason" not in svc.settings()
    assert admin.patch("/api/settings", json={"blocked_override": False,
                                              "blocked_override_reason": "Advice withdrawn"}).status_code == 200
    assert svc.cameras.watcher(cam) is None
    assert svc.store.audit_rows(limit=5, action="override_off")[1] == 1


def test_live_camera_and_video_uploads_are_refused_in_a_blocked_jurisdiction(svc):
    svc.update_settings({"jurisdiction": "US-VT"})
    admin = signed_in(svc.test_app, base_url=LOCAL, client=THIS_MAC)
    r = admin.post("/api/live/tab1", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert r.status_code == 409 and "Vermont" in r.json()["detail"] and "Cameras are off" in r.json()["detail"]
    r = admin.post("/api/videos", files={"video": ("clip.mp4", b"\x00" * 100, "video/mp4")})
    assert r.status_code == 409 and "Video files can't be read" in r.json()["detail"]
    assert "Vermont" in r.json()["detail"]
    assert not any(svc.paths.uploads.iterdir()) if svc.paths.uploads.exists() else True
    # photo scans still work
    assert admin.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).status_code == 200
    # with the override, the live camera works again
    svc.update_settings({"blocked_override": True})
    assert admin.post("/api/live/tab1", files={"image": ("a.jpg", jpg(), "image/jpeg")}).status_code == 200
