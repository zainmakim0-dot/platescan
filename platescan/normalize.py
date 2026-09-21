"""Clean up raw OCR output into a comparable plate string."""
import re
from collections.abc import Sequence

_KEEP = re.compile(r"[^A-Z0-9]")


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
