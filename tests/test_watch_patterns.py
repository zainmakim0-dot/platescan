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
