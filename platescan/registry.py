"""Simulated vehicle registry.

There is no real database here. Every plate gets a deterministic, made-up record
derived from a hash of its text, so the same plate always "runs" the same way.
Lookups are dictionary hits after the first call: microseconds, not milliseconds.
Swap `MockRegistry` for a real client that implements `Registry` when you have one.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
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
