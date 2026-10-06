"""Secrets never leave the server: camera passwords and webhook tokens (spec §6)."""
import pytest

from platescan.api import cameras as camapi
from platescan.redact import is_masked_echo, mask_source, mask_text, webhook_shown
from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import signed_in
from .test_api import LOCAL, THIS_MAC, R

SECRET = "rtsp://admin:s3cret@10.0.0.7:554/live/ch1"
MASKED = "rtsp://admin:•••@10.0.0.7:554/live/ch1"


@pytest.fixture
def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    yield s
    s.stop()


@pytest.fixture
def admin(svc, tmp_path):
    with signed_in(create_app(svc, static_dir=tmp_path / "nostatic"), base_url=LOCAL, client=THIS_MAC) as c:
        yield c


def test_mask_source():
    assert mask_source(SECRET) == MASKED
    assert mask_source("https://user:p@ss/word@cam.local/mjpg?x=1") == "https://user:•••@cam.local/mjpg?x=1"
    assert mask_source("http://T0KEN@cam.local/") == "http://•••@cam.local/"  # a lone user name may be a token
    for kept in ("0", "/Users/me/lot.mp4", "rtsp://cam.local/live", ""):
        assert mask_source(kept) == kept
    assert mask_text(f"cannot open {SECRET!r}; retrying in 4s", SECRET) == f"cannot open {MASKED!r}; retrying in 4s"
    assert is_masked_echo(MASKED, SECRET) and not is_masked_echo(SECRET, SECRET)
    assert webhook_shown("https://hooks.example:8443/services/T0KEN?k=v") == "https://hooks.example:8443/…"
    assert webhook_shown("") == ""


def test_camera_responses_never_show_the_password(admin, svc):
    cam = admin.post("/api/cameras", json={"name": "Gate", "source": SECRET, "enabled": False}).json()
    assert cam["source"] == MASKED and svc.store.get_camera(cam["id"])["source"] == SECRET
    assert admin.get("/api/cameras").json()[0]["source"] == MASKED
    assert admin.get(f"/api/cameras/{cam['id']}").json()["source"] == MASKED
    # the masked value sent back keeps the stored one; a new one replaces it
    r = admin.patch(f"/api/cameras/{cam['id']}", json={"source": MASKED, "name": "Gate 2"})
    assert r.json()["source"] == MASKED and svc.store.get_camera(cam["id"])["source"] == SECRET
    new = "rtsp://admin:other@10.0.0.7:554/live/ch1"
    assert admin.patch(f"/api/cameras/{cam['id']}", json={"source": new}).json()["source"] == MASKED
    assert svc.store.get_camera(cam["id"])["source"] == new


def test_camera_errors_never_show_the_password(admin, svc, monkeypatch):
    cid = svc.store.add_camera("Gate", SECRET, enabled=False)
    real = svc.cameras.states
    monkeypatch.setattr(svc.cameras, "states", lambda: [
        {**c, "error": f"cannot open {SECRET!r}; retrying in 4s"} for c in real()])
    [shown] = admin.get("/api/cameras").json()
    assert "s3cret" not in str(shown) and MASKED in shown["error"]
    assert "s3cret" not in admin.get(f"/api/cameras/{cid}").text


def test_probe_masks_its_error_and_tests_the_stored_source_for_a_masked_one(admin, svc, monkeypatch):
    probed = []

    def fake_probe(source):
        probed.append(source)
        return {"ok": False, "width": 0, "height": 0, "error": f"cannot open {source!r}"}

    monkeypatch.setattr(camapi, "probe_source", fake_probe)
    r = admin.post("/api/cameras/probe", json={"source": SECRET}).json()
    assert "s3cret" not in r["error"] and MASKED in r["error"]
    cid = svc.store.add_camera("Gate", SECRET, enabled=False)
    admin.post("/api/cameras/probe", json={"source": MASKED, "camera_id": cid})
    assert probed[-1] == SECRET


def test_webhook_address_is_shown_as_its_host_only(admin, svc):
    url = "https://hooks.example/services/T0KEN"
    r = admin.patch("/api/settings", json={"webhook_url": url}).json()["settings"]
    assert r["webhook_url"] == "https://hooks.example/…" and r["webhook_set"] is True
    got = admin.get("/api/settings")
    assert "T0KEN" not in got.text
    # sending the shown value (and webhook_set) back keeps the stored address
    back = got.json()["settings"]
    assert admin.patch("/api/settings", json={"webhook_url": back["webhook_url"], "webhook_set": True}).status_code == 200
    assert svc.settings()["webhook_url"] == url
    off = admin.patch("/api/settings", json={"webhook_url": ""}).json()["settings"]
    assert off["webhook_url"] == "" and off["webhook_set"] is False


@pytest.mark.parametrize("raw,shown", [
    ("http://cam/snapshot.cgi?user=admin&pwd=secret", "http://cam/snapshot.cgi?user=•••&pwd=•••"),
    ("rtsp://host/stream?token=abc&channel=1", "rtsp://host/stream?token=•••&channel=1"),
    ("http://cam/a?API_KEY=k1&Password=p#frag", "http://cam/a?API_KEY=•••&Password=•••#frag"),
    ("rtsp://admin:pa?ss@host/", "rtsp://admin:•••@host/"),
    ("rtsp://admin:pa#ss@host/", "rtsp://admin:•••@host/"),
    ("rtsp://admin:p@ss@host/live?pwd=x", "rtsp://admin:•••@host/live?pwd=•••"),
])
def test_query_credentials_and_odd_passwords_are_masked(raw, shown):
    assert mask_source(raw) == shown
    assert is_masked_echo(shown, raw)
    assert mask_text(f"cannot open {raw!r}", raw) == f"cannot open {shown!r}"


def test_watcher_state_and_open_errors_never_hold_the_password():
    from platescan.watcher import Watcher, open_problem
    assert "s3cret" not in open_problem(SECRET)
    w = Watcher(SECRET, R(), name="Gate")
    w.error = "frame failed"
    assert w.state()["source"] == MASKED


@pytest.mark.parametrize("behaviour,ok,message", [
    ("refused", False, "Couldn't connect."),
    ("timeout", False, "Timed out."),
    (404, False, "The webhook answered HTTP 404."),
    (503, False, "The webhook answered HTTP 503."),
    (200, True, "The webhook answered HTTP 200."),
])
def test_notify_test_says_what_happened_in_plain_words(admin, svc, behaviour, ok, message):
    import httpx

    def handler(request):
        if behaviour == "refused":
            raise httpx.ConnectError("[Errno 61] Connection refused to 10.1.2.3:443 T0KEN", request=request)
        if behaviour == "timeout":
            raise httpx.ReadTimeout("timed out reading hooks.example/T0KEN", request=request)
        return httpx.Response(behaviour)

    svc.update_settings({"webhook_url": "https://hooks.example/T0KEN"})
    svc.alerts.webhook._client = httpx.Client(transport=httpx.MockTransport(handler))
    r = admin.post("/api/notify/test")
    assert r.status_code == 200 and r.json()["webhook"] == [ok, message]
    assert "T0KEN" not in r.text and "10.1.2.3" not in r.text


def test_settings_show_administrators_the_webhook_queue(admin, svc, tmp_path):
    import httpx

    def handler(request):
        raise httpx.ConnectError("[Errno 61] Connection refused to 10.1.2.3:443 T0KEN", request=request)

    svc.update_settings({"webhook_url": "https://hooks.example/T0KEN"})
    svc.alerts.webhook._client = httpx.Client(transport=httpx.MockTransport(handler))
    svc.alerts.webhook.send("t", "b", {})
    svc.alerts.outbox.run_once()
    r = admin.get("/api/settings")
    assert r.json()["webhook_status"] == {"pending": 1, "dead": 0, "dropped": 0, "last_error": "Couldn't connect."}
    assert "T0KEN" not in r.text and "10.1.2.3" not in r.text
