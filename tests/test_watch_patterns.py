"""R16: watchlist patterns are NFKC-normalised, refused when they could never match, never cut
short, and a normalised duplicate returns the existing rule."""
import pytest

from platescan.alerts import pattern_matches
from platescan.normalize import MAX_PATTERN, plate_pattern

from .test_api import app_svc  # noqa: F401 (fixture)


def test_plate_pattern_normalises_and_refuses():
    assert plate_pattern("ＡＢＣＤ１２３") == "ABCD123"
    assert plate_pattern(" abcd-12? ") == "ABCD12?"
    for bad in ("", "***", "-- --", "ÄBC123", "é", "日本"):
        with pytest.raises(ValueError):
            plate_pattern(bad)
    with pytest.raises(ValueError, match="at most"):
        plate_pattern("A" * (MAX_PATTERN + 1))
    assert plate_pattern("A" * MAX_PATTERN) == "A" * MAX_PATTERN


def test_a_full_width_rule_stored_earlier_still_matches():
    assert pattern_matches("ＡＢＣＤ１２３", "ABCD123")


def test_api_normalises_refuses_and_reuses(app_svc):  # noqa: F811
    c, s = app_svc
    r = c.post("/api/watchlist", json={"pattern": "ＡＸＪＬ５９５", "label": "x"})
    assert r.status_code == 200 and r.json()["pattern"] == "AXJL595"
    again = c.post("/api/watchlist", json={"pattern": "axjl 595"})
    assert again.json()["id"] == r.json()["id"]
    for bad in ("ÄXJL595", "%%", "A" * (MAX_PATTERN + 1)):
        resp = c.post("/api/watchlist", json={"pattern": bad})
        assert resp.status_code == 400 and resp.json()["detail"]
    # a rule stored un-normalised before this release is the same rule
    legacy = s.store.add_watch("ＢＥＰＣ３３０", "old")
    assert c.post("/api/watchlist", json={"pattern": "BEPC330"}).json()["id"] == legacy
    assert len(c.get("/api/watchlist").json()) == 2


# -- one normaliser for rules, corrections and search ------------------------------------

from platescan.normalize import clean_plate, plate_key  # noqa: E402
from platescan.store import plate_glob  # noqa: E402

CASES = [
    # typed            key        lost
    ("ＡＸＪＬ５９５", "AXJL595", False),  # full-width: NFKC
    ("ﬁ12345", "FI12345", False),       # the ligature is f + i under NFKC (ASCII), like full-width
    ("AXJLı95", "AXJL95", True),       # dotless i is not I: dropped, never upper-cased into I
    ("STRAßE1", "STRAE1", True),       # ß is not SS
    ("ÄXJL595", "XJL595", True),       # accented letters are not A-Z
    ("axjl-595", "AXJL595", False),
]


def test_plate_key_never_turns_a_non_ascii_letter_into_a_to_z():
    for typed, key, lost in CASES:
        assert plate_key(typed) == (key, lost), typed
        assert clean_plate(typed) == key


def test_rule_correction_and_search_normalise_alike(app_svc):  # noqa: F811
    c, s = app_svc
    for typed, key, lost in CASES:
        # rule
        r = c.post("/api/watchlist", json={"pattern": typed})
        if lost:
            assert r.status_code == 400, typed
        else:
            assert r.status_code == 200 and r.json()["pattern"] == key, typed
        # search key
        assert plate_glob(typed) == f"*{key}*", typed
        # correction (a correction that loses characters is refused by the API in batch B; the
        # key itself is never a non-ASCII letter upper-cased into A-Z)
        eid = s.store.add_event(plate="ZZZZ999", display="ZZZZ-999", read="ZZZZ999", source="photo",
                                first_seen=1.0, last_seen=1.0)
        resp = c.patch(f"/api/events/{eid}", json={"plate": typed})
        if resp.status_code == 200:
            assert resp.json()["plate"] == key, typed
