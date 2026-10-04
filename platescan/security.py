"""Which requests reach platescan at all, and the certificate for HTTPS on the network.

Every request must be addressed (its Host header) to a name platescan answers at, so a web
page that DNS-rebinds its own name to this Mac never reaches a route: without LAN mode the
server only listens on loopback and LoopbackHostOnly accepts loopback names only; in LAN mode
LanHostOnly also accepts this Mac's LAN addresses, <name>.local and --allow-host names.
Signing in (accounts.py, signin.py) comes after this check, for everyone.

from_this_mac() recognises a browser tab on this Mac: only it may create the first account.
"""
from __future__ import annotations

import html
import ipaddress
import re
import socket
import subprocess
import time
from pathlib import Path

import anyio
from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse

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
    Its requests still carry its own name in Host, and that is what this refuses. The server is
    only reachable from this Mac in this mode, so no other name is ever answered (--allow-host
    needs LAN mode). Pure ASGI.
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
    page that DNS-rebinds its name to this Mac can't reach the API or spend sign-in tries. An unknown name may trigger a new look (off the event loop, rate-limited)."""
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
