import httpx
import pytest

from platescan.vehicle import AutoDevLookup, BASE_URL


def make_lookup(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer k"})
    return AutoDevLookup("k", default_state="NY", client=client)


def test_hit_parses_make_model_year_and_caches():
    seen = []
    def handler(req):
        seen.append(str(req.url))
        assert req.headers["authorization"] == "Bearer k"
        return httpx.Response(200, json={"vin": "1HGCM82633A004352", "year": "2019", "make": "Honda",
                                         "model": "Civic", "trim": "EX", "color": "Blue"})
    lk = make_lookup(handler)
    v = lk.lookup("abc-123")
    assert v.make == "Honda" and v.model == "Civic" and v.year == 2019 and v.color == "Blue"
    assert seen == [f"{BASE_URL}/NY/ABC123"]
    lk.lookup("ABC123")
    assert lk.calls == 1  # cached


def test_state_override_in_url():
    def handler(req):
        assert str(req.url).endswith("/TX/XYZ789")
        return httpx.Response(200, json={"data": {"make": "Ford", "model": "F-150"}})
    assert make_lookup(handler).lookup("XYZ789", state="tx").make == "Ford"


def test_miss_returns_none_and_is_cached():
    lk = make_lookup(lambda req: httpx.Response(404, json={"error": "not found"}))
    assert lk.lookup("NOPE111") is None
    assert lk.lookup("NOPE111") is None
    assert lk.calls == 1


def test_bad_key_raises():
    lk = make_lookup(lambda req: httpx.Response(401, json={"error": "unauthorized"}))
    with pytest.raises(PermissionError):
        lk.lookup("ABC123")


def test_network_error_is_not_cached():
    def handler(req):
        raise httpx.ConnectError("down")
    lk = make_lookup(handler)
    assert lk.lookup("ABC123") is None
    assert lk.lookup("ABC123") is None
    assert lk.calls == 2


def test_plan_limit_surfaces_api_message():
    lk = make_lookup(lambda req: httpx.Response(402, json={"message": "This feature requires the Scale plan."}))
    with pytest.raises(PermissionError, match="Scale plan"):
        lk.lookup("ABC123")
