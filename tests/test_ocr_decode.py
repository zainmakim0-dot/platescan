import numpy as np

from platescan.ocr import decode

ALPHA = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_"


def onehot(text, slots=10, sure=0.9, second=None):
    """Probability matrix whose argmax spells `text` then pads with '_'."""
    p = np.full((slots, len(ALPHA)), (1 - sure) / (len(ALPHA) - 1), np.float32)
    for i, ch in enumerate(text.ljust(slots, "_")):
        p[i, :] = (1 - sure) / (len(ALPHA) - 1)
        p[i, ALPHA.index(ch)] = sure
    if second:
        for i, (ch, pr) in second.items():
            p[i, ALPHA.index(ch)] = pr
            p[i, ALPHA.index(text[i])] = sure - pr
    return p


def test_decode_text_confidence_and_alts():
    probs = onehot("AXJL595", second={4: ("S", 0.3)})
    out = decode(probs, ALPHA, "_")
    assert out.text == "AXJL595"
    assert len(out.chars) == 7 and len(out.alts) == 7
    assert out.alts[4][0][0] == "5" and out.alts[4][1][0] == "S"
    assert abs(out.chars[4] - 0.6) < 1e-5
    assert out.country is None and out.country_conf == 0.0


def test_decode_drops_inner_pad_and_symbols():
    probs = onehot("AB_12")
    out = decode(probs, ALPHA, "_")
    assert out.text == "AB12"
    assert len(out.chars) == len(out.alts) == 4


def test_decode_region():
    probs = onehot("ABC123")
    labels = ["Canada", "United States", "Unknown"]
    out = decode(probs, ALPHA, "_", region_probs=np.array([0.1, 0.85, 0.05]), region_labels=labels)
    assert out.country == "United States" and abs(out.country_conf - 0.85) < 1e-6
    out = decode(probs, ALPHA, "_", region_probs=np.array([0.1, 0.1, 0.8]), region_labels=labels)
    assert out.country is None
