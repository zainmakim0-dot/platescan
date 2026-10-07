import csv
import io
import json
import os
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

from .conftest import signed_in

# A browser on this Mac addresses the app by a loopback name; TestClient's default Host is
# refused like any other name (the DNS-rebinding guard, see tests/test_security.py).
LOCAL = "http://localhost"
THIS_MAC = ("127.0.0.1", 50000)  # a loopback peer: a browser tab on this Mac (files and USB cameras allowed)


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
    with signed_in(app, base_url=LOCAL, client=THIS_MAC) as c:
        yield c, s
    s.stop()


def test_health_and_spa_routes(app_svc):
    c, s = app_svc
    h = c.get("/api/health").json()
    assert h["ok"] is True and h["plates_on_list"] == 1
    for path in ("/", "/scan", "/plates/AXJL595", "/settings", "/audit"):
        assert c.get(path).status_code == 200 and "platescan" in c.get(path).text


def test_real_static_shell_is_served(tmp_path):
    from platescan.server import STATIC
    assert (STATIC / "index.html").is_file()                        # the default static_dir is the real shell
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    with signed_in(create_app(s), base_url=LOCAL) as c:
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
    csv_text = c.get("/api/events.csv", params={"q": "AXJL", "reason": "audit"}).text
    assert csv_text.splitlines()[0].startswith("id,plate,display") and len(csv_text.splitlines()) == 3
    lines = c.get("/api/events.jsonl", params={"reason": "audit"}).text.strip().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["plate"] == "AXJL595"
    eid = got["items"][0]["id"]
    e = c.patch(f"/api/events/{eid}", json={"plate": "axjl-596", "note": "fixed"}).json()
    assert e["plate"] == "AXJL596" and e["display"] == "AXJL-596" and e["original"] == "AXJL595"
    assert e["corrected"] is True and e["note"] == "fixed" and e["record_id"] is None
    z = c.get("/api/export/corrections.zip", params={"reason": "training"})
    assert z.status_code == 200 and z.content[:2] == b"PK"
    assert c.delete(f"/api/events/{eid}").json() == {"ok": True}
    assert c.get(f"/api/events/{eid}").status_code == 404


def test_plate_summary_and_stats(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    s.store.add_watch("AXJL*", "watched")
    p = c.get("/api/plates/AXJL-595").json()
    assert p["visits"] == 1 and p["record"]["special_code"] == "84CRO" and p["watch"][0]["label"] == "watched"
    assert p["found"] is True
    never = c.get("/api/plates/ZZZZ999")
    assert never.status_code == 200 and never.json()["found"] is False
    st = c.get("/api/stats", params={"range": "7d"}).json()
    assert st["total"] == 1 and len(st["series"]) == 28


def test_watchlist_and_alert_flow(app_svc):
    c, s = app_svc
    w = c.post("/api/watchlist", json={"pattern": "AXJL*", "label": "Stolen", "fuzzy": True}).json()
    assert w["id"] and c.get("/api/watchlist").json()[0]["pattern"] == "AXJL*"
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["plates"][0]["alerts"][0]["label"] == "Stolen"
    [al] = c.get("/api/alerts", params={"open": True}).json()
    assert c.post("/api/alerts/ack", json={"outcome": "dismissed", "ids": [al["id"]]}).json()["acked"] == 1
    assert c.get("/api/alerts", params={"open": True}).json() == []
    assert c.patch(f"/api/watchlist/{w['id']}", json={"active": False}).json()["active"] is False
    assert c.delete(f"/api/watchlist/{w['id']}").json() == {"ok": True}
    assert c.post("/api/watchlist", json={"pattern": ""}).status_code == 400


def test_watchlist_rules_carry_display(app_svc):
    c, s = app_svc
    listed = c.post("/api/watchlist", json={"pattern": "axjl595"}).json()     # on the plate list
    shaped = c.post("/api/watchlist", json={"pattern": "RCKW386"}).json()     # an Ontario shape
    odd = c.post("/api/watchlist", json={"pattern": "0BC123"}).json()         # never repaired
    wild = c.post("/api/watchlist", json={"pattern": "LVJY*"}).json()
    assert (listed["display"], shaped["display"], odd["display"], wild["display"]) == \
        ("AXJL-595", "RCKW-386", "0BC123", "LVJY*")
    assert {w["pattern"]: w["display"] for w in c.get("/api/watchlist").json()}["RCKW386"] == "RCKW-386"
    assert c.patch(f"/api/watchlist/{shaped['id']}", json={"active": False}).json()["display"] == "RCKW-386"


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
def live_server(app_svc, monkeypatch):
    """The same app on a real uvicorn server. Starlette's TestClient buffers a whole response
    before returning it, so it can never read from an endless SSE stream. httpx's request
    functions carry the test client's session cookie for the test's duration."""
    import functools
    import socket
    import threading

    import httpx
    import uvicorn

    c, s = app_svc
    cookies = dict(c.cookies)
    for name in ("get", "post", "patch", "delete", "stream"):
        monkeypatch.setattr(httpx, name, functools.partial(getattr(httpx, name), cookies=cookies))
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
    assert c.delete("/api/data").json() == {"ok": True, "held_kept": 0}
    assert c.get("/api/events").json()["total"] == 0
    assert c.get("/media/2020-01-01/1-plate.jpg").status_code == 404   # media folder still served


def test_bad_input_is_a_400_not_a_crash(app_svc):
    c, s = app_svc
    assert c.get("/api/events", params={"since": "yesterday"}).status_code == 400
    assert c.get("/api/events.csv", params={"camera_id": "gate", "reason": "x"}).status_code == 400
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
    assert c.delete("/api/data").json() == {"ok": True, "held_kept": 0}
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
    rows = {int(r["id"]): r for r in csv.DictReader(io.StringIO(c.get("/api/events.csv", params={"reason": "check"}).text))}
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
    assert c.delete("/api/data").json() == {"ok": True, "held_kept": 0}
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


# -- server batch ---------------------------------------------------------------------------

def test_scan_results_link_their_saved_images(app_svc):
    c, s = app_svc
    [p] = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"]
    e = c.get(f"/api/events/{p['event_id']}").json()
    assert p["crop_url"] == e["crop_url"] and p["frame_url"] == e["frame_url"] and p["frame_url"]
    assert c.get(p["crop_url"]).status_code == 200 and c.get(p["frame_url"]).status_code == 200
    assert (e["image_w"], e["image_h"]) == (320, 240) and e["region_name"] == "Ontario"
    [q] = c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"]
    assert q["event_id"] is None and q["crop_url"] is None and q["frame_url"] is None


def test_event_dicts_carry_alerts_and_alert_rows_carry_chars(app_svc):
    c, s = app_svc
    c.post("/api/watchlist", json={"pattern": "AXJL*", "label": "Stolen"})
    eid = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
    e = c.get(f"/api/events/{eid}").json()
    assert e["alert_count"] == 1 and e["alert_reasons"] == ["watchlist"]
    assert c.get("/api/events").json()["items"][0]["alert_reasons"] == ["watchlist"]
    assert c.get("/api/plates/AXJL595").json()["events"][0]["alert_count"] == 1
    [a] = c.get("/api/alerts").json()
    assert a["chars"] == [0.95] * 7 and a["event_id"] == eid


def test_patch_event_returns_the_alerts_a_new_plate_raised(app_svc):
    c, s = app_svc
    c.post("/api/watchlist", json={"pattern": "ZZZZ999", "label": "Wanted"})
    eid = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
    noted = c.patch(f"/api/events/{eid}", json={"note": "hi"}).json()
    assert noted["alerts"] == [] and noted["alert_count"] == 0
    fixed = c.patch(f"/api/events/{eid}", json={"plate": "ZZZZ-999"}).json()
    assert [(a["reason"], a["label"], a["event_id"]) for a in fixed["alerts"]] == [("watchlist", "Wanted", eid)]
    assert fixed["plate"] == "ZZZZ999" and fixed["alert_count"] == 1 and fixed["alert_reasons"] == ["watchlist"]
    assert c.patch(f"/api/events/{eid}", json={"plate": "AXJL595"}).json()["alerts"] == []


def test_alert_rows_say_what_was_read_and_whether_it_was_corrected(app_svc):
    c, s = app_svc
    c.post("/api/watchlist", json={"pattern": "ZZZZ999", "label": "Wanted"})
    eid = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
    c.patch(f"/api/events/{eid}", json={"plate": "ZZZZ-999"})
    [a] = c.get("/api/alerts").json()
    assert a["plate"] == "ZZZZ999" and a["corrected"] is True and a["read"] == "AXJL595" and a["match_kind"] is None
    assert a["chars"] == [0.95] * 7                               # the confidences belong to the read


def test_cameras_answer_has_the_server_time_and_whether_a_still_is_kept(app_svc):
    c, s = app_svc
    c.post("/api/cameras", json={"name": "Off", "source": "rtsp://off", "enabled": False})
    before = time.time()
    [cam] = c.get("/api/cameras").json()
    assert cam["has_still"] is False and before - 1 <= cam["now"] <= time.time()
    assert c.get(f"/api/cameras/{cam['id']}").json()["has_still"] is False


def test_never_seen_plate_is_found_false_with_the_same_keys(app_svc):
    c, s = app_svc
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    c.post("/api/watchlist", json={"pattern": "BCDF*", "label": "Fleet"})
    seen = c.get("/api/plates/AXJL595").json()
    r = c.get("/api/plates/bcdf-123")
    assert r.status_code == 200
    never = r.json()
    assert set(never) == set(seen) and seen["found"] is True and never["found"] is False
    assert never["plate"] == "BCDF123" and never["display"] == "BCDF-123" and never["visits"] == 0
    assert never["events"] == [] and never["record"] is None and never["record_id"] is None
    assert [w["label"] for w in never["watch"]] == ["Fleet"]
    assert c.get("/api/plates/---").status_code == 400


@pytest.fixture
def local_tz(monkeypatch):
    """Run under a named local time zone (TZ + tzset), restored afterwards."""
    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield use
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("zone", ["America/Toronto", "Asia/Kolkata"])
def test_stats_buckets_start_on_local_clock_boundaries(local_tz, zone):
    from datetime import datetime

    from platescan.api.events import bucket_edges
    local_tz(zone)
    now = time.mktime((2026, 9, 22, 14, 37, 12, 0, 0, -1)) + 0.5    # 14:37:12.5 local
    h = bucket_edges("24h", now)
    assert len(h) == 25 and datetime.fromtimestamp(h[-1]).strftime("%d %H:%M:%S") == "22 15:00:00"
    assert all(b - a == 3600 for a, b in zip(h, h[1:])) and h[0] <= now - 23 * 3600
    q = bucket_edges("7d", now)
    assert len(q) == 29 and datetime.fromtimestamp(q[-1]).strftime("%d %H:%M") == "22 18:00"
    assert {datetime.fromtimestamp(t).strftime("%H:%M") for t in q} == {"00:00", "06:00", "12:00", "18:00"}
    d = bucket_edges("30d", now)
    assert len(d) == 31 and datetime.fromtimestamp(d[-1]).strftime("%m-%d %H:%M") == "09-23 00:00"
    assert {datetime.fromtimestamp(t).strftime("%H:%M") for t in d} == {"00:00"}
    assert datetime.fromtimestamp(d[0]).strftime("%m-%d") == "08-24"


def test_stats_days_follow_local_midnight_across_dst(local_tz):
    from datetime import datetime

    from platescan.api.events import bucket_edges
    local_tz("America/Toronto")
    now = time.mktime((2026, 11, 3, 9, 0, 0, 0, 0, -1))            # DST ended on Sunday 1 November
    d = bucket_edges("30d", now)
    assert {datetime.fromtimestamp(t).strftime("%H:%M") for t in d} == {"00:00"}
    assert 25 * 3600 in {b - a for a, b in zip(d, d[1:])}           # the 25-hour day is one bucket
    q = bucket_edges("7d", now)
    assert {datetime.fromtimestamp(t).strftime("%H:%M") for t in q} == {"00:00", "06:00", "12:00", "18:00"}


def test_stats_endpoint_counts_into_aligned_buckets(app_svc, local_tz):
    c, s = app_svc
    local_tz("America/Toronto")
    now = time.time()
    seen = now - 60
    s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=seen)
    s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=now - 40 * 86400)
    for rng, n in (("24h", 24), ("7d", 28), ("30d", 30)):
        st = c.get("/api/stats", params={"range": rng}).json()
        assert len(st["series"]) == n and st["total"] == 1 and sum(b["n"] for b in st["series"]) == 1
        starts = [b["t"] for b in st["series"]]
        [hit] = [i for i, t in enumerate(starts) if t <= seen < (starts[i + 1] if i + 1 < n else st["until"])]
        assert st["series"][hit]["n"] == 1 and hit >= n - 2         # counted in its own bucket, at the end
        assert st["until"] > now and st["since"] == starts[0]
        assert set(st) >= {"since", "until", "total", "unique", "listed", "alerts", "open_alerts", "series",
                           "by_source", "top"}


def test_vehicle_lookup_provider_is_a_display_name(app_svc):
    from platescan.vehicle import AutoDevLookup, CarsXELookup
    c, s = app_svc
    assert c.get("/api/settings").json()["vehicle_lookup"] == {"provider": None, "error": None}
    s.vehicle_lookup = AutoDevLookup("key", client=object())
    assert c.get("/api/settings").json()["vehicle_lookup"]["provider"] == "Auto.dev"
    s.vehicle_lookup = CarsXELookup("key", client=object())
    assert c.get("/api/settings").json()["vehicle_lookup"]["provider"] == "CarsXE"


def test_settings_errors_are_plain_words(app_svc):
    from platescan.store import DEFAULT_SETTINGS
    c, s = app_svc
    r = c.patch("/api/settings", json={"revisit_gap_s": 5})
    assert r.status_code == 400 and r.json()["detail"] == "Visit gap must be between 10 seconds and 24 hours."
    bad = [{"home_regions": ["XX"]}, {"min_confidence": 2}, {"retention_days": -1}, {"revisit_gap_s": "x"},
           {"webhook_url": "ftp://x"}, {"webhook_url": 5}, {"webhook_events": "some"}, {"save_images": 1},
           {"vehicle_attrs": "yes"}, {"notify_macos": None}, {"notify_sound": 0}, {"notify_browser": "on"},
           {"alert_unlisted": 1}]
    for patch in bad:
        r = c.patch("/api/settings", json=patch)
        detail = r.json()["detail"]
        assert r.status_code == 400 and detail[0].isupper() and detail.endswith("."), (patch, detail)
        assert not any(k in detail for k in DEFAULT_SETTINGS), (patch, detail)


def test_long_video_names_keep_their_extension(app_svc, monkeypatch):
    c, s = app_svc
    submitted = []
    monkeypatch.setattr(s.jobs, "submit", lambda path, name: submitted.append((path, name)) or s.store.add_job(name))
    long = "dashcam " * 30 + "final.MOV"
    j = c.post("/api/videos", files={"video": (long, b"0123", "video/quicktime")}).json()
    [(path, name)] = submitted
    assert path.suffix == ".mov"
    assert len(name) <= 120 and name.endswith(".MOV") and name.startswith("dashcam") and j["name"] == name


def test_live_answer_has_updated_events(app_svc):
    c, s = app_svc
    out = c.post("/api/live/tab9", files={"image": ("f.jpg", jpg(), "image/jpeg")}).json()
    assert out["updated_events"] == [] and "new_events" in out and "in_view" in out


def test_stopped_camera_frame_is_its_last_still(live_server, monkeypatch):
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    base, s = live_server
    off = httpx.post(f"{base}/api/cameras", json={"name": "Off", "source": "rtsp://off", "enabled": False}).json()
    assert httpx.get(f"{base}/api/cameras/{off['id']}/frame.jpg").status_code == 404   # no frame yet
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}).json()
    assert httpx.get(f"{base}/api/cameras/{cam['id']}/frame.jpg").content == SlowStopWatcher.JPG
    httpx.patch(f"{base}/api/cameras/{cam['id']}", json={"enabled": False})
    got = httpx.get(f"{base}/api/cameras/{cam['id']}/frame.jpg")
    assert got.status_code == 200 and got.content == SlowStopWatcher.JPG
    assert httpx.get(f"{base}/api/cameras/{cam['id']}").json()["running"] is False
    httpx.delete(f"{base}/api/cameras/{cam['id']}")
    assert httpx.get(f"{base}/api/cameras/{cam['id']}/frame.jpg").status_code == 404
    again = httpx.post(f"{base}/api/cameras", json={"name": "New", "source": "rtsp://new", "enabled": False}).json()
    assert again["id"] > cam["id"]                                  # a deleted camera's id is never reused


def test_delete_all_data_forgets_stopped_camera_stills(live_server, monkeypatch):
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    base, s = live_server
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}).json()
    httpx.patch(f"{base}/api/cameras/{cam['id']}", json={"enabled": False})
    assert httpx.get(f"{base}/api/cameras/{cam['id']}/frame.jpg").status_code == 200    # the kept still
    assert httpx.delete(f"{base}/api/data").json() == {"ok": True, "held_kept": 0}
    assert httpx.get(f"{base}/api/cameras/{cam['id']}/frame.jpg").status_code == 404
    assert httpx.get(f"{base}/api/cameras/{cam['id']}").json()["name"] == "Gate"       # cameras stay


# -- final review ---------------------------------------------------------------------------

def test_ctrl_c_with_a_tab_open_ends_the_streams_without_a_traceback(app_svc, monkeypatch):
    """Ctrl+C while a tab holds /api/stream and an MJPEG stream open: both end as soon as
    shutdown starts, so uvicorn neither waits out its graceful timeout nor cancels them and
    prints "Exception in ASGI application"."""
    import logging
    import signal
    import socket

    import httpx
    import uvicorn

    from platescan import cameras as cammod
    from platescan.server import Server
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    c, s = app_svc
    cam = s.cameras.add("Gate", "rtsp://gate")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = Server(uvicorn.Config(c.app, lifespan="off", log_level="warning", timeout_graceful_shutdown=3),
                    c.app.state.stopping)
    records = []
    keep = logging.Handler()
    keep.emit = records.append
    uvicorn_log = logging.getLogger("uvicorn.error")   # after Config(): its logging setup drops old handlers
    uvicorn_log.addHandler(keep)
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    opened, ended = {}, {}

    def read(name, path):
        try:
            with httpx.stream("GET", base + path, timeout=10, cookies=dict(c.cookies)) as r:
                opened[name] = r.status_code
                for _ in r.iter_bytes():
                    pass
            ended[name] = "clean"
        except httpx.HTTPError as e:
            ended[name] = repr(e)

    readers = [threading.Thread(target=read, args=(n, p), daemon=True)
               for n, p in (("sse", "/api/stream"), ("mjpeg", f"/api/cameras/{cam['id']}/stream.mjpg"))]
    try:
        for r in readers:
            r.start()
        deadline = time.time() + 5
        while len(opened) < 2 and time.time() < deadline:
            time.sleep(0.02)
        assert opened == {"sse": 200, "mjpeg": 200}
        time.sleep(0.3)
        t0 = time.perf_counter()
        server.handle_exit(signal.SIGINT, None)          # what Ctrl+C calls
        t.join(6)
        took = time.perf_counter() - t0
        for r in readers:
            r.join(2)
    finally:
        uvicorn_log.removeHandler(keep)
        sock.close()
    assert not t.is_alive() and took < 2.0, f"shutdown took {took:.1f} s"   # the timeout (3 s) never ran out
    assert ended == {"sse": "clean", "mjpeg": "clean"}
    messages = [r.getMessage() for r in records]
    assert not any("Exception in ASGI application" in m or "timeout graceful shutdown" in m
                   for m in messages), messages


def test_typed_plates_are_never_swapped_for_a_lookalike_on_the_list(app_svc):
    """RCKW-388 is on the list. RCKW38B typed into the watchlist, a correction or the plate page
    is a different plate: it is shown as typed and carries no record from the list."""
    c, s = app_svc
    s.paths.plates_csv.write_text("id,plate,special_code\n7,RCKW-388,C7\n")
    s.reload_registry()
    rule = c.post("/api/watchlist", json={"pattern": "RCKW38B"}).json()
    assert rule["display"] == "RCKW38B"
    assert [w["display"] for w in c.get("/api/watchlist").json()] == ["RCKW38B"]
    assert c.post("/api/watchlist", json={"pattern": "RCKW388"}).json()["display"] == "RCKW-388"
    eid = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()["plates"][0]["event_id"]
    e = c.patch(f"/api/events/{eid}", json={"plate": "RCKW38B"}).json()
    assert (e["plate"], e["display"], e["record_id"], e["special_code"], e["match_kind"]) == \
        ("RCKW38B", "RCKW38B", None, None, None)
    page = c.get("/api/plates/RCKW38B").json()
    assert page["record"] is None and page["display"] == "RCKW38B" and page["record_id"] is None
    never = c.get("/api/plates/RCKW-388").json()
    assert never["record"]["record_id"] == "7" and never["display"] == "RCKW-388"


def test_adding_a_watched_pattern_again_returns_its_rule_instead_of_a_duplicate(app_svc):
    """Two rules for one pattern would send every alert twice."""
    c, s = app_svc
    first = c.post("/api/watchlist", json={"pattern": "AXJL595", "label": "Stolen", "fuzzy": True})
    assert first.status_code == 200
    rule = first.json()
    assert c.patch(f"/api/watchlist/{rule['id']}", json={"active": False}).json()["active"] is False
    again = c.post("/api/watchlist", json={"pattern": "axjl-595", "label": "Stolen 2", "fuzzy": False})
    assert again.status_code == 200
    back = again.json()
    assert (back["id"], back["active"], back["label"], back["fuzzy"]) == (rule["id"], True, "Stolen 2", False)
    kept = c.post("/api/watchlist", json={"pattern": "AXJL595"}).json()        # leaves label and fuzzy out
    assert (kept["id"], kept["label"], kept["fuzzy"]) == (rule["id"], "Stolen 2", False)
    assert [w["id"] for w in c.get("/api/watchlist").json()] == [rule["id"]]
    other = c.post("/api/watchlist", json={"pattern": "AXJL59?"}).json()       # another pattern: a new rule
    assert other["id"] != rule["id"] and other["label"] == "" and other["fuzzy"] is True
    r = c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert sorted(a["watch_id"] for a in r["plates"][0]["alerts"]) == sorted([rule["id"], other["id"]])


def test_a_refused_vehicle_lookup_is_explained_in_settings(app_svc):
    c, s = app_svc

    class Refusing:
        display_name = "CarsXE"
        calls = 0

        def lookup(self, plate, state=None):
            Refusing.calls += 1
            raise PermissionError("CarsXE: Your plan does not include plate decoding")

    s.vehicle_lookup = Refusing()
    assert c.get("/api/settings").json()["vehicle_lookup"] == {"provider": "CarsXE", "error": None}
    r = c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")}).json()
    assert r["lookup_error"] == "CarsXE: Your plan does not include plate decoding"
    assert c.get("/api/settings").json()["vehicle_lookup"] == \
        {"provider": None, "error": "CarsXE: Your plan does not include plate decoding"}
    c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert Refusing.calls == 1                                   # not asked again this session


def test_web_added_camera_keeps_a_relative_file_as_an_absolute_path(app_svc, tmp_path, monkeypatch):
    # The CLI's --camera stores a local file as an absolute path; a camera added or edited on
    # the web does the same, so "samples/lot.mp4" still works when the app starts elsewhere.
    # Device indexes, URLs and paths that do not exist (yet) are kept as typed.
    c, s = app_svc
    (tmp_path / "samples").mkdir()
    (tmp_path / "samples" / "lot.mp4").write_bytes(b"not really a video")
    monkeypatch.chdir(tmp_path)
    off = {"enabled": False}
    cam = c.post("/api/cameras", json={"name": "Lot", "source": "samples/lot.mp4", **off}).json()
    want = os.path.join(os.getcwd(), "samples", "lot.mp4")  # the working folder + what was typed
    assert cam["source"] == want
    assert s.store.list_cameras()[0]["source"] == want
    # kept as typed too: a user that does not exist, and a name too long for the file system
    for typed in ("0", "rtsp://user:pw@gate/stream", "samples/missing.mp4", want, "~nosuchuser7/lot.mp4",
                  "samples/" + "x" * 300 + ".mp4"):
        r = c.patch(f"/api/cameras/{cam['id']}", json={"source": typed})
        assert r.status_code == 200 and s.store.get_camera(cam["id"])["source"] == typed, typed
        assert r.json()["source"] == typed.replace(":pw@", ":•••@")  # responses never show the password
    assert c.patch(f"/api/cameras/{cam['id']}", json={"source": "./samples/lot.mp4"}).json()["source"] == want
    assert c.post("/api/cameras", json={"name": "USB", "source": 1, **off}).json()["source"] == "1"
    # a symlink stays the link (the user may repoint it), not the file it points at today
    (tmp_path / "samples" / "current.mp4").symlink_to(tmp_path / "samples" / "lot.mp4")
    linked = c.patch(f"/api/cameras/{cam['id']}", json={"source": "samples/current.mp4"}).json()["source"]
    assert linked == os.path.join(os.getcwd(), "samples", "current.mp4")
    # an absolute form longer than a source may be is kept as typed
    monkeypatch.setattr(os, "getcwd", lambda: "/" + "d" * 4100)
    monkeypatch.setattr(os.path, "isfile", lambda p: True)
    assert c.patch(f"/api/cameras/{cam['id']}", json={"source": "samples/lot.mp4"}).json()["source"] == "samples/lot.mp4"


def test_static_files_are_revalidated_so_upgrades_reach_the_browser(app_svc):
    c, s = app_svc
    from platescan.server import STATIC, create_app
    from tests.conftest import signed_in
    client = signed_in(create_app(s), base_url=LOCAL)
    r = client.get("/static/js/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and r.headers.get("etag")
    assert client.get("/static/js/app.js", headers={"If-None-Match": r.headers["etag"]}).status_code == 304


def test_scan_refuses_huge_pictures_and_empty_uploads_before_decoding(app_svc):
    """A half-megabyte PNG can be 8000x8000 pixels (gigabytes decoded): refused from its header,
    on every upload route. An empty upload is a plain 400, not a 500."""
    c, _ = app_svc
    ok, png = cv2.imencode(".png", np.zeros((8000, 8000), np.uint8))
    assert ok and len(png) < 25 * 1024 * 1024
    for path in ("/api/scan", "/scan", "/api/live/tab1"):
        r = c.post(path, files={"image": ("big.png", png.tobytes(), "image/png")})
        assert r.status_code == 413 and "megapixels" in r.json()["detail"], (path, r.text)
        r = c.post(path, files={"image": ("empty.jpg", b"", "image/jpeg")})
        assert r.status_code == 400 and "Could not decode image" in r.json()["detail"], (path, r.text)


def test_search_without_letters_or_digits_is_refused_not_everything(app_svc):
    c, s = app_svc
    s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=time.time(), chars=[])
    for q in ("%", "\U0001F697", "*", "  -  ", "ÄÖÜ"):
        r = c.get("/api/events", params={"q": q})
        assert r.status_code == 400 and r.json()["detail"] == "Search with letters and digits.", (q, r.text)
    assert c.get("/api/events", params={"q": "ＡＸＪＬ"}).json()["total"] == 1   # full-width: NFKC
    assert c.get("/api/events").json()["total"] == 1                            # no q: browsing


def test_a_correction_that_would_lose_characters_is_refused(app_svc):
    c, s = app_svc
    eid = s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=time.time(), chars=[])
    r = c.patch(f"/api/events/{eid}", json={"plate": "ÄÖÜ123"})
    assert r.status_code == 400 and "letters A" in r.json()["detail"]
    assert s.store.get_event(eid)["plate"] == "AXJL595"
    assert c.patch(f"/api/events/{eid}", json={"plate": "ＡＸＪＬ５９６"}).json()["plate"] == "AXJL596"


def _png_claiming(w: int, h: int) -> bytes:
    """A PNG whose header says w x h, with one tiny compressed row: decoders size by the header."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" * (w + 1))) + chunk(b"IEND", b""))


def test_image_decoding_fails_closed(app_svc, monkeypatch):
    """The size check can't be skipped: a header claiming a huge size is refused, a file whose
    size Pillow can't read is refused rather than decoded, and when the header check is fooled
    OpenCV's own cap (and the decoded size) still refuse the picture."""
    from platescan.api import deps
    c, _ = app_svc
    r = c.post("/api/scan", files={"image": ("claim.png", _png_claiming(20000, 20000), "image/png")})
    assert r.status_code == 413
    ok, hdr = cv2.imencode(".hdr", np.zeros((40, 40, 3), np.float32))  # OpenCV reads it, Pillow can't
    assert ok and cv2.imdecode(hdr, cv2.IMREAD_COLOR) is not None
    r = c.post("/api/scan", files={"image": ("x.hdr", hdr.tobytes(), "image/png")})
    assert r.status_code == 400 and r.json()["detail"] == "Could not read this image's size. Send a JPEG, PNG, or WebP."
    ok, png = cv2.imencode(".png", np.zeros((8000, 8000), np.uint8))
    with pytest.raises(cv2.error):                                       # the cap is live in this process
        cv2.imdecode(png, cv2.IMREAD_COLOR)
    monkeypatch.setattr(deps, "image_size", lambda data: (10, 10))       # a header that lies
    r = c.post("/api/scan", files={"image": ("big.png", png.tobytes(), "image/png")})
    assert r.status_code == 413 and "megapixels" in r.json()["detail"]
    monkeypatch.setattr(deps, "MAX_PIXELS", 100)                         # decoded size, checked after
    r = c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert r.status_code == 413


def test_bulk_dismiss_takes_only_the_alerts_shown_and_alerts_filter_by_plate(app_svc):
    c, s = app_svc
    w = s.store.add_watch("AXJL*", "Stolen")
    t = time.time()
    a1 = s.store.add_alert(s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=t, chars=[]), w, "watchlist")
    a2 = s.store.add_alert(s.store.add_event(plate="AXJL596", display="AXJL-596", source="photo", first_seen=t, chars=[]), w, "watchlist")
    a3 = s.store.add_alert(s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=t, chars=[]), w, "watchlist")
    s.store.ack_alert(a3, "confirmed", "someone")
    assert {a["id"] for a in c.get("/api/alerts", params={"plate": "axjl-595"}).json()} == {a1, a3}
    assert c.get("/api/alerts", params={"plate": "ÄXJL"}).status_code == 400
    sent = []
    s.bus.publish = lambda kind, data: sent.append((kind, data))
    r = c.post("/api/alerts/ack", json={"outcome": "dismissed", "ids": [a1, a3]})
    assert r.json() == {"acked": 1, "outcome": "dismissed", "ids": [a1]}      # a3 keeps its answer
    assert sent == [("alerts.ack", {"id": None, "ids": [a1], "outcome": "dismissed"})]
    assert [a["id"] for a in c.get("/api/alerts", params={"open": True}).json()] == [a2]   # not shown: still open
    assert {a["id"]: a["outcome"] for a in c.get("/api/alerts", params={"plate": "AXJL595"}).json()} == {
        a1: "dismissed", a3: "confirmed"}
    for body in ({"outcome": "dismissed"}, {"outcome": "dismissed", "ids": []}, {"outcome": "dismissed", "ids": ["1"]},
                 {"outcome": "dismissed", "ids": [True]}, {"outcome": "confirmed", "ids": [a2]},
                 {"outcome": "dismissed", "ids": [a2], "id": a2}):
        assert c.post("/api/alerts/ack", json=body).status_code == 400, body
    assert c.get("/api/alerts", params={"open": True}).json()[0]["id"] == a2


def test_list_import_refuses_duplicate_plates_with_their_lines(app_svc):
    c, s = app_svc
    before = c.get("/api/list").json()["count"]
    body = b"id,plate,special_code\n1,ABC-123,A\n2,XYZ789,B\n3,abc 123,C\n4,ABC123,D\n5,XYZ-789,E\n6,QQQ111,F\n"
    r = c.post("/api/list", files={"file": ("p.csv", body, "text/csv")})
    assert r.status_code == 400
    d = r.json()["detail"]
    assert "ABC123 on lines 2, 4, 5" in d and "XYZ789 on lines 3, 6" in d and "QQQ111" not in d
    assert c.get("/api/list").json()["count"] == before                      # the old list stays


def test_browser_page_errors_are_html_and_the_api_keeps_json(app_svc):
    c, s = app_svc
    viewer = signed_in(c.app, "viewer", base_url=c.base_url)
    page = {"Accept": "text/html,application/xhtml+xml"}
    r = viewer.get("/signage", headers=page)
    assert r.status_code == 403 and r.headers["content-type"].startswith("text/html") and "Not allowed" in r.text
    r = c.get("/no/such/page", headers=page)
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "There is no page at this address." in r.text and '{"detail"' not in r.text
    assert c.get("/no/such/page").json() == {"detail": "Not Found"}                  # a script: JSON
    r = c.get("/api/nothing", headers=page)
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}               # the API: always JSON
    assert viewer.get("/api/users", headers=page).headers["content-type"].startswith("application/json")


def test_a_refused_lookup_key_is_still_reported_as_configured_by_compliance_and_privacy(app_svc):
    """The provider refusing the key stops lookups this session, but the key is still set (and
    lookups resume on restart): the checklist and the privacy page must not say no plate is sent."""
    c, s = app_svc

    class Refusing:
        display_name = "CarsXE"

        def lookup(self, plate, state=None):
            raise PermissionError("CarsXE: refused")

    s.vehicle_lookup = Refusing()
    c.post("/api/scan", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    assert s.vehicle_lookup is None
    s.update_settings({"operator_name": "Lot Co", "operator_contact": "privacy@lot.example",
                       "purposes": ["Security"]})
    text = c.get("/privacy").text
    assert "CarsXE" in text
    r = c.get("/api/compliance").json()
    assert "Plates are sent to CarsXE" in json.dumps(r)


def test_dev_server_sends_no_plate_to_a_lookup_service_unless_asked(tmp_path, monkeypatch):
    import importlib.util
    import sys as _sys
    from pathlib import Path as _P
    import platescan.server as server_mod
    import platescan.services as services_mod
    spec = importlib.util.spec_from_file_location("dev_server", _P(__file__).resolve().parent.parent / "scripts" / "dev_server.py")
    dev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev)
    made = []

    def fake_services(paths):
        s = Services(paths, photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[], start_threads=False)
        s.vehicle_lookup = object()  # what a repo apikey.txt would give
        made.append(s)
        return s
    monkeypatch.setattr(services_mod, "default_services", fake_services)
    monkeypatch.setattr(server_mod, "serve", lambda *a, **k: None)
    monkeypatch.setattr(server_mod, "create_app", lambda *a, **k: None)
    for argv, kept in ((["--port", "1", "--data", str(tmp_path / "a")], False),
                       (["--port", "1", "--data", str(tmp_path / "b"), "--vehicle-lookup"], True)):
        monkeypatch.setattr(_sys, "argv", ["dev_server.py", *argv])
        dev.main()
        assert (made[-1].vehicle_lookup is not None) is kept
        made[-1].stop()


def test_alerts_for_a_plate_are_audited_as_a_lookup_of_each_plate(app_svc):
    c, s = app_svc

    def rows(action):
        return [r for r in s.store.audit_rows(limit=100)[0] if r["action"] == action]
    c.get("/api/alerts")
    c.get("/api/alerts")
    assert len(rows("alerts_view")) == 1                                   # the plain list: debounced
    c.get("/api/alerts", params={"plate": "AXJL595"})
    c.get("/api/alerts", params={"plate": "BBBB222"})
    c.get("/api/alerts", params={"plate": "BBBB222"})                       # a repeat within 10 s merges
    looked = rows("plate_view")
    assert sorted(r["target"] for r in looked) == ["AXJL595", "BBBB222"]
    assert all(r["query"] == r["target"] and json.loads(r["detail"])["source"] == "alerts" for r in looked)
    assert len(rows("alerts_view")) == 1
