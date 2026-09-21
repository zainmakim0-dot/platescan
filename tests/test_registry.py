import time

from platescan.registry import MockRegistry, Record


def test_lookup_returns_record_for_any_plate():
    reg = MockRegistry()
    rec = reg.lookup("ABC1234")
    assert isinstance(rec, Record)
    assert rec.plate == "ABC1234"
    assert rec.status in {"clear", "expired", "flagged"}
    assert rec.simulated is True


def test_lookup_is_deterministic():
    a = MockRegistry().lookup("XYZ987")
    b = MockRegistry().lookup("XYZ987")
    assert a == b


def test_seeded_plate_has_fixed_record():
    rec = MockRegistry().lookup("5AU5341")
    assert rec.status == "clear"
    assert rec.make == "Skoda"


def test_lookup_normalizes_input():
    reg = MockRegistry()
    assert reg.lookup(" abc-1234 ") == reg.lookup("ABC1234")


def test_empty_plate_returns_none():
    assert MockRegistry().lookup("") is None


def test_lookup_many_and_timing():
    reg = MockRegistry()
    plates = [f"PLT{i:05d}" for i in range(10_000)]
    reg.lookup_many(plates)  # warm
    t0 = time.perf_counter()
    recs = reg.lookup_many(plates)
    elapsed = time.perf_counter() - t0
    assert len(recs) == 10_000
    assert elapsed < 0.5  # ten thousand lookups in well under half a second


def test_record_to_dict_shape():
    d = MockRegistry().lookup("ABC1234").to_dict()
    assert set(d) >= {"plate", "status", "make", "model", "color", "year", "registration_expires", "note", "simulated"}
