"""Using platescan from a phone or another computer on your network.

A browser tab on this Mac is always trusted. Anyone else must enter the access code once;
the browser then holds a signed, expiring cookie. The code (in settings) and the signing
secret (data/tls/session.key) stay in data/. Changing the code signs every device out.

Every request must also be addressed (its Host header) to a name platescan answers at, so a
web page that DNS-rebinds its own name to this Mac never reaches a route: without LAN mode
the server only listens on loopback and LoopbackHostOnly accepts loopback names only; in LAN
mode LanHostOnly also accepts this Mac's LAN addresses, <name>.local and --allow-host names
(everyone arriving by those still signs in, which is why --allow-host needs LAN mode).
"""
from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import os
import re
import secrets
import socket
import subprocess
import time
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, quote

import anyio
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: easy to read off a screen
COOKIE = "ps_auth"
LIFETIME = 30 * 86400
ATTEMPTS, WINDOW = 10, 300  # wrong-or-right login tries per address per five minutes
GLOBAL_ATTEMPTS = 100  # ... and from everyone together, so many addresses don't multiply the guesses
MAX_ADDRESSES = 4096  # distinct addresses tracked at once; a new one beyond this waits
PRUNE_EVERY = 30.0  # seconds between sweeps of quiet addresses (1 s while the table is full)
MAX_LOGIN_BODY = 4096
OPEN_PATHS = {"/login", "/favicon.ico"}
OPEN_PREFIXES = ("/static/",)  # the login page's icon and fonts; nothing in it is private
# A request carrying one of these came through a proxy, so its TCP peer says nothing about
# who sent it: a loopback peer then gets no exemption.
FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
                      "via", "cf-connecting-ip", "true-client-ip")
LOOPBACK_NAMES = {"localhost"}
HOSTS_REFRESH_S = 30.0  # LAN mode: how often an unknown Host may trigger a new look at this Mac's addresses
clock = time.monotonic  # the Host allowlist's clock; tests replace this, never time.monotonic itself
# A Host header is a name or a bracketed IPv6 address, then an optional port: nothing else
# (no userinfo, path, list, or bare IPv6).
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST_RE = re.compile(rf"(?:(?P<name>{_LABEL}(?:\.{_LABEL})*)|\[(?P<ip6>[0-9a-f:.]+)\])(?::(?P<port>[0-9]{{1,5}}))?",
                     re.IGNORECASE)
OPENSSL = "openssl"
CERT_DAYS = 825  # the longest validity Apple platforms accept for a TLS server certificate


def new_access_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(8))


def normalize_code(code: str) -> str:
    """What the code check compares: upper case, letters and digits only ("abcd-2345" == "ABCD2345")."""
    return "".join(ch for ch in code.upper() if ch.isascii() and ch.isalnum())


def format_code(code: str) -> str:
    c = normalize_code(code)
    return f"{c[:4]}-{c[4:]}" if len(c) == 8 else c


def canonical_code(code) -> str | None:
    """The stored form of an access code ("abcd-2345" -> "ABCD2345"), or None if it is not
    8 characters from ALPHABET once dashes and spaces are removed."""
    if not isinstance(code, str):
        return None
    c = code.upper().replace("-", "").replace(" ", "")
    return c if len(c) == 8 and all(ch in ALPHABET for ch in c) else None


def load_secret(path: Path) -> bytes:
    """The cookie-signing key, made on first use. Every load makes the key file 0600 and its
    folder 0700 again, in case either was loosened (a copy, a restore, an unzip)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    if path.exists() and len(key := path.read_bytes()) >= 32:
        path.chmod(0o600)
        return key
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    path.chmod(0o600)
    return key


def is_loopback(host: str | None) -> bool:
    """True for a loopback IP address (127.0.0.0/8, ::1, or an IPv4-mapped 127.x)."""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def host_name(value: str | None) -> str | None:
    """The name a Host header addresses, lower case, without brackets or port. None unless the
    header is exactly `name[:port]` or `[IPv6][:port]` with a port up to 65535."""
    m = HOST_RE.fullmatch(value or "")
    if m is None or (m["port"] and int(m["port"]) > 65535):
        return None
    if m["ip6"] is None:
        return m["name"].lower()
    try:
        return str(ipaddress.IPv6Address(m["ip6"]))
    except ValueError:
        return None


def request_host(scope) -> str | None:
    """The request's Host name (see host_name); None when it is missing, malformed or sent twice."""
    values = [v for k, v in scope.get("headers") or () if k.lower() == b"host"]
    return host_name(values[0].decode("latin-1")) if len(values) == 1 else None


def _loopback_name(name: str | None) -> bool:
    return name is not None and (name in LOOPBACK_NAMES or is_loopback(name))


def allowed_host(value: str) -> str:
    """A name given with --allow-host (a bare IPv6 address too), as host_name has it;
    ValueError if it is not a host name."""
    value = value.strip()
    try:
        return str(ipaddress.IPv6Address(value))
    except ValueError:
        pass
    name = host_name(value)
    if name is None:
        raise ValueError(f"{value!r} is not a host name")
    return name


def local_names(addresses: list[str] | None = None) -> set[str]:
    """Names this Mac is reached by from the LAN: its addresses (looked up unless given) and
    <short hostname>.local."""
    names = set(lan_addresses() if addresses is None else addresses)
    if short := socket.gethostname().split(".")[0].lower():
        names.add(f"{short}.local")
    return names


def from_this_mac(conn: HTTPConnection) -> bool:
    """A request made on this Mac to a loopback address, as a browser tab here makes it.

    The TCP peer must be loopback (uvicorn runs with proxy_headers off, so X-Forwarded-For
    can never rewrite it); the request must not carry forwarding headers (a local proxy or
    tunnel would put the whole internet behind 127.0.0.1); and the Host must be a loopback
    name, so a web page that DNS-rebinds its own name to 127.0.0.1 is not trusted.
    """
    peer = conn.client.host if conn.client else None
    if not is_loopback(peer):
        return False
    if any(h in conn.headers for h in FORWARDING_HEADERS):
        return False
    return _loopback_name(request_host(conn.scope))


WRONG_HOST = "platescan only answers at localhost or 127.0.0.1 on the Mac running it."
WRONG_LAN_HOST = ("platescan doesn't answer at this name. Use an address it shows on the Mac running it, "
                  "or start it with --allow-host NAME.")


class LoopbackHostOnly:
    """Without LAN mode: refuse every request whose Host is not a loopback name.

    The server only listens on loopback then, so the peer is always this Mac, but a web page
    can DNS-rebind its own name to 127.0.0.1 and then read and write as a same-origin page.
    Its requests still carry its own name in Host, and that is what this refuses. There is no
    sign-in in this mode, so no other name is ever answered (--allow-host needs LAN mode).
    Pure ASGI.
    """
    message = WRONG_HOST

    def __init__(self, app) -> None:
        self.app = app

    async def allows(self, name: str | None) -> bool:
        return _loopback_name(name)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket") or await self.allows(request_host(scope)):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["path"].startswith("/api/"):
            response = JSONResponse({"detail": self.message}, status_code=403)
        else:
            response = HTMLResponse(f"<!doctype html><title>Wrong address</title><p>{html.escape(self.message)}</p>",
                                    status_code=403)
        await response(scope, receive, send)


class LanHosts:
    """The names LAN mode answers at: loopback names, this Mac's LAN addresses, <short
    hostname>.local and --allow-host names. Looked up when made (with the app, not on its first
    request), again whenever /api/lan is served, and on an unknown name at most every
    HOSTS_REFRESH_S, so a Mac that joins another network is reachable at its new address."""

    def __init__(self, allow_hosts=()) -> None:
        self.extra = frozenset(allowed_host(h) for h in allow_hosts)
        self.refresh()

    def refresh(self, addresses: list[str] | None = None) -> None:
        self.looked = clock()
        self.names = frozenset(local_names(addresses))

    def allows(self, name: str | None) -> bool:
        return name is not None and (_loopback_name(name) or name in self.extra or name in self.names)


class LanHostOnly(LoopbackHostOnly):
    """LAN mode: answer only at LanHosts names; everything else is a 403 before sign-in, so a
    page that DNS-rebinds its name to this Mac can't reach the API or spend the sign-in limit
    everyone shares. An unknown name may trigger a new look (off the event loop, rate-limited)."""
    message = WRONG_LAN_HOST

    def __init__(self, app, hosts: LanHosts) -> None:
        super().__init__(app)
        self.hosts = hosts

    async def allows(self, name: str | None) -> bool:
        if name is None:
            return False
        if self.hosts.allows(name):
            return True
        if clock() - self.hosts.looked < HOSTS_REFRESH_S:
            return False
        self.hosts.looked = clock()  # before the look: requests meanwhile don't start another
        addresses = await anyio.to_thread.run_sync(lan_addresses)
        self.hosts.refresh(addresses)
        return self.hosts.allows(name)


def _limit_key(ip: str) -> str:
    """Rate-limit bucket: the address, or its /64 for IPv6 (one device can hold a whole /64)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped is not None:
            return str(a.ipv4_mapped)
        return str(ipaddress.IPv6Network((a, 64), strict=False))
    return str(a)


class Guard:
    def __init__(self, secret: bytes, code_getter, https: bool = False) -> None:
        self.secret, self.code_getter, self.https = secret, code_getter, https
        self._attempts: dict[str, deque] = {}  # rate-limit bucket -> times of recent tries
        self._everyone: deque = deque()  # times of recent tries from any address
        self._swept = float("-inf")
        self.max_attempts, self.global_attempts, self.max_addresses = ATTEMPTS, GLOBAL_ATTEMPTS, MAX_ADDRESSES

    def _code(self) -> str:
        return normalize_code(self.code_getter() or "")

    def _sig(self, expiry: str, code: str) -> bytes:
        # The code is part of what is signed, so a new code invalidates every cookie.
        return hmac.new(self.secret, f"{expiry}.{code}".encode(), hashlib.sha256).hexdigest().encode()

    def cookie_value(self, now: float | None = None) -> str:
        expiry = str(int((time.time() if now is None else now) + LIFETIME))
        return f"{expiry}.{self._sig(expiry, self._code()).decode()}"

    def valid(self, value: str | None, now: float | None = None) -> bool:
        code = self._code()
        if not code or not value or "." not in value:
            return False
        expiry, sig = value.split(".", 1)
        if not (expiry.isascii() and expiry.isdigit()):
            return False
        if not hmac.compare_digest(sig.encode(), self._sig(expiry, code)):
            return False
        return int(expiry) > (time.time() if now is None else now)

    def check_code(self, code: str | None) -> bool:
        expected = self._code()
        return bool(expected) and hmac.compare_digest(normalize_code(code or "").encode(), expected.encode())

    def allow_attempt(self, ip: str, now: float | None = None) -> bool:
        """Count one sign-in try; False (answer 429) when it is over a limit: per address
        (IPv6 per /64), for everyone together, or for how many addresses are tracked."""
        now = time.time() if now is None else now
        self._maybe_sweep(now)
        while self._everyone and now - self._everyone[0] > WINDOW:
            self._everyone.popleft()
        if len(self._everyone) >= self.global_attempts:
            return False
        key = _limit_key(ip)
        q = self._attempts.get(key)
        if q is None:
            if len(self._attempts) >= self.max_addresses:
                return False
            q = self._attempts[key] = deque()
        while q and now - q[0] > WINDOW:
            q.popleft()
        if len(q) >= self.max_attempts:
            return False
        q.append(now)
        self._everyone.append(now)
        return True

    def _maybe_sweep(self, now: float) -> None:
        # A sweep walks the whole table, so it runs every PRUNE_EVERY seconds (every second
        # while the table is full), never on every try.
        full = len(self._attempts) >= self.max_addresses
        if now - self._swept < (1.0 if full else PRUNE_EVERY):
            return
        self._swept = now
        self._sweep(now)

    def _sweep(self, now: float) -> None:
        for key in [k for k, q in self._attempts.items() if not q or now - q[-1] > WINDOW]:
            del self._attempts[key]


def safe_next(target: str) -> str:
    """A path on this site to return to after signing in; anything else becomes "/"."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in target):  # browsers drop tabs/newlines: "/\t/x" is "//x"
        return "/"
    if target == "/login" or target.startswith(("/login?", "/login/")):
        return "/"
    return target


# The sign-in page's look: the app's "Night drive" (static/app.css), self-contained. It uses
# only the vendored fonts and icon under /static/ (open before sign-in); no script, no CDN.
# The colours are app.css's own values (tests/test_security.py checks they stay the same), so
# scripts/check_contrast.py's ratios hold here too.
LOGIN_CSS = """
@font-face{font-family:"Barlow";src:url("/static/fonts/barlow-400.woff2") format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:"Barlow";src:url("/static/fonts/barlow-500.woff2") format("woff2");font-weight:500;font-display:swap}
@font-face{font-family:"Barlow Condensed";src:url("/static/fonts/barlow-condensed-700.woff2") format("woff2");font-weight:700;font-display:swap}
:root{color-scheme:dark;--road:#0B1026;--road-2:#131A3A;--road-3:#1B2450;--line:#2A3566;--ink:#E9EDFB;--fog:#9AA6CF;
--amber:#FFB224;--amber-fill:#FFB224;--amber-ink:#1F1400;--stop:#FF4D6A;--xenon:#45D4FF;--dusk:#8B6CFF;
--plate:#F4F0E2;--plate-ink:#1F3B8F;
--stop-text:color-mix(in srgb,var(--stop) 90%,var(--ink));--line-strong:color-mix(in srgb,var(--fog) 58%,var(--line));
--glow-amber:14%;--glow-xenon:13%;--glow-dusk:9%;--grain:.04;--hi:rgba(255,255,255,.07);
--plate-drop:0 3px 10px -3px rgba(0,0,0,.7);--shadow-dialog:0 28px 70px -12px rgba(0,0,0,.7),0 0 0 1px rgba(255,255,255,.03);
--glass:color-mix(in srgb,var(--road-2) 88%,transparent);
--font-body:"Barlow","Helvetica Neue",Arial,system-ui,sans-serif;
--font-display:"Barlow Condensed","Arial Narrow","Helvetica Neue",sans-serif;
--ease-out:cubic-bezier(.2,.8,.2,1)}
@media (prefers-color-scheme:light){:root{color-scheme:light;--road:#F3F5FC;--road-2:#FFFFFF;--road-3:#F6F7FE;--line:#DCE1F2;
--ink:#0F1533;--fog:#505A80;--amber:#9A5B00;--stop:#C8233F;--xenon:#006FA8;--dusk:#5B3FD6;
--stop-text:color-mix(in srgb,var(--stop) 92%,var(--ink));--line-strong:color-mix(in srgb,var(--fog) 72%,var(--line));
--glow-amber:7%;--glow-xenon:6%;--glow-dusk:5%;--grain:.05;--hi:rgba(255,255,255,.95);
--plate-drop:0 2px 6px -2px rgba(15,21,51,.3);--shadow-dialog:0 28px 70px -16px rgba(15,21,51,.35)}}
*,*::before,*::after{box-sizing:border-box}
html{background:var(--road)}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:16px;
color:var(--ink);font:15px/1.5 var(--font-body);-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}
/* the night road behind: streetlight bottom left, headlights top right, dusk between; still */
body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;background:
radial-gradient(70vmax 70vmax at 0 100%,color-mix(in srgb,var(--amber-fill) var(--glow-amber),transparent),
color-mix(in srgb,var(--amber-fill) calc(var(--glow-amber)*.62),transparent) 28%,
color-mix(in srgb,var(--amber-fill) calc(var(--glow-amber)*.26),transparent) 56%,transparent),
radial-gradient(64vmax 64vmax at 100% 0,color-mix(in srgb,var(--xenon) var(--glow-xenon),transparent),
color-mix(in srgb,var(--xenon) calc(var(--glow-xenon)*.62),transparent) 28%,
color-mix(in srgb,var(--xenon) calc(var(--glow-xenon)*.26),transparent) 56%,transparent),
radial-gradient(52vmax 38vmax at 50% 46%,color-mix(in srgb,var(--dusk) var(--glow-dusk),transparent),
color-mix(in srgb,var(--dusk) calc(var(--glow-dusk)*.5),transparent) 45%,transparent)}
body::after{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;opacity:var(--grain);
background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E")}
form{position:relative;width:min(400px,100%);display:grid;gap:16px;padding:28px 28px 30px;border:1px solid var(--line);
border-radius:18px;background:radial-gradient(60% 40% at 0 100%,color-mix(in srgb,var(--amber-fill) 9%,transparent),transparent),var(--glass);
background-clip:padding-box;box-shadow:var(--shadow-dialog),inset 0 1px 0 var(--hi);animation:rise .42s var(--ease-out) both}
/* streetlight in the card's bottom corner (under the button only: no text sits on it), and an
   amber light trail along its foot, like the Overview hero's */
form::after{content:"";position:absolute;left:18px;right:18px;bottom:-1px;height:2px;border-radius:2px;pointer-events:none;
background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--amber-fill) 22%,transparent) 30%,color-mix(in srgb,var(--amber-fill) 85%,transparent) 82%,transparent);
box-shadow:0 0 14px 1px color-mix(in srgb,var(--amber-fill) 40%,transparent);transform-origin:0 50%;animation:streak .9s .2s var(--ease-out) both}
.brand{display:flex;align-items:center;gap:10px;margin:0 0 4px;color:var(--ink);font:700 22px/1 var(--font-display);letter-spacing:.015em}
.brand img{width:26px;height:26px;filter:drop-shadow(0 2px 6px color-mix(in srgb,var(--amber-fill) 35%,transparent))}
h1{position:relative;margin:0;padding-bottom:10px;font:700 30px/1.1 var(--font-display);letter-spacing:.01em}
/* the amber streak under the title, like every page's */
h1::after{content:"";position:absolute;left:1px;bottom:0;width:56px;height:3px;border-radius:2px;
background:linear-gradient(90deg,var(--amber-fill),color-mix(in srgb,var(--amber-fill) 0%,transparent));
box-shadow:0 0 10px color-mix(in srgb,var(--amber-fill) 55%,transparent);transform-origin:0 50%;
animation:streak .7s .12s var(--ease-out) both}
p{margin:0;color:var(--fog)}
.err{display:flex;align-items:center;gap:8px;padding:8px 12px;border-radius:10px;font-weight:500;
background:color-mix(in srgb,var(--stop) 16%,transparent);color:color-mix(in srgb,var(--stop) 70%,var(--ink));
box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--stop) 22%,transparent)}
.err::before{content:"";flex:none;width:7px;height:7px;border-radius:50%;background:var(--stop);
box-shadow:0 0 8px color-mix(in srgb,var(--stop) 70%,transparent)}
/* the access code is typed onto a plate; its rivets sit well inside the plate's rim, clear of
   the rim ring and the focus outline around it */
.plate{position:relative;display:block;margin-top:4px}
.plate::before,.plate::after{content:"";position:absolute;top:10px;width:5px;height:5px;border-radius:50%;z-index:1;pointer-events:none;
background:radial-gradient(circle at 35% 30%,#ffffff 0 18%,#b7b09a 55%,#7a7461 100%)}
.plate::before{left:24%}.plate::after{right:24%}
.code{display:block;width:100%;margin:0;padding:16px 8px 12px;border:0;border-radius:10px;
font:700 34px/1.1 var(--font-display);letter-spacing:.16em;text-transform:uppercase;text-align:center;color:var(--plate-ink);
background:linear-gradient(180deg,rgba(255,255,255,.55),rgba(255,255,255,0) 38%,rgba(0,0,0,0) 70%,rgba(31,59,143,.06)),var(--plate);
box-shadow:inset 0 0 0 2px color-mix(in srgb,var(--plate-ink) 26%,var(--plate)),inset 0 -1px 0 2px rgba(31,59,143,.06),var(--plate-drop)}
.code::placeholder{color:color-mix(in srgb,var(--plate-ink) 75%,var(--plate));opacity:1}
button{position:relative;margin-top:4px;padding:14px;border:1px solid color-mix(in srgb,var(--amber-fill) 70%,#000);border-radius:10px;
font:700 18px/1 var(--font-display);letter-spacing:.04em;color:var(--amber-ink);cursor:pointer;
background:linear-gradient(180deg,rgba(255,255,255,.34),rgba(255,255,255,.06) 48%,rgba(0,0,0,0) 52%,rgba(120,60,0,.1)),var(--amber-fill);
box-shadow:inset 0 1px 0 rgba(255,255,255,.6),0 1px 2px rgba(0,0,0,.25),0 8px 24px -10px color-mix(in srgb,var(--amber-fill) 80%,transparent);
transition:transform .16s var(--ease-out)}
button:hover{transform:translateY(-1px)}
button:active{transform:scale(.98)}
/* the amber outline is the keyboard focus; the xenon halo on the plate is only light */
:focus-visible{outline:2px solid var(--amber);outline-offset:2px}
.code:focus{outline:2px solid var(--amber);outline-offset:3px;
box-shadow:inset 0 0 0 2px color-mix(in srgb,var(--plate-ink) 26%,var(--plate)),var(--plate-drop),0 0 0 7px color-mix(in srgb,var(--xenon) 16%,transparent),0 0 26px 2px color-mix(in srgb,var(--xenon) 24%,transparent)}
@keyframes rise{from{opacity:0;transform:translateY(10px)}}
@keyframes streak{from{opacity:0;transform:scaleX(0)}35%{opacity:1}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
@media (max-width:420px){form{padding:24px 20px 26px}.code{font-size:30px;letter-spacing:.12em}}
"""


def login_page(error: str | None = None, next_path: str = "/", status_code: int = 200) -> HTMLResponse:
    """The sign-in page: self-contained apart from the app's vendored fonts and icon.

    Referrer policy same-origin, not no-referrer: no-referrer makes the browser send the form's
    POST with `Origin: null`, which the CSRF check (server.SameOriginWrites) refuses as another
    site, so nobody could sign in. same-origin still sends no referrer to any other site."""
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark light">
<meta name="referrer" content="same-origin">
<title>Enter access code · platescan</title><link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<style>{LOGIN_CSS}</style></head><body>
<form method="post" action="/login">
<p class="brand"><img src="/static/favicon.svg" alt="" width="26" height="26">platescan</p>
<h1>Enter the access code</h1>
<p>It is shown on the Mac running platescan: in the window where it started, and under Settings.</p>{err}
<span class="plate"><input class="code" name="code" autocomplete="one-time-code" autocapitalize="characters" autocorrect="off"
 spellcheck="false" maxlength="12" placeholder="XXXX-XXXX" required autofocus aria-label="Access code"></span>
<input type="hidden" name="next" value="{html.escape(next_path)}">
<button type="submit">Open platescan</button>
</form></body></html>"""
    return HTMLResponse(body, status_code=status_code,
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


class AccessMiddleware:
    """Everyone but this Mac needs a valid sign-in cookie.

    Pages redirect to /login; the API, media and every write get a 401. Pure ASGI, so
    streaming responses (SSE, MJPEG) pass through unwrapped.
    """

    def __init__(self, app, guard: Guard) -> None:
        self.app, self.guard = app, guard

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket") or self.allowed(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        path = scope["path"]
        if path.startswith(("/api/", "/media/")) or scope["method"] not in ("GET", "HEAD"):
            response = JSONResponse({"detail": "Enter the access code first."}, status_code=401)
        else:
            qs = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{qs}" if qs else "")
            response = RedirectResponse(f"/login?next={quote(target)}", status_code=303)
        await response(scope, receive, send)

    def allowed(self, scope) -> bool:
        path = scope["path"]
        if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
            return True
        conn = HTTPConnection(scope)
        return from_this_mac(conn) or self.guard.valid(conn.cookies.get(COOKIE))


async def _read_capped(request: Request, limit: int) -> bytes | None:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return body


def install_login_routes(app, guard: Guard) -> None:
    @app.get("/login", include_in_schema=False)
    def login_form(next: str = "/"):
        return login_page(None, safe_next(next))

    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        ip = request.client.host if request.client else "?"
        if not guard.allow_attempt(ip):
            return login_page("Too many tries. Wait five minutes, then try again.", "/", status_code=429)
        raw = await _read_capped(request, MAX_LOGIN_BODY)
        if raw is None:
            return JSONResponse({"detail": "That sign-in request is too large."}, status_code=413)
        form = parse_qs(raw.decode("utf-8", "replace"))
        nxt = safe_next((form.get("next") or ["/"])[0])
        if not guard.check_code((form.get("code") or [""])[0]):
            return login_page("That code is not right. Check Settings on the Mac running platescan.", nxt)
        response = RedirectResponse(nxt, status_code=303)
        response.set_cookie(COOKIE, guard.cookie_value(), max_age=LIFETIME, httponly=True, samesite="lax",
                            secure=guard.https)
        return response


def lan_addresses() -> list[str]:
    """IPv4 addresses other devices can reach this Mac on: the default-route one first."""
    found: list[str] = []
    try:  # the address a default route would use (no packet is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for a in dict.fromkeys(found):
        try:
            ip = ipaddress.IPv4Address(a)
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
            out.append(a)
    return out


def lan_urls(https: bool, port: int | None, addresses: list[str] | None = None) -> list[str]:
    scheme = "https" if https else "http"
    suffix = "" if port in (None, 443 if https else 80) else f":{port}"
    return [f"{scheme}://{a}{suffix}" for a in (lan_addresses() if addresses is None else addresses)]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _cert_fresh(cert: Path) -> bool:
    """False if the certificate is unreadable or expires within a week."""
    try:
        r = subprocess.run([OPENSSL, "x509", "-checkend", str(7 * 86400), "-noout", "-in", str(cert)],
                           capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def ensure_cert(tls_dir: Path, hosts: list[str]) -> tuple[Path, Path]:
    """A self-signed certificate for this Mac's LAN addresses, localhost and <name>.local.

    Reused while it covers every host asked for; otherwise made again with `openssl req`.
    Raises RuntimeError when openssl is missing or fails.
    """
    tls_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    tls_dir.chmod(0o700)  # the key is briefly world-readable while openssl writes it
    cert, key, stamp = tls_dir / "cert.pem", tls_dir / "key.pem", tls_dir / "hosts.txt"
    wanted = set(hosts) | {"localhost", "127.0.0.1"}
    if name := socket.gethostname().split(".")[0]:
        wanted.add(f"{name}.local")
    want = sorted(wanted)
    if cert.exists() and key.exists() and stamp.exists() and wanted <= set(stamp.read_text().split()) \
            and _cert_fresh(cert):
        return cert, key
    stamp.unlink(missing_ok=True)  # a half-made pair must never be reused
    san = ",".join(("IP:" if _is_ip(h) else "DNS:") + h for h in want)
    cmd = [OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes", "-days", str(CERT_DAYS),
           "-keyout", str(key), "-out", str(cert), "-subj", "/CN=platescan",
           "-addext", f"subjectAltName={san}", "-addext", "extendedKeyUsage=serverAuth"]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise RuntimeError("HTTPS needs the openssl command, and it was not found.") from None
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip().splitlines()[-1:] or ["no details"]
        raise RuntimeError(f"openssl could not make a certificate: {detail[0]}") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("openssl took too long to make a certificate.") from None
    key.chmod(0o600)
    stamp.write_text(" ".join(want))
    return cert, key
