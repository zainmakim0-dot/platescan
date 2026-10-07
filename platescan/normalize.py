"""Clean up raw OCR output into a comparable plate string."""
import re
import unicodedata
from collections.abc import Sequence

_KEEP = re.compile(r"[^A-Z0-9]")
MAX_PATTERN = 16  # a watchlist pattern longer than any plate (with room for wildcards) is a typo


def clean_plate(text: str) -> str:
    """Uppercase and keep only letters and digits. OCR pads with '_'; drop it."""
    return _KEEP.sub("", text.upper())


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
    text = unicodedata.normalize("NFKC", raw or "").upper()
    out = []
    for ch in text:
        if ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch in "*?":
            out.append(ch)
        elif ch.isalnum():
            raise ValueError("Use only letters A-Z, digits 0-9, * and ? in a plate pattern.")
    pattern = "".join(out)
    if not pattern.strip("*?"):
        raise ValueError("Enter a plate or a pattern with at least one letter or digit.")
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"A plate pattern can be at most {MAX_PATTERN} characters.")
    return pattern
