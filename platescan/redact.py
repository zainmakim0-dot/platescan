"""Secrets stay on the server: what an API response may show of a camera source or a webhook.

A camera URL often carries a password (rtsp://admin:pass@host/...) and a webhook address a
token, so responses show them masked. The masked value is stable, so a form that sends it
back unchanged means "keep what is stored" (see is_masked_echo).
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import unquote_plus, urlsplit

MASK = "•••"

# -- reading a camera URL one way only ------------------------------------------------------
# The web API validates a camera URL and OpenCV/FFmpeg then opens it: if the two read a
# different host out of it (backslashes, spaces, several "@", junk after "[...]"), the check
# means nothing. So a URL is read by parse_url below, strictly, and anything it can't read in
# exactly one way is refused rather than interpreted. Masking uses the same reading.
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DNS_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*\.?")
_HOSTPORT = re.compile(r"(?P<host>[^:\[\]]+)(?::(?P<port>[0-9]{1,5}))?")
_HOSTPORT6 = re.compile(r"\[(?P<host>[0-9A-Fa-f:.]+)\](?::(?P<port>[0-9]{1,5}))?")
_DOTTED_QUAD = re.compile(r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(?:\.(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}")

AMBIGUOUS_CHARS = "A camera address can't contain spaces, control characters or backslashes."
SEVERAL_AT = ("A camera address can hold only one @ before the host. Write an @ in a user name or "
              "password as %40.")
PERCENT_HOST = "A camera address can't have %-encoded characters in its host."
BAD_URL_HOST = ("The camera address needs a plain host: a name like cam.local, an IPv4 address "
                "like 192.168.1.20, or an IPv6 address in [brackets].")


class UnclearUrl(ValueError):
    """A URL that could be read more than one way; str() says what to change."""


@dataclass(frozen=True)
class UrlParts:
    scheme: str            # as written
    userinfo: str | None   # between :// and the @, None without one
    host: str              # the name or address (an IPv6 one without brackets)
    hostport: str          # as written, brackets and port included
    port: int | None
    rest: str              # from the first /, ? or # after the authority (may be "")


def parse_url(source: str) -> UrlParts:
    """A camera URL read strictly; UnclearUrl for anything ambiguous (see above)."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in source):
        raise UnclearUrl(AMBIGUOUS_CHARS)
    sep = source.find("://")
    if sep <= 0 or not _SCHEME.fullmatch(source[:sep]):
        raise UnclearUrl(BAD_URL_HOST)
    scheme, after = source[:sep], source[sep + 3:]
    end = min([i for i in (after.find(c) for c in "/?#") if i != -1], default=len(after))
    authority, rest = after[:end], after[end:]
    if authority.count("@") > 1:
        raise UnclearUrl(SEVERAL_AT)
    userinfo, at, hostport = authority.rpartition("@")
    if "%" in hostport:
        raise UnclearUrl(PERCENT_HOST)
    m = _HOSTPORT6.fullmatch(hostport) or _HOSTPORT.fullmatch(hostport)
    if m is None:
        raise UnclearUrl(BAD_URL_HOST)
    host = m["host"]
    if hostport.startswith("["):
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise UnclearUrl(BAD_URL_HOST) from None
    elif not (_DOTTED_QUAD.fullmatch(host) or _DNS_HOST.fullmatch(host)):
        raise UnclearUrl(BAD_URL_HOST)
    port = int(m["port"]) if m["port"] else None
    if port is not None and not 0 < port < 65536:
        raise UnclearUrl(BAD_URL_HOST)
    return UrlParts(scheme, userinfo if at else None, host, hostport, port, rest)


# Query keys whose values are credentials on many IP cameras (snapshot.cgi?user=admin&pwd=...).
SECRET_KEYS = {"user", "username", "usr", "login", "pwd", "pass", "passwd", "password", "token",
               "access_token", "auth", "key", "apikey", "api_key", "secret", "sig", "signature", "code"}


def _userinfo_split(source: str) -> tuple[str, str, str] | None:
    """(scheme://, userinfo, rest from the host on) for a URL with userinfo, else None.

    A URL parse_url reads, with no "@" after its host, is split exactly as it reads it.
    Anything else (a source stored by the CLI or before the web checks existed, or an "@"
    later on that may be the end of a password with "/" in it) is split at the last "@": a password may hold
    "@", "/", "?" or "#" unencoded, and a path or query with an "@" in it is only masked too
    much, never too little."""
    try:
        p = parse_url(source)
    except UnclearUrl:
        p = None
    if p is not None and "@" not in p.rest:
        if p.userinfo is None:
            return None
        return f"{p.scheme}://", p.userinfo, p.hostport + p.rest
    sep = source.find("://")
    if sep <= 0:
        return None
    head, rest = source[:sep + 3], source[sep + 3:]
    at = rest.rfind("@")
    if at == -1:
        return None
    return head, rest[:at], rest[at + 1:]


def _mask_query(rest: str) -> str:
    """`rest` (host, path, query, fragment) with the values of credential-like query keys masked."""
    q = rest.find("?")
    if q == -1:
        return rest
    frag = rest.find("#", q)
    query, tail = (rest[q + 1:frag], rest[frag:]) if frag != -1 else (rest[q + 1:], "")
    parts = []
    for part in query.split("&"):
        key, eq, value = part.partition("=")
        if eq and value and unquote_plus(key).strip().lower() in SECRET_KEYS:
            part = f"{key}={MASK}"
        parts.append(part)
    return f"{rest[:q + 1]}{'&'.join(parts)}{tail}"


def mask_source(source) -> str:
    """A camera source as responses show it: rtsp://admin:•••@host/path (a user name alone,
    which may itself be a token, becomes •••), and the values of credential-like query keys
    (?user=•••&pwd=•••) masked too. Device indexes and paths are shown as they are."""
    if source is None:
        return source
    source = str(source)
    if "://" not in source:
        return source
    parts = _userinfo_split(source)
    if parts is None:
        sep = source.find("://") + 3
        return source[:sep] + _mask_query(source[sep:])
    head, userinfo, rest = parts
    user, has_password, _ = userinfo.partition(":")
    shown = f"{user}:{MASK}" if has_password and user else MASK
    return f"{head}{shown}@{_mask_query(rest)}"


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
