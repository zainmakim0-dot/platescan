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
