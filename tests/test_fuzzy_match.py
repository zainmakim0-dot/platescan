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


def test_a_sure_character_is_never_changed_because_another_one_was_unsure(reg):
    # A camera read from the demo lot: the last 5 was certain, the L was not. The plate on the
    # car is AXJL-555; snapping it to AXJL-595 on the list changed the one character that was sure.
    chars = [1.0, 0.9967, 0.7504, 0.9991, 1.0, 1.0, 0.9822]
    assert reg.match("AXJL555", chars) is None
    weak_l = [0.999, 0.999, 0.999, 0.6, 0.999, 0.999, 0.999]
    assert reg.match("AXJL555", weak_l) is None


def test_a_fairly_sure_lookalike_can_still_be_snapped(reg):
    # A camera read from the demo lot: the plate is RHNP-855 (on the list); the reader saw an M,
    # 97.5% sure. M and N look alike, so under 99% the list may still correct it...
    chars = [0.9947, 1.0, 0.9749, 0.8895, 0.9987, 1.0, 1.0]
    assert reg.match("RHMP855", chars).record.plate == "RHNP-855"
    # ...but not a lookalike it was sure of, and never a character that doesn't look alike.
    sure = [0.9947, 1.0, 0.995, 0.8895, 0.9987, 1.0, 1.0]
    assert reg.match("RHMP855", sure) is None


def test_two_wrong_characters_need_both_to_be_unsure(reg):
    # MOHR133 -> MXHR-133 is one substitution; AXJL-595 from AAJL555 is two (pos 1 and 5).
    one_weak = [0.999, 0.6, 0.999, 0.999, 0.999, 0.999, 0.999]
    assert reg.match("AAJL555", one_weak) is None
    both_weak = [0.999, 0.6, 0.999, 0.999, 0.999, 0.6, 0.999]
    assert reg.match("AAJL555", both_weak).record.plate == "AXJL-595"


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


# -- R2/R3/R4: confidence, home formats and ambiguity -----------------------------------

SURE6 = [0.999] * 6
SURE7 = [0.999] * 7


def test_confident_valid_short_read_is_never_lengthened(reg):
    # HFK268 is a valid Ontario LLL-DDD plate read with full confidence: it must not become
    # VHFK-268 (or HFEK-268) on the list; ADB432 must not become DVDB-432 (two edits).
    for read in ("HFK268", "ADB432", "ZPR066"):
        assert reg.match(read, SURE6) is None, read


def test_ambiguous_missing_character_is_not_guessed(reg):
    # HFK268 fits both HFEK-268 and VHFK-268 with one character added: never pick one, not
    # even through the clipped-read (tail/head) lookup.
    assert {"HFEK268", "VHFK268"} <= set(reg._neighbours("HFK268", 1))
    assert reg.match("HFK268") is None
    assert reg.match("HFK268", [0.5] * 6) is None


def test_clipped_read_with_an_equally_close_other_plate_is_not_guessed(reg):
    # BA089 is the tail of LLBA-089, but KBAW-089 is just as close (two edits).
    assert reg.match("BA089") is None


def test_missing_character_snaps_when_the_read_is_unsure_next_to_the_gap(reg):
    # LLHW82 is not a valid Ontario plate: snapped without further evidence.
    assert reg.match("LLHW82", SURE6).record.plate == "LLHW-824"
    # DSM012 is a valid LLL-DDD plate: only when a character beside the gap was unsure.
    assert reg.match("DSM012", SURE6) is None
    assert reg.match("DSM012", [0.999, 0.999, 0.7, 0.999, 0.999, 0.999]).record.plate == "DSMM-012"


def test_extra_character_snaps_only_with_evidence(reg):
    # RJRHH958 is 8 characters: no home format, so the extra H goes.
    assert reg.match("RJRHH958", [0.999] * 8).record.plate == "RJRH-958"


def test_shape_repair_follows_home_regions(reg):
    # A New York plate read with full confidence is not an Ontario plate with a misread letter.
    p = next(k for k in sorted(reg._by_key) if k[3] == "A" and k[4:].isdigit())
    ny = p[:3] + "4" + p[4:]
    assert reg.match(ny, SURE7) is None
    assert reg.match(ny, SURE7, regions=("CA-ON", "US-NY")) is None
    # an unsure 4 in a letter slot of an Ontario-only setup is repaired...
    unsure = SURE7[:3] + [0.9] + SURE7[4:]
    m = reg.match(ny, unsure)
    assert m.kind == "corrected" and clean(m.record.plate) == p
    # ...but where New York plates are home it is a valid plate: the shape changes nothing
    assert reg.match(ny, unsure, regions=("US-NY",)) is None or reg.match(ny, unsure, regions=("US-NY",)).kind == "near"


def test_repaired_character_is_not_damaged_when_sure_and_unlike(reg):
    # AXY0929: the 0 is sure (0.999); it may become O by shape (lookalike) only under 0.99,
    # and never E (not a lookalike).
    assert reg.match("AXY0929", SURE7) is None


def test_corrected_needs_the_repaired_character_to_be_unsure(reg):
    assert reg.match("8EPC330", [0.98] + [0.999] * 6).kind == "corrected"
    assert reg.match("8EPC330", [0.994] + [0.999] * 6) is None


def test_confident_unlisted_reads_are_rarely_snapped(reg):
    import random
    import string
    rnd = random.Random(7)
    for pat in ("LLLDDD", "LLLLDDD"):
        n = snapped = 0
        while n < 3000:
            p = "".join(rnd.choice(string.ascii_uppercase if c == "L" else string.digits) for c in pat)
            if reg.lookup_exact(p):
                continue
            n += 1
            snapped += reg.match(p, [0.999] * len(p)) is not None
        assert snapped == 0, (pat, snapped)


def test_near_snaps_only_to_the_unique_nearest_plate(reg):
    # The fuzz invariant: a near snap is to the one plate at the minimum edit distance.
    import random
    import string
    from platescan.registry import _edit_distance
    keys = list(reg._by_key)
    rnd = random.Random(1)
    al = string.ascii_uppercase + string.digits
    reads = []
    for _ in range(600):
        s = list(rnd.choice(keys))
        kind = rnd.choice(["sub1", "sub2", "del1", "ins1", "clip1", "clip2"])
        if kind == "sub1":
            s[rnd.randrange(len(s))] = rnd.choice(al)
        elif kind == "sub2":
            for i in rnd.sample(range(len(s)), 2):
                s[i] = rnd.choice(al)
        elif kind == "del1":
            del s[rnd.randrange(len(s))]
        elif kind == "ins1":
            s.insert(rnd.randrange(len(s) + 1), rnd.choice(al))
        elif kind == "clip1":
            s = s[1:] if rnd.random() < .5 else s[:-1]
        else:
            s = s[2:] if rnd.random() < .5 else s[:-2]
        r = "".join(s)
        reads.append(r)
        m = reg.match(r)
        if m is None or m.kind != "near":
            continue
        hit = clean(m.record.plate)
        near = reg._neighbours(r, 2)
        d = near[hit]
        assert [k for k, dk in near.items() if dk <= d] == [hit], (r, hit)
    # and the index finds every plate within two edits (brute force on a sample)
    for r in reads[:15]:
        brute = {k: _edit_distance(r, k) for k in keys}
        assert reg._neighbours(r, 2) == {k: v for k, v in brute.items() if v <= 2}, r


def clean(p):
    return p.replace("-", "")


def test_missing_repeated_character_counts_the_whole_run_as_its_neighbours(reg):
    # A low-res photo read DSMM-012 as DSM012: the second M was unsure (0.895), so the missing M
    # beside it may be put back, whichever of the two Ms the alignment calls missing.
    assert reg.match("DSM012", [0.455, 1.0, 0.982, 0.895, 0.973, 0.98]).record.plate == "DSMM-012"
    assert reg.match("DSM012", [0.999, 0.999, 0.999, 0.999, 0.98, 0.98]) is None
