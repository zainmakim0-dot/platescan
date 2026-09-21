from fastapi.testclient import TestClient

from platescan.engine import PlateRead
from platescan.registry import MockRegistry
from platescan.server import create_app
from tests.test_server import FakeReader, png_bytes


def make_client(text="5AU5341"):
    reader = FakeReader([PlateRead(text=text, confidence=0.99, box=(1, 2, 30, 20))])
    return TestClient(create_app(reader=reader, registry=MockRegistry(), dedupe_seconds=60))


def test_scan_includes_registry_record():
    c = make_client()
    body = c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")}).json()
    rec = body["plates"][0]["record"]
    assert rec["plate"] == "5AU5341"
    assert rec["status"] == "clear"
    assert rec["simulated"] is True
    assert body["lookup_us"] >= 0


def test_lookup_endpoint():
    c = make_client()
    r = c.get("/lookup/abc-1234")
    assert r.status_code == 200
    assert r.json()["plate"] == "ABC1234"


def test_lookup_endpoint_empty_plate_is_404():
    assert make_client().get("/lookup/---").status_code == 404


def test_history_rows_carry_status():
    c = make_client()
    c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")})
    row = c.get("/history").json()[0]
    assert row["status"] == "clear"
    assert "plate,status,confidence" in c.get("/history.csv").text.splitlines()[0]


def test_scan_includes_vehicle_when_lookup_configured():
    from platescan.vehicle import VehicleInfo

    class FakeVehicles:
        def lookup(self, plate, state=None):
            return VehicleInfo(plate, "NY", "VIN1", 2020, "Honda", "Civic", "EX", "Blue")

    reader = FakeReader([PlateRead(text="ABC1234", confidence=0.99, box=(1, 2, 30, 20))])
    c = TestClient(create_app(reader=reader, registry=MockRegistry(), vehicles=FakeVehicles()))
    body = c.post("/scan", files={"image": ("f.png", png_bytes(), "image/png")}).json()
    assert body["vehicle_lookup"] is True
    assert body["plates"][0]["vehicle"]["make"] == "Honda"
    assert body["plates"][0]["vehicle"]["color"] == "Blue"
