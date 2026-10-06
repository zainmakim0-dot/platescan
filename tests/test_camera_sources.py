"""Where a camera may point, set from the web (spec §6)."""
import time

import pytest

from platescan import camhosts
from platescan.api import cameras as camapi
from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import signed_in
from .test_api import LOCAL, THIS_MAC, R

ELSEWHERE = ("192.168.1.20", 50000)  # a browser on another device


@pytest.fixture
def app(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    yield create_app(s, static_dir=tmp_path / "nostatic")
    s.stop()


@pytest.fixture
def probed(monkeypatch):
    calls = []

    def fake(source):
        calls.append(source)
        return {"ok": False, "width": 0, "height": 0, "error": f"cannot open {source!r}"}

    monkeypatch.setattr(camapi, "probe_source", fake)
    return calls


@pytest.mark.parametrize("source", ["ftp://cam/x", "file:///etc/passwd", "rtsp:///nohost",
                                    "http://169.254.169.254/latest/meta-data", "rtsp://[fe80::1]/live",
                                    "http://0.0.0.0:8080/", "http://[::ffff:169.254.169.254]/"])
def test_bad_addresses_are_refused_everywhere(app, probed, source):
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    assert c.post("/api/cameras", json={"name": "X", "source": source, "enabled": False}).status_code == 400
    cid = app.state.services.store.add_camera("Gate", "rtsp://cam.local/live", enabled=False)
    assert c.patch(f"/api/cameras/{cid}", json={"source": source}).status_code == 400
    assert c.post("/api/cameras/probe", json={"source": source}).status_code == 400
    assert probed == []


def test_files_and_devices_only_from_this_mac(app, probed, tmp_path):
    video = tmp_path / "lot.mp4"
    video.write_bytes(b"x")
    there = signed_in(app, base_url=LOCAL, client=ELSEWHERE)
    here = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    for source in (str(video), "0", "/etc/passwd"):
        r = there.post("/api/cameras", json={"name": "X", "source": source, "enabled": False})
        assert r.status_code == 403 and "Mac running platescan" in r.json()["detail"]
        assert there.post("/api/cameras/probe", json={"source": source}).status_code == 403
    cam = here.post("/api/cameras", json={"name": "Lot", "source": str(video), "enabled": False}).json()
    assert cam["source"] == str(video)
    assert there.patch(f"/api/cameras/{cam['id']}", json={"source": "1"}).status_code == 403
    # a remote edit that leaves the stored file as it is, is fine
    assert there.patch(f"/api/cameras/{cam['id']}", json={"source": str(video), "name": "Lot 2"}).status_code == 200
    # network addresses are fine from anywhere
    assert there.post("/api/cameras", json={"name": "Gate", "source": "rtsp://cam.local/live",
                                            "enabled": False}).status_code == 200


def test_probe_errors_are_generic_from_elsewhere(app, probed):
    there = signed_in(app, base_url=LOCAL, client=ELSEWHERE)
    here = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    assert there.post("/api/cameras/probe", json={"source": "rtsp://cam.local/x"}).json()["error"] == \
        "couldn't open that camera"
    assert "cam.local" in here.post("/api/cameras/probe", json={"source": "rtsp://cam.local/x"}).json()["error"]


@pytest.mark.parametrize("source", ["http://2852039166/", "http://0xA9FEA9FE/", "http://169.254.43518/",
                                    "rtsp://0251.0376.0251.0376/live", "http://0/"])
def test_numeric_host_spellings_are_refused(app, probed, source):
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    assert c.post("/api/cameras", json={"name": "X", "source": source, "enabled": False}).status_code == 400


def test_names_are_refused_by_what_they_resolve_to(app, probed, monkeypatch):
    answers = {"metadata.evil": ["10.0.0.5", "169.254.169.254"], "mapped.evil": ["::ffff:169.254.1.1"],
               "multi.evil": ["224.0.0.1"], "cam.example": ["10.0.0.7", "fd00::7"]}

    def fake(host, port, *a, **kw):
        if host not in answers:
            raise OSError("no such name")
        return [(None, None, None, "", (a_, 0)) for a_ in answers[host]]

    monkeypatch.setattr(camhosts, "getaddrinfo", fake)
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    for host in ("metadata.evil", "mapped.evil", "multi.evil"):
        r = c.post("/api/cameras", json={"name": "X", "source": f"rtsp://{host}/live", "enabled": False})
        assert r.status_code == 400, host
        assert c.post("/api/cameras/probe", json={"source": f"http://{host}/"}).status_code == 400
    ok = c.post("/api/cameras", json={"name": "Gate", "source": "rtsp://cam.example/live", "enabled": False})
    assert ok.status_code == 200
    # a name that doesn't resolve (a network not reachable yet) can still be saved
    assert c.post("/api/cameras", json={"name": "Later", "source": "rtsp://not-yet.example/live",
                                        "enabled": False}).status_code == 200


@pytest.mark.parametrize("source,says", [
    ("http://evil\\@169.254.169.254/", "backslashes"),
    ("http://cam.local/a b", "spaces"),
    ("http://cam.local/\tx", "spaces"),
    ("rtsp://cam.local/live\r\nX: y", "spaces"),
    ("rtsp://cam.local/\x00", "spaces"),
    ("rtsp://a@b@169.254.169.254/", "%40"),
    ("rtsp://user:p@ss@cam.local/", "%40"),
    ("http://[::1]junk/", "plain host"),
    ("http://[::1]:80x/", "plain host"),
    ("http://cam%2elocal/", "%-encoded"),
    ("http://169.254.169.254%00.cam.local/", "%-encoded"),
    ("http://cam_1.local/", "plain host"),
    ("http://cam.local:99999/", "plain host"),
    ("http:///path", "plain host"),
])
def test_ambiguous_urls_are_refused_not_interpreted(app, probed, source, says):
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    r = c.post("/api/cameras", json={"name": "X", "source": source, "enabled": False})
    assert r.status_code == 400 and says in r.json()["detail"], (source, r.json())
    assert c.post("/api/cameras/probe", json={"source": source}).status_code == 400
    assert probed == []


def test_an_encoded_at_in_a_password_is_fine(app, probed):
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    src = "rtsp://user:p%40ss@cam.local:554/stream"
    r = c.post("/api/cameras", json={"name": "Gate", "source": src, "enabled": False})
    assert r.status_code == 200 and r.json()["source"] == "rtsp://user:•••@cam.local:554/stream"
    assert app.state.services.store.get_camera(r.json()["id"])["source"] == src
    for ok in ("http://192.168.1.20:8080/video", "rtsp://[fd00::7]:554/live", "https://cam.example./x?y=1"):
        assert c.post("/api/cameras", json={"name": "C", "source": ok, "enabled": False}).status_code == 200, ok


def test_a_name_that_later_resolves_to_link_local_is_refused_at_open(app, monkeypatch):
    """Saved while it didn't resolve; at open it resolves to 169.254.x.x: nothing opens it."""
    import cv2

    from platescan.cameras import probe_source
    from platescan.watcher import Watcher, open_problem
    c = signed_in(app, base_url=LOCAL, client=THIS_MAC)
    src = "rtsp://later.example/live"
    assert c.post("/api/cameras", json={"name": "Later", "source": src, "enabled": False}).status_code == 200
    monkeypatch.setattr(camhosts, "getaddrinfo",
                        lambda host, port, *a, **kw: [(None, None, None, "", ("169.254.169.254", 0))])
    opened = []
    monkeypatch.setattr(cv2, "VideoCapture", lambda *a, **kw: opened.append(a) or (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: opened.append(a) or (_ for _ in ()).throw(AssertionError))
    assert camhosts.connect_problem(src) == camhosts.NOT_ALLOWED
    assert probe_source(src, timeout=2.0)["error"] == camhosts.NOT_ALLOWED
    assert open_problem("http://later.example/") == camhosts.NOT_ALLOWED
    w = Watcher(src, R(), name="Later")
    w.start()
    deadline = time.time() + 2
    while w.error is None and time.time() < deadline:
        time.sleep(0.02)
    w.stop()
    assert w.error.startswith("This camera's address isn't allowed.") and not w.connected
    assert opened == []  # neither OpenCV nor the HTTP look ever saw it


def test_an_unresolvable_name_does_not_open_and_says_so():
    assert camhosts.connect_problem("rtsp://nowhere.example/") == camhosts.COULDNT_CONNECT
    assert camhosts.connect_problem("/Users/me/lot.mp4") is None and camhosts.connect_problem("0") is None
    assert camhosts.connect_problem("rtsp://10.0.0.7/live") is None  # a literal address needs no lookup
