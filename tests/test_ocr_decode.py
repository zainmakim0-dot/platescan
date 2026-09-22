import numpy as np

from platescan.ocr import BatchOcr, decode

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


# --- BatchOcr: fakes a fast_plate_ocr LicensePlateRecognizer so the batching and
# batch-failure-fallback logic can be exercised without the real ONNX models. ---


class FakeConfig:
    def __init__(self, plate_regions=None):
        self.image_color_mode = "rgb"
        self.max_plate_slots = 10
        self.alphabet = ALPHA
        self.pad_char = "_"
        self.plate_regions = plate_regions


class FakeModel:
    """Stands in for the onnxruntime session: serves pre-baked plates in call order.

    `fail_message`, if set, is raised on the first call whose batch size is > 1 (simulating
    a model that rejects a batch it wasn't exported for, or some other batch-time error);
    with `fail_forever=True` every such call raises it instead of just the first."""

    def __init__(self, plates: np.ndarray, fail_message: str | None = None, fail_forever: bool = False):
        self.plates = plates
        self.fail_message = fail_message
        self.fail_forever = fail_forever
        self.calls: list[int] = []  # batch size requested on each call, in order
        self._next = 0

    def run(self, names, feeds):
        n = feeds["input"].shape[0]
        self.calls.append(n)
        if n > 1 and self.fail_message is not None:
            msg = self.fail_message
            if not self.fail_forever:
                self.fail_message = None
            raise RuntimeError(msg)
        i, j = self._next, self._next + n
        self._next = j
        return [self.plates[i:j]]


class FakeRecognizer:
    def __init__(self, model: FakeModel, plate_regions=None):
        self.model = model
        self.config = FakeConfig(plate_regions=plate_regions)
        self.plate_output_name = "plate"
        self.region_output_name = "region"
        self.has_region_head = False


def _patch_loader(monkeypatch):
    """`BatchOcr._run` calls fast_plate_ocr's own image-loading/resizing internals; swap
    them for the identity so these tests exercise BatchOcr's batching and error-handling
    logic, not the vendor's resize pipeline (that path is covered by the real-model
    integration tests)."""
    monkeypatch.setattr("fast_plate_ocr.inference.plate_recognizer._load_image_from_source",
                        lambda imgs, cfg: np.stack(imgs, axis=0))
    monkeypatch.setattr("fast_plate_ocr.core.process.preprocess_image", lambda x: x)


def _crops(n, h=4, w=10):
    return [np.zeros((h, w, 3), np.uint8) for _ in range(n)]


def test_batch_ocr_reads_multiple_crops_in_one_call(monkeypatch):
    _patch_loader(monkeypatch)
    plates = np.stack([onehot("ABC123"), onehot("XYZ789"), onehot("DEF456")])
    model = FakeModel(plates)
    out = BatchOcr(FakeRecognizer(model)).read(_crops(3))
    assert [o.text for o in out] == ["ABC123", "XYZ789", "DEF456"]
    assert model.calls == [3]  # one call, not three: proves the crops were truly batched


def test_batch_ocr_falls_back_per_crop_on_batch_failure(monkeypatch):
    _patch_loader(monkeypatch)
    plates = np.stack([onehot("ABC123"), onehot("XYZ789")])
    model = FakeModel(plates, fail_message="boom", fail_forever=True)
    out = BatchOcr(FakeRecognizer(model)).read(_crops(2))
    assert [o.text for o in out] == ["ABC123", "XYZ789"]
    assert model.calls == [2, 1, 1]  # the failed batch attempt, then two singles


def test_batch_ocr_disables_batching_after_dimension_error(monkeypatch):
    _patch_loader(monkeypatch)
    plates = np.stack([onehot(t) for t in ("ABC123", "XYZ789", "LMN000", "PQR111")])
    model = FakeModel(plates, fail_message="Got invalid dimensions for input: index 0 Got: 2 Expected: 1")
    ocr = BatchOcr(FakeRecognizer(model))

    out = ocr.read(_crops(2))
    assert [o.text for o in out] == ["ABC123", "XYZ789"]
    assert ocr._batch_ok is False

    out2 = ocr.read(_crops(2))
    assert [o.text for o in out2] == ["LMN000", "PQR111"]
    assert model.calls == [2, 1, 1, 1, 1]  # batch failed once; never tried again


def test_batch_ocr_keeps_batching_after_unrelated_error(monkeypatch):
    _patch_loader(monkeypatch)
    plates = np.stack([onehot(t) for t in ("ABC123", "XYZ789", "LMN000", "PQR111")])
    model = FakeModel(plates, fail_message="boom: transient provider glitch")
    ocr = BatchOcr(FakeRecognizer(model))

    out = ocr.read(_crops(2))
    assert [o.text for o in out] == ["ABC123", "XYZ789"]
    assert ocr._batch_ok is True

    out2 = ocr.read(_crops(2))
    assert [o.text for o in out2] == ["LMN000", "PQR111"]
    assert model.calls == [2, 1, 1, 2]  # first batch failed once; the next call retries and succeeds
