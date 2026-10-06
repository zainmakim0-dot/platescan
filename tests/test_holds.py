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


def test_a_bad_patch_changes_nothing(svc):
    eid = svc.store.add_event(plate="ABC123", display="ABC-123", source="photo", first_seen=1000.0)
    admin = signed_in(svc.test_app, base_url=LOCAL)
    for body in ({"hold": True, "reason": "Court order", "plate": "!!!"},
                 {"hold": True, "reason": "Court order", "plate": "A" * 11},
                 {"hold": True, "reason": "Court order", "note": {"x": 1}},
                 {"note": "kept?", "plate": 7}):
        assert admin.patch(f"/api/events/{eid}", json=body).status_code == 400, body
    e = svc.store.get_event(eid)
    assert e["hold"] is False and e["note"] in (None, "") and e["plate"] == "ABC123"
    assert svc.store.audit_rows(limit=5, action="hold_on")[1] == 0


def test_a_held_read_refuses_corrections_but_takes_notes(svc):
    import json
    eid = svc.store.add_event(plate="ABC123", display="ABC-123", source="photo", first_seen=1000.0)
    admin = signed_in(svc.test_app, base_url=LOCAL)
    op = signed_in(svc.test_app, "operator", base_url=LOCAL)
    # putting on hold and correcting in one go is refused too, and nothing is applied
    r = admin.patch(f"/api/events/{eid}", json={"hold": True, "reason": "Court order", "plate": "XYZ789"})
    assert r.status_code == 409 and "on legal hold" in r.json()["detail"]
    assert svc.store.get_event(eid)["hold"] is False
    assert admin.patch(f"/api/events/{eid}", json={"hold": True, "reason": "Court order"}).status_code == 200
    r = op.patch(f"/api/events/{eid}", json={"plate": "XYZ789"})
    assert r.status_code == 409 and "on legal hold" in r.json()["detail"]
    assert op.patch(f"/api/events/{eid}", json={"plate": "ABC-123"}).status_code == 200   # the same plate
    r = op.patch(f"/api/events/{eid}", json={"note": "Seen by the court clerk"})
    assert r.status_code == 200 and r.json()["note"] == "Seen by the court clerk" and r.json()["plate"] == "ABC123"
    edit = svc.store.audit_rows(limit=5, action="event_edit")[0][0]
    assert json.loads(edit["detail"]) == {"note": "Seen by the court clerk", "held": True}
