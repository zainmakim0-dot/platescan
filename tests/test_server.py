import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from platescan.engine import PlateRead
from platescan.registry import MockRegistry
from platescan.server import create_app


class FakeReader:
    def __init__(self, reads):
        self.reads = reads
        self.calls = 0

    def read(self, image):
        self.calls += 1
        return self.reads


def png_bytes(w=64, h=32):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def client():
    reader = FakeReader([PlateRead(text="ABC1234", confidence=0.97, box=(1, 2, 30, 20))])
    app = create_app(reader=reader, registry=MockRegistry(), dedupe_seconds=60)
    return TestClient(app), reader


def test_index_serves_html(client):
    c, _ = client
    r = c.get("/")
    assert r.status_code == 200
    assert "<html" in r.text.lower()


def test_scan_returns_plates_and_timing(client):
    c, reader = client
    r = c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")})
    assert r.status_code == 200
    body = r.json()
    assert body["plates"] == [
        {"text": "ABC1234", "confidence": 0.97, "box": [1, 2, 30, 20], "chars": [],
         "country": None, "country_conf": 0.0, "alts": [],
         "record": body["plates"][0]["record"], "vehicle": None}
    ]
    assert body["width"] == 64 and body["height"] == 32
    assert body["ms"] >= 0
    assert reader.calls == 1


def test_scan_rejects_non_image(client):
    c, _ = client
    r = c.post("/scan", files={"image": ("f.txt", b"not an image", "text/plain")})
    assert r.status_code == 400


def test_history_dedupes_repeat_sightings(client):
    c, _ = client
    for _ in range(3):
        c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")})
    hist = c.get("/history").json()
    assert len(hist) == 1
    assert hist[0]["text"] == "ABC1234"
    assert hist[0]["count"] == 3


def test_history_csv_and_clear(client):
    c, _ = client
    c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")})
    csv = c.get("/history.csv").text
    assert csv.splitlines()[0] == "plate,status,confidence,first_seen,last_seen,count"
    assert "ABC1234" in csv
    c.delete("/history")
    assert c.get("/history").json() == []


def test_live_page_serves_html(client):
    c, _ = client
    r = c.get("/live")
    assert r.status_code == 200 and "<html" in r.text.lower()
