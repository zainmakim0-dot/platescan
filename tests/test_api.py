import csv
import io
import json
import re
import threading
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from platescan.engine import PlateRead
from platescan.server import create_app
from platescan.services import Paths, Services

# A browser on this Mac addresses the app by a loopback name; TestClient's default Host is
# refused like any other name (the DNS-rebinding guard, see tests/test_security.py).
LOCAL = "http://localhost"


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
    with TestClient(app, base_url=LOCAL) as c:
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
    assert (STATIC / "index.html").is_file()                        # the default static_dir is the real shell
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    with TestClient(create_app(s), base_url=LOCAL) as c:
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


# -- fix round 1 -------------------------------------------------------------------------

LIST_CSV = b"id,plate,special_code\n1,ZZZZ-999,C1\n"


def _health_ms(base) -> float:
    import httpx
    t0 = time.perf_counter()
    assert httpx.get(f"{base}/api/health", timeout=10).status_code == 200
    return (time.perf_counter() - t0) * 1000


class SlowStopWatcher:
    """Stands in for a camera Watcher whose stop() takes a while (a stream that is slow to close)."""
    stop_s = 0.0
    JPG = jpg(64, 48)

    def __init__(self, source, recognizer, **kw):
        self.seq = 0

    def start(self):
        return self

    def stop(self):
        time.sleep(self.stop_s)

    def jpeg(self):
        return self.JPG

    def wait_frame(self, after_seq, timeout=1.0):
        time.sleep(0.02)
        self.seq += 1
        return self.seq, self.JPG

    def state(self):
        return {"running": True, "connected": True, "frames": self.seq, "skipped": 0, "fps": 0.0, "frame_ms": 0.0,
                "error": None, "width": 64, "height": 48, "in_view": []}


def test_camera_restart_does_not_freeze_the_event_loop(live_server, monkeypatch):
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    monkeypatch.setattr(SlowStopWatcher, "stop_s", 1.5)
    base, s = live_server
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}, timeout=10).json()
    stop_reading, parts = threading.Event(), []

    def watch_mjpeg():
        with httpx.stream("GET", f"{base}/api/cameras/{cam['id']}/stream.mjpg", timeout=10) as r:
            for _ in r.iter_bytes():
                parts.append(time.perf_counter())
                if stop_reading.is_set():
                    break

    reader = threading.Thread(target=watch_mjpeg, daemon=True)
    reader.start()
    time.sleep(0.3)
    patched = []
    patcher = threading.Thread(target=lambda: patched.append(
        httpx.patch(f"{base}/api/cameras/{cam['id']}", json={"loop": True}, timeout=10)), daemon=True)
    patcher.start()
    time.sleep(0.3)                                  # the PATCH is inside Watcher.stop(), holding the camera lock
    took = _health_ms(base)
    patcher.join(10)
    done = time.perf_counter()
    time.sleep(0.3)
    stop_reading.set()
    reader.join(5)
    monkeypatch.setattr(SlowStopWatcher, "stop_s", 0.0)
    assert patched and patched[0].status_code == 200 and patched[0].json()["loop"] is True
    assert took < 500, f"/api/health took {took:.0f} ms while a camera restarted"
    assert any(t > done for t in parts), "the MJPEG stream should survive a camera restart"


@pytest.mark.parametrize("slow", ["settings", "list"])
def test_slow_handler_work_runs_off_the_event_loop(live_server, monkeypatch, slow):
    import httpx

    from platescan.api import manage
    base, s = live_server
    if slow == "settings":
        real = manage._dir_bytes
        monkeypatch.setattr(manage, "_dir_bytes", lambda p: (time.sleep(1.0), real(p))[1])
        call = lambda: httpx.patch(f"{base}/api/settings", json={"retention_days": 9}, timeout=10)  # noqa: E731
    else:
        real = manage.CsvRegistry
        monkeypatch.setattr(manage, "CsvRegistry", lambda p: (time.sleep(1.0), real(p))[1])
        call = lambda: httpx.post(f"{base}/api/list", files={"file": ("p.csv", LIST_CSV, "text/csv")},  # noqa: E731
                                  timeout=10)
    got = []
    t = threading.Thread(target=lambda: got.append(call()), daemon=True)
    t.start()
    time.sleep(0.3)
    took = _health_ms(base)
    t.join(10)
    assert got and got[0].status_code == 200
    assert took < 500, f"/api/health took {took:.0f} ms during a slow {slow} request"


def test_settings_storage_sizes_are_cached_and_reset_by_delete_all(app_svc, monkeypatch):
    from platescan.api import manage
    c, s = app_svc
    calls = []
    real = manage._dir_bytes
    monkeypatch.setattr(manage, "_dir_bytes", lambda p: calls.append(p) or real(p))
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    first = c.get("/api/settings").json()["storage"]
    c.get("/api/settings")
    c.patch("/api/settings", json={"retention_days": 5})
    assert len(calls) == 1 and first["media_bytes"] > 0 and first["events"] == 1
    assert c.delete("/api/data").json() == {"ok": True}
    after = c.get("/api/settings").json()["storage"]
    assert len(calls) == 2 and after["media_bytes"] == 0 and after["events"] == 0


def test_cross_site_writes_are_refused(app_svc):
    c, s = app_svc
    rule = b'{"pattern": "AXJL*"}'
    cross = {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}
    assert c.post("/api/watchlist", content=rule, headers={"Content-Type": "text/plain", **cross}).status_code == 403
    assert c.post("/api/watchlist", content=rule, headers={"Content-Type": "text/plain"}).status_code == 415
    assert c.post("/api/list", files={"file": ("p.csv", LIST_CSV, "text/csv")},
                  headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/list", files={"file": ("p.csv", LIST_CSV, "text/csv")},
                  headers={"Origin": "http://localhost:8080"}).status_code == 403     # another port is another origin
    assert c.delete("/api/data", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.post("/api/alerts/ack", json={}, headers={"Origin": "null"}).status_code == 403
    assert c.get("/api/list").json()["count"] == 1 and c.get("/api/watchlist").json() == []
    # reads are never blocked, same-origin browser writes work, and so do plain clients (curl, scripts)
    assert c.get("/api/list", headers=cross).status_code == 200
    same = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}
    assert c.post("/api/watchlist", json={"pattern": "AXJL*"}, headers=same).status_code == 200
    assert c.post("/api/list", files={"file": ("p.csv", LIST_CSV, "text/csv")}, headers=same).json()["count"] == 1
    assert c.patch("/api/settings", json={"retention_days": 7}, headers={"Sec-Fetch-Site": "none"}).status_code == 200
    assert c.post("/api/watchlist", json={"pattern": "ZZ*"}).status_code == 200


def test_csv_export_neutralises_formulas(app_svc):
    c, s = app_svc
    ids = [c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
           for _ in range(3)]
    for eid, note in zip(ids, ("=1+2", "@SUM(A1)", "-2+3")):
        c.patch(f"/api/events/{eid}", json={"note": note})
    rows = {int(r["id"]): r for r in csv.DictReader(io.StringIO(c.get("/api/events.csv").text))}
    assert [rows[i]["note"] for i in ids] == ["'=1+2", "'@SUM(A1)", "'-2+3"]
    assert rows[ids[0]]["plate"] == "AXJL595" and rows[ids[0]]["confidence"] == "0.95"


def test_video_events_are_the_jobs_own_even_behind_500_others(app_svc):
    c, s = app_svc
    mine, other = s.store.add_job("mine.mp4"), s.store.add_job("other.mp4")
    for ts in (5.0, 1.0):
        s.store.add_event(plate="AXJL595", display="AXJL-595", source="video", job_id=mine, video_ts=ts,
                          first_seen=1000.0 + ts)
    for i in range(501):
        s.store.add_event(plate=f"ZZ{i}", display=f"ZZ{i}", source="video", job_id=other, video_ts=float(i),
                          first_seen=5000.0 + i)
    got = c.get(f"/api/videos/{mine}").json()
    assert [e["video_ts"] for e in got["events"]] == [1.0, 5.0] and got["name"] == "mine.mp4"


def test_video_upload_limit_and_server_side_filename(app_svc, monkeypatch):
    from platescan.api import cameras as camapi
    c, s = app_svc
    submitted = []

    def fake_submit(path, name):
        submitted.append((path, name, path.read_bytes()))
        return s.store.add_job(name)

    monkeypatch.setattr(s.jobs, "submit", fake_submit)
    j = c.post("/api/videos", files={"video": ("../../my clip.MP4", b"0123456789", "video/mp4")}).json()
    [(path, name, data)] = submitted
    assert path.parent == s.paths.uploads and re.fullmatch(r"\d+-[0-9a-f]{32}\.mp4", path.name), path.name
    assert data == b"0123456789" and j["name"] == name and "/" not in name and name.endswith("my clip.MP4")
    c.post("/api/videos", files={"video": ("x.$(rm)", b"0123", "video/mp4")})
    assert submitted[1][0].suffix == ".bin"
    monkeypatch.setattr(camapi, "MAX_VIDEO", 5)
    assert c.post("/api/videos", files={"video": ("big.mp4", b"0123456789", "video/mp4")}).status_code == 413
    assert len(submitted) == 2 and sorted(p.name for p in s.paths.uploads.iterdir()) == \
        sorted(p.name for p, _, _ in submitted)                      # the refused upload left nothing behind


def test_more_bad_input_is_a_400(app_svc):
    c, s = app_svc
    w = c.post("/api/watchlist", json={"pattern": "AXJL*"}).json()
    assert c.patch(f"/api/watchlist/{w['id']}", json={"active": "no"}).status_code == 400
    assert c.patch(f"/api/watchlist/{w['id']}", json={"label": ["x"]}).status_code == 400
    assert c.patch(f"/api/watchlist/{w['id']}", json={"fuzzy": None}).status_code == 400
    assert c.post("/api/alerts/ack", json={"id": "7"}).status_code == 400
    assert c.post("/api/alerts/ack", json={"id": True}).status_code == 400
    assert c.get("/api/events", params={"offset": 10**20, "limit": -3}).json() == {"items": [], "total": 0}
    assert c.get("/api/alerts", params={"limit": 10**20}).status_code == 200
    assert c.get("/api/alerts", params={"limit": 0}).status_code == 200
    eid = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
    assert c.patch(f"/api/events/{eid}", json={"note": None}).json()["note"] == ""
    assert c.patch(f"/api/events/{eid}", json={"plate": ["AXJL595"]}).status_code == 400
    cam = c.post("/api/cameras", json={"name": "Gate", "source": "0", "enabled": False}).json()
    assert c.patch(f"/api/cameras/{cam['id']}", json={"name": "  "}).status_code == 400
    assert c.patch(f"/api/cameras/{cam['id']}", json={"source": ""}).status_code == 400
    assert c.patch(f"/api/cameras/{cam['id']}", json={"enabled": "false"}).status_code == 400
    assert c.get(f"/api/cameras/{cam['id']}").json()["name"] == "Gate"
    assert c.delete("/api/videos/999").status_code == 404


def test_delete_all_data_survives_a_stuck_media_folder(app_svc, monkeypatch):
    import shutil

    from platescan import store as storemod
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    real = shutil.rmtree

    def stubborn(path, ignore_errors=False, **kw):
        if not ignore_errors:
            raise PermissionError("in use")
        real(path, ignore_errors=True, **kw)

    monkeypatch.setattr(storemod.shutil, "rmtree", stubborn)
    published = []
    real_publish = s.bus.publish
    monkeypatch.setattr(s.bus, "publish", lambda kind, data: (published.append(kind), real_publish(kind, data)))
    assert c.delete("/api/data").json() == {"ok": True}
    assert "data.cleared" in published and s.paths.media.is_dir()
    assert c.get("/api/events").json()["total"] == 0


def test_plate_list_messages(app_svc):
    c, s = app_svc
    r = c.post("/api/list", files={"file": ("p.csv", b"id,plate,special_code\n", "text/csv")})
    assert r.status_code == 400 and "no plates" in r.json()["detail"]
    r = c.post("/api/list", files={"file": ("p.csv", b"id,plate,special_code\n1,ZZZZ-999\n", "text/csv")})
    assert r.status_code == 400 and "Error" not in r.json()["detail"]
    r = c.post("/api/list", files={"file": ("p.csv", b"a,b\n1,2\n", "text/csv")})
    assert r.status_code == 400 and "id, plate, special_code" in r.json()["detail"]


def test_list_only_plate_has_the_same_keys_as_a_seen_plate(app_svc):
    c, s = app_svc
    two = b"id,plate,special_code\n00440,AXJL-595,84CRO\n7,ZZZZ-999,C1\n"
    assert c.post("/api/list", files={"file": ("p.csv", two, "text/csv")}).json()["count"] == 2
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    seen, listed = c.get("/api/plates/AXJL595").json(), c.get("/api/plates/ZZZZ999").json()
    assert set(listed) == set(seen)
    assert listed["record_id"] == "7" and listed["special_code"] == "C1" and listed["visits"] == 0
    assert listed["alerts"] == 0 and listed["vehicle_type"] is None


@pytest.mark.parametrize("how", ["disable", "delete"])
def test_mjpeg_stream_ends_when_the_camera_goes_away(live_server, monkeypatch, how):
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    base, s = live_server
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}, timeout=10).json()
    ended = threading.Event()

    def watch_mjpeg():
        with httpx.stream("GET", f"{base}/api/cameras/{cam['id']}/stream.mjpg", timeout=10) as r:
            for _ in r.iter_bytes():
                pass
        ended.set()

    threading.Thread(target=watch_mjpeg, daemon=True).start()
    time.sleep(0.3)
    if how == "disable":
        httpx.patch(f"{base}/api/cameras/{cam['id']}", json={"enabled": False}, timeout=10)
    else:
        httpx.delete(f"{base}/api/cameras/{cam['id']}", timeout=10)
    assert ended.wait(3), "the stream should end, not wait for a camera that is gone"
