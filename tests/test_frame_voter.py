from platescan.engine import FrameVoter, PlateRead


def r(text, conf, box=(10, 10, 80, 30)):
    return PlateRead(text, conf, box, tuple([conf] * len(text)))


def test_voter_holds_plate_through_a_corrupted_frame():
    v = FrameVoter()
    for t in (0.0, 0.1, 0.2):
        assert v.update([r("BEPC330", 0.95)], now=t)[0].text == "BEPC330"
    out = v.update([r("BEPL330", 0.9)], now=0.3)   # rain drop hides one char
    assert out[0].text == "BEPC330"


def test_voter_separates_two_plates():
    v = FrameVoter()
    out = v.update([r("AAAA111", 0.9, (0, 0, 50, 20)), r("BBBB222", 0.9, (200, 0, 250, 20))], now=0)
    assert {o.text for o in out} == {"AAAA111", "BBBB222"}


def test_voter_forgets_old_tracks():
    v = FrameVoter(max_age=1.0)
    v.update([r("AAAA111", 0.9)], now=0)
    out = v.update([r("CCCC333", 0.9)], now=5.0)
    assert out[0].text == "CCCC333"
