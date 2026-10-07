"""Clean up raw OCR output into a comparable plate string."""
import unicodedata
from collections.abc import Sequence

MAX_PATTERN = 16  # a watchlist pattern longer than any plate (with room for wildcards) is a typo


def plate_key(text: str, wildcards: bool = False) -> tuple[str, bool]:
    """The one normaliser for plate text, used for reads, typed corrections, search keys and
    watchlist patterns: (key, lost).

    1. NFKC (a full-width ＡＢＣ１２３ from an input method is ABC123).
    2. Keep only ASCII letters and digits (and * ? when `wildcards`), BEFORE upper-casing, so
       upper() can never turn a non-ASCII letter into A-Z (ı -> I, ß -> SS).
    3. Upper-case. Separators (spaces, dashes, dots, OCR's '_' padding) are dropped.

    `lost` is True when a letter or digit outside A-Z/0-9 was dropped (an accented letter, ß,
    ı, another script): the key then no longer says what was typed, and callers that take
    typed text refuse it."""
    text = text or ""
    if not text.isascii():  # OCR output is ASCII: the hot path skips NFKC
        text = unicodedata.normalize("NFKC", text)
    out, lost = [], False
    for ch in text:
        if ch.isascii() and (ch.isalnum() or (wildcards and ch in "*?")):
            out.append(ch)
        elif ch.isalnum():
            lost = True
    return "".join(out).upper(), lost


SEARCH_NEEDS = "Search with letters and digits."


def searchable(q: str) -> bool:
    """A search that names a plate: blank (no plate filter), or with at least one letter or
    digit left after normalising. Emoji, '%' or a lone '*' would otherwise match everything."""
    if not (q or "").strip():
        return True
    key, _lost = plate_key(q, wildcards=True)
    return any(ch.isalnum() for ch in key)


def clean_plate(text: str) -> str:
    """Uppercase and keep only letters A-Z and digits (plate_key without the flag)."""
    return plate_key(text)[0]


def confidence_score(conf: float | Sequence[float]) -> float:
    """Collapse per-character confidences to one number.

    The weakest character decides whether the whole plate can be trusted,
    so use the minimum rather than the mean.
    """
    if isinstance(conf, (int, float)):
        return float(conf)
    values = list(conf)
    if not values:
        return 0.0
    return float(min(values))


def plate_pattern(raw: str) -> str:
    """A watchlist pattern as stored and matched: NFKC-normalised (a full-width ＡＢＣ１２３ from
    an input method is ABC123), upper case, letters A-Z, digits and the * ? wildcards; spaces,
    dashes and other separators dropped. ValueError, with a sentence to show, when it holds a
    letter outside A-Z (it could never match a read), no letter or digit at all, or is too long
    (never cut short silently)."""
    pattern, lost = plate_key(raw, wildcards=True)
    if lost:
        raise ValueError("Use only letters A-Z, digits 0-9, * and ? in a plate pattern.")
    if not pattern.strip("*?"):
        raise ValueError("Enter a plate or a pattern with at least one letter or digit.")
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"A plate pattern can be at most {MAX_PATTERN} characters.")
    return pattern
