from platescan.formats import candidates, lookalike_class, region_choices, resolve


def test_ontario_display_and_region():
    r = resolve("AXJL595", (0.99,) * 7, ["CA-ON"])
    assert (r.key, r.display, r.region, r.corrected) == ("AXJL595", "AXJL-595", "CA-ON", False)


def test_lookalike_repair_in_letter_and_digit_slots():
    r = resolve("AXJ1S95", (0.99, 0.99, 0.99, 0.6, 0.5, 0.99, 0.99), ["CA-ON"])
    assert r.key == "AXJIS95" or r.key == "AXJI595"
    r = resolve("0XJL5B5", (0.7, 0.99, 0.99, 0.99, 0.99, 0.6, 0.99), ["CA-ON"])
    assert (r.key, r.corrected) == ("OXJL585", True)


def test_confident_char_is_not_forced_into_the_format():
    r = resolve("0XJL595", (0.999,) * 7, ["CA-ON"])
    assert r.region is None and r.key == "0XJL595" and not r.corrected


def test_unknown_shape_passes_through():
    r = resolve("AB12", (0.9,) * 4, ["CA-ON"])
    assert (r.key, r.display, r.region) == ("AB12", "AB12", None)


def test_multiple_regions_pick_the_one_that_fits():
    r = resolve("7ABC123", (0.99,) * 7, ["CA-ON", "US-CA"])
    assert (r.region, r.display) == ("US-CA", "7ABC123")
    r = resolve("ABC1234", (0.99,) * 7, ["CA-ON", "US-NY"])
    assert (r.region, r.display) == ("US-NY", "ABC-1234")


def test_czech_sample_plate():
    r = resolve("5AU5341", (0.99,) * 7, ["CZ"])
    assert r.display == "5AU 5341" and r.region == "CZ"


def test_candidates_from_model_alternatives():
    alts = [(("A", 0.99),), (("X", 0.99),), (("J", 0.99),), (("L", 0.99),),
            (("5", 0.55), ("S", 0.4)), (("9", 0.6), ("8", 0.35)), (("5", 0.99),)]
    cands = candidates("AXJL595", (0.99, 0.99, 0.99, 0.99, 0.55, 0.6, 0.99), alts, ["CA-ON"])
    keys = [c.key for c in cands]
    assert "AXJL585" in keys          # digit slot alternative kept
    assert "AXJLS95" not in keys      # 'S' in a digit slot is not an Ontario plate
    assert all(c.score <= 1 for c in cands) and cands == sorted(cands, key=lambda c: -c.score)
    assert "AXJL595" not in keys      # the primary reading is not its own candidate


def test_candidates_without_alts_use_lookalikes():
    # '1' in a digit slot is confusable with '7' (and with I/L, which the format rules out)
    cands = candidates("AXJL515", (0.99, 0.99, 0.99, 0.99, 0.99, 0.5, 0.99), (), ["CA-ON"])
    assert cands and cands[0].key == "AXJL575"


def test_lookalike_class_and_region_choices():
    assert set("O0DQ") <= set(lookalike_class("0"))
    assert lookalike_class("K") == "KX"
    codes = [r["code"] for r in region_choices()]
    assert "CA-ON" in codes and "US-CA" in codes
