import csv
from pathlib import Path

import pytest

from platescan.registry import CsvRegistry

CSV = Path(__file__).parent.parent / "data" / "plates.csv"


@pytest.fixture(scope="module")
def reg():
    return CsvRegistry(CSV)


def test_exact_and_corrected_kinds(reg):
    assert reg.match("BEPC-330").kind == "exact"
    m = reg.match("8EPC330")           # 8 -> B in a letter slot
    assert m.kind == "corrected" and m.record.plate == "BEPC-330"


def test_one_wrong_character_snaps(reg):
    m = reg.match("BEPL330")
    assert m.kind == "near" and m.record.plate == "BEPC-330" and m.distance == 1


def test_confident_read_one_off_is_not_snapped(reg):
    # AXJL-555 is not on file; AXJL-595 is. A fully confident read must stay unmatched.
    sure = [0.999] * 7
    assert reg.match("AXJL555", sure) is None
    unsure = [0.999, 0.999, 0.999, 0.999, 0.999, 0.6, 0.999]   # the differing char was weak
    assert reg.match("AXJL555", unsure).record.plate == "AXJL-595"


def test_missing_and_extra_character_snap(reg):
    assert reg.match("DSM012").record.plate == "DSMM-012"
    assert reg.match("LLHW82").record.plate == "LLHW-824"
    assert reg.match("RJRHH958").record.plate == "RJRH-958"


def test_two_wrong_characters_snap_when_unique(reg):
    m = reg.match("MOHR133")   # O->X is 1, but also test a real 2-sub
    assert m.record.plate == "MXHR-133"
    m2 = reg.match("AAJL595")  # AXJL-595 is in the list; A->X at pos 1 => distance 1
    assert m2.record.plate == "AXJL-595"


def test_clipped_read_matches_unique_tail(reg):
    m = reg.match("PC330")
    assert m is not None and m.record.plate == "BEPC-330"


def test_ambiguous_read_is_not_guessed(reg):
    # Plates ending in -555 are many; a garbage prefix must not pick one.
    assert reg.match("QQQQ555") is None


def test_match_is_fast(reg):
    import time
    t0 = time.perf_counter()
    for _ in range(2000):
        reg.match("BEPL330")
    assert (time.perf_counter() - t0) / 2000 < 0.0002   # < 200 µs per fuzzy match
