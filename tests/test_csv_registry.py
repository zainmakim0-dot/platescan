from pathlib import Path

from platescan.registry import CsvRegistry, correct_plate

CSV = Path(__file__).parent.parent / "data" / "plates.csv"


def test_loads_csv_and_returns_special_code():
    reg = CsvRegistry(CSV)
    rec = reg.lookup("AABX-366")
    assert rec is not None
    assert rec.special_code == "V20SX"
    assert rec.record_id == "00001"
    assert rec.plate == "AABX-366"


def test_lookup_ignores_hyphen_and_case():
    reg = CsvRegistry(CSV)
    assert reg.lookup("aabx366") == reg.lookup("AABX-366")


def test_unknown_plate_is_none():
    assert CsvRegistry(CSV).lookup("QQQQ-000") is None


def test_ocr_confusions_are_corrected_by_position():
    # Letters block can't contain 0/1/8/5/2 ; digits block can't contain O/I/B/S/Z
    assert correct_plate("AABX3G6") == "AABX366"   # G -> 6 in digit slot
    assert correct_plate("AA8X366") == "AABX366"   # 8 -> B in letter slot
    assert correct_plate("AABXO66") == "AABX066"   # O -> 0 in digit slot
    assert correct_plate("ABC") == "ABC"           # wrong length: untouched


def test_lookup_applies_correction():
    reg = CsvRegistry(CSV)
    assert reg.lookup("AA8X3G6").special_code == "V20SX"


def test_lookup_many_is_fast():
    import time
    reg = CsvRegistry(CSV)
    plates = [r.plate for r in list(reg.records())[:5000]]
    t0 = time.perf_counter(); reg.lookup_many(plates); dt = time.perf_counter() - t0
    assert dt < 0.2


def test_lookup_exact_never_repairs_a_typed_plate(tmp_path):
    p = tmp_path / "plates.csv"
    p.write_text("id,plate,special_code\n7,RCKW-388,C7\n")
    reg = CsvRegistry(p)
    assert reg.lookup("RCKW38B").plate == "RCKW-388"      # a read: B in a digit slot is an 8
    assert reg.lookup_exact("RCKW38B") is None             # typed: a different plate
    assert reg.lookup_exact("rckw-388").record_id == "7" and reg.lookup_exact("") is None
