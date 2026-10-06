"""Which hosts a camera URL may point at, checked when it is saved and before every open.

A camera URL set from the web could otherwise point platescan at this network's link-local
services (169.254.169.254 serves cloud credentials) or other addresses that aren't cameras.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import threading
from urllib.parse import urlsplit

from .redact import UnclearUrl, parse_url

NOT_ALLOWED = "This camera's address isn't allowed."
COULDNT_CONNECT = "couldn't connect: the camera's name doesn't resolve"
RESOLVE_TIMEOUT_S = 2.0
getaddrinfo = socket.getaddrinfo  # tests replace this, never socket.getaddrinfo itself
_NUMERIC_HOST = re.compile(r"[0-9a-fx.]+", re.IGNORECASE)


def _bad_address(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


def resolve(host: str) -> list[str] | None:
    """The addresses `host` resolves to, or None when it doesn't resolve within
    RESOLVE_TIMEOUT_S (looked up in a daemon thread: getaddrinfo has no timeout of its own)."""
    out: list = []

    def run():
        try:
            out.append([ai[4][0] for ai in getaddrinfo(host, None)])
        except (OSError, UnicodeError, ValueError):
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(RESOLVE_TIMEOUT_S)
    return out[0] if out else None


FORBIDDEN, UNRESOLVED = "forbidden", "unresolved"


def host_problem(host: str) -> str | None:
    """FORBIDDEN for a camera host that must not be used: 0.0.0.0, link-local (cloud metadata
    services live at 169.254.169.254), multicast or reserved, written literally or resolved by
    name; UNRESOLVED for a name that doesn't resolve (within RESOLVE_TIMEOUT_S); else None."""
    bare = host.split("%")[0]  # an IPv6 zone (fe80::1%en0)
    try:
        return FORBIDDEN if _bad_address(ipaddress.ip_address(bare)) else None
    except ValueError:
        pass
    # 2852039166, 0xA9FEA9FE, 169.254.43518, 0251.0376.0251.0376: ipaddress refuses these, but
    # inet_aton (and so the socket libraries) accepts them. Only a plain dotted quad is a number.
    if _NUMERIC_HOST.fullmatch(bare) and any(ch.isdigit() for ch in bare):
        return FORBIDDEN
    addresses = resolve(bare)
    if addresses is None:
        return UNRESOLVED
    for a in addresses:
        try:
            if _bad_address(ipaddress.ip_address(a.split("%")[0])):
                return FORBIDDEN
        except ValueError:
            continue
    return None


def forbidden_host(host: str) -> bool:
    """Saving a camera from the web: a forbidden host is refused. A name that doesn't resolve
    is allowed: a camera on a network that isn't reachable yet can still be added, because
    connect_problem runs the same check again before every open."""
    return host_problem(host) == FORBIDDEN


def url_host(source: str) -> str | None:
    """The host of a URL source as parse_url reads it; for a URL only the CLI could have stored
    (parse_url refuses it), as urlsplit reads it. None for a file or device."""
    if "://" not in str(source):
        return None
    try:
        return parse_url(source).host
    except UnclearUrl:
        try:
            return urlsplit(source).hostname or None
        except ValueError:
            return None


def connect_problem(source) -> str | None:
    """Run right before anything opens a URL source (a camera's watcher, every reconnect, a
    probe, open_problem's HTTP look): why it must not be opened now, or None.

    This is what makes allowing an unresolvable name at save time safe: a name that later
    resolves to a link-local address is refused here. Limit: OpenCV/FFmpeg resolve the name
    again themselves and can't be handed the address checked here, so a DNS answer that
    changes within that moment (rebinding) is not caught."""
    host = url_host(source) if isinstance(source, str) else None
    if host is None:
        return None
    problem = host_problem(host)
    if problem == FORBIDDEN:
        return NOT_ALLOWED
    if problem == UNRESOLVED:
        return COULDNT_CONNECT
    return None
