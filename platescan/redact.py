"""Secrets stay on the server: what an API response may show of a camera source or a webhook.

A camera URL often carries a password (rtsp://admin:pass@host/...) and a webhook address a
token, so responses show them masked. The masked value is stable, so a form that sends it
back unchanged means "keep what is stored" (see is_masked_echo).
"""
from __future__ import annotations

from urllib.parse import urlsplit

MASK = "•••"


def _userinfo_split(source: str) -> tuple[str, str, str] | None:
    """(scheme://, userinfo, rest from the host on) for a URL with userinfo, else None."""
    sep = source.find("://")
    if sep <= 0:
        return None
    head, rest = source[:sep + 3], source[sep + 3:]
    # The last "@" before any query or fragment: a password may hold "@" or "/" unencoded, and
    # a path with an "@" in it is only masked too much, never too little.
    end = len(rest)
    for ch in "?#":
        i = rest.find(ch)
        if i != -1:
            end = min(end, i)
    at = rest.rfind("@", 0, end)
    if at == -1:
        return None
    return head, rest[:at], rest[at + 1:]


def mask_source(source) -> str:
    """A camera source as responses show it: rtsp://admin:•••@host/path (a user name alone,
    which may itself be a token, becomes •••). Device indexes and paths are shown as they are."""
    if source is None:
        return source
    source = str(source)
    parts = _userinfo_split(source)
    if parts is None:
        return source
    head, userinfo, rest = parts
    user, has_password, _ = userinfo.partition(":")
    shown = f"{user}:{MASK}" if has_password and user else MASK
    return f"{head}{shown}@{rest}"


def mask_text(text, source) -> str | None:
    """`text` (an error message, say) with every copy of `source` replaced by its masked form."""
    if not text or not source:
        return text
    source = str(source)
    masked = mask_source(source)
    if masked == source:
        return text
    return text.replace(repr(source), repr(masked)).replace(source, masked)


def is_masked_echo(sent, stored) -> bool:
    """The client sent back what a response showed it (the masked value), not a new one."""
    return bool(stored) and isinstance(sent, str) and MASK in sent and sent.strip() == mask_source(stored)


def webhook_shown(url: str | None) -> str:
    """A webhook address as responses show it: scheme://host/… (its path and query, where a
    token usually rides, are never shown)."""
    if not url:
        return ""
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        port = f":{u.port}" if u.port else ""
    except ValueError:
        return MASK
    if not u.scheme or not host:
        return MASK
    if ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}{port}/…"


def is_webhook_echo(sent, stored) -> bool:
    return bool(stored) and isinstance(sent, str) and sent.strip() == webhook_shown(stored)
