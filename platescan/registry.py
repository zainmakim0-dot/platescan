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

from . import formats
from .formats import TO_DIGIT, TO_LETTER, lookalike_class  # noqa: F401 (re-exported)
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


def match_any(registry, text: str, chars=None, regions=None):
    """Use registry.match() when available, else wrap an exact lookup."""
    m = getattr(registry, "match", None)
    if m is not None:
        return m(text, chars, regions=regions) if regions is not None else m(text, chars)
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
# CSV-backed registry: plates with an ID and special code.
# ---------------------------------------------------------------------------

DEFAULT_REGIONS = ("CA-ON",)  # store.DEFAULT_SETTINGS["home_regions"]


def correct_plate(text: str, chars=(), regions=DEFAULT_REGIONS) -> str:
    """Fix letter/digit confusions using the home regions' plate shapes (formats.resolve)."""
    return formats.resolve(text, chars or (), regions or DEFAULT_REGIONS).key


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


def _deletes(key: str, depth: int) -> set[str]:
    """`key` with up to `depth` characters removed (key itself included)."""
    out, frontier = {key}, {key}
    for _ in range(depth):
        frontier = {k[:i] + k[i + 1:] for k in frontier for i in range(len(k))}
        out |= frontier
    return out


def _align(a: str, b: str) -> list[tuple]:
    """One cheapest edit script turning read `a` into plate `b`: ("pair", i, j) for an aligned
    character (same or substituted), ("extra", i) for a read character the plate lacks, and
    ("missing", i, j) for plate character j absent from the read before read position i."""
    n, m = len(a), len(b)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
    ops, i, j = [], n, m
    while i or j:
        if i and j and d[i][j] == d[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            ops.append(("pair", i - 1, j - 1)); i -= 1; j -= 1
        elif i and d[i][j] == d[i - 1][j] + 1:
            ops.append(("extra", i - 1)); i -= 1
        else:
            ops.append(("missing", i, j - 1)); j -= 1
    return ops[::-1]


class CsvRegistry:
    """Loads `data/plates.csv` (id, plate, special_code) into memory.

    Exact lookups are dictionary hits (well under a microsecond). `match()` also
    repairs reads damaged by rain, blur, or a cheap camera: one wrong, missing, or
    extra character, two wrong characters, or a read clipped at an edge, is snapped to the
    list entry it fits, when that entry is the only one that close (counting every kind of
    edit) and the scanner's own confidences say the changed characters were damaged.
    Ambiguous reads are never guessed.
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
    # Symmetric deletion: two plates within edit distance 2 always share a string made by
    # removing at most 2 characters from each, so this index finds every plate that close.
    MAX_DISTANCE = 2

    def _build_fuzzy_index(self) -> None:
        from collections import defaultdict
        self._dels: dict[str, set[str]] = defaultdict(set)
        for key in self._by_key:
            for v in _deletes(key, self.MAX_DISTANCE):
                self._dels[v].add(key)

    def _neighbours(self, read: str, max_distance: int) -> dict[str, int]:
        found: set[str] = set()
        for v in _deletes(read, max_distance):
            found |= self._dels.get(v, set())
        out = {}
        for key in found:
            if abs(len(key) - len(read)) <= max_distance:
                dist = _edit_distance(read, key)
                if dist <= max_distance:
                    out[key] = dist
        return out

    # A substitution is only snapped when the scanner was not sure of every character it
    # replaces. A confident read that is a character away from a plate on file is more likely
    # a different plate than a misread: AXJL-555 on a car must not become AXJL-595 on the list
    # because the reader was unsure of the L.
    CHAR_SNAP_BELOW = 0.95
    # A lookalike (M for N, S for 5, B for 8, ...) is the reader's commonest mistake even when
    # it is fairly sure: one may still be changed under this. 5 for 9 is not a lookalike.
    LOOKALIKE_SNAP_BELOW = 0.99
    # A read clipped at the plate's edge must keep at least this many characters.
    MIN_CLIPPED = 5

    def match(self, text: str, chars: "Sequence[float] | None" = None,
              max_distance: int = 2, regions=None) -> Match | None:
        """Best-effort match of an OCR read to a plate on file.

        `chars` are per-character confidences aligned with `text` (optional; without them every
        character counts as possibly damaged). `regions` are the home regions whose plate shapes
        repair letter/digit slips and decide whether the read is already a valid plate."""
        read = clean_plate(text)
        if not read:
            return None
        if read in self._by_key:
            return Match(self._by_key[read], "exact", read, 0)
        regions = tuple(regions or DEFAULT_REGIONS)
        chars = tuple(chars) if chars and len(chars) == len(read) else None
        fixed = formats.resolve(read, chars or (), regions).key
        if fixed != read and fixed in self._by_key:
            changed = [i for i in range(len(read)) if read[i] != fixed[i]]
            if all(self._damaged(read, chars, i, fixed[i]) for i in changed):
                return Match(self._by_key[fixed], "corrected", read, len(changed))
        valid = any(f.fits(read) for _, f in formats._formats(regions))
        max_distance = min(max_distance, self.MAX_DISTANCE)
        for cand in dict.fromkeys((read, fixed)):
            near = self._neighbours(cand, max_distance)
            if not near:
                continue
            best = min(near.values())
            hits = [k for k, dist in near.items() if dist == best]
            if len(hits) != 1:
                return None  # two plates equally close: never guess, nor try a weaker reading
            hit = hits[0]
            if self._snap_allowed(read, cand, hit, chars, valid):
                return Match(self._by_key[hit], "near", read, _edit_distance(read, hit))
        return None

    def _damaged(self, read: str, chars, i: int, want: str) -> bool:
        """Whether read[i] may be changed to `want`: the scanner was unsure of it, or it is a
        lookalike of `want` the scanner was not quite sure of. Without confidences: yes."""
        if chars is None:
            return True
        if chars[i] < self.CHAR_SNAP_BELOW:
            return True
        return chars[i] < self.LOOKALIKE_SNAP_BELOW and read[i] in lookalike_class(want)

    def _unsure(self, chars, i: int) -> bool:
        return chars is None or (0 <= i < len(chars) and chars[i] < self.CHAR_SNAP_BELOW)

    def _snap_allowed(self, read: str, cand: str, hit: str, chars, valid: bool) -> bool:
        """Whether a near match may replace the read. Every character it changes must be
        damaged (see _damaged): the others are evidence of a different plate. A missing or extra
        character needs the same evidence: the read is not a valid plate in a home format, or a
        character next to the gap (or the extra one) was unsure. `cand` is the read or its
        format repair (same length); a repaired character must be damaged too."""
        ops = _align(cand, hit)
        extra = [op for op in ops if op[0] == "extra"]
        missing = [op for op in ops if op[0] == "missing"]
        subs = [op for op in ops if op[0] == "pair" and read[op[1]] != hit[op[2]]]
        # The shapes of damage a camera produces; anything else is a different plate.
        if len(extra) > 1 or (extra and (missing or subs)):
            return False
        if missing:
            n = len(cand)
            at_edge = all(op[1] in (0, n) for op in missing)
            if len(missing) > 1 or subs:
                if not at_edge or n < self.MIN_CLIPPED:
                    return False
            if len(missing) + len(subs) > 2:
                return False
        if not all(self._damaged(read, chars, i, hit[j]) for _, i, j in subs):
            return False
        if valid:
            for op in extra:
                if not self._unsure(chars, op[1]):
                    return False
            for _, i, j in missing:
                # the gap may sit anywhere in a run of the missing character (DSM012 lacks
                # either M of DSMM-012): its neighbours are every character of that run, plus one
                lo, hi = i, i
                while lo > 0 and cand[lo - 1] == hit[j]:
                    lo -= 1
                while hi < len(cand) and cand[hi] == hit[j]:
                    hi += 1
                if not any(self._unsure(chars, k) for k in range(lo - 1, hi + 1)):
                    return False
        return True

    def __len__(self) -> int:
        return len(self._by_key)

    def records(self) -> Iterable[Record]:
        return self._by_key.values()

    def lookup(self, plate: str, regions=None) -> Record | None:
        """The plate on file, repairing lookalike characters from the home regions' plate
        shapes (a read)."""
        key = clean_plate(plate)
        if not key:
            return None
        return self._by_key.get(key) or self._by_key.get(correct_plate(key, (), regions))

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
