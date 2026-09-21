from platescan.normalize import clean_plate, confidence_score


def test_uppercases_and_strips_padding():
    assert clean_plate("5au5341__") == "5AU5341"


def test_removes_spaces_and_punctuation():
    assert clean_plate(" ab-12 cd ") == "AB12CD"


def test_empty_when_nothing_left():
    assert clean_plate("___") == ""


def test_confidence_is_min_of_characters():
    assert confidence_score([0.99, 0.5, 0.9]) == 0.5


def test_confidence_of_empty_is_zero():
    assert confidence_score([]) == 0.0


def test_confidence_scalar_passthrough():
    assert confidence_score(0.87) == 0.87
