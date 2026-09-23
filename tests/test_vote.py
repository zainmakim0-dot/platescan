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


# Tile-edge truncation (OpenALPR eu RK346AL): the 2x tiles cut the plate, and the partial reads
# are as confident and as numerous as the full read. Boxes and confidences are the real ones.
FULL_BOX = (230, 205, 347, 233)


def _truncated_plate_reads():
    return [
        PlateRead("RK346", 1.0, (229, 203, 319, 234), (1.0,) * 5),
        PlateRead("RK346", 1.0, (228, 205, 319, 233), (1.0,) * 5),
        PlateRead("RK346AL", 0.9996, FULL_BOX, (1.0,) * 6 + (0.9996,)),
        PlateRead("RK346AL", 0.9995, FULL_BOX, (1.0,) * 6 + (0.9995,)),
        PlateRead("K346AL", 0.87, (256, 203, 348, 235), (0.87,) + (1.0,) * 5),
        PlateRead("K346AL", 0.62, (257, 205, 348, 234), (0.62,) + (1.0,) * 5),
    ]


def test_partial_tile_reads_do_not_outvote_the_full_plate():
    out = vote_text(_truncated_plate_reads())
    assert out.text == "RK346AL"
    assert out.box == FULL_BOX  # the full read's box, not the most confident partial's


def test_merge_keeps_the_full_plate_when_tiles_truncate_it():
    out = merge_reads(_truncated_plate_reads())
    assert [r.text for r in out] == ["RK346AL"]


def test_merge_drops_a_partial_read_left_in_a_group_of_its_own():
    # OpenALPR eu VW4X4WP: the most confident read is the left part, so the right part ("4WP")
    # does not overlap the group's first box and forms its own group.
    reads = [
        PlateRead("VW4X4", 1.0, (841, 957, 1087, 1043), (1.0,) * 5),
        PlateRead("VW4X4WP", 0.9957, (847, 956, 1199, 1039), (0.9957,) * 7),
        PlateRead("VW4X4W", 0.9946, (841, 954, 1149, 1043), (0.9946,) * 6),
        PlateRead("VW4X4W", 0.99, (847, 960, 1147, 1040), (0.99,) * 6),
        PlateRead("4WP", 0.9937, (1024, 949, 1201, 1044), (0.9937,) * 3),
        PlateRead("4WP", 0.98, (1026, 954, 1200, 1040), (0.98,) * 3),
    ]
    assert [r.text for r in merge_reads(reads)] == ["VW4X4WP"]


def test_equal_votes_prefer_the_longer_text():
    a = PlateRead("ABC123", 0.95, (0, 0, 60, 20), (0.95,) * 6)
    b = PlateRead("ABC1234", 0.94, (100, 0, 160, 20), (0.94,) * 7)  # not inside a: no truncation
    assert vote_text([a, b]).text == "ABC1234"


def test_shorter_read_of_the_same_crop_is_not_a_truncation():
    # Same box width: the OCR dropped a character, the tile did not cut the plate, so the
    # ordinary majority-length vote still decides.
    reads = [PlateRead("ABC123", 0.95, (0, 0, 60, 20), (0.95,) * 6),
             PlateRead("ABC123", 0.9, (1, 0, 61, 20), (0.9,) * 6),
             PlateRead("ABC1234", 0.9, (0, 0, 60, 20), (0.9,) * 7)]
    assert vote_text(reads).text == "ABC123"


def test_a_weak_longer_read_does_not_suppress_a_confident_one():
    a = PlateRead("ABC123", 0.95, (0, 0, 50, 20), (0.95,) * 6)
    b = PlateRead("ABC1234", 0.5, (0, 0, 70, 20), (0.5,) * 7)
    assert vote_text([a, b]).text == "ABC123"


def test_a_leading_frame_character_does_not_make_the_majority_a_truncation():
    # OpenALPR us7 (5VCF203): two reads took the plate frame for a leading "1". The shorter
    # reads span nearly the same box, so they are not tile truncations and the majority wins.
    reads = [PlateRead("5VCF203", 0.9996, (339, 198, 634, 368), (0.9996,) * 7),
             PlateRead("5VCF203", 0.9994, (341, 197, 638, 368), (0.9994,) * 7),
             PlateRead("5VCF203", 0.999, (336, 198, 633, 369), (0.999,) * 7),
             PlateRead("15VCF203", 0.9728, (322, 198, 640, 376), (0.9728,) * 8),
             PlateRead("15VCF203", 0.8232, (329, 199, 649, 371), (0.8232,) * 8)]
    assert vote_text(reads).text == "5VCF203"
    assert [r.text for r in merge_reads(reads)] == ["5VCF203"]


def test_a_voted_text_is_not_lifted_to_a_disagreeing_best_reads_confidence():
    # OpenALPR wts-lg-000135 (CWM3083): the 6-character reads win the length vote, but the
    # most confident read disagrees, so the result must stay weak (it sends the robust ladder
    # on to the next stage) instead of borrowing the winning length's top confidence.
    reads = [PlateRead("CWM3083", 0.9976, (490, 414, 595, 495), (0.9976,) * 7),
             PlateRead("CWM3083", 0.9962, (482, 411, 598, 499), (0.9962,) * 7),
             PlateRead("CWM3083", 0.9865, (492, 415, 589, 491), (0.9865,) * 7),
             PlateRead("WH3083", 0.9795, (512, 412, 594, 497), (0.9795,) * 6),
             PlateRead("CWH308", 0.9731, (487, 412, 575, 498), (0.9731,) * 6),
             PlateRead("CWH308", 0.8585, (490, 416, 574, 494), (0.8585,) * 6),
             PlateRead("WH3083", 0.7574, (512, 415, 591, 494), (0.7574,) * 6),
             PlateRead("WH3083", 0.7055, (512, 414, 591, 494), (0.7055,) * 6)]
    out = vote_text(reads)
    assert out.confidence < 0.9
    # box and country come from the winning 6-character reads, never from the 7-character best
    assert out.box == (512, 412, 594, 497)


def test_box_and_country_come_from_the_winning_length_group():
    # Coordinator repro: the length vote ties and the longer text wins, so the result must not
    # carry the box or country of the most confident read, which has the other length.
    best = PlateRead("ABC123", 0.95, (0, 0, 60, 20), (0.95,) * 6, "Canada", 0.9)
    best2 = PlateRead("ABC123", 0.93, (1, 1, 61, 21), (0.93,) * 6, "Canada", 0.9)
    b1 = PlateRead("ABC1234", 0.94, (200, 0, 270, 20), (0.94,) * 7, "United States", 0.8)
    b2 = PlateRead("ABC123X", 0.90, (201, 1, 271, 21), (0.90,) * 7, "United States", 0.7)
    out = vote_text([best, best2, b1, b2])
    assert out.text == "ABC1234"
    assert out.box == (200, 0, 270, 20)  # b1: the most confident read of the winning length
    assert (out.country, out.country_conf) == ("United States", 0.8)
    assert out.confidence < best.confidence  # not lifted by a read of different text
