"""VisitRecorder: a revisit is checked against the watchlist (R5); a deleted event is let go of,
never updated through a reused id or re-announced (R10, R12)."""
import types

import numpy as np

from platescan.alerts import AlertService
from platescan.cameras import VisitRecorder
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.store import DEFAULT_SETTINGS, Store

FRAME = np.zeros((480, 640, 3), np.uint8)


def _env(tmp_path):
    st = Store(tmp_path / "v.db")
    settings = lambda: {**DEFAULT_SETTINGS, "save_images": False, "vehicle_attrs": False}  # noqa: E731
    rec = Recognizer(reader=None, settings=settings)
    alerts = AlertService(st, notifiers=[], settings=settings)
    return st, rec, alerts, VisitRecorder(st, rec, alerts, settings, source="camera", camera_id=1)


def _track(tid, t, frames=5):
    return types.SimpleNamespace(id=tid, first_seen=t, last_seen=t, frames=frames, frame_w=640,
                                 event_id=None, result=None, direction=lambda w: None)


def _visit(vr, rec, tid, t, text="ABCD123"):
    res = rec.resolve(PlateRead(text, 0.99, (100, 100, 200, 140), (0.99,) * len(text)), FRAME)
    tr = _track(tid, t)
    tr.result = res
    tr.event_id = vr.confirm(tr, res, FRAME, t)
    return tr


def test_returning_car_fires_a_rule_added_since_its_first_visit(tmp_path):
    st, rec, alerts, vr = _env(tmp_path)
    first = _visit(vr, rec, 1, 1000.0)
    st.add_watch("ABCD123", "reported stolen", fuzzy=False)
    again = _visit(vr, rec, 2, 1300.0)  # back 5 minutes later: merged into the first visit
    assert again.event_id == first.event_id
    assert [(a["event_id"], a["reason"]) for a in st.list_alerts()] == [(first.event_id, "watchlist")]
    _visit(vr, rec, 3, 1400.0)  # and only once per rule
    assert len(st.list_alerts()) == 1


def test_track_lets_go_of_a_deleted_event_and_never_touches_a_new_one(tmp_path):
    st, rec, alerts, vr = _env(tmp_path)
    tr = _visit(vr, rec, 1, 1000.0)
    old = tr.event_id
    st.delete_all()
    other = st.add_event(plate="ZZZZ999", display="ZZZZ-999", source="upload", first_seen=5.0)
    tr.last_seen, tr.frames = 1100.0, 50
    vr.update(tr, 1100.0)
    assert tr.event_id is None
    e = st.get_event(other)
    assert e["last_seen"] == 5.0 and e["frames"] == 1 and other != old
    vr.leave(tr, 1101.0)  # nothing to do, no error
    assert st.search()[1] == 1


def test_revisit_into_a_deleted_event_starts_a_new_one(tmp_path):
    st, rec, alerts, vr = _env(tmp_path)
    first = _visit(vr, rec, 1, 1000.0)
    real = st.update_visit
    # the earlier visit is deleted between finding it and extending it
    def racing(eid, *a, **kw):
        if eid == first.event_id:
            st.delete_event(eid)
        return real(eid, *a, **kw)
    st.update_visit = racing
    again = _visit(vr, rec, 2, 1300.0)
    st.update_visit = real
    assert again.event_id not in (None, first.event_id)
    assert st.get_event(again.event_id)["plate"] == "ABCD123"


def test_confirm_survives_its_new_event_being_deleted(tmp_path):
    st, rec, alerts, vr = _env(tmp_path)
    real = st.get_event
    st.get_event = lambda eid: None  # deleted right after it was written
    st.add_watch("ABCD123", "x", fuzzy=False)
    tr = _visit(vr, rec, 1, 1000.0)
    st.get_event = real
    assert tr.event_id is None and st.list_alerts() == []
