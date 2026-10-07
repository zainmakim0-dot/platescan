"""R1: the reading the camera produced is always checked against the watchlist, even when the
plate list snapped it onto a listed neighbour; R12: a deleted event is not a crash."""
from pathlib import Path

from platescan.alerts import AlertService
from platescan.engine import PlateRead
from platescan.pipeline import Recognizer
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store


def _setup(tmp_path, **extra):
    csv = tmp_path / "plates.csv"
    csv.write_text("id,plate,special_code\n00002,AACA-576,06AW8\n")
    st = Store(tmp_path / "t.db")
    settings = lambda: {**DEFAULT_SETTINGS, "save_images": False, "vehicle_attrs": False, **extra}  # noqa: E731
    rec = Recognizer(reader=None, registry=CsvRegistry(csv), settings=settings)
    return st, rec, AlertService(st, notifiers=[], settings=settings)


def _scan(st, rec, alerts, text, chars):
    r = rec.resolve(PlateRead(text, min(chars) if chars else 0.9, (0, 0, 10, 5), chars))
    [eid] = rec.save(st, [r], None, "photo")
    ev = st.get_event(eid)
    return ev, alerts.check(ev, r.read.chars, [c["plate"] for c in r.candidates])


def test_watchlisted_read_alerts_although_the_list_snapped_it(tmp_path):
    st, rec, alerts = _setup(tmp_path)
    for fuzzy in (False, True):
        st._x("DELETE FROM watchlist")
        st._x("DELETE FROM alerts")
        st.add_watch("AACA579", "stolen", fuzzy=fuzzy)
        ev, got = _scan(st, rec, alerts, "AACA579", (0.99,) * 6 + (0.93,))
        assert ev["plate"] == "AACA576"  # the list snapped the unsure 9 onto the listed plate
        assert [a["reason"] for a in got] == ["watchlist"]
        assert got[0]["matched"] == "AACA579"


def test_watchlisted_read_without_confidences_alerts(tmp_path):
    st, rec, alerts = _setup(tmp_path)
    st.add_watch("AACA579", "stolen", fuzzy=False)
    ev, got = _scan(st, rec, alerts, "AACA579", ())
    assert [a["reason"] for a in got] == ["watchlist"]


def test_format_repaired_read_is_checked(tmp_path):
    # The read has a 0 in a letter slot (unsure): its Ontario shape AACO-579 is on the watchlist.
    st, rec, alerts = _setup(tmp_path)
    st.add_watch("AACO579", "stolen", fuzzy=False)
    ev, got = _scan(st, rec, alerts, "AAC0579", (0.99, 0.99, 0.99, 0.9, 0.99, 0.99, 0.99))
    assert [a["reason"] for a in got] == ["watchlist"]


def test_search_finds_the_raw_read(tmp_path):
    st, rec, alerts = _setup(tmp_path)
    ev, _ = _scan(st, rec, alerts, "AACA579", (0.99,) * 6 + (0.93,))
    assert ev["plate"] == "AACA576"
    assert [e["id"] for e in st.search("AACA579")[0]] == [ev["id"]]
    assert [e["id"] for e in st.search("CA57")[0]] == [ev["id"]]


def test_check_and_event_skip_a_deleted_event(tmp_path):
    st, rec, alerts = _setup(tmp_path, alert_unlisted=True)
    assert alerts.check(None) == []
    alerts.event(None, "new")  # no exception
