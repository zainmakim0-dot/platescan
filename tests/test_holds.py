"""Legal holds through the API: admin only, a reason both ways, audited, searchable."""
import pytest

from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import signed_in
from .test_api import LOCAL, R


@pytest.fixture
def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    s.test_app = create_app(s, static_dir=tmp_path / "nostatic")
    yield s
    s.stop()


def test_hold_rules(svc):
    eid = svc.store.add_event(plate="ABC123", display="ABC-123", source="photo", first_seen=1000.0)
    other = svc.store.add_event(plate="ABC124", display="ABC-124", source="photo", first_seen=1001.0)
    admin = signed_in(svc.test_app, base_url=LOCAL)
    op = signed_in(svc.test_app, "operator", base_url=LOCAL)
    assert admin.get(f"/api/events/{eid}").json()["hold"] is False
    assert op.patch(f"/api/events/{eid}", json={"hold": True, "reason": "court order"}).status_code == 403
    r = admin.patch(f"/api/events/{eid}", json={"hold": True})
    assert r.status_code == 400 and "Say why" in r.json()["detail"]
    assert admin.patch(f"/api/events/{eid}", json={"hold": "yes", "reason": "x"}).status_code == 400
    assert admin.patch("/api/events/999", json={"hold": True, "reason": "x"}).status_code == 404
    r = admin.patch(f"/api/events/{eid}", json={"hold": True, "reason": "Court order 42"})
    assert r.status_code == 200 and r.json()["hold"] is True
    held = admin.get("/api/events", params={"hold": 1}).json()
    assert held["total"] == 1 and held["items"][0]["id"] == eid
    assert admin.get("/api/events").json()["total"] == 2
    # an operator's note still works without touching the hold
    assert op.patch(f"/api/events/{other}", json={"note": "n"}).json()["note"] == "n"
    assert admin.patch(f"/api/events/{eid}", json={"hold": False}).status_code == 400
    assert admin.patch(f"/api/events/{eid}", json={"hold": False, "reason": "Case closed"}).json()["hold"] is False
    rows = {r["action"]: r for r in svc.store.audit_rows(limit=50)[0]}
    assert "Court order 42" in rows["hold_on"]["detail"] and "Case closed" in rows["hold_off"]["detail"]
    assert rows["hold_on"]["target"] == f"event {eid}"
