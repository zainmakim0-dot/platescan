"""Request-size limits, the video queue cap, and the server's thread pool (spec §6)."""
import json

import cv2
import numpy as np
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from platescan.server import BodyLimit, body_limit, create_app
from platescan.services import Paths, Services

from .conftest import signed_in
from .test_api import LOCAL, R

MB = 1024 * 1024


@pytest.fixture
def app(tmp_path):
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    yield create_app(s, static_dir=tmp_path / "nostatic")
    s.stop()


def test_limits_by_route():
    assert body_limit("POST", "/api/scan") == body_limit("POST", "/scan") == 26 * MB
    assert body_limit("POST", "/api/live/abc") == 10 * MB
    assert body_limit("POST", "/api/videos") == 501 * MB
    assert body_limit("POST", "/api/list") == 20 * MB
    assert body_limit("POST", "/login") == body_limit("POST", "/setup") == 4096
    assert body_limit("PATCH", "/api/settings") == body_limit("DELETE", "/api/videos/x") == 1 * MB


def test_oversized_content_length_is_refused_before_the_route(app):
    with signed_in(app, base_url=LOCAL) as c:
        r = c.patch("/api/settings", content=b"x" * (MB + 1), headers={"Content-Type": "application/json"})
        assert r.status_code == 413 and "1 MB" in r.json()["detail"]
        r = c.post("/login", content=b"u=" + b"A" * 5000,
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert r.status_code == 413 and "4 KB" in r.json()["detail"]


def test_streamed_body_is_cut_off_and_the_route_never_sees_more():
    """Drive the middleware with a chunked body (no Content-Length) as a server would."""
    import anyio
    seen = []
    inner = FastAPI()

    @inner.post("/api/thing")
    async def thing(request: Request):
        async for chunk in request.stream():
            seen.append(len(chunk))
        return {"got": sum(seen)}

    def call(n_chunks):
        sent = []
        chunks = [{"type": "http.request", "body": b"x" * (256 * 1024), "more_body": True}
                  for _ in range(n_chunks)] + [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive():
            return chunks.pop(0) if chunks else {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "path": "/api/thing", "raw_path": b"/api/thing",
                 "query_string": b"", "headers": [(b"transfer-encoding", b"chunked")],
                 "http_version": "1.1", "scheme": "http", "server": ("t", 80), "client": ("c", 1),
                 "root_path": ""}
        anyio.run(BodyLimit(inner), scope, receive, send)
        status = sent[0]["status"]
        body = b"".join(m.get("body", b"") for m in sent[1:])
        return status, json.loads(body)

    status, body = call(8)  # 2 MB in 256 KB pieces
    assert status == 413 and "1 MB" in body["detail"]
    assert 0 < sum(seen) <= MB  # it was streamed to the route, and cut off at the cap
    seen.clear()
    assert call(2) == (200, {"got": 512 * 1024})


def test_a_normal_upload_still_works(app):
    ok, buf = cv2.imencode(".jpg", np.full((240, 320, 3), 90, np.uint8))
    with signed_in(app, base_url=LOCAL) as c:
        r = c.post("/api/scan", files={"image": ("a.jpg", buf.tobytes(), "image/jpeg")})
        assert r.status_code == 200 and r.json()["plates"]
        big = c.post("/api/scan", files={"image": ("a.jpg", b"x" * (27 * MB), "image/jpeg")})
        assert big.status_code == 413 and "26 MB" in big.json()["detail"]


def test_at_most_five_videos_wait_or_run(app, monkeypatch):
    from platescan.api import cameras as camapi
    s = app.state.services
    monkeypatch.setattr(s.jobs, "submit", lambda path, name: s.store.add_job(name))  # stays "queued"
    with signed_in(app, role="operator", base_url=LOCAL) as c:
        assert c.post("/api/videos", data={"x": "1"}).status_code == 400  # no file
        for i in range(5):
            r = c.post("/api/videos", files={"video": (f"{i}.mp4", b"0123", "video/mp4")})
            assert r.status_code == 200, r.text
        spooled = []
        monkeypatch.setattr(camapi, "_save_upload", lambda *a: spooled.append(a))
        r = c.post("/api/videos", files={"video": ("6.mp4", b"0123", "video/mp4")})
        assert r.status_code == 429 and "5 videos" in r.json()["detail"] and not spooled
        assert len(list(s.paths.uploads.iterdir())) == 5
        s.store.update_job(s.store.list_jobs(1)[0]["id"], status="done")  # one finishes: room again
        monkeypatch.undo()
        monkeypatch.setattr(s.jobs, "submit", lambda path, name: s.store.add_job(name))
        assert c.post("/api/videos", files={"video": ("7.mp4", b"0123", "video/mp4")}).status_code == 200


def test_the_thread_pool_is_raised_at_startup(app):
    import anyio.to_thread
    with signed_in(app, base_url=LOCAL) as c:  # entering the client runs the lifespan
        assert c.portal.call(lambda: anyio.to_thread.current_default_thread_limiter().total_tokens) == 200
