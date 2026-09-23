import json
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from platescan.engine import PlateRead
from platescan.server import create_app
from platescan.services import Paths, Services


class R:
    def __init__(self, text="AXJL595", conf=0.95):
        self.text, self.conf = text, conf
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead(self.text, self.conf, (100, 150, 180, 175), (self.conf,) * len(self.text),
                          "Canada", 0.97)]


def jpg(w=320, h=240):
    ok, buf = cv2.imencode(".jpg", np.full((h, w, 3), 90, np.uint8))
    return buf.tobytes()


@pytest.fixture
def app_svc(tmp_path):
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>platescan</title>")
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    app = create_app(s, static_dir=static)
    with TestClient(app) as c:
        yield c, s
    s.stop()


def test_health_and_spa_routes(app_svc):
    c, s = app_svc
    h = c.get("/api/health").json()
    assert h["ok"] is True and h["plates_on_list"] == 1
    for path in ("/", "/scan", "/plates/AXJL595", "/settings"):
        assert c.get(path).status_code == 200 and "platescan" in c.get(path).text


def test_real_static_shell_is_served(tmp_path):
    from platescan.server import STATIC
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    with TestClient(create_app(s)) as c:
        html = c.get("/cameras").text
        assert '<script type="module" src="/static/js/app.js"' in html
        for path in ("/static/app.css", "/static/js/app.js", "/static/js/api.js", "/static/js/ui.js"):
            assert c.get(path).status_code == 200, path
    s.stop()


def test_scan_saves_event_with_media(app_svc):
    c, s = app_svc
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    [p] = r["plates"]
    assert p["plate"] == "AXJL595" and p["display"] == "AXJL-595" and p["record"]["special_code"] == "84CRO"
    assert p["event_id"] and r["width"] == 320
    e = c.get(f"/api/events/{p['event_id']}").json()
    assert e["source"] == "photo" and e["crop_url"]
    assert c.get(e["crop_url"]).status_code == 200


def test_scan_rejects_garbage_and_huge(app_svc):
    c, _ = app_svc
    assert c.post("/api/scan", files={"image": ("a.jpg", b"nope", "image/jpeg")}).status_code == 400
    big = b"\xff\xd8" + b"0" * (25 * 1024 * 1024 + 10)
    assert c.post("/api/scan", files={"image": ("a.jpg", big, "image/jpeg")}).status_code == 413


def test_events_search_export_patch_delete(app_svc):
    c, s = app_svc
    for _ in range(2):
        c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    got = c.get("/api/events", params={"q": "AXJL"}).json()
    assert got["total"] == 2
    csv_text = c.get("/api/events.csv", params={"q": "AXJL"}).text
    assert csv_text.splitlines()[0].startswith("id,plate,display") and len(csv_text.splitlines()) == 3
    lines = c.get("/api/events.jsonl").text.strip().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["plate"] == "AXJL595"
    eid = got["items"][0]["id"]
    e = c.patch(f"/api/events/{eid}", json={"plate": "axjl-596", "note": "fixed"}).json()
    assert e["plate"] == "AXJL596" and e["display"] == "AXJL-596" and e["original"] == "AXJL595"
    assert e["corrected"] is True and e["note"] == "fixed" and e["record_id"] is None
    z = c.get("/api/export/corrections.zip")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    assert c.delete(f"/api/events/{eid}").json() == {"ok": True}
    assert c.get(f"/api/events/{eid}").status_code == 404


def test_plate_summary_and_stats(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    s.store.add_watch("AXJL*", "watched")
    p = c.get("/api/plates/AXJL-595").json()
    assert p["visits"] == 1 and p["record"]["special_code"] == "84CRO" and p["watch"][0]["label"] == "watched"
    assert c.get("/api/plates/ZZZZ999").status_code == 404
    st = c.get("/api/stats", params={"range": "7d"}).json()
    assert st["total"] == 1 and len(st["series"]) == 28


def test_watchlist_and_alert_flow(app_svc):
    c, s = app_svc
    w = c.post("/api/watchlist", json={"pattern": "AXJL*", "label": "Stolen", "fuzzy": True}).json()
    assert w["id"] and c.get("/api/watchlist").json()[0]["pattern"] == "AXJL*"
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["plates"][0]["alerts"][0]["label"] == "Stolen"
    assert len(c.get("/api/alerts", params={"open": True}).json()) == 1
    assert c.post("/api/alerts/ack", json={}).json()["acked"] == 1
    assert c.get("/api/alerts", params={"open": True}).json() == []
    assert c.patch(f"/api/watchlist/{w['id']}", json={"active": False}).json()["active"] is False
    assert c.delete(f"/api/watchlist/{w['id']}").json() == {"ok": True}
    assert c.post("/api/watchlist", json={"pattern": ""}).status_code == 400


def test_live_session_confirms(app_svc):
    c, s = app_svc
    new = []
    for _ in range(4):
        new += c.post("/api/live/tab1", files={"image": ("f.jpg", jpg(), "image/jpeg")}).json()["new_events"]
    assert [e["plate"] for e in new] == ["AXJL595"] and new[0]["source"] == "live"


def test_settings_roundtrip_and_validation(app_svc):
    c, s = app_svc
    g = c.get("/api/settings").json()
    assert g["settings"]["home_regions"] == ["CA-ON"] and any(r["code"] == "US-CA" for r in g["regions"])
    assert "db_bytes" in g["storage"]
    assert c.patch("/api/settings", json={"retention_days": 9}).json()["settings"]["retention_days"] == 9
    assert c.patch("/api/settings", json={"webhook_url": "ftp://x"}).status_code == 400


def test_plate_list_replace(app_svc):
    c, s = app_svc
    assert c.get("/api/list").json()["count"] == 1
    body = b"id,plate,special_code\n1,ZZZZ-999,C1\n2,YYYY-888,C2\n"
    assert c.post("/api/list", files={"file": ("p.csv", body, "text/csv")}).json()["count"] == 2
    assert c.post("/api/list", files={"file": ("p.csv", b"a,b\n1,2\n", "text/csv")}).status_code == 400
    r = c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["plates"][0]["record"] is None                       # AXJL-595 is no longer on the list


def test_plate_list_rejects_unloadable_csv_and_keeps_the_old_list(app_svc):
    c, s = app_svc
    before = s.paths.plates_csv.read_text()
    short = b"id,plate,special_code\n1,ZZZZ-999\n"                 # right headers, a row missing a column
    assert c.post("/api/list", files={"file": ("p.csv", short, "text/csv")}).status_code == 400
    assert s.paths.plates_csv.read_text() == before and c.get("/api/list").json()["count"] == 1
    assert list(s.paths.root.glob("tmp*.csv")) == []                # no temp file left behind


def test_cameras_crud_probe_and_frame(app_svc, tmp_path):
    c, s = app_svc
    vid = tmp_path / "v.mp4"
    vw = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for i in range(20):
        vw.write(np.full((240, 320, 3), i * 10, np.uint8))
    vw.release()
    assert c.post("/api/cameras/probe", json={"source": str(vid)}).json()["ok"] is True
    cam = c.post("/api/cameras", json={"name": "Gate", "source": str(vid), "loop": True}).json()
    deadline = time.time() + 5
    while time.time() < deadline and c.get(f"/api/cameras/{cam['id']}/frame.jpg").status_code != 200:
        time.sleep(0.1)
    assert c.get(f"/api/cameras/{cam['id']}/frame.jpg").content[:2] == b"\xff\xd8"
    assert c.get("/api/cameras").json()[0]["running"] is True
    assert c.patch(f"/api/cameras/{cam['id']}", json={"enabled": False}).json()["enabled"] is False
    assert c.delete(f"/api/cameras/{cam['id']}").json() == {"ok": True}
    assert c.post("/api/cameras", json={"name": "", "source": ""}).status_code == 400


def test_video_upload_job(app_svc, tmp_path):
    c, s = app_svc
    vid = tmp_path / "clip.mp4"
    vw = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for i in range(30):
        vw.write(np.full((240, 320, 3), 90, np.uint8))
    vw.release()
    j = c.post("/api/videos", files={"video": ("clip.mp4", vid.read_bytes(), "video/mp4")}).json()
    s.jobs.wait(j["id"], timeout=20)
    got = c.get(f"/api/videos/{j['id']}").json()
    assert got["status"] == "done" and got["events"][0]["plate"] == "AXJL595"
    assert c.get("/api/videos").json()[0]["id"] == j["id"]


@pytest.fixture
def live_server(app_svc):
    """The same app on a real uvicorn server. Starlette's TestClient buffers a whole response
    before returning it, so it can never read from an endless SSE stream."""
    import socket
    import threading

    import uvicorn

    c, s = app_svc
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(c.app, lifespan="off", log_level="warning",
                                           timeout_graceful_shutdown=2))
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f"http://127.0.0.1:{sock.getsockname()[1]}", s
    server.should_exit = True
    t.join(timeout=5)
    sock.close()


def test_sse_stream_delivers_published_events(live_server):
    import httpx

    base, s = live_server
    got = []
    with httpx.stream("GET", f"{base}/api/stream", timeout=10) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line == ": connected":                  # subscribed: publish from another thread
                s.bus.publish("alert", {"plate": "AXJL595"})
            got.append(line)
            if line.startswith("data:"):
                assert json.loads(line[5:])["plate"] == "AXJL595"
                break
    assert "event: alert" in got
    deadline = time.time() + 5                        # the handler leaves bus.subscribe() on disconnect
    while s.bus.subscribers and time.time() < deadline:
        time.sleep(0.05)
    assert s.bus.subscribers == 0


def test_delete_all_data(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert c.delete("/api/data").json() == {"ok": True}
    assert c.get("/api/events").json()["total"] == 0
    assert c.get("/media/2020-01-01/1-plate.jpg").status_code == 404   # media folder still served


def test_bad_input_is_a_400_not_a_crash(app_svc):
    c, s = app_svc
    assert c.get("/api/events", params={"since": "yesterday"}).status_code == 400
    assert c.get("/api/events.csv", params={"camera_id": "gate"}).status_code == 400
    assert c.post("/api/watchlist", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert c.post("/api/watchlist", json=["AXJL*"]).status_code == 400
    assert c.post("/api/cameras", json={"name": "Gate", "source": "0", "config": {"max_fps": "fast"}}).status_code == 400
    assert c.post("/api/cameras", json={"name": "Gate", "source": "0", "config": {"zone": [0, 0, 1]}}).status_code == 400
    assert c.get("/api/cameras").json() == []
