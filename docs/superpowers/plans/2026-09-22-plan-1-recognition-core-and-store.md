# Plan 1: Recognition core and store

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One recognition pipeline and one SQLite store that every entry point uses. The
pipeline covers the full OCR probability matrix, the plate's country, alternative
readings, per-region plate formats, and vehicle type and colour.

**Architecture:** `engine.py` keeps detection and the robust ladder, but decodes the OCR
itself (batched, with full per-slot probabilities). `formats.py` owns plate shapes and
lookalike repair. `attrs.py` finds the vehicle and names its colour. `store.py` is a
thread-safe SQLite + media store. `pipeline.py` glues these into `Recognizer`, which
returns `PlateResult`s and can persist them as events. Plans 2 to 4 build cameras,
alerts, the API, the UI, and the CLI on top.

**Tech stack:** Python 3.12 (uv), fast-alpr 0.4 / fast-plate-ocr 1.1 / open-image-models
0.6 (ONNX Runtime), OpenCV, NumPy, sqlite3 (stdlib), pytest.

**Spec:** `docs/superpowers/specs/2026-09-22-platescan-overhaul-design.md`

## Global constraints

- Everything runs locally. The only network use is the one-time model download (and the
  optional vehicle lookup providers, which already exist).
- Models must be MIT or Apache-2.0. Never add Ultralytics or other AGPL code.
- Run tests with `uv run pytest -q` from `~/platescan`. The suite must stay green after
  every task.
- Style: match the existing code. That means `from __future__ import annotations`,
  dataclasses, short docstrings that explain *why*, no type-checker-only noise, and
  4-space indents.
- Do not commit `data/platescan.db*`, `data/media/`, `data/bench/`, or `data/tls/`. They
  are already git-ignored.
- Commit after each task with a message in the repo's style (a short imperative subject).
  End every commit message with the line
  `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`.
- No personal-information lookups. Vehicle attributes are fine; owner or driver identity
  is out of scope.

---

### Task 1: Engine decodes the OCR itself: batched, with probabilities, country, and alternatives

**Files:**
- Create: `platescan/ocr.py`
- Modify: `platescan/engine.py` (the `PlateRead` fields, `vote_text`, `PlateReader.load`,
  and `_read_once`)
- Test: `tests/test_ocr_decode.py`, plus the existing `tests/test_engine_integration.py`
  (extended)

**Interfaces:**
- Produces:
  - `PlateRead(text, confidence, box, chars=(), country=None, country_conf=0.0, alts=())`.
    `alts` is a tuple with one entry per character of `text`. Each entry is a tuple of up
    to 3 `(char, prob)` pairs, most likely first.
  - `PlateRead.to_dict()` adds `country`, `country_conf`, and `alts` as a list of lists of
    `[char, prob]`.
  - `ocr.decode(probs, alphabet, pad_char, region_probs=None, region_labels=None) -> OcrOut`,
    where `OcrOut(text, chars, alts, country, country_conf)`.
  - `ocr.BatchOcr(recognizer).read(crops_bgr: list[np.ndarray]) -> list[OcrOut]`.
  - `PlateReader(min_confidence=0.0, detector=DETECTOR, ocr=OCR, providers="auto", threads=0)`.
    `providers` is one of `auto|cpu|coreml`, and `threads=0` means the ONNX default.
    (`detector`, `ocr`, `providers`, and `threads` already exist in the working tree from
    the benchmarking spike. Keep them.)

- [ ] **Step 1: Write the failing decode tests** in `tests/test_ocr_decode.py`:

```python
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
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_ocr_decode.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'platescan.ocr'`

- [ ] **Step 3: Implement `platescan/ocr.py`**

```python
"""Batched plate OCR with the full probability matrix.

fast-alpr reads one crop at a time and keeps only the top character per slot. Decoding the
model output here instead gives three things: every plate in a photo is read in one batch,
each character keeps its runners-up (for alternative readings and fuzzy matching), and the
v2 models' country head comes along for free.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class OcrOut:
    text: str
    chars: tuple[float, ...]
    alts: tuple[tuple[tuple[str, float], ...], ...]
    country: str | None
    country_conf: float


def decode(probs: np.ndarray, alphabet: str, pad_char: str | None,
           region_probs: np.ndarray | None = None, region_labels=None, top: int = 3) -> OcrOut:
    """One plate: `probs` is (slots, len(alphabet)) softmax output."""
    probs = np.asarray(probs, dtype=np.float32).reshape(-1, len(alphabet))
    order = np.argsort(-probs, axis=1)[:, :top]
    text, chars, alts = [], [], []
    for slot in range(probs.shape[0]):
        ch = alphabet[order[slot, 0]]
        if not ch.isalnum():
            continue  # padding (anywhere) or a symbol the plate alphabet does not use
        text.append(ch)
        chars.append(round(float(probs[slot, order[slot, 0]]), 4))
        alts.append(tuple((alphabet[j], round(float(probs[slot, j]), 4))
                          for j in order[slot] if alphabet[j].isalnum()))
    country, country_conf = None, 0.0
    if region_probs is not None and region_labels:
        rp = np.asarray(region_probs, dtype=np.float32).reshape(-1)
        k = int(np.argmax(rp))
        if region_labels[k] != "Unknown":
            country, country_conf = region_labels[k], round(float(rp[k]), 4)
    return OcrOut("".join(text), tuple(chars), tuple(alts), country, country_conf)


class BatchOcr:
    """Wraps a fast_plate_ocr LicensePlateRecognizer; reads many crops in one call."""

    def __init__(self, recognizer) -> None:
        self.r = recognizer
        self.cfg = recognizer.config
        self._batch_ok = True

    def _prep(self, crop: np.ndarray) -> np.ndarray:
        if self.cfg.image_color_mode == "grayscale":
            return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if self.cfg.image_color_mode == "rgb":
            return cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        return crop

    def read(self, crops: list[np.ndarray]) -> list[OcrOut]:
        if not crops:
            return []
        imgs = [self._prep(c) for c in crops]
        if self._batch_ok and len(imgs) > 1:
            try:
                return self._run(imgs)
            except Exception:
                self._batch_ok = False  # model exported with a fixed batch of 1
        out: list[OcrOut] = []
        for im in imgs:
            out += self._run([im])
        return out

    def _run(self, imgs: list[np.ndarray]) -> list[OcrOut]:
        from fast_plate_ocr.core.process import preprocess_image
        from fast_plate_ocr.inference.plate_recognizer import _load_image_from_source

        x = preprocess_image(_load_image_from_source(imgs, self.cfg))
        names = [self.r.plate_output_name]
        if self.r.has_region_head:
            names.append(self.r.region_output_name)
        raw = dict(zip(names, self.r.model.run(names, {"input": x})))
        plates = raw[self.r.plate_output_name].reshape(len(imgs), self.cfg.max_plate_slots, len(self.cfg.alphabet))
        regions = raw.get(self.r.region_output_name) if self.r.has_region_head else None
        labels = self.cfg.plate_regions if self.r.has_region_head else None
        return [decode(plates[i], self.cfg.alphabet, self.cfg.pad_char,
                       None if regions is None else regions[i], labels)
                for i in range(len(imgs))]
```

- [ ] **Step 4: Run the decode tests and confirm they pass**

Run: `uv run pytest tests/test_ocr_decode.py -q`
Expected: 3 passed

- [ ] **Step 5: Update `PlateRead`, `vote_text`, and `_read_once` in `platescan/engine.py`**

Replace the `PlateRead` dataclass with:

```python
@dataclass(frozen=True)
class PlateRead:
    text: str
    confidence: float  # 0..1, weakest character
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in source-image pixels
    chars: tuple[float, ...] = ()  # per-character confidence, same length as text (may be empty)
    country: str | None = None  # the OCR's country guess (v2 models), e.g. "Canada"
    country_conf: float = 0.0
    alts: tuple = ()  # per character: ((char, prob), ...) most likely first; may be empty

    def to_dict(self) -> dict:
        d = asdict(self)
        d["box"] = list(self.box)
        d["chars"] = list(self.chars)
        d["alts"] = [[list(p) for p in slot] for slot in self.alts]
        return d
```

Add a helper under `PlateRead` that rebuilds a read with a new box, and use it wherever the
file currently writes `PlateRead(c.text, c.confidence, box, c.chars)` (the crop-zoom loop,
`_deblur_pass`, `_read_tiles`, and `FrameVoter.update`). This stops the country and alts
from being dropped:

```python
def _moved(r: PlateRead, box) -> PlateRead:
    from dataclasses import replace
    return replace(r, box=tuple(int(v) for v in box))
```

In `vote_text`, the country and alts must survive the vote. Replace the final `return`
with:

```python
    alts = best.alts if len(best.alts) == L and best.text == voted else ()
    return PlateRead(voted, conf, best.box, tuple(round(c, 4) for c in confs),
                     best.country, best.country_conf, alts)
```

Also make the `FrameVoter.update` output keep the voted read's extras:
`out.append(replace(voted, box=r.box))` (import `replace` from dataclasses).

In `PlateReader.load`, after creating `self._alpr`, add:

```python
            from .ocr import BatchOcr
            self._ocr = BatchOcr(self._alpr.ocr.ocr_model)
```

(Set `self._ocr = None` in `__init__`.) Then replace `_read_once` with:

```python
    def _read_once(self, image: np.ndarray) -> list[PlateRead]:
        h, w = image.shape[:2]
        crops, boxes = [], []
        for d in self._alpr.detector.predict(image):
            b = d.bounding_box
            x1, y1, x2, y2 = max(0, int(b.x1)), max(0, int(b.y1)), min(w, int(b.x2)), min(h, int(b.y2))
            if x2 - x1 < 4 or y2 - y1 < 3:
                continue
            crops.append(image[y1:y2, x1:x2])
            boxes.append((x1, y1, x2, y2))
        reads: list[PlateRead] = []
        for box, o in zip(boxes, self._ocr.read(crops)):
            conf = round(confidence_score(list(o.chars)), 4) if o.chars else 0.0
            if not o.text or conf < self.min_confidence:
                continue
            reads.append(PlateRead(o.text, conf, box, o.chars, o.country, o.country_conf, o.alts))
        return reads
```

- [ ] **Step 6: Extend the integration test** so it proves the real model gives alts
  (and a country when the OCR model has a region head). Append to
  `tests/test_engine_integration.py`:

```python
def test_real_model_returns_alternatives():
    import cv2
    from platescan.engine import PlateReader
    reader = PlateReader()
    reads = reader.read(cv2.imread("samples/car1.png"))
    assert reads, "no plate read"
    r = reads[0]
    assert len(r.alts) == len(r.text) and all(slot for slot in r.alts)
    assert r.alts[0][0][0] == r.text[0]
    if reader._ocr.r.has_region_head:
        assert r.country is not None
```

- [ ] **Step 7: Run the whole suite**

Run: `uv run pytest -q`
Expected: all pass. The existing `vote_text`, `FrameVoter`, and tiled tests construct
`PlateRead` positionally with four fields, which still works because the new fields have
defaults.

- [ ] **Step 8: Commit**

```bash
git add platescan/ocr.py platescan/engine.py tests/test_ocr_decode.py tests/test_engine_integration.py scripts/bench_models.py scripts/bench_real.py .gitignore
git commit -m "Decode OCR in batches with per-slot probabilities, country, and alternatives; model/provider/thread options; model benchmarks"
```

---

### Task 2: Plate formats, lookalike repair, display, and candidates

**Files:**
- Create: `platescan/formats.py`
- Modify: `platescan/registry.py` (import `TO_LETTER` and `TO_DIGIT` from `formats`,
  and delete the local copies)
- Test: `tests/test_formats.py`

**Interfaces:**
- Produces:
  - `formats.REGIONS: dict[str, Region]` where `Region(code, name, country, formats: tuple[PlateFormat, ...])`.
  - `formats.PlateFormat(pattern, display)` with `.fits(key) -> bool` and `.render(key) -> str`.
  - `formats.resolve(text, chars=(), regions=("CA-ON",)) -> Resolved`, where
    `Resolved(key, display, region, region_name, corrected)`.
  - `formats.candidates(text, chars=(), alts=(), regions=("CA-ON",), k=5) -> list[Candidate]`,
    where `Candidate(key, display, score)`.
  - `formats.LOOKALIKES: dict[str, str]`, `formats.TO_LETTER`, `formats.TO_DIGIT`.
  - `formats.lookalike_class(ch) -> str`: the characters confusable with `ch`, including
    `ch` itself.
  - `formats.region_choices() -> list[dict]`: `[{"code", "name", "country", "example"}]`
    for the Settings UI.

- [ ] **Step 1: Write the failing tests** in `tests/test_formats.py`:

```python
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
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_formats.py -q`
Expected: FAIL (`No module named 'platescan.formats'`)

- [ ] **Step 3: Implement `platescan/formats.py`**

```python
"""Plate shapes per region: validate, repair lookalike characters, format for display, and
rank alternative readings.

A pattern uses L for a letter, D for a digit, and A for either. Only the user's home regions
are used for repair, because a shape that is valid in one place is a misread in another.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

from .normalize import clean_plate

# What the OCR tends to output in the wrong slot -> what it should be there.
TO_LETTER = {"0": "O", "1": "I", "8": "B", "5": "S", "2": "Z", "6": "G", "4": "A", "7": "T"}
TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "B": "8", "S": "5", "Z": "2",
            "G": "6", "A": "4", "T": "7"}
# Visually confusable characters (both directions), used for candidates and fuzzy search.
LOOKALIKES = {
    "0": "OQD", "O": "0QD", "Q": "O0", "D": "0O", "1": "IL7", "I": "1L", "L": "1I", "7": "1T",
    "T": "7", "8": "B", "B": "8", "5": "S", "S": "5", "2": "Z", "Z": "2", "6": "G", "G": "6C",
    "C": "G", "4": "A", "A": "4", "M": "NH", "N": "MH", "H": "NM", "V": "YU", "U": "VW",
    "W": "VU", "Y": "V", "K": "X", "X": "K", "E": "F", "F": "E", "P": "R", "R": "P",
}


def lookalike_class(ch: str) -> str:
    return ch + "".join(c for c in LOOKALIKES.get(ch, "") if c != ch)


def _slot_ok(p: str, c: str) -> bool:
    return (p == "A" and c.isalnum()) or (p == "L" and c.isalpha()) or (p == "D" and c.isdigit())


@dataclass(frozen=True)
class PlateFormat:
    pattern: str   # "LLLLDDD"
    display: str   # "LLLL-DDD": each L/D/A is replaced by the next character of the key

    def fits(self, key: str) -> bool:
        return len(key) == len(self.pattern) and all(_slot_ok(p, c) for p, c in zip(self.pattern, key))

    def render(self, key: str) -> str:
        it = iter(key)
        return "".join(next(it) if ch in "LDA" else ch for ch in self.display)


@dataclass(frozen=True)
class Region:
    code: str
    name: str
    country: str          # as the OCR's country head names it
    formats: tuple[PlateFormat, ...]


def _r(code, name, country, *fmts) -> Region:
    return Region(code, name, country, tuple(PlateFormat(p, d) for p, d in fmts))


REGIONS: dict[str, Region] = {r.code: r for r in [
    _r("CA-ON", "Ontario", "Canada", ("LLLLDDD", "LLLL-DDD"), ("LLLDDD", "LLL-DDD")),
    _r("US-CA", "California", "United States", ("DLLLDDD", "DLLLDDD")),
    _r("US-NY", "New York", "United States", ("LLLDDDD", "LLL-DDDD")),
    _r("US-TX", "Texas", "United States", ("LLLDDDD", "LLL-DDDD")),
    _r("US-PA", "Pennsylvania", "United States", ("LLLDDDD", "LLL-DDDD")),
    _r("US-OH", "Ohio", "United States", ("LLLDDDD", "LLL DDDD")),
    _r("US-MI", "Michigan", "United States", ("LLLDDDD", "LLL DDDD")),
    _r("US-GA", "Georgia", "United States", ("LLLDDDD", "LLL DDDD")),
    _r("US-WA", "Washington", "United States", ("LLLDDDD", "LLL DDDD")),
    _r("US-IL", "Illinois", "United States", ("LLDDDDD", "LL DDDDD")),
    _r("US-NJ", "New Jersey", "United States", ("LDDLLL", "LDD-LLL")),
    _r("GB", "United Kingdom", "United Kingdom", ("LLDDLLL", "LLDD LLL")),
    _r("FR", "France", "France", ("LLDDDLL", "LL-DDD-LL")),
    _r("CZ", "Czech Republic", "Czech Republic", ("DLADDDD", "DLA DDDD")),
]}

EXAMPLES = {"L": "A", "D": "1", "A": "B"}


def region_choices() -> list[dict]:
    out = []
    for r in REGIONS.values():
        f = r.formats[0]
        example = f.render("".join(EXAMPLES[p] for p in f.pattern))
        out.append({"code": r.code, "name": r.name, "country": r.country, "example": example})
    return out


def _formats(regions) -> list[tuple[Region, PlateFormat]]:
    return [(REGIONS[c], f) for c in regions or () if c in REGIONS for f in REGIONS[c].formats]


# A character the OCR is this sure of is not a lookalike slip; the plate is some other shape.
CERTAIN = 0.995


def _conform(key: str, pattern: str, chars) -> tuple[str | None, float]:
    out, cost = [], 0.0
    for i, (p, c) in enumerate(zip(pattern, key)):
        if _slot_ok(p, c):
            out.append(c)
            continue
        fix = (TO_LETTER if p == "L" else TO_DIGIT).get(c) if p in "LD" else None
        conf = chars[i] if i < len(chars) else 0.5
        if fix is None or conf >= CERTAIN:
            return None, 0.0
        out.append(fix)
        cost += conf
    return "".join(out), cost


@dataclass(frozen=True)
class Resolved:
    key: str
    display: str
    region: str | None
    region_name: str | None
    corrected: bool


def resolve(text: str, chars=(), regions=("CA-ON",)) -> Resolved:
    key = clean_plate(text)
    best = None
    for region, fmt in _formats(regions):
        if len(fmt.pattern) != len(key):
            continue
        fixed, cost = _conform(key, fmt.pattern, chars)
        if fixed is not None and (best is None or cost < best[0]):
            best = (cost, fixed, region, fmt)
    if best is None:
        return Resolved(key, key, None, None, False)
    _, fixed, region, fmt = best
    return Resolved(fixed, fmt.render(fixed), region.code, region.name, fixed != key)


@dataclass(frozen=True)
class Candidate:
    key: str
    display: str
    score: float  # joint probability of this reading, assuming independent characters


def _options(text: str, chars, alts) -> list[list[tuple[str, float]]]:
    if alts and len(alts) == len(text):
        return [[(c, float(p)) for c, p in slot if p >= 0.02] or [(text[i], 1.0)]
                for i, slot in enumerate(alts)]
    opts = []
    for i, ch in enumerate(text):
        conf = float(chars[i]) if i < len(chars) else 0.9
        looks = LOOKALIKES.get(ch, "")
        slot = [(ch, conf)]
        if looks and conf < 0.97:
            slot += [(c, (1 - conf) / len(looks)) for c in looks]
        opts.append(slot)
    return opts


def candidates(text: str, chars=(), alts=(), regions=("CA-ON",), k: int = 5,
               min_score: float = 0.01) -> list[Candidate]:
    """Most likely alternative readings, best first, excluding the primary reading.

    Beam search over the per-character options; a reading that does not fit any home
    format of its length (when one exists) is dropped rather than suggested."""
    key = clean_plate(text)
    if not key:
        return []
    opts = _options(key, chars, alts)
    beams: list[tuple[float, str]] = [(0.0, "")]
    for slot in opts:
        nxt = [(lp + math.log(max(p, 1e-9)), s + c) for lp, s in beams for c, p in slot]
        beams = heapq.nlargest(64, nxt)
    fmts = _formats(regions)
    primary = resolve(key, chars, regions).key
    seen, out = {primary}, []
    for lp, s in sorted(beams, reverse=True):
        same_len = [(r, f) for r, f in fmts if len(f.pattern) == len(s)]
        fit = next(((r, f) for r, f in same_len if f.fits(s)), None)
        if same_len and fit is None:
            continue
        if s in seen:
            continue
        seen.add(s)
        score = math.exp(lp)
        if score < min_score:
            break
        out.append(Candidate(s, fit[1].render(s) if fit else s, round(score, 4)))
        if len(out) >= k:
            break
    return out
```

- [ ] **Step 4: Point `registry.py` at the shared tables.** Delete its `TO_LETTER` and
  `TO_DIGIT` dicts and add `from .formats import TO_DIGIT, TO_LETTER` next to the
  existing `from .normalize import clean_plate`. Keep `correct_plate`, since the CSV
  list's own 4+3 shape still uses it.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest -q`
Expected: all pass, including the 9 new format tests. If
`test_lookalike_repair_in_letter_and_digit_slots` fails on its first assertion, check that
`_conform` maps `1` to `I` in slot 3 and `S` stays in slot 4. `S` is a letter in a digit
slot (slot index 4 of `LLLLDDD`), so it must become `5`. The expected key is `AXJI595`,
and the test accepts either spelling only to stay robust to tie order.

- [ ] **Step 6: Commit**

```bash
git add platescan/formats.py platescan/registry.py tests/test_formats.py
git commit -m "Plate formats per region: lookalike repair, display formatting, ranked alternative readings"
```

---

### Task 3: Vehicle attributes (type from a local detector, colour estimate)

**Files:**
- Create: `platescan/attrs.py`
- Test: `tests/test_attrs.py`

**Interfaces:**
- Produces:
  - `Vehicle(kind: str | None, score: float, box: tuple | None, color: str | None, rgb: tuple | None)`,
    with `.to_dict()`.
  - `VehicleDetector(model="rf-detr-nano-384-coco", threads=2, min_score=0.4)` with
    `.load()` and `.detect(image) -> list[tuple[str, float, tuple]]` (kind, score, box).
  - `name_color(lab_center: tuple[float, float, float]) -> str` (OpenCV 8-bit LAB).
  - `estimate_color(image, plate_box, vehicle_box=None) -> tuple[str, tuple[int, int, int]] | None`
    returns the colour name and an RGB swatch.
  - `describe(image, plate_box, detections) -> Vehicle | None`: picks the smallest
    detected vehicle whose box contains the plate centre, then estimates the colour.

- [ ] **Step 1: Write the failing tests** in `tests/test_attrs.py`:

```python
import cv2
import numpy as np
import pytest

from platescan.attrs import describe, estimate_color, name_color

COLORS_BGR = {"red": (40, 40, 200), "blue": (190, 90, 30), "white": (245, 245, 245),
              "black": (22, 22, 22), "green": (60, 150, 50), "yellow": (40, 210, 230)}


def fake_car(bgr):
    """A 400x300 'car': body colour, a dark windscreen, a white plate, grey road."""
    img = np.full((300, 400, 3), 110, np.uint8)
    cv2.rectangle(img, (40, 40), (360, 260), bgr, -1)
    cv2.rectangle(img, (80, 50), (320, 110), (35, 35, 35), -1)
    cv2.rectangle(img, (160, 200), (240, 230), (250, 250, 250), -1)
    return img


@pytest.mark.parametrize("name", list(COLORS_BGR))
def test_estimate_color_with_vehicle_box(name):
    got = estimate_color(fake_car(COLORS_BGR[name]), (160, 200, 240, 230), (40, 40, 360, 260))
    assert got is not None and got[0] == name


@pytest.mark.parametrize("name", ["red", "blue", "white", "black"])
def test_estimate_color_without_vehicle_box(name):
    got = estimate_color(fake_car(COLORS_BGR[name]), (160, 200, 240, 230), None)
    assert got is not None and got[0] == name


def test_name_color_greys():
    assert name_color((250, 128, 128)) == "white"
    assert name_color((180, 128, 128)) == "silver"
    assert name_color((110, 128, 128)) == "gray"
    assert name_color((30, 128, 128)) == "black"


def test_describe_picks_vehicle_containing_plate():
    img = fake_car(COLORS_BGR["red"])
    dets = [("truck", 0.8, (0, 0, 60, 60)), ("car", 0.9, (40, 40, 360, 260))]
    v = describe(img, (160, 200, 240, 230), dets)
    assert v.kind == "car" and v.box == (40, 40, 360, 260) and v.color == "red"
    v = describe(img, (160, 200, 240, 230), [])
    assert v.kind is None and v.color == "red"
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_attrs.py -q`
Expected: FAIL (`No module named 'platescan.attrs'`)

- [ ] **Step 3: Implement `platescan/attrs.py`**

```python
"""Vehicle type and colour, locally.

Type comes from a small COCO detector (RF-DETR nano, Apache-2.0) run once per photo or once
per confirmed camera track. Colour is estimated from the body panel next to the plate: the
bumper band beside it and the bonnet/boot band above it, with glass, shadow and plate
masked out, clustered in LAB and named. It is shown as an estimate.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass

import cv2
import numpy as np

KINDS = {"car": "car", "truck": "truck", "bus": "bus", "motorcycle": "motorcycle", "bicycle": "bicycle"}


@dataclass(frozen=True)
class Vehicle:
    kind: str | None
    score: float
    box: tuple[int, int, int, int] | None
    color: str | None
    rgb: tuple[int, int, int] | None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["box"] = list(self.box) if self.box else None
        d["rgb"] = list(self.rgb) if self.rgb else None
        return d


class VehicleDetector:
    MODEL = "rf-detr-nano-384-coco"

    def __init__(self, model: str = MODEL, threads: int = 2, min_score: float = 0.4) -> None:
        self.model, self.threads, self.min_score = model, threads, min_score
        self._det = None
        self._lock = threading.Lock()

    def load(self) -> None:
        if self._det is None:
            import onnxruntime as ort
            from open_image_models import create_detector
            opts = ort.SessionOptions()
            if self.threads:
                opts.intra_op_num_threads = self.threads
            self._det = create_detector(self.model, conf_thresh=self.min_score,
                                        providers=["CPUExecutionProvider"], sess_options=opts)

    def detect(self, image: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        self.load()
        with self._lock:
            results = self._det.predict(image)
        out = []
        for r in results:
            kind = KINDS.get(str(r.label).lower())
            if kind:
                b = r.bounding_box
                out.append((kind, round(float(r.confidence), 3), (int(b.x1), int(b.y1), int(b.x2), int(b.y2))))
        return out


def name_color(lab) -> str:
    """Name an OpenCV 8-bit LAB colour (L 0..255, a/b centred on 128)."""
    L, a, b = (float(v) for v in lab)
    da, db = a - 128.0, b - 128.0
    chroma = (da * da + db * db) ** 0.5
    if chroma < 12:
        if L > 215:
            return "white"
        if L > 150:
            return "silver"
        if L > 70:
            return "gray"
        return "black"
    # Hue bins measured on OpenCV LAB of reference paints: red ~34, orange ~64, brown ~54 (dark),
    # yellow ~97, beige ~90 (low chroma), green ~141, blue ~290, purple ~321.
    hue = (np.degrees(np.arctan2(db, da)) + 360.0) % 360.0
    if L < 35 and chroma < 25:
        return "black"
    if hue < 50 or hue >= 345:
        return "brown" if (L < 90 and chroma < 40) else "red"
    if hue < 80:
        if L < 120:
            return "brown"
        return "beige" if chroma < 30 else "orange"
    if hue < 115:
        if chroma < 30:
            return "beige"
        return "brown" if L < 120 else "yellow"
    if hue < 200:
        return "green"
    if hue < 305:
        return "blue"
    return "purple"


def _clip(box, w, h):
    x1, y1, x2, y2 = box
    return max(0, int(x1)), max(0, int(y1)), min(w, int(x2)), min(h, int(y2))


def _panels(plate_box, vehicle_box, w, h) -> list[tuple[int, int, int, int]]:
    px1, py1, px2, py2 = plate_box
    pw, ph = max(1, px2 - px1), max(1, py2 - py1)
    if vehicle_box:
        vx1, vy1, vx2, vy2 = vehicle_box
        vw, vh = vx2 - vx1, vy2 - vy1
        panels = [
            (vx1 + 0.12 * vw, vy1 + 0.42 * vh, vx2 - 0.12 * vw, py1 - 0.3 * ph),        # bonnet / boot lid
            (max(vx1 + 0.05 * vw, px1 - 1.5 * pw), py1, px1 - 0.15 * pw, py2),           # bumper, left of plate
            (px2 + 0.15 * pw, py1, min(vx2 - 0.05 * vw, px2 + 1.5 * pw), py2),           # bumper, right of plate
        ]
    else:
        panels = [
            (px1 - 1.0 * pw, py1 - 3.2 * ph, px2 + 1.0 * pw, py1 - 1.0 * ph),
            (px1 - 1.4 * pw, py1, px1 - 0.15 * pw, py2),
            (px2 + 0.15 * pw, py1, px2 + 1.4 * pw, py2),
        ]
    out = []
    for p in panels:
        x1, y1, x2, y2 = _clip(p, w, h)
        if x2 - x1 >= 4 and y2 - y1 >= 3:
            out.append((x1, y1, x2, y2))
    return out


def estimate_color(image: np.ndarray, plate_box, vehicle_box=None):
    h, w = image.shape[:2]
    pix = [image[y1:y2, x1:x2].reshape(-1, 3) for x1, y1, x2, y2 in _panels(plate_box, vehicle_box, w, h)]
    if not pix:
        return None
    px = np.concatenate(pix).astype(np.uint8)
    if len(px) < 30:
        return None
    if len(px) > 6000:
        px = px[np.random.default_rng(0).choice(len(px), 6000, replace=False)]
    lab = cv2.cvtColor(px.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    k = min(4, len(np.unique(lab, axis=0)))
    if k == 1:  # a flat panel: nothing to cluster
        c = lab[0]
        bgr = cv2.cvtColor(np.uint8([[c]]), cv2.COLOR_LAB2BGR)[0, 0]
        return name_color(c), (int(bgr[2]), int(bgr[1]), int(bgr[0]))
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(lab, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.ravel(), minlength=k) / len(labels)
    chroma = np.hypot(centers[:, 1] - 128, centers[:, 2] - 128)
    colored = [i for i in range(k) if chroma[i] >= 18 and counts[i] >= 0.2]
    i = max(colored, key=lambda j: counts[j]) if colored else int(np.argmax(counts))
    c = centers[i]
    bgr = cv2.cvtColor(np.uint8([[c]]), cv2.COLOR_LAB2BGR)[0, 0]
    return name_color(c), (int(bgr[2]), int(bgr[1]), int(bgr[0]))


def describe(image: np.ndarray, plate_box, detections) -> Vehicle | None:
    px = (plate_box[0] + plate_box[2]) / 2
    py = (plate_box[1] + plate_box[3]) / 2
    inside = [d for d in detections if d[2][0] <= px <= d[2][2] and d[2][1] <= py <= d[2][3]]
    best = min(inside, key=lambda d: (d[2][2] - d[2][0]) * (d[2][3] - d[2][1])) if inside else None
    color = estimate_color(image, plate_box, best[2] if best else None)
    if best is None and color is None:
        return None
    return Vehicle(best[0] if best else None, best[1] if best else 0.0, best[2] if best else None,
                   color[0] if color else None, color[1] if color else None)
```

- [ ] **Step 4: Run the tests.** If a synthetic colour case fails, adjust *only* the
  `name_color` thresholds (not the tests). Every test colour is well inside its class.

Run: `uv run pytest tests/test_attrs.py -q`
Expected: 12 passed

- [ ] **Step 5: Add a real-image check** in `tests/test_engine_integration.py`. This
  labelled truth comes from looking at `samples/ten_cars.jpg`. Silver and gray count as
  one class, because the photo's light makes them ambiguous:

```python
TEN_CAR_COLORS = {"RCKW386": "white", "LVJY164": "black", "DSMM012": "silver", "LXZV892": "blue",
                  "LLHW824": "red", "RHNP855": "gray", "BEPC330": "black", "MXHR133": "silver",
                  "RJRH958": "gray", "AXJL555": "blue"}


def test_colour_estimates_on_ten_cars():
    import cv2
    from platescan.attrs import VehicleDetector, describe
    from platescan.engine import PlateReader
    img = cv2.imread("samples/ten_cars.jpg")
    reads = PlateReader().read(img, tiled=True, robust=True)
    dets = VehicleDetector().detect(img)
    assert sum(1 for d in dets if d[0] == "car") >= 8
    same = lambda a, b: a == b or {a, b} <= {"silver", "gray"}
    hits = 0
    for r in reads:
        v = describe(img, r.box, dets)
        if r.text in TEN_CAR_COLORS and v is not None and same(v.color, TEN_CAR_COLORS[r.text]):
            hits += 1
    assert hits >= 8, hits
```

Run: `uv run pytest tests/test_engine_integration.py -q` (the first run downloads the
RF-DETR nano model, about 120 MB). If fewer than 8 colours match, tune the panel
geometry in `_panels` or the thresholds in `name_color` until at least 8 do. Print each
car's estimate while tuning. Then rerun `tests/test_attrs.py` to make sure the synthetic
cases still pass.

- [ ] **Step 6: Commit**

```bash
git add platescan/attrs.py tests/test_attrs.py tests/test_engine_integration.py
git commit -m "Vehicle type from a local RF-DETR detector and colour estimated from the body panels"
```

---

### Task 4: SQLite store for events, media, watchlist, alerts, cameras, jobs, and settings

**Files:**
- Create: `platescan/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Produces:
  - `DEFAULT_SETTINGS: dict`.
  - `Store(path, media_dir=None)`, thread-safe. `media_dir` defaults to `<db dir>/media`.
  - Events:
    - `add_event(**fields) -> int`. Required: `plate`, `display`, `source`, `first_seen`.
      `last_seen` defaults to `first_seen`.
    - `update_event(event_id, **fields)`, `get_event(id) -> dict | None`.
    - `recent_visit(plate, source, camera_id, since) -> dict | None`.
    - `search(q="", lookalike=False, since=None, until=None, source=None, camera_id=None, listed=None, alerts_only=False, limit=50, offset=0) -> tuple[list[dict], int]`.
    - `plate_summary(plate) -> dict | None`, `stats(since, until=None, buckets=24) -> dict`.
    - `delete_event(id) -> bool`, `delete_all()`, `prune(before) -> int`.
  - Media: `save_media(event_id, frame=None, crop=None, when=None) -> dict`.
  - Watchlist: `add_watch(pattern, label="", fuzzy=True) -> int`, `list_watch()`,
    `update_watch(id, **f)`, `delete_watch(id)`.
  - Alerts: `add_alert(event_id, watch_id, reason) -> int`,
    `list_alerts(unacked_only=False, limit=100)`, `ack_alert(alert_id=None) -> int`.
  - Cameras: `add_camera(name, source, loop=False, enabled=True, config=None) -> int`,
    `list_cameras()`, `get_camera(id)`, `update_camera(id, **f)`, `delete_camera(id)`.
  - Jobs: `add_job(name) -> int`, `update_job(id, **f)`, `get_job(id)`,
    `list_jobs(limit=20)`.
  - Settings: `settings() -> dict`, `update_settings(patch) -> dict`.
  - Event dicts have JSON columns decoded (`chars`, `box`) plus `frame_url` / `crop_url`
    (`"/media/<relpath>"` or `None`) and `dwell` (`last_seen - first_seen`, in seconds).

- [ ] **Step 1: Write the failing tests** in `tests/test_store.py`:

```python
import numpy as np
import pytest

from platescan.store import DEFAULT_SETTINGS, Store


@pytest.fixture
def st(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def ev(st, plate="AXJL595", t=1000.0, **kw):
    kw.setdefault("display", plate[:4] + "-" + plate[4:])
    kw.setdefault("source", "photo")
    return st.add_event(plate=plate, first_seen=t, **kw)


def test_add_get_update_event(st):
    i = ev(st, confidence=0.93, chars=[0.9] * 7, box=[1, 2, 3, 4], record_id="00440", special_code="84CRO")
    e = st.get_event(i)
    assert e["plate"] == "AXJL595" and e["chars"] == [0.9] * 7 and e["box"] == [1, 2, 3, 4]
    assert e["last_seen"] == 1000.0 and e["dwell"] == 0 and e["frame_url"] is None
    st.update_event(i, last_seen=1060.0, frames=12)
    assert st.get_event(i)["dwell"] == 60 and st.get_event(i)["frames"] == 12


def test_search_wildcards_lookalikes_filters_and_paging(st):
    for n, p in enumerate(["AXJL595", "AXJL555", "RCKW386", "BEPC330"]):
        ev(st, p, t=1000.0 + n, source="camera" if n % 2 else "photo", record_id="x" if p != "AXJL555" else None)
    assert {r["plate"] for r in st.search("AXJL")[0]} == {"AXJL595", "AXJL555"}
    assert {r["plate"] for r in st.search("AXJL5?5")[0]} == {"AXJL595", "AXJL555"}
    assert {r["plate"] for r in st.search("*386")[0]} == {"RCKW386"}
    assert st.search("RCKVV386")[1] == 0
    assert {r["plate"] for r in st.search("8EPC330", lookalike=True)[0]} == {"BEPC330"}
    assert {r["plate"] for r in st.search(source="camera")[0]} == {"AXJL555", "BEPC330"}
    assert {r["plate"] for r in st.search(listed=False)[0]} == {"AXJL555"}
    rows, total = st.search(limit=2, offset=0)
    assert total == 4 and [r["plate"] for r in rows] == ["BEPC330", "RCKW386"]  # newest first
    assert st.search(since=1002.0)[1] == 2


def test_recent_visit_for_merging(st):
    i = ev(st, "AXJL595", t=1000.0, source="camera", camera_id=1)
    st.update_event(i, last_seen=1100.0)
    assert st.recent_visit("AXJL595", "camera", 1, since=1050.0)["id"] == i
    assert st.recent_visit("AXJL595", "camera", 2, since=1050.0) is None
    assert st.recent_visit("AXJL595", "camera", 1, since=1200.0) is None


def test_media_saved_and_pruned(st, tmp_path):
    i = ev(st, t=1_700_000_000.0)
    frame = np.full((900, 1600, 3), 120, np.uint8)
    crop = np.full((20, 60, 3), 200, np.uint8)
    paths = st.save_media(i, frame=frame, crop=crop, when=1_700_000_000.0)
    e = st.get_event(i)
    assert e["frame_url"].startswith("/media/2023-11-14/") and e["crop_url"].endswith("-plate.jpg")
    assert (st.media_dir / paths["frame_path"]).exists()
    import cv2
    assert cv2.imread(str(st.media_dir / paths["frame_path"])).shape[1] == 1280
    assert cv2.imread(str(st.media_dir / paths["crop_path"])).shape[1] >= 240
    st.add_alert(i, None, "unlisted")
    assert st.prune(before=1_800_000_000.0) == 1
    assert st.get_event(i) is None and not (st.media_dir / paths["frame_path"]).exists()
    assert st.list_alerts() == []


def test_plate_summary_and_stats(st):
    a = ev(st, "AXJL595", t=1000.0, source="camera", camera_id=1)
    st.update_event(a, last_seen=1300.0)
    ev(st, "AXJL595", t=5000.0, source="photo")
    ev(st, "RCKW386", t=5000.0, record_id="1")
    s = st.plate_summary("AXJL595")
    assert s["visits"] == 2 and s["first_seen"] == 1000.0 and s["last_seen"] == 5000.0
    assert s["avg_dwell"] == 300.0 and len(s["events"]) == 2
    assert st.plate_summary("NOPE123") is None
    stt = st.stats(since=0.0, until=6000.0, buckets=6)
    assert stt["total"] == 3 and stt["unique"] == 2 and stt["listed"] == 1
    assert len(stt["series"]) == 6 and sum(b["n"] for b in stt["series"]) == 3
    assert stt["by_source"] == {"camera": 1, "photo": 2}
    assert stt["top"][0]["plate"] == "AXJL595" and stt["top"][0]["n"] == 2


def test_watchlist_and_alerts(st):
    w = st.add_watch("AXJL*", "Stolen", fuzzy=True)
    i = ev(st)
    st.add_alert(i, w, "watchlist")
    rows = st.list_watch()
    assert rows[0]["pattern"] == "AXJL*" and rows[0]["hits"] == 1 and rows[0]["last_hit"] == 1000.0
    al = st.list_alerts(unacked_only=True)
    assert al[0]["plate"] == "AXJL595" and al[0]["label"] == "Stolen" and al[0]["display"] == "AXJL-595"
    assert st.ack_alert() == 1 and st.list_alerts(unacked_only=True) == []
    st.update_watch(w, active=False)
    assert st.list_watch()[0]["active"] is False
    assert st.delete_watch(w) and st.list_watch() == []


def test_cameras_jobs_settings(st):
    c = st.add_camera("Gate", "rtsp://x", config={"zone": [0, 0, 1, 1]})
    assert st.get_camera(c)["config"]["zone"] == [0, 0, 1, 1] and st.get_camera(c)["enabled"] is True
    st.update_camera(c, enabled=False, config={"min_plate_px": 40})
    assert st.list_cameras()[0]["enabled"] is False and st.get_camera(c)["config"] == {"min_plate_px": 40}
    assert st.delete_camera(c) and st.list_cameras() == []
    j = st.add_job("clip.mp4")
    st.update_job(j, status="done", progress=1.0)
    assert st.get_job(j)["status"] == "done" and st.list_jobs()[0]["id"] == j
    s = st.settings()
    assert s == DEFAULT_SETTINGS
    s2 = st.update_settings({"retention_days": 7, "bogus": 1})
    assert s2["retention_days"] == 7 and "bogus" not in s2
    assert Store(st.path).settings()["retention_days"] == 7


def test_delete_all(st):
    i = ev(st)
    st.save_media(i, crop=np.zeros((10, 30, 3), np.uint8), when=1000.0)
    st.delete_all()
    assert st.search()[1] == 0 and not any(st.media_dir.rglob("*.jpg"))
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_store.py -q`
Expected: FAIL (`No module named 'platescan.store'`)

- [ ] **Step 3: Implement `platescan/store.py`**

```python
"""Everything platescan remembers: plate events with their images, cameras, the watchlist,
alerts, video jobs, and settings. One SQLite file (WAL) plus a media folder of JPEGs.

One connection guarded by a lock: writes are tiny and infrequent (a few per second at most),
so this is simpler than a pool and safe across the camera threads.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .formats import lookalike_class

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  plate TEXT NOT NULL, display TEXT NOT NULL, read TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0, chars TEXT NOT NULL DEFAULT '[]',
  region TEXT, country TEXT,
  source TEXT NOT NULL, camera_id INTEGER, job_id INTEGER, video_ts REAL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL, frames INTEGER NOT NULL DEFAULT 1,
  match_kind TEXT, record_id TEXT, special_code TEXT,
  vehicle_type TEXT, vehicle_color TEXT, make TEXT, model TEXT, direction TEXT,
  box TEXT, frame_path TEXT, crop_path TEXT,
  corrected INTEGER NOT NULL DEFAULT 0, original TEXT, note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ev_plate ON events(plate);
CREATE INDEX IF NOT EXISTS ev_first ON events(first_seen);
CREATE INDEX IF NOT EXISTS ev_visit ON events(plate, source, camera_id, last_seen);
CREATE TABLE IF NOT EXISTS cameras (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, loop INTEGER NOT NULL DEFAULT 0,
  config TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
  id INTEGER PRIMARY KEY, pattern TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  fuzzy INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, watch_id INTEGER, reason TEXT NOT NULL,
  created_at REAL NOT NULL, acked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS al_event ON alerts(event_id);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
  progress REAL NOT NULL DEFAULT 0, error TEXT, plates INTEGER NOT NULL DEFAULT 0,
  duration REAL, created_at REAL NOT NULL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DEFAULT_SETTINGS: dict = {
    "home_regions": ["CA-ON"],
    "min_confidence": 0.5,
    "save_images": True,
    "retention_days": 30,
    "revisit_gap_s": 600,
    "vehicle_attrs": True,
    "notify_macos": True,
    "notify_sound": True,
    "notify_browser": False,
    "webhook_url": "",
    "webhook_events": "alerts",   # "alerts" | "all"
    "alert_unlisted": False,
    "access_code": "",
}

EVENT_COLS = {"plate", "display", "read", "confidence", "chars", "region", "country", "source",
              "camera_id", "job_id", "video_ts", "first_seen", "last_seen", "frames", "match_kind",
              "record_id", "special_code", "vehicle_type", "vehicle_color", "make", "model",
              "direction", "box", "frame_path", "crop_path", "corrected", "original", "note"}
JSON_COLS = {"chars", "box"}


def plate_glob(q: str, lookalike: bool = False) -> str:
    """User pattern -> SQLite GLOB on the plate key. Plain text matches anywhere."""
    key = re.sub(r"[^A-Z0-9*?]", "", (q or "").upper())
    if not key:
        return "*"
    if "*" not in key and "?" not in key:
        key = f"*{key}*"
    out = []
    for ch in key:
        if ch in "*?" or not lookalike:
            out.append(ch)
        else:
            cls = lookalike_class(ch)
            out.append(f"[{cls}]" if len(cls) > 1 else ch)
    return "".join(out)


class Store:
    def __init__(self, path: str | Path, media_dir: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.media_dir = Path(media_dir) if media_dir else self.path.parent / "media"
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    # -- events --------------------------------------------------------------
    def _event(self, row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        for c in JSON_COLS:
            d[c] = json.loads(d[c]) if d.get(c) else ([] if c == "chars" else None)
        d["corrected"] = bool(d["corrected"])
        d["frame_url"] = f"/media/{d['frame_path']}" if d.get("frame_path") else None
        d["crop_url"] = f"/media/{d['crop_path']}" if d.get("crop_path") else None
        d["dwell"] = round(d["last_seen"] - d["first_seen"], 1)
        return d

    @staticmethod
    def _enc(fields: dict) -> dict:
        bad = set(fields) - EVENT_COLS
        if bad:
            raise ValueError(f"unknown event fields: {sorted(bad)}")
        out = {}
        for k, v in fields.items():
            if k in JSON_COLS and v is not None:
                v = json.dumps(list(v))
            elif k == "corrected":
                v = int(bool(v))
            out[k] = v
        return out

    def add_event(self, **fields) -> int:
        fields.setdefault("last_seen", fields.get("first_seen"))
        f = self._enc(fields)
        cols = ", ".join(f)
        marks = ", ".join("?" for _ in f)
        return self._x(f"INSERT INTO events ({cols}) VALUES ({marks})", tuple(f.values())).lastrowid

    def update_event(self, event_id: int, **fields) -> None:
        if not fields:
            return
        f = self._enc(fields)
        sets = ", ".join(f"{k}=?" for k in f)
        self._x(f"UPDATE events SET {sets} WHERE id=?", (*f.values(), event_id))

    def get_event(self, event_id: int) -> dict | None:
        rows = self._q("SELECT * FROM events WHERE id=?", (event_id,))
        return self._event(rows[0] if rows else None)

    def recent_visit(self, plate: str, source: str, camera_id: int | None, since: float) -> dict | None:
        rows = self._q("SELECT * FROM events WHERE plate=? AND source=? AND camera_id IS ? AND last_seen>=? "
                       "ORDER BY last_seen DESC LIMIT 1", (plate, source, camera_id, since))
        return self._event(rows[0] if rows else None)

    def _where(self, q="", lookalike=False, since=None, until=None, source=None, camera_id=None,
               listed=None, alerts_only=False, plate=None) -> tuple[str, list]:
        w, a = [], []
        if plate:
            w.append("plate=?"); a.append(plate)
        elif q:
            w.append("plate GLOB ?"); a.append(plate_glob(q, lookalike))
        if since is not None:
            w.append("first_seen>=?"); a.append(since)
        if until is not None:
            w.append("first_seen<?"); a.append(until)
        if source:
            w.append("source=?"); a.append(source)
        if camera_id is not None:
            w.append("camera_id=?"); a.append(camera_id)
        if listed is True:
            w.append("record_id IS NOT NULL")
        elif listed is False:
            w.append("record_id IS NULL")
        if alerts_only:
            w.append("EXISTS (SELECT 1 FROM alerts a WHERE a.event_id=events.id)")
        return (" WHERE " + " AND ".join(w)) if w else "", a

    def search(self, q: str = "", lookalike: bool = False, since=None, until=None, source=None,
               camera_id=None, listed=None, alerts_only=False, limit: int = 50, offset: int = 0):
        where, args = self._where(q, lookalike, since, until, source, camera_id, listed, alerts_only)
        total = self._q(f"SELECT COUNT(*) FROM events{where}", args)[0][0]
        rows = self._q(f"SELECT * FROM events{where} ORDER BY first_seen DESC, id DESC LIMIT ? OFFSET ?",
                       (*args, int(limit), int(offset)))
        return [self._event(r) for r in rows], total

    def plate_summary(self, plate: str) -> dict | None:
        rows = self._q("SELECT * FROM events WHERE plate=? ORDER BY first_seen DESC", (plate,))
        if not rows:
            return None
        events = [self._event(r) for r in rows]
        dwells = [e["dwell"] for e in events if e["source"] in ("camera", "live", "video") and e["dwell"] > 0]
        latest = events[0]
        return {
            "plate": plate, "display": latest["display"], "visits": len(events),
            "first_seen": min(e["first_seen"] for e in events), "last_seen": max(e["last_seen"] for e in events),
            "avg_dwell": round(sum(dwells) / len(dwells), 1) if dwells else None,
            "cameras": sorted({e["camera_id"] for e in events if e["camera_id"] is not None}),
            "record_id": next((e["record_id"] for e in events if e["record_id"]), None),
            "special_code": next((e["special_code"] for e in events if e["special_code"]), None),
            "vehicle_type": next((e["vehicle_type"] for e in events if e["vehicle_type"]), None),
            "vehicle_color": next((e["vehicle_color"] for e in events if e["vehicle_color"]), None),
            "alerts": self._q("SELECT COUNT(*) FROM alerts WHERE event_id IN (SELECT id FROM events WHERE plate=?)",
                              (plate,))[0][0],
            "events": events,
        }

    def stats(self, since: float, until: float | None = None, buckets: int = 24) -> dict:
        until = time.time() if until is None else until
        where, args = self._where(since=since, until=until)
        one = lambda sql, a=args: self._q(sql, a)[0][0]
        total = one(f"SELECT COUNT(*) FROM events{where}")
        unique = one(f"SELECT COUNT(DISTINCT plate) FROM events{where}")
        listed = one(f"SELECT COUNT(*) FROM events{where}{' AND' if where else ' WHERE'} record_id IS NOT NULL")
        width = (until - since) / max(1, buckets)
        series = [{"t": since + i * width, "n": 0} for i in range(buckets)]
        for (t,) in self._q(f"SELECT first_seen FROM events{where}", args):
            i = min(buckets - 1, int((t - since) / width)) if width > 0 else 0
            series[i]["n"] += 1
        by_source = {r[0]: r[1] for r in self._q(f"SELECT source, COUNT(*) FROM events{where} GROUP BY source ORDER BY source", args)}
        top = [{"plate": r[0], "display": r[1], "n": r[2]} for r in self._q(
            f"SELECT plate, MAX(display), COUNT(*) AS n FROM events{where} GROUP BY plate ORDER BY n DESC, plate LIMIT 5", args)]
        alerts = one("SELECT COUNT(*) FROM alerts WHERE created_at>=? AND created_at<?", (since, until))
        open_alerts = one("SELECT COUNT(*) FROM alerts WHERE acked=0", ())
        return {"since": since, "until": until, "total": total, "unique": unique, "listed": listed,
                "alerts": alerts, "open_alerts": open_alerts, "series": series, "by_source": by_source, "top": top}

    def _unlink_media(self, rows) -> None:
        for r in rows:
            for c in ("frame_path", "crop_path"):
                if r[c]:
                    (self.media_dir / r[c]).unlink(missing_ok=True)

    def delete_event(self, event_id: int) -> bool:
        rows = self._q("SELECT frame_path, crop_path FROM events WHERE id=?", (event_id,))
        if not rows:
            return False
        self._unlink_media(rows)
        with self._lock:
            self._db.execute("DELETE FROM alerts WHERE event_id=?", (event_id,))
            self._db.execute("DELETE FROM events WHERE id=?", (event_id,))
        return True

    def prune(self, before: float) -> int:
        rows = self._q("SELECT id, frame_path, crop_path FROM events WHERE last_seen<?", (before,))
        self._unlink_media(rows)
        with self._lock:
            self._db.execute("DELETE FROM alerts WHERE event_id IN (SELECT id FROM events WHERE last_seen<?)", (before,))
            self._db.execute("DELETE FROM events WHERE last_seen<?", (before,))
        return len(rows)

    def delete_all(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM alerts")
            self._db.execute("DELETE FROM events")
            self._db.execute("DELETE FROM jobs")
        if self.media_dir.exists():
            shutil.rmtree(self.media_dir)

    # -- media ---------------------------------------------------------------
    def save_media(self, event_id: int, frame: np.ndarray | None = None, crop: np.ndarray | None = None,
                   when: float | None = None) -> dict:
        day = datetime.fromtimestamp(time.time() if when is None else when).strftime("%Y-%m-%d")
        folder = self.media_dir / day
        folder.mkdir(parents=True, exist_ok=True)
        out: dict = {}
        if frame is not None and frame.size:
            h, w = frame.shape[:2]
            if w > 1280:
                frame = cv2.resize(frame, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA)
            rel = f"{day}/{event_id}-frame.jpg"
            if cv2.imwrite(str(self.media_dir / rel), frame, [cv2.IMWRITE_JPEG_QUALITY, 80]):
                out["frame_path"] = rel
        if crop is not None and crop.size:
            h, w = crop.shape[:2]
            if w < 240:
                crop = cv2.resize(crop, (240, max(1, int(h * 240 / w))), interpolation=cv2.INTER_CUBIC)
            rel = f"{day}/{event_id}-plate.jpg"
            if cv2.imwrite(str(self.media_dir / rel), crop, [cv2.IMWRITE_JPEG_QUALITY, 90]):
                out["crop_path"] = rel
        if out:
            self.update_event(event_id, **out)
        return out

    # -- watchlist & alerts --------------------------------------------------
    def add_watch(self, pattern: str, label: str = "", fuzzy: bool = True) -> int:
        return self._x("INSERT INTO watchlist (pattern, label, fuzzy, active, created_at) VALUES (?,?,?,1,?)",
                       (pattern.upper().strip(), label.strip(), int(fuzzy), time.time())).lastrowid

    def list_watch(self) -> list[dict]:
        rows = self._q("""SELECT w.*, COUNT(a.id) AS hits, MAX(e.first_seen) AS last_hit
                          FROM watchlist w LEFT JOIN alerts a ON a.watch_id=w.id LEFT JOIN events e ON e.id=a.event_id
                          GROUP BY w.id ORDER BY w.created_at DESC, w.id DESC""")
        return [{**dict(r), "fuzzy": bool(r["fuzzy"]), "active": bool(r["active"])} for r in rows]

    def update_watch(self, watch_id: int, **fields) -> None:
        allowed = {"pattern", "label", "fuzzy", "active"}
        f = {k: (int(v) if k in ("fuzzy", "active") else v) for k, v in fields.items() if k in allowed}
        if f:
            self._x(f"UPDATE watchlist SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), watch_id))

    def delete_watch(self, watch_id: int) -> bool:
        return self._x("DELETE FROM watchlist WHERE id=?", (watch_id,)).rowcount > 0

    def add_alert(self, event_id: int, watch_id: int | None, reason: str) -> int:
        return self._x("INSERT INTO alerts (event_id, watch_id, reason, created_at) VALUES (?,?,?,?)",
                       (event_id, watch_id, reason, time.time())).lastrowid

    def list_alerts(self, unacked_only: bool = False, limit: int = 100) -> list[dict]:
        rows = self._q(f"""SELECT a.*, e.plate, e.display, e.crop_path, e.camera_id, e.source, e.first_seen,
                                  w.label, w.pattern
                           FROM alerts a JOIN events e ON e.id=a.event_id LEFT JOIN watchlist w ON w.id=a.watch_id
                           {'WHERE a.acked=0' if unacked_only else ''}
                           ORDER BY a.created_at DESC, a.id DESC LIMIT ?""", (limit,))
        return [{**dict(r), "acked": bool(r["acked"]),
                 "crop_url": f"/media/{r['crop_path']}" if r["crop_path"] else None} for r in rows]

    def ack_alert(self, alert_id: int | None = None) -> int:
        if alert_id is None:
            return self._x("UPDATE alerts SET acked=1 WHERE acked=0").rowcount
        return self._x("UPDATE alerts SET acked=1 WHERE id=?", (alert_id,)).rowcount

    # -- cameras ---------------------------------------------------------------
    @staticmethod
    def _camera(r) -> dict:
        return {**dict(r), "enabled": bool(r["enabled"]), "loop": bool(r["loop"]), "config": json.loads(r["config"] or "{}")}

    def add_camera(self, name: str, source: str, loop: bool = False, enabled: bool = True,
                   config: dict | None = None) -> int:
        return self._x("INSERT INTO cameras (name, source, enabled, loop, config, created_at) VALUES (?,?,?,?,?,?)",
                       (name, str(source), int(enabled), int(loop), json.dumps(config or {}), time.time())).lastrowid

    def list_cameras(self) -> list[dict]:
        return [self._camera(r) for r in self._q("SELECT * FROM cameras ORDER BY id")]

    def get_camera(self, camera_id: int) -> dict | None:
        rows = self._q("SELECT * FROM cameras WHERE id=?", (camera_id,))
        return self._camera(rows[0]) if rows else None

    def update_camera(self, camera_id: int, **fields) -> None:
        f = {}
        for k, v in fields.items():
            if k in ("name", "source"):
                f[k] = str(v)
            elif k in ("enabled", "loop"):
                f[k] = int(bool(v))
            elif k == "config":
                f[k] = json.dumps(v or {})
        if f:
            self._x(f"UPDATE cameras SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), camera_id))

    def delete_camera(self, camera_id: int) -> bool:
        return self._x("DELETE FROM cameras WHERE id=?", (camera_id,)).rowcount > 0

    # -- jobs ------------------------------------------------------------------
    def add_job(self, name: str) -> int:
        return self._x("INSERT INTO jobs (name, created_at) VALUES (?, ?)", (name, time.time())).lastrowid

    def update_job(self, job_id: int, **fields) -> None:
        allowed = {"status", "progress", "error", "plates", "duration", "finished_at"}
        f = {k: v for k, v in fields.items() if k in allowed}
        if f:
            self._x(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), job_id))

    def get_job(self, job_id: int) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return dict(rows[0]) if rows else None

    def list_jobs(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    # -- settings ----------------------------------------------------------------
    def settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        for r in self._q("SELECT key, value FROM settings"):
            if r["key"] in s:
                s[r["key"]] = json.loads(r["value"])
        return s

    def update_settings(self, patch: dict) -> dict:
        with self._lock:
            for k, v in patch.items():
                if k in DEFAULT_SETTINGS:
                    self._db.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, json.dumps(v)))
        return self.settings()
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_store.py -q`
Expected: 8 passed. `test_media_saved_and_pruned` uses `when=1_700_000_000`, which is
2023-11-14 in UTC. It can be 2023-11-14 or 2023-11-15 local time, so if the machine's
timezone shifts the day, change the assertion to `startswith("/media/2023-11-1")`. Do not
change the store.

- [ ] **Step 5: Commit**

```bash
git add platescan/store.py tests/test_store.py
git commit -m "SQLite store: events with images, search, stats, watchlist, alerts, cameras, jobs, settings, retention"
```

---

### Task 5: `Recognizer` pipeline used by every entry point

**Files:**
- Create: `platescan/pipeline.py`
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes:
  - `PlateReader.read(image, tiled=, robust=, video=)` and `PlateRead` (Task 1).
  - `formats.resolve`, `formats.candidates` (Task 2).
  - `attrs.describe`, `VehicleDetector.detect` (Task 3).
  - `Store` (Task 4).
  - `registry.match_any`, `Match`, `CsvRegistry` (existing).
- Produces:
  - `PlateResult` (dataclass) with `.to_dict()`. The keys are everything in
    `PlateRead.to_dict()` plus: `plate`, `display`, `region`, `region_name`, `corrected`,
    `candidates`, `record`, `vehicle`, `event_id`, `alerts`.
  - `Recognizer(reader, registry=None, vehicles=None, settings=None)`. `settings` is a
    zero-argument callable that returns the settings dict (default: `DEFAULT_SETTINGS`).
  - `Recognizer.analyze(image, mode="photo") -> list[PlateResult]`. The modes are `photo`
    (tiled + robust, with attributes), `frame` (robust video path, no attributes), and
    `plain`.
  - `Recognizer.resolve(read, image=None, detections=(), attrs=False) -> PlateResult`. Vehicle
    attributes are computed only when `attrs` is true and the `vehicle_attrs` setting is on.
  - `Recognizer.vehicle_detections(image) -> list` returns `[]` when attributes are off
    or the detector failed.
  - `Recognizer.event_fields(result, source, when, camera_id=None, job_id=None, video_ts=None) -> dict`
    returns the kwargs for `Store.add_event`.
  - `Recognizer.save(store, results, image, source, when=None, camera_id=None, job_id=None, video_ts=None) -> list[int]`
    sets `result.event_id` and saves media when `save_images` is on.
  - `crop_plate(image, box, pad=0.15) -> np.ndarray`.

- [ ] **Step 1: Write the failing tests** in `tests/test_pipeline.py`:

```python
import numpy as np

from platescan.engine import PlateRead
from platescan.pipeline import Recognizer, crop_plate
from platescan.registry import CsvRegistry
from platescan.store import DEFAULT_SETTINGS, Store


class FakeReader:
    def __init__(self, reads):
        self.reads = reads
        self.calls = []
    def read(self, image, tiled=False, robust=False, video=False):
        self.calls.append((tiled, robust, video))
        return list(self.reads)


class FakeVehicles:
    def __init__(self):
        self.n = 0
    def detect(self, image):
        self.n += 1
        return [("car", 0.9, (0, 0, 300, 200))]


def read(text, conf=0.95, box=(100, 150, 180, 175), **kw):
    return PlateRead(text, conf, box, tuple([conf] * len(text)), **kw)


def img():
    im = np.full((200, 300, 3), (40, 40, 200), np.uint8)
    im[150:175, 100:180] = 250
    return im


def reg(tmp_path):
    p = tmp_path / "plates.csv"
    p.write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n00001,RCKW-386,V20SX\n")
    return CsvRegistry(p)


def test_photo_mode_resolves_format_list_vehicle_and_candidates(tmp_path):
    r = Recognizer(FakeReader([read("AXJL595", country="Canada", country_conf=0.97)]), reg(tmp_path), FakeVehicles())
    [res] = r.analyze(img(), "photo")
    assert r.reader.calls == [(True, True, False)]
    d = res.to_dict()
    assert d["plate"] == "AXJL595" and d["display"] == "AXJL-595" and d["region"] == "CA-ON"
    assert d["country"] == "Canada" and d["record"]["special_code"] == "84CRO"
    assert d["vehicle"]["kind"] == "car" and d["vehicle"]["color"] == "red"
    assert isinstance(d["candidates"], list) and res.crop is not None and "crop" not in d


def test_near_match_uses_list_plate_and_keeps_read(tmp_path):
    chars = (0.99, 0.99, 0.99, 0.99, 0.6, 0.99, 0.99)
    rd = PlateRead("AXJL5S5", 0.6, (100, 150, 180, 175), chars)
    [res] = Recognizer(FakeReader([rd]), reg(tmp_path)).analyze(img(), "photo")
    assert res.key == "AXJL595" and res.display == "AXJL-595" and res.match.kind in ("corrected", "near")
    assert res.to_dict()["text"] == "AXJL5S5"


def test_frame_mode_skips_attributes_and_filters_low_confidence(tmp_path):
    v = FakeVehicles()
    settings = dict(DEFAULT_SETTINGS, min_confidence=0.5)
    r = Recognizer(FakeReader([read("AXJL595"), read("ZZZZ999", conf=0.3)]), reg(tmp_path), v, lambda: settings)
    res = r.analyze(img(), "frame")
    assert [x.key for x in res] == ["AXJL595"] and v.n == 0 and res[0].vehicle is None
    assert r.reader.calls == [(False, True, True)]


def test_vehicle_attrs_off(tmp_path):
    v = FakeVehicles()
    s = dict(DEFAULT_SETTINGS, vehicle_attrs=False)
    [res] = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), v, lambda: s).analyze(img(), "photo")
    assert v.n == 0 and res.vehicle is None


def test_candidates_mark_listed(tmp_path):
    # confident enough that the list does not snap it, but the model's runner-up is on the list
    alts = tuple(((c, 0.99),) for c in "AXJL5") + ((("5", 0.97), ("9", 0.03)), (("5", 0.99),))
    rd = PlateRead("AXJL555", 0.97, (100, 150, 180, 175), (0.99,) * 5 + (0.97, 0.99), alts=alts)
    [res] = Recognizer(FakeReader([rd]), reg(tmp_path)).analyze(img(), "plain")
    c = {x["plate"]: x for x in res.to_dict()["candidates"]}
    assert c["AXJL595"]["listed"] is True and c["AXJL595"]["display"] == "AXJL-595"


def test_save_writes_events_and_media(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    r = Recognizer(FakeReader([read("AXJL595")]), reg(tmp_path), FakeVehicles())
    res = r.analyze(img(), "photo")
    ids = r.save(st, res, img(), "photo", when=1000.0)
    e = st.get_event(ids[0])
    assert res[0].event_id == ids[0]
    assert e["plate"] == "AXJL595" and e["display"] == "AXJL-595" and e["special_code"] == "84CRO"
    assert e["vehicle_type"] == "car" and e["vehicle_color"] == "red" and e["region"] == "CA-ON"
    assert e["crop_url"] and e["frame_url"] and e["source"] == "photo"


def test_crop_plate_pads_and_clips():
    c = crop_plate(img(), (0, 0, 40, 20))
    assert c.shape[0] >= 20 and c.shape[1] >= 40
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_pipeline.py -q`
Expected: FAIL (`No module named 'platescan.pipeline'`)

- [ ] **Step 3: Implement `platescan/pipeline.py`**

```python
"""The one path from pixels to a plate result, shared by the web app, cameras, video jobs
and the CLI: read -> plate format -> plate list -> vehicle -> (optionally) saved event."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import numpy as np

from . import formats
from .attrs import Vehicle, describe
from .engine import PlateRead
from .normalize import clean_plate
from .registry import Match, match_any
from .store import DEFAULT_SETTINGS

log = logging.getLogger("platescan")


def crop_plate(image: np.ndarray, box, pad: float = 0.15) -> np.ndarray:
    h, w = image.shape[:2]
    x1, y1, x2, y2 = box
    px, py = int((x2 - x1) * pad) + 2, int((y2 - y1) * pad) + 2
    return image[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)].copy()


@dataclass
class PlateResult:
    read: PlateRead
    key: str
    display: str
    region: str | None
    region_name: str | None
    corrected: bool
    candidates: list[dict]
    match: Match | None
    vehicle: Vehicle | None
    crop: np.ndarray | None = None
    event_id: int | None = None
    alerts: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = self.read.to_dict()
        d.update(plate=self.key, display=self.display, region=self.region, region_name=self.region_name,
                 corrected=self.corrected, candidates=self.candidates,
                 record=self.match.to_dict() if self.match else None,
                 vehicle=self.vehicle.to_dict() if self.vehicle else None,
                 event_id=self.event_id, alerts=self.alerts)
        return d


class Recognizer:
    def __init__(self, reader, registry=None, vehicles=None, settings=None) -> None:
        self.reader = reader
        self.registry = registry
        self.vehicles = vehicles
        self.settings = settings or (lambda: DEFAULT_SETTINGS)
        self._vehicles_broken = False

    def analyze(self, image: np.ndarray, mode: str = "photo") -> list[PlateResult]:
        if mode == "photo":
            reads = self.reader.read(image, tiled=True, robust=True)
        elif mode == "frame":
            reads = self.reader.read(image, robust=True, video=True)
        else:
            reads = self.reader.read(image)
        s = self.settings()
        reads = [r for r in reads if r.confidence >= s["min_confidence"]]
        attrs = mode == "photo"
        dets = self.vehicle_detections(image) if attrs and reads else []
        return [self.resolve(r, image, dets, attrs) for r in reads]

    def vehicle_detections(self, image: np.ndarray) -> list:
        if self.vehicles is None or self._vehicles_broken or not self.settings()["vehicle_attrs"]:
            return []
        try:
            return self.vehicles.detect(image)
        except Exception as e:  # a missing model download must not break plate reading
            log.warning("vehicle detector unavailable: %s", e)
            self._vehicles_broken = True
            return []

    def resolve(self, read: PlateRead, image: np.ndarray | None = None, detections=(),
                attrs: bool = False) -> PlateResult:
        s = self.settings()
        regions = s["home_regions"]
        res = formats.resolve(read.text, read.chars, regions)
        m = match_any(self.registry, read.text, read.chars) if self.registry is not None else None
        if m is not None:
            key, display = clean_plate(m.record.plate), m.record.plate
        else:
            key, display = res.key, res.display
        cands = []
        for c in formats.candidates(read.text, read.chars, read.alts, regions):
            if c.key == key:
                continue
            listed = bool(self.registry is not None and self.registry.lookup(c.key))
            cands.append({"plate": c.key, "display": c.display, "score": c.score, "listed": listed})
        vehicle = None
        if attrs and image is not None and s["vehicle_attrs"]:
            vehicle = describe(image, read.box, detections)
        crop = crop_plate(image, read.box) if image is not None else None
        region = res.region if res.key == key or m is None else formats.resolve(key, (), regions).region
        region_name = formats.REGIONS[region].name if region else None
        return PlateResult(read, key, display, region, region_name, res.corrected, cands, m, vehicle, crop)

    def event_fields(self, r: PlateResult, source: str, when: float, camera_id=None, job_id=None,
                     video_ts=None) -> dict:
        rec = r.match.record if r.match else None
        return dict(
            plate=r.key, display=r.display, read=r.read.text, confidence=r.read.confidence,
            chars=list(r.read.chars), region=r.region, country=r.read.country, source=source,
            camera_id=camera_id, job_id=job_id, video_ts=video_ts, first_seen=when, last_seen=when,
            match_kind=r.match.kind if r.match else None,
            record_id=rec.record_id if rec else None, special_code=rec.special_code if rec else None,
            vehicle_type=r.vehicle.kind if r.vehicle else None,
            vehicle_color=r.vehicle.color if r.vehicle else None,
            box=list(r.read.box),
        )

    def save(self, store, results: list[PlateResult], image: np.ndarray | None, source: str,
             when: float | None = None, camera_id=None, job_id=None, video_ts=None) -> list[int]:
        when = time.time() if when is None else when
        save_images = self.settings()["save_images"]
        ids = []
        for r in results:
            eid = store.add_event(**self.event_fields(r, source, when, camera_id, job_id, video_ts))
            if save_images:
                try:
                    store.save_media(eid, frame=image, crop=r.crop, when=when)
                except Exception as e:  # disk full etc.: keep the event, lose the pictures
                    log.warning("could not save images for event %s: %s", eid, e)
            r.event_id = eid
            ids.append(eid)
        return ids
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_pipeline.py -q`
Expected: 7 passed.

- [ ] **Step 5: Run the whole suite and commit**

Run: `uv run pytest -q` (all green)

```bash
git add platescan/pipeline.py tests/test_pipeline.py
git commit -m "Recognizer pipeline: one path from image to plate result and saved event"
```

---

### Task 6: Choose the models by measurement and set the defaults

**Files:**
- Modify: `platescan/engine.py` (module constants and a `make_reader` factory)
- Modify: `scripts/bench_models.py`, `scripts/bench_real.py` (already present) as needed
  to run with the chosen providers
- Test: `tests/test_engine_integration.py` (must stay green)

**Interfaces:**
- Produces:
  - `engine.PHOTO_MODELS = (detector, ocr)` and `engine.FRAME_MODELS = (detector, ocr)`.
  - `engine.PROVIDERS` is `"cpu"` or `"auto"`.
  - `engine.make_reader(kind="photo", min_confidence=0.0, threads=2) -> PlateReader`.

- [ ] **Step 1: Run the real-photo benchmark** for every pair below, with both providers,
  in `plain` mode and then `photo` mode (tiled + robust) for the top 3:

```bash
P="yolo-v9-t-384-license-plate-end2end:cct-xs-v1-global-model yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model yolo-v9-t-384-license-plate-end2end:cct-xs-v2-global-model yolo-v9-t-640-license-plate-end2end:cct-s-v2-global-model yolo-v9-s-608-license-plate-end2end:cct-s-v2-global-model yolo-v9-t-640-license-plate-end2end:cct-xs-v1-global-model"
uv run python scripts/bench_real.py --providers cpu --pairs $P
uv run python scripts/bench_real.py --providers auto --pairs $P
uv run python scripts/bench_models.py --pairs <top 3 from above>
uv run python scripts/bench_video.py
```

- [ ] **Step 2: Apply the decision rule**
  - Real photos are the primary evidence. The synthetic set is one AI-generated image, so it
    only guards against regressions.
  - Preflight measurement (plain mode, US / EU / ms per image), with CoreML (`auto`)
    against CPU:

    | pair | auto | cpu |
    |---|---|---|
    | t-384 + xs-v1 (current) | 82% / 94% / 5.2 | 82% / 93% / 13.7 |
    | t-384 + s-v2 | 87% / 94% / 15.3 | 88% / 94% / 24.0 |
    | t-384 + xs-v2 | 83% / 94% / 6.7 | 84% / 94% / 14.2 |
    | t-640 + s-v2 | 88% / 93% / 19.6 | 87% / 93% / 40.1 |
    | s-608 + s-v2 | 87% / 93% / 21.7 | 88% / 93% / 61.1 |

  - **PHOTO_MODELS:** the pair with the highest US + EU accuracy in `photo` mode. The
    synthetic `bench_models` "+list" score must be within 5 points of the current pair's
    80.1%. Break ties by lower ms.
  - **FRAME_MODELS:** the pair with the highest plain-mode accuracy at 25 ms per image or
    less.
  - **PROVIDERS:** `auto` (CoreML) unless CPU measures faster for the chosen pairs.
    CoreML was 2–3× faster in preflight. Its "zero detections" error is caught inside
    open-image-models and returns no plates, which is correct.
  - **Optional ensemble (Step 4b):** a second OCR model re-reads only the *weak* crops
    (below `CONFIDENT`), and the per-character vote includes both models. Adopt it only
    if it raises both the real `photo`-mode accuracy and the synthetic "+list" score,
    while adding no more than 30% to ms per still.
  - Record the table and every choice in `docs/superpowers/plans/model-choice.md`.

- [ ] **Step 3: Set the defaults** in `platescan/engine.py`:

```python
PHOTO_MODELS = ("<detector>", "<ocr>")   # values from Step 2
FRAME_MODELS = ("<detector>", "<ocr>")
PROVIDERS = "<cpu|auto>"
DETECTOR, OCR = PHOTO_MODELS  # kept for callers that import the old names


def make_reader(kind: str = "photo", min_confidence: float = 0.0, threads: int = 2) -> "PlateReader":
    det, ocr = PHOTO_MODELS if kind == "photo" else FRAME_MODELS
    return PlateReader(min_confidence=min_confidence, detector=det, ocr=ocr, providers=PROVIDERS, threads=threads)
```

The `<...>` values are filled in from the recorded measurement in Step 2. They are not
guesses.

- [ ] **Step 4: Re-tune the robust ladder** only if the chosen OCR's confidences are
  calibrated differently. Run `uv run python scripts/bench_models.py --pairs <PHOTO pair>`
  with `CONFIDENT` in {0.85, 0.90, 0.95}, keep the best, and make sure
  `scripts/bench_video.py` still confirms at least 9/10 on each video.

- [ ] **Step 5: Run the whole suite and commit**

```bash
uv run pytest -q
git add platescan/engine.py docs/superpowers/plans/model-choice.md scripts/
git commit -m "Pick detector/OCR/provider defaults from real-photo and synthetic benchmarks"
```

---

## Self-review

- **Spec coverage.** Plan 1 covers:
  - The spec's Recognition pipeline section: OCR decode, country, formats, candidates,
    list match, attributes, and the result.
  - The Model choices section, measured.
  - The Data model: every table, the media files, and retention.
  - Problem list items 5 (local vehicle info), 6 (formats), 10 (one pipeline), and part
    of 3 (persistence). The CPU fix (item 1), the dead button (item 2), and duplicate log
    rows (item 4) are in Plans 2 and 3.
- **Types.** `PlateRead.country/country_conf/alts` are used consistently in `ocr.decode`,
  `vote_text`, `formats.candidates(alts=...)`, and `PlateResult.to_dict`.
  `Store.add_event` field names match `Recognizer.event_fields`.
