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


def _key_from_file(name: str = "apikey.txt") -> str:
    """Fallback: a plain text file in the project root holding just the key."""
    f = _ROOT / name
    if f.exists():
        text = f.read_text().strip().splitlines()
        if text:
            return text[0].strip().removeprefix("PLATE_API_KEY=").strip().strip('"').strip("'")
    return ""

BASE_URL = "https://api.auto.dev/plate"
CARSXE_URL = "https://api.carsxe.com/v2/platedecoder"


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
    display_name = "Auto.dev"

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


class CarsXELookup:
    """CarsXE plate decoder. Free Sandbox plan: 100 calls, lifetime.

    GET https://api.carsxe.com/v2/platedecoder?key=..&plate=..&state=..&country=..
    Covers the US plus 50+ countries incl. Canada (state = province code, e.g. ON).
    """
    display_name = "CarsXE"

    def __init__(self, api_key: str, default_state: str = "CA", default_country: str = "US",
                 timeout: float = 6.0, client: httpx.Client | None = None) -> None:
        if not api_key:
            raise ValueError("CarsXE API key is empty")
        self._key = api_key
        self.default_state = default_state.upper()
        self.default_country = default_country.upper()
        self._client = client or httpx.Client(timeout=timeout)
        self._cache: dict[tuple[str, str, str], VehicleInfo | None] = {}
        self.calls = 0

    def lookup(self, plate: str, state: str | None = None, country: str | None = None) -> VehicleInfo | None:
        key = clean_plate(plate)
        st = (state or self.default_state).upper()
        co = (country or self.default_country).upper()
        if not key:
            return None
        ck = (co, st, key)
        if ck in self._cache:
            return self._cache[ck]
        self.calls += 1
        try:
            r = self._client.get(CARSXE_URL, params={"key": self._key, "plate": key, "state": st, "country": co})
        except httpx.HTTPError:
            return None  # network problem: don't cache
        if r.status_code in (401, 402, 403, 429):
            msg = f"CarsXE returned {r.status_code}"
            try:
                body = r.json()
                msg = body.get("message") or body.get("error") or msg
            except ValueError:
                pass
            # shown in Settings; an error that quotes the key must not show it there
            raise PermissionError(f"CarsXE: {str(msg).replace(self._key, '…')}")
        info: VehicleInfo | None = None
        if r.status_code == 200:
            try:
                body = r.json()
            except ValueError:
                body = {}
            if isinstance(body, dict) and body.get("success", True) and (body.get("make") or body.get("vin")):
                year = body.get("year")
                try:
                    year = int(year) if year not in (None, "") else None
                except (TypeError, ValueError):
                    year = None
                info = VehicleInfo(plate=key, state=st, vin=body.get("vin"), year=year, make=body.get("make"),
                                   model=body.get("model"), trim=body.get("trim"), color=body.get("color"))
        self._cache[ck] = info
        return info


def provider_name(lookup) -> str | None:
    """The provider's name as people know it ("Auto.dev", "CarsXE"); None when lookups are off."""
    if lookup is None:
        return None
    return getattr(lookup, "display_name", None) or type(lookup).__name__


def configured_provider(svc) -> str | None:
    """The lookup provider this server is set up with, whether or not it is answering: a key
    the provider refused is still configured, and lookups resume with the next start."""
    return provider_name(getattr(svc, "vehicle_lookup", None) or getattr(svc, "vehicle_lookup_refused", None))


def default_vehicle_lookup() -> VehicleLookup | None:
    """Pick a provider from the environment / key files. None means the feature is off.

    VEHICLE_PROVIDER=carsxe|autodev (default: whichever key is present, CarsXE first).
    Keys: CARSXE_API_KEY or carsxe_key.txt; PLATE_API_KEY or apikey.txt (Auto.dev).
    Location: PLATE_STATE (default CA), PLATE_COUNTRY (default US).
    """
    state = os.environ.get("PLATE_STATE", os.environ.get("PLATE_API_STATE", "CA"))
    country = os.environ.get("PLATE_COUNTRY", "US")
    carsxe_key = os.environ.get("CARSXE_API_KEY", "").strip() or _key_from_file("carsxe_key.txt")
    autodev_key = os.environ.get("PLATE_API_KEY", "").strip() or _key_from_file("apikey.txt")
    if autodev_key == "your-key-here":
        autodev_key = ""
    provider = os.environ.get("VEHICLE_PROVIDER", "").lower() or ("carsxe" if carsxe_key else "autodev" if autodev_key else "")
    if provider == "carsxe" and carsxe_key:
        return CarsXELookup(carsxe_key, default_state=state, default_country=country)
    if provider == "autodev" and autodev_key:
        return AutoDevLookup(autodev_key, default_state=state)
    return None
