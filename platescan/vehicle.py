"""Vehicle details for a plate via the Auto.dev Plate-to-VIN API.

Auto.dev is US-only and needs a two-letter state. The key is read from the
PLATE_API_KEY environment variable (a `.env` file in the project root is loaded
automatically). Results, including misses, are cached in memory so a plate is
only ever billed once per run.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

import httpx
from dotenv import load_dotenv

from .normalize import clean_plate

_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_ROOT / ".env")


def _key_from_file() -> str:
    """Fallback: a plain `apikey.txt` in the project root holding just the key."""
    f = _ROOT / "apikey.txt"
    if f.exists():
        text = f.read_text().strip().splitlines()
        if text:
            return text[0].strip().removeprefix("PLATE_API_KEY=").strip().strip('"').strip("'")
    return ""

BASE_URL = "https://api.auto.dev/plate"


@dataclass(frozen=True)
class VehicleInfo:
    plate: str
    state: str
    vin: str | None
    year: int | None
    make: str | None
    model: str | None
    trim: str | None
    color: str | None  # Auto.dev does not document a color field; filled when present

    def to_dict(self) -> dict:
        return asdict(self)


class VehicleLookup(Protocol):
    def lookup(self, plate: str, state: str | None = None) -> VehicleInfo | None: ...


class AutoDevLookup:
    def __init__(self, api_key: str, default_state: str = "CA", timeout: float = 4.0,
                 client: httpx.Client | None = None) -> None:
        if not api_key:
            raise ValueError("Auto.dev API key is empty")
        self.default_state = default_state.upper()
        self._client = client or httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout,
        )
        self._cache: dict[tuple[str, str], VehicleInfo | None] = {}
        self.calls = 0

    def lookup(self, plate: str, state: str | None = None) -> VehicleInfo | None:
        key = clean_plate(plate)
        st = (state or self.default_state).upper()
        if not key:
            return None
        ck = (st, key)
        if ck in self._cache:
            return self._cache[ck]
        self.calls += 1
        info: VehicleInfo | None = None
        try:
            r = self._client.get(f"{BASE_URL}/{st}/{key}")
            if r.status_code == 200:
                info = self._parse(r.json(), key, st)
            elif r.status_code in (401, 403, 402):
                msg = "Auto.dev rejected the API key"
                try:
                    msg = r.json().get("message") or msg
                except ValueError:
                    pass
                raise PermissionError(f"Auto.dev: {msg}")
            # 404 / 422 etc: no record for this plate -> None
        except httpx.HTTPError:
            return None  # network problem: don't cache, try again next time
        self._cache[ck] = info
        return info

    @staticmethod
    def _parse(body: dict, plate: str, state: str) -> VehicleInfo | None:
        # Auto.dev nests differently across versions; look in the obvious places.
        d = body.get("data", body) if isinstance(body, dict) else {}
        if isinstance(d, list):
            d = d[0] if d else {}
        if not isinstance(d, dict) or not any(k in d for k in ("vin", "make", "model")):
            return None
        color = d.get("color") or d.get("exteriorColor") or (d.get("colors") or [{}])[0].get("name") \
            if isinstance(d.get("colors"), list) else d.get("color") or d.get("exteriorColor")
        year = d.get("year")
        try:
            year = int(year) if year is not None else None
        except (TypeError, ValueError):
            year = None
        return VehicleInfo(
            plate=plate, state=state, vin=d.get("vin"), year=year,
            make=d.get("make"), model=d.get("model"), trim=d.get("trim"), color=color,
        )


def default_vehicle_lookup() -> VehicleLookup | None:
    """AutoDevLookup if PLATE_API_KEY is set, else None (feature off)."""
    key = os.environ.get("PLATE_API_KEY", "").strip() or _key_from_file()
    if not key or key == "your-key-here":
        return None
    return AutoDevLookup(key, default_state=os.environ.get("PLATE_API_STATE", "CA"))
