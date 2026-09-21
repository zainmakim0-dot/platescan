"""Simulated vehicle registry.

There is no real database here. Every plate gets a deterministic, made-up record
derived from a hash of its text, so the same plate always "runs" the same way.
Lookups are dictionary hits after the first call: microseconds, not milliseconds.
Swap `MockRegistry` for a real client that implements `Registry` when you have one.
"""
from __future__ import annotations

import csv
import hashlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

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
    def lookup_many(self, plates: list[str]) -> list[Record | None]: ...


# Fixed records for plates used in demos and tests.
SEED: dict[str, Record] = {
    "5AU5341": Record("5AU5341", "clear", "Skoda", "Citigo", "Silver", 2015, "2027-03", NOTES["clear"]),
}


class MockRegistry:
    """Deterministic fake registry with an in-memory cache."""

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
# What the OCR tends to output in the wrong slot -> what it should be there.
TO_LETTER = {"0": "O", "1": "I", "8": "B", "5": "S", "2": "Z", "6": "G", "4": "A", "7": "T"}
TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "B": "8", "S": "5", "Z": "2",
            "G": "6", "A": "4", "T": "7"}


def correct_plate(text: str) -> str:
    """Fix letter/digit confusions using the plate's fixed shape (4 letters, 3 digits)."""
    key = clean_plate(text)
    if len(key) != LETTER_SLOTS + DIGIT_SLOTS:
        return key
    head = "".join(TO_LETTER.get(c, c) for c in key[:LETTER_SLOTS])
    tail = "".join(TO_DIGIT.get(c, c) for c in key[LETTER_SLOTS:])
    return head + tail


class CsvRegistry:
    """Loads `data/plates.csv` (id, plate, special_code) into memory.

    Lookups are exact dictionary hits after normalising and correcting the
    read text, so they cost well under a microsecond each.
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

    def __len__(self) -> int:
        return len(self._by_key)

    def records(self) -> Iterable[Record]:
        return self._by_key.values()

    def lookup(self, plate: str) -> Record | None:
        key = clean_plate(plate)
        if not key:
            return None
        return self._by_key.get(key) or self._by_key.get(correct_plate(key))

    def lookup_many(self, plates: list[str]) -> list[Record | None]:
        return [self.lookup(p) for p in plates]


DEFAULT_CSV = Path(__file__).resolve().parent.parent / "data" / "plates.csv"


def default_registry() -> Registry:
    """The CSV list if it exists, otherwise the generated mock."""
    return CsvRegistry(DEFAULT_CSV) if DEFAULT_CSV.exists() else MockRegistry()
