from platescan.engine import PlateRead, vote_text, merge_reads


def test_vote_fixes_one_bad_character_by_confidence():
    a = PlateRead("BEPL330", 0.6, (0, 0, 60, 20), (0.99, 0.99, 0.99, 0.60, 0.99, 0.99, 0.99))
    b = PlateRead("BEPC330", 0.5, (1, 0, 61, 20), (0.99, 0.99, 0.99, 0.95, 0.99, 0.99, 0.99))
    c = PlateRead("BEPC330", 0.5, (0, 1, 60, 21), (0.99, 0.99, 0.99, 0.90, 0.99, 0.99, 0.99))
    assert vote_text([a, b, c]).text == "BEPC330"


def test_vote_prefers_majority_length_then_votes():
    full1 = PlateRead("LLHW824", 0.9, (0, 0, 60, 20), (0.9,) * 7)
    full2 = PlateRead("LLHW824", 0.85, (0, 0, 60, 20), (0.85,) * 7)
    short = PlateRead("LLHW82", 0.93, (0, 0, 55, 20), (0.93,) * 6)
    assert vote_text([short, full1, full2]).text == "LLHW824"


def test_merge_groups_then_votes():
    reads = [
        PlateRead("RJPH958", 0.88, (10, 10, 70, 30), (0.9, 0.9, 0.5, 0.9, 0.9, 0.9, 0.9)),
        PlateRead("RJRH958", 0.80, (11, 10, 71, 30), (0.9, 0.9, 0.8, 0.9, 0.9, 0.9, 0.9)),
        PlateRead("RJRH958", 0.80, (10, 11, 70, 31), (0.9, 0.9, 0.8, 0.9, 0.9, 0.9, 0.9)),
        PlateRead("AXJL555", 0.99, (300, 10, 360, 30), (0.99,) * 7),
    ]
    out = merge_reads(reads)
    assert sorted(r.text for r in out) == ["AXJL555", "RJRH958"]
