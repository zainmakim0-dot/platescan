"""Data-subject requests: everything about one plate, exported or deleted (holds kept)."""
import io
import json
import zipfile

import cv2
import numpy as np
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


def add(st, plate, t, image=True):
    eid = st.add_event(plate=plate, display=plate, source="camera", first_seen=t)
    if image:
        img = np.full((40, 80, 3), 120, np.uint8)
        st.save_media(eid, frame=img, crop=img[:20, :40])
    return eid


def test_export_holds_every_sighting_alerts_and_images(svc, tmp_path):
    st = svc.store
    a = add(st, "ABC123", 1000.0)
    b = add(st, "ABC123", 2000.0, image=False)
    add(st, "ABC124", 1500.0)                      # a lookalike: not this plate
    w = st.add_watch("ABC123", "Stolen")
    st.add_alert(a, w, "On your watchlist")
    st.update_event(b, plate="ABC123", corrected=True, original="ABC128", note="fixed")
    admin = signed_in(svc.test_app, base_url=LOCAL)
    assert admin.get("/api/plates/ABC123/export.zip").status_code == 400          # no reason
    assert signed_in(svc.test_app, "operator", base_url=LOCAL).get(
        "/api/plates/ABC123/export.zip", params={"reason": "x"}).status_code == 403
    r = admin.get("/api/plates/abc-123/export.zip", params={"reason": "Access request #7"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert {"README.txt", "sightings.json", f"images/{a}-crop.jpg"} <= names
    assert not any(n.endswith("-frame.jpg") for n in names)                    # other people's plates
    assert "frame" not in json.dumps(json.loads(z.read("sightings.json"))["sightings"][0]["images"])
    assert not any(n.startswith(f"images/{b}-") for n in names)
    doc = json.loads(z.read("sightings.json"))
    assert doc["plate"] == "ABC123" and doc["count"] == 2 and len(doc["sightings"]) == 2
    by_id = {e["id"]: e for e in doc["sightings"]}
    assert by_id[a]["alerts"][0]["label"] == "Stolen" and by_id[a]["alerts"][0]["reason"] == "On your watchlist"
    assert by_id[b]["corrected"] is True and by_id[b]["original"] == "ABC128" and by_id[b]["note"] == "fixed"
    assert by_id[a]["images"]["crop"] == f"images/{a}-crop.jpg" and "frame_path" not in by_id[a]
    assert cv2.imdecode(np.frombuffer(z.read(f"images/{a}-crop.jpg"), np.uint8), cv2.IMREAD_COLOR) is not None
    readme = z.read("README.txt").decode()
    assert "ABC123" in readme and "Sightings: 2" in readme
    assert not list(tmp_path.glob("plate-export-*"))                              # temp file removed
    row = svc.store.audit_rows(limit=5, action="subject_export")[0][0]
    assert row["target"] == "ABC123" and "Access request #7" in row["detail"]


def test_export_of_an_unseen_plate_is_an_empty_archive(svc):
    admin = signed_in(svc.test_app, base_url=LOCAL)
    r = admin.get("/api/plates/ZZZ999/export.zip", params={"reason": "request"})
    doc = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("sightings.json"))
    assert doc == {"plate": "ZZZ999", "made_at": doc["made_at"], "count": 0, "sightings": []}


def test_delete_keeps_held_sightings(svc):
    st = svc.store
    a, b, held = add(st, "ABC123", 1000.0), add(st, "ABC123", 2000.0), add(st, "ABC123", 3000.0)
    other = add(st, "ABC124", 1000.0)
    st.add_alert(a, None, "x")
    st.set_hold(held, True)
    frame = st.media_dir / st.get_event(a)["frame_path"]
    assert frame.exists()
    admin = signed_in(svc.test_app, base_url=LOCAL)
    assert admin.delete("/api/plates/ABC123").status_code == 400
    assert signed_in(svc.test_app, "operator", base_url=LOCAL).delete(
        "/api/plates/ABC123", params={"reason": "x"}).status_code == 403
    r = admin.delete("/api/plates/ABC123", params={"reason": "Deletion request #9"})
    assert r.json() == {"deleted": 2, "held_back": 1}
    assert st.get_event(a) is None and st.get_event(b) is None and not frame.exists()
    assert st.get_event(held) and st.get_event(other)
    assert st._q("SELECT COUNT(*) FROM alerts")[0][0] == 0
    row = st.audit_rows(limit=5, action="subject_delete")[0][0]
    assert json.loads(row["detail"]) == {"reason": "Deletion request #9", "deleted": 2, "held_back": 1}


def test_requests_find_sightings_read_as_the_plate_but_corrected_or_snapped_away(svc):
    """A sighting first read as AXJL555 and corrected to "123", or read AXJL-555 and snapped to a
    listed plate, is still that car's: both the access export and the deletion take it."""
    st = svc.store
    fixed = st.add_event(plate="123", display="123", read="AXJL555", source="camera", first_seen=1000.0,
                         corrected=True, original="AXJL555")
    snapped = st.add_event(plate="AXJL565", display="AXJL-565", read="AXJL-555", source="camera", first_seen=1100.0)
    mine = st.add_event(plate="AXJL555", display="AXJL-555", read="AXJL555", source="camera", first_seen=1200.0)
    other = st.add_event(plate="AXJL565", display="AXJL-565", read="AXJL565", source="camera", first_seen=1300.0)
    admin = signed_in(svc.test_app, base_url=LOCAL)
    r = admin.get("/api/plates/AXJL555/export.zip", params={"reason": "Access request"})
    doc = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("sightings.json"))
    assert {e["id"] for e in doc["sightings"]} == {fixed, snapped, mine} and doc["count"] == 3
    assert admin.delete("/api/plates/AXJL555", params={"reason": "Deletion request"}).json() == {
        "deleted": 3, "held_back": 0}
    assert st.get_event(other) and not any(st.get_event(i) for i in (fixed, snapped, mine))
