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


LOGIN_CSS = """
@font-face{font-family:"Barlow";src:url("/static/fonts/barlow-400.woff2") format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:"Barlow Condensed";src:url("/static/fonts/barlow-condensed-600.woff2") format("woff2");font-weight:600;font-display:swap}
@font-face{font-family:"Barlow Condensed";src:url("/static/fonts/barlow-condensed-700.woff2") format("woff2");font-weight:700;font-display:swap}
:root{color-scheme:dark;--road:#1a2029;--road-2:#212a35;--line:#334152;--ink:#dde2e9;--fog:#8e99a8;
--plate:#f2eee0;--plate-ink:#1f3b8f;--amber:#f2b33d;--amber-fill:#f2b33d;--amber-ink:#1a1405;--stop:#ef5b5f;
--font-body:"Barlow","Helvetica Neue",Arial,system-ui,sans-serif;
--font-display:"Barlow Condensed","Arial Narrow","Helvetica Neue",sans-serif}
@media (prefers-color-scheme:light){:root{color-scheme:light;--road:#e4e7ea;--road-2:#f3f4f6;--line:#cdd3da;
--ink:#18202a;--fog:#5a6573;--amber:#a86f09;--stop:#c9383d}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:16px;
background:var(--road);color:var(--ink);font:15px/1.5 var(--font-body);-webkit-text-size-adjust:100%}
form{background:var(--road-2);border:1px solid var(--line);padding:28px 24px;border-radius:14px;
width:min(380px,100%);display:grid;gap:14px}
.brand{font:700 13px/1 var(--font-display);letter-spacing:.14em;text-transform:uppercase;color:var(--fog);margin:0}
h1{margin:0;font:600 26px/1.15 var(--font-display);letter-spacing:.01em}
p{margin:0;color:var(--fog)}
.err{color:var(--stop);font-weight:500}
.code{font:700 30px/1.2 var(--font-display);letter-spacing:.18em;text-transform:uppercase;text-align:center;
width:100%;padding:10px 8px;border-radius:8px;border:2px solid #d9d2bd;background:var(--plate);color:var(--plate-ink);
box-shadow:inset 0 0 0 3px var(--plate),inset 0 0 0 4px color-mix(in srgb,var(--plate-ink) 35%,transparent)}
.code::placeholder{color:color-mix(in srgb,var(--plate-ink) 35%,transparent)}
button{font:600 17px/1 var(--font-display);letter-spacing:.04em;padding:14px;border:0;border-radius:8px;
background:var(--amber-fill);color:var(--amber-ink);cursor:pointer}
button:hover{filter:brightness(1.06)}
:focus-visible{outline:2px solid var(--amber);outline-offset:2px}
"""


def login_page(error: str | None = None, next_path: str = "/", status_code: int = 200) -> HTMLResponse:
    """The sign-in page: self-contained apart from the app's vendored fonts and icon."""
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark light">
<meta name="referrer" content="no-referrer">
<title>Enter access code · platescan</title><link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<style>{LOGIN_CSS}</style></head><body>
<form method="post" action="/login">
<p class="brand">platescan</p>
<h1>Enter the access code</h1>
<p>It is shown on the Mac running platescan: in the window where it started, and under Settings.</p>{err}
<input class="code" name="code" autocomplete="one-time-code" autocapitalize="characters" autocorrect="off"
 spellcheck="false" maxlength="12" placeholder="XXXX-XXXX" required autofocus aria-label="Access code">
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
