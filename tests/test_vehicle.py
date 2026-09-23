import httpx
import pytest

from platescan.vehicle import AutoDevLookup, BASE_URL, CarsXELookup, CARSXE_URL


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



def make_carsxe(handler):
    return CarsXELookup("ck", default_state="NY", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_carsxe_hit_uses_query_key_and_returns_color():
    seen = []
    def handler(req):
        seen.append(req.url)
        return httpx.Response(200, json={"success": True, "make": "Toyota", "model": "Camry", "trim": "SE",
                                         "vin": "4T1G11AK9MU451234", "year": "2021", "color": "Silver"})
    lk = make_carsxe(handler)
    v = lk.lookup("7xer187", state="ca", country="us")
    assert (v.make, v.model, v.year, v.color, v.trim) == ("Toyota", "Camry", 2021, "Silver", "SE")
    q = dict(seen[0].params)
    assert str(seen[0]).startswith(CARSXE_URL)
    assert q == {"key": "ck", "plate": "7XER187", "state": "CA", "country": "US"}
    lk.lookup("7XER187", state="CA", country="US")
    assert lk.calls == 1


def test_carsxe_canadian_province_passes_through():
    def handler(req):
        assert dict(req.url.params)["state"] == "ON" and dict(req.url.params)["country"] == "CA"
        return httpx.Response(200, json={"success": False, "message": "no match"})
    assert make_carsxe(handler).lookup("RCKW386", state="ON", country="CA") is None


def test_carsxe_quota_or_key_error_raises():
    lk = make_carsxe(lambda req: httpx.Response(402, json={"message": "Sandbox limit reached"}))
    with pytest.raises(PermissionError, match="Sandbox limit"):
        lk.lookup("ABC123")


def test_default_provider_prefers_carsxe(monkeypatch):
    from platescan import vehicle
    monkeypatch.setenv("CARSXE_API_KEY", "x")
    monkeypatch.setenv("PLATE_API_KEY", "y")
    monkeypatch.delenv("VEHICLE_PROVIDER", raising=False)
    assert isinstance(vehicle.default_vehicle_lookup(), CarsXELookup)
    monkeypatch.setenv("VEHICLE_PROVIDER", "autodev")
    assert isinstance(vehicle.default_vehicle_lookup(), AutoDevLookup)


def test_provider_name_is_what_people_know_it_as():
    from platescan.vehicle import AutoDevLookup, CarsXELookup, provider_name
    assert provider_name(None) is None
    assert provider_name(AutoDevLookup("k", client=object())) == "Auto.dev"
    assert provider_name(CarsXELookup("k", client=object())) == "CarsXE"
