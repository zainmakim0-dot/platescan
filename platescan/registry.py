"""The plate list: which plates are on file, and matching reads to them.

`CsvRegistry` loads `data/plates.csv` (id, plate, special_code) into memory. `lookup_exact()`
answers for a plate someone typed, `lookup()` also repairs lookalike characters, and `match()`
snaps a damaged read to the one plate on file it fits.

`MockRegistry` is a test fixture: it makes up a deterministic record for any plate (from a
hash of its text), so the tests can run the tracker without a plate list.
"""
from __future__ import annotations

import csv
import hashlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from .formats import TO_DIGIT, TO_LETTER, lookalike_class
from .normalize import clean_plate

STATUSES = ("clear", "expired", "flagged")

VEHICLES = [
    ("Toyota", "Camry"), ("Toyota", "RAV4"), ("Honda", "Civic"), ("Honda", "CR-V"),
    ("Ford", "F-150"), ("Ford", "Escape"), ("Chevrolet", "Silverado"), ("Chevrolet", "Equinox"),
    ("Nissan", "Altima"), ("Hyundai", "Elantra"), ("Kia", "Sportage"), ("Subaru", "Outback"),
    ("Tesla", "Model 3"), ("Tesla", "Model Y"), ("BMW", "3 Series"), ("Mercedes-Benz", "C-Class"),
    ("Volkswagen", "Jetta"), ("Jeep", "Wrangler"), ("Mazda", "CX-5"), ("Ram", "1500"),
]
COLORS = ["White", "Black", "Silver", "Gray", "Blue", "Red", "Green", "Brown"]
NOTES = {
    "clear": "Registration current. No alerts.",
    "expired": "Registration lapsed. Renewal notice sent.",
    "flagged": "Reported stolen. Do not approach; notify dispatch.",
}


@dataclass(frozen=True)
class Record:
    plate: str
    status: str
    make: str
    model: str
    color: str
    year: int
    registration_expires: str  # YYYY-MM
    note: str
    simulated: bool = True
    special_code: str | None = None
    record_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class Registry(Protocol):
    def lookup(self, plate: str) -> Record | None: ...
    def lookup_exact(self, plate: str) -> Record | None: ...
    def lookup_many(self, plates: list[str]) -> list[Record | None]: ...


def match_any(registry, text: str, chars=None):
    """Use registry.match() when available, else wrap an exact lookup."""
    m = getattr(registry, "match", None)
    if m is not None:
        return m(text, chars)
    rec = registry.lookup(text)
    return Match(rec, "exact", clean_plate(text), 0) if rec else None


# Fixed records for plates used in demos and tests.
SEED: dict[str, Record] = {
    "5AU5341": Record("5AU5341", "clear", "Skoda", "Citigo", "Silver", 2015, "2027-03", NOTES["clear"]),
}


class MockRegistry:
    """Test fixture: a deterministic made-up record for every plate, cached in memory."""

    def __init__(self, seed: dict[str, Record] | None = None) -> None:
        self._cache: dict[str, Record] = dict(SEED if seed is None else seed)

    def lookup(self, plate: str) -> Record | None:
        key = clean_plate(plate)
        if not key:
            return None
        rec = self._cache.get(key)
        if rec is None:
            rec = self._generate(key)
            self._cache[key] = rec
        return rec

    def lookup_exact(self, plate: str) -> Record | None:
        return self.lookup(plate)  # no lookalike repair here to leave out

    def lookup_many(self, plates: list[str]) -> list[Record | None]:
        return [self.lookup(p) for p in plates]

    @staticmethod
    def _generate(plate: str) -> Record:
        h = hashlib.blake2b(plate.encode(), digest_size=8).digest()
        # Roughly 80% clear, 15% expired, 5% flagged.
        roll = h[0] % 100
        status = "clear" if roll < 80 else "expired" if roll < 95 else "flagged"
        make, model = VEHICLES[h[1] % len(VEHICLES)]
        color = COLORS[h[2] % len(COLORS)]
        year = 2008 + h[3] % 18  # 2008..2025
        if status == "expired":
            exp_year, exp_month = 2024 + h[4] % 2, 1 + h[5] % 12
        else:
            exp_year, exp_month = 2026 + h[4] % 3, 1 + h[5] % 12
        return Record(plate, status, make, model, color, year, f"{exp_year}-{exp_month:02d}", NOTES[status])


# ---------------------------------------------------------------------------
# CSV-backed registry: plates of the form AAAA-123 with an ID and special code.
# ---------------------------------------------------------------------------

LETTER_SLOTS = 4
DIGIT_SLOTS = 3


def correct_plate(text: str) -> str:
    """Fix letter/digit confusions using the plate's fixed shape (4 letters, 3 digits)."""
    key = clean_plate(text)
    if len(key) != LETTER_SLOTS + DIGIT_SLOTS:
        return key
    head = "".join(TO_LETTER.get(c, c) for c in key[:LETTER_SLOTS])
    tail = "".join(TO_DIGIT.get(c, c) for c in key[LETTER_SLOTS:])
    return head + tail


@dataclass(frozen=True)
class Match:
    record: Record
    kind: str        # "exact" | "corrected" | "near"
    read: str        # what the OCR produced (cleaned)
    distance: int    # edits between the read and the matched plate

    def to_dict(self) -> dict:
        d = self.record.to_dict()
        d["match"] = self.kind
        d["read"] = self.read
        d["distance"] = self.distance
        return d


class CsvRegistry:
    """Loads `data/plates.csv` (id, plate, special_code) into memory.

    Exact lookups are dictionary hits (well under a microsecond). `match()` also
    repairs reads damaged by rain, blur, or a cheap camera: one wrong, missing, or
    extra character, or two wrong characters, is snapped to the list entry it
    uniquely fits. Ambiguous reads are never guessed.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._by_key: dict[str, Record] = {}
        with self.path.open(newline="") as f:
            for row in csv.DictReader(f):
                plate = row["plate"].strip()
                rec = Record(
                    plate=plate, status="clear", make="", model="", color="", year=0,
                    registration_expires="", note="On file.", simulated=True,
                    special_code=row["special_code"].strip(), record_id=row["id"].strip(),
                )
                self._by_key[clean_plate(plate)] = rec
        self._build_fuzzy_index()

    # -- fuzzy index ---------------------------------------------------------
    def _build_fuzzy_index(self) -> None:
        from collections import defaultdict
        self._sub1: dict[str, set[str]] = defaultdict(set)   # one char wildcarded
        self._sub2: dict[str, set[str]] = defaultdict(set)   # two chars wildcarded
        self._del1: dict[str, set[str]] = defaultdict(set)   # one char removed
        self._tail: dict[str, set[str]] = defaultdict(set)   # last 5 chars
        self._head: dict[str, set[str]] = defaultdict(set)   # first 5 chars
        for key in self._by_key:
            n = len(key)
            for i in range(n):
                self._sub1[key[:i] + "?" + key[i + 1:]].add(key)
                self._del1[key[:i] + key[i + 1:]].add(key)
                for j in range(i + 1, n):
                    self._sub2[key[:i] + "?" + key[i + 1:j] + "?" + key[j + 1:]].add(key)
            if n >= 6:
                self._tail[key[-5:]].add(key)
                self._head[key[:5]].add(key)

    def _unique(self, cands: set[str]) -> str | None:
        return next(iter(cands)) if len(cands) == 1 else None

    # A substitution is only snapped when the scanner was not sure of every character it
    # replaces. A confident read that is a character away from a plate on file is more likely
    # a different plate than a misread: AXJL-555 on a car must not become AXJL-595 on the list
    # because the reader was unsure of the L.
    CHAR_SNAP_BELOW = 0.95
    # A lookalike (M for N, S for 5, B for 8, ...) is the reader's commonest mistake even when
    # it is fairly sure: one may still be changed under this. 5 for 9 is not a lookalike.
    LOOKALIKE_SNAP_BELOW = 0.99

    def match(self, text: str, chars: "Sequence[float] | None" = None,
              max_distance: int = 2) -> Match | None:
        """Best-effort match of an OCR read to a plate on file.

        `chars` are per-character confidences aligned with `text` (optional)."""
        read = clean_plate(text)
        if not read:
            return None
        if read in self._by_key:
            return Match(self._by_key[read], "exact", read, 0)
        fixed = correct_plate(read)
        if fixed in self._by_key:
            return Match(self._by_key[fixed], "corrected", read, sum(a != b for a, b in zip(read, fixed)))
        for cand_read in dict.fromkeys((read, fixed)):
            hit = self._near(cand_read, max_distance)
            if hit and self._snap_allowed(read, fixed, hit, chars):
                return Match(self._by_key[hit], "near", read, _edit_distance(read, hit))
        return None

    def _snap_allowed(self, read: str, fixed: str, hit: str, chars) -> bool:
        """Whether a near match may replace the read. Every character it changes must be one
        the scanner was unsure of, a lookalike of the listed one it was not quite sure of, or
        one it read as impossible for the plate's shape (a letter where a digit belongs, which
        format repair had to change): those are damaged, the others are evidence of a
        different plate."""
        if len(read) != len(hit):
            return True  # a missing/extra character is a read error by construction
        if not chars or len(chars) != len(read):
            return True  # no per-character evidence: fall back to the unique match

        def damaged(i: int) -> bool:
            if chars[i] < self.CHAR_SNAP_BELOW or read[i] != fixed[i]:
                return True
            return chars[i] < self.LOOKALIKE_SNAP_BELOW and read[i] in lookalike_class(hit[i])

        return all(damaged(i) for i in range(len(read)) if read[i] != hit[i])

    def _near(self, read: str, max_distance: int) -> str | None:
        n = len(read)
        # one wrong character
        if n == LETTER_SLOTS + DIGIT_SLOTS:
            cands: set[str] = set()
            for i in range(n):
                cands |= self._sub1.get(read[:i] + "?" + read[i + 1:], set())
            if (u := self._unique(cands)):
                return u
        # one character missing
        if n == LETTER_SLOTS + DIGIT_SLOTS - 1:
            if (u := self._unique(self._del1.get(read, set()))):
                return u
        # one extra character
        if n == LETTER_SLOTS + DIGIT_SLOTS + 1:
            cands = set()
            for i in range(n):
                k = read[:i] + read[i + 1:]
                if k in self._by_key:
                    cands.add(k)
            if (u := self._unique(cands)):
                return u
        if max_distance < 2:
            return None
        # two wrong characters
        if n == LETTER_SLOTS + DIGIT_SLOTS:
            cands = set()
            for i in range(n):
                for j in range(i + 1, n):
                    cands |= self._sub2.get(read[:i] + "?" + read[i + 1:j] + "?" + read[j + 1:], set())
            if (u := self._unique(cands)):
                return u
        # a clipped read: the tail or head of exactly one plate
        if 5 <= n < LETTER_SLOTS + DIGIT_SLOTS:
            if (u := self._unique(self._tail.get(read[-5:], set()))):
                return u
            if (u := self._unique(self._head.get(read[:5], set()))):
                return u
        return None

    def __len__(self) -> int:
        return len(self._by_key)

    def records(self) -> Iterable[Record]:
        return self._by_key.values()

    def lookup(self, plate: str) -> Record | None:
        """The plate on file, repairing lookalike characters from the plate's shape (a read)."""
        key = clean_plate(plate)
        if not key:
            return None
        return self._by_key.get(key) or self._by_key.get(correct_plate(key))

    def lookup_exact(self, plate: str) -> Record | None:
        """The plate on file with exactly these characters. For plates people type: RCKW38B
        is what they mean, never RCKW-388 on the list."""
        return self._by_key.get(clean_plate(plate))

    def lookup_many(self, plates: list[str]) -> list[Record | None]:
        return [self.lookup(p) for p in plates]


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]
