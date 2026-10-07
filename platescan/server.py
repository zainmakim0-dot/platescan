"""Web app: JSON API under /api, media under /media, and the single-page UI."""
from __future__ import annotations

import contextlib
import html
import logging
import logging.handlers
import os
import re
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import anyio.to_thread
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exception_handlers import http_exception_handler
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, engine, policy
from .api import auditlog, cameras, compliance, events, manage, media, scan, stream, users
from .redact import mask_source
from .security import LanHosts, LanHostOnly, LoopbackHostOnly, allowed_host
from .signin import AuthMiddleware, install_signin_routes, page

STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/", "/scan", "/live", "/cameras", "/plates", "/watchlist", "/settings", "/audit"]
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEFAULT_PORTS = {"http": 80, "https": 443}
CROSS_SITE = "Another website can't change platescan's data. Open platescan itself and try there."
ALLOW_HOST_NEEDS_LAN = "--allow-host needs --host 0.0.0.0 (without it platescan only listens on this Mac)"
NEW_CODE_GONE = ("platescan: --new-code is gone: everyone now signs in with their own account. "
                 "To set someone a new password, run: platescan users reset-password NAME")
# Their INFO lines carry whole request URLs: the CarsXE key rides in its query string, and a
# webhook URL often holds a token.
QUIET_LOGGERS = ("httpx", "httpcore")
NO_FRAMES = "frame-ancestors 'none'"
THREAD_LIMIT = 200  # anyio's worker threads for sync routes and run_in_threadpool
LAN_NEEDS_HTTPS = ("--host {host} lets other devices connect, so platescan needs HTTPS: add --https "
                   "(a self-signed certificate) or --cert PATH --key PATH (your own). To serve plain HTTP "
                   "on your network anyway, add --insecure-http: passwords and plates then cross it unencrypted.")
INSECURE_HTTP_WARNING = ("platescan: WARNING: serving plain HTTP on your network (--insecure-http). Passwords, "
                         "session cookies and plate photos cross it unencrypted.")
CERT_KEY_TOGETHER = "--cert and --key go together: give both, or neither"


def _host_port(netloc: str, scheme: str) -> tuple[str, int | None] | None:
    try:
        u = urlsplit("//" + netloc)
        return (u.hostname or "").lower(), u.port or DEFAULT_PORTS.get(scheme)
    except ValueError:
        return None


class SameOriginWrites:
    """Refuse a state-changing request that a browser sent on another site's behalf (CSRF).

    A browser labels a request's origin: `Sec-Fetch-Site` (modern browsers) and `Origin` (every
    cross-origin POST). Either one naming another site gets a 403. Requests with neither header,
    such as curl, scripts and the CLI, are not browsers acting for a web page and pass.
    Pure ASGI, so streaming responses (SSE, MJPEG) are not wrapped.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["method"] in UNSAFE_METHODS and self.cross_site(scope):
            await JSONResponse({"detail": CROSS_SITE}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def cross_site(scope) -> bool:
        headers = Headers(scope=scope)
        site = headers.get("sec-fetch-site")
        if site is not None and site.strip().lower() not in ("same-origin", "none"):
            return True
        origin = headers.get("origin")
        if origin is None:
            return False
        try:
            o = urlsplit(origin.strip())
        except ValueError:
            return True
        if not o.scheme or not o.netloc:  # "null" (sandboxed frames, file://) and other opaque origins
            return True
        mine = _host_port(headers.get("host", ""), scope.get("scheme", "http"))
        return mine is None or _host_port(o.netloc, o.scheme.lower()) != mine


MB, KB = 1024 * 1024, 1024
DEFAULT_BODY_LIMIT = 1 * MB


def body_limit(method: str, path: str) -> int:
    """The most bytes a request to `path` may carry. Uploads get room for their file plus the
    multipart wrapping (the routes check the file itself: 25 MB images, 500 MB videos, ...)."""
    if path in ("/login", "/setup"):
        return 4 * KB
    if path.startswith("/api/live/"):
        return 10 * MB
    if method == "POST":
        if path in ("/api/scan", "/scan"):
            return 26 * MB
        if path == "/api/videos":
            return 501 * MB
        if path == "/api/list":
            return 20 * MB
    return DEFAULT_BODY_LIMIT


def too_large_message(limit: int) -> str:
    size = f"{limit // MB} MB" if limit >= MB else f"{limit // KB} KB"
    return f"That request is too large: the limit here is {size}."


class BodyTooLarge(Exception):
    pass


class BodyLimit:
    """Cap every request body by route (body_limit) before anything parses it. A Content-Length
    over the cap gets a 413 at once; a body sent without one (chunked) is counted as it arrives
    and cut off with a 413 as soon as it passes the cap: the route never receives more.
    Pure ASGI, so streaming responses are passed through as they are sent."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["method"], scope["path"])
        refusal = JSONResponse({"detail": too_large_message(limit)}, status_code=413)
        length = Headers(scope=scope).get("content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                declared = -1
            if declared < 0 or declared > limit:
                if declared < 0:
                    refusal = JSONResponse({"detail": "Bad Content-Length."}, status_code=400)
                await refusal(scope, receive, send)
                return
        received = 0
        over = False
        started = False

        async def counted_receive():
            nonlocal received, over
            if over:
                raise BodyTooLarge()
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    over = True
                    raise BodyTooLarge()
            return message

        async def guarded_send(message) -> None:
            nonlocal started
            if over and not started:
                return  # whatever the route made of the cut-off body: the 413 goes out instead
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except BodyTooLarge:
            pass
        except Exception:
            if not over:
                raise
        if over and not started:
            await refusal(scope, receive, send)


class NoFraming:
    """Every response tells the browser never to show it inside another site's frame
    (clickjacking): X-Frame-Options for older browsers, CSP frame-ancestors for the rest.
    Outermost, so refusals (wrong Host, sign-in) carry it too. Pure ASGI, so streaming
    responses are passed through as they are sent."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_no_framing(message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])  # optional in ASGI
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                csp = headers.get("Content-Security-Policy")
                if csp is None:
                    headers["Content-Security-Policy"] = NO_FRAMES
                elif "frame-ancestors" not in csp:
                    headers["Content-Security-Policy"] = f"{csp.rstrip('; ')}; {NO_FRAMES}"
            await send(message)

        await self.app(scope, receive, send_no_framing)


class RevalidatedStatic(StaticFiles):
    """The app's own scripts and styles, which the browser must check with the server before
    each use (a cheap 304 when unchanged). Without a Cache-Control header a browser guesses a
    freshness lifetime and keeps running the old JavaScript after an upgrade."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


ERROR_TITLES = {400: "That didn't work", 403: "Not allowed", 404: "Page not found", 405: "Not available here",
                409: "Not right now", 413: "Too large"}


def wants_page(request) -> bool:
    """A browser asking for a page (not the API, not a script): errors come back as HTML."""
    path = request.url.path
    if path.startswith("/api/") or path == "/api" or path.startswith(("/static/", "/media/")):
        return False
    return "text/html" in request.headers.get("accept", "")


async def error_page_or_json(request, exc: StarletteHTTPException):
    """Server pages (/signage, /privacy, an unknown address) show a plain page to a browser;
    the API and scripts keep FastAPI's JSON {"detail": ...}."""
    if not wants_page(request):
        return await http_exception_handler(request, exc)
    code = exc.status_code
    title = ERROR_TITLES.get(code, "Something went wrong")
    detail = exc.detail if isinstance(exc.detail, str) else ""
    if code == 404 and detail in ("", "Not Found"):
        detail = "There is no page at this address."
    body = (f"<h1>{html.escape(title)}</h1><p>{html.escape(detail)}</p>"
            '<p><a href="/">Back to platescan</a></p>')
    resp = page(title, body, status_code=code)
    for k, v in (getattr(exc, "headers", None) or {}).items():
        resp.headers.setdefault(k, v)
    return resp


def create_app(services, static_dir: Path = STATIC, start: bool = False, lan: bool = False,
               https: bool = False, allow_hosts=()) -> FastAPI:
    """Everyone signs in, in either mode (signin.py). `lan`: other devices can connect, so only
    requests addressed to this Mac's own names are answered (see security.py); otherwise only
    requests addressed to a loopback name are. `allow_hosts`: more names to answer at
    (--allow-host), LAN mode only: the server listens on loopback otherwise, so another name
    could only arrive through a local proxy or tunnel. `https`: the server runs with TLS
    (Secure cookies)."""
    @contextlib.asynccontextmanager
    async def lifespan(app):
        # Sync routes and run_in_threadpool share anyio's pool (40 by default): a few MJPEG
        # streams and slow camera restarts would otherwise leave every other request waiting.
        anyio.to_thread.current_default_thread_limiter().total_tokens = THREAD_LIMIT
        if start:
            services.start()
        try:
            yield
        finally:
            if start:
                services.stop()

    allow_hosts = [allowed_host(h) for h in allow_hosts]  # a bad name fails here, not on the first request
    if allow_hosts and not lan:
        raise ValueError(ALLOW_HOST_NEEDS_LAN)
    app = FastAPI(title="platescan", version=__version__, lifespan=lifespan)
    app.state.services = services
    app.state.lan, app.state.https = lan, https
    app.add_exception_handler(StarletteHTTPException, error_page_or_json)
    # Set when the server starts shutting down (Server below): open SSE and MJPEG streams
    # watch it and end, instead of waiting out the graceful-shutdown timeout and being cancelled.
    app.state.stopping = threading.Event()
    app.add_middleware(SameOriginWrites)
    install_signin_routes(app)
    app.add_middleware(AuthMiddleware, services=services)  # runs before the CSRF check
    if lan:
        # outermost check: a DNS-rebinding page never reaches sign-in (or spends its tries)
        app.state.lan_hosts = LanHosts(allow_hosts)  # looked up now, not on the first request
        app.add_middleware(LanHostOnly, hosts=app.state.lan_hosts)
    else:
        app.add_middleware(LoopbackHostOnly)  # outermost check: DNS rebinding never reaches a route
    app.add_middleware(BodyLimit)  # before anything reads a body (sign-in included)
    app.add_middleware(NoFraming)  # wraps everything, so even a refusal carries its headers
    for r in (scan.router, events.router, manage.router, cameras.router, stream.router, users.router,
              auditlog.router, compliance.router, policy.router, media.router):
        app.include_router(r)

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__,
                "models": {"photo": list(engine.PHOTO_MODELS), "frame": list(engine.FRAME_MODELS)},
                "plates_on_list": len(services.registry) if services.registry is not None else None}

    services.paths.media.mkdir(parents=True, exist_ok=True)  # served by api/media.py (checked, audited)
    if static_dir.exists():
        app.mount("/static", RevalidatedStatic(directory=static_dir), name="static")

    def index():
        f = static_dir / "index.html"
        if not f.exists():
            raise HTTPException(404, "UI not built")
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    for path in SPA_ROUTES:
        app.add_api_route(path, index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/plates/{plate}", lambda plate: index(), methods=["GET"], include_in_schema=False)
    return app


class Server(uvicorn.Server):
    """uvicorn's server, but shutting down (Ctrl+C, or anything that stops it) first sets
    `stopping`, so open SSE and MJPEG streams end on their own within a second. Otherwise they
    run until the graceful-shutdown timeout, get cancelled, and uvicorn prints a traceback."""

    def __init__(self, config: uvicorn.Config, stopping: threading.Event) -> None:
        super().__init__(config)
        self.stopping = stopping

    def handle_exit(self, sig, frame) -> None:
        self.stopping.set()
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets=None) -> None:
        self.stopping.set()
        await super().shutdown(sockets=sockets)


UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def server_config(app: FastAPI, **config) -> uvicorn.Config:
    """uvicorn's Config without uvicorn's own logging setup: its loggers get no handlers of
    their own and pass every line to the root logger, whose handlers (configure_logging) mask
    secrets and write --log-file. Otherwise a traceback uvicorn logs (an error in a route, a
    URL in an exception) would go to stderr unmasked and never reach the log file."""
    config.setdefault("log_config", None)
    cfg = uvicorn.Config(app, **config)
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for h in list(logger.handlers):
            logger.removeHandler(h)
        logger.propagate = True
    return cfg


def serve(app: FastAPI, **config) -> None:
    """uvicorn.run(app, **config), with the Server above."""
    server = Server(server_config(app, **config), app.state.stopping)
    try:
        server.run()
    except KeyboardInterrupt:  # uvicorn re-raises the Ctrl+C it caught once it has shut down
        pass
    if not server.started:
        sys.exit(3)  # uvicorn's own exit code for a server that never started (port in use, ...)


LOG_FILE_BYTES = 10 * 1024 * 1024
LOG_FILE_COUNT = 5
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")


class MaskSecrets(logging.Filter):
    """A last line of defence: any URL in a log line loses its password, user name and
    credential-like query values (redact.mask_source), whatever logged it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        masked = _mask_urls(msg)
        if masked != msg:
            record.msg, record.args = masked, None
        # A traceback carries the exception's message, and a camera or webhook error often
        # names its URL: format it now, masked, so no handler formats the raw one later.
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _mask_urls(record.exc_text)
            record.exc_info = None
        if record.stack_info:
            record.stack_info = _mask_urls(record.stack_info)
        return True


def _mask_urls(text: str) -> str:
    return _URL.sub(lambda m: mask_source(m.group(0)), text)


class PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating log whose files are created 0600 and kept so: the first one and each new one
    after a rollover (RotatingFileHandler opens them with the process umask otherwise)."""

    def _open(self):
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.fchmod(fd, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)


def configure_logging(log_file: str | Path | None = None) -> None:
    """INFO to stderr and, with `log_file`, to that file too (10 MB, then rotated; 5 kept)."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = logging.getLogger()
    if log_file:
        path = Path(log_file).expanduser()
        # The log names cameras, accounts and addresses: only this user may read it. The folder
        # is made 0700 even if it already existed, and every file (rotated ones too) 0600.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        handler = PrivateRotatingFileHandler(path, maxBytes=LOG_FILE_BYTES, backupCount=LOG_FILE_COUNT,
                                             encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(handler)
    for handler in root.handlers:
        if not any(isinstance(f, MaskSecrets) for f in handler.filters):
            handler.addFilter(MaskSecrets())
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def camera_source(raw: str) -> str:
    """A --camera value as stored: a local file as an absolute path, so the camera still works
    when the app is started from another folder. A device index or a URL is kept as given."""
    if raw.isdigit() or "://" in raw:
        return raw
    return str(Path(raw).expanduser().resolve())


def main() -> None:
    import argparse

    from .security import ensure_cert, is_loopback, lan_addresses, lan_urls
    from .services import Paths, data_dir, default_services
    from .vehicle import provider_name

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--camera", help="add (or update) a camera: USB index (0), RTSP/HTTP URL, or a video file")
    ap.add_argument("--loop", action="store_true", help="loop a video file camera (demo)")
    ap.add_argument("--https", action="store_true",
                    help="serve HTTPS with a self-signed certificate (phone cameras need it)")
    ap.add_argument("--cert", metavar="PATH", help="your own TLS certificate (PEM); implies --https, needs --key")
    ap.add_argument("--key", metavar="PATH", help="the private key for --cert (PEM)")
    ap.add_argument("--insecure-http", action="store_true",
                    help="allow plain HTTP with a network --host (not recommended)")
    ap.add_argument("--data", metavar="DIR",
                    help="the data folder (default: $PLATESCAN_DATA, else data/ in a source checkout, "
                         "else ~/Library/Application Support/platescan)")
    ap.add_argument("--log-file", metavar="PATH", help="also log to PATH (rotated at 10 MB, 5 kept)")
    ap.add_argument("--new-code", action="store_true", help=argparse.SUPPRESS)  # retired: explained below

    def host_arg(value: str) -> str:
        try:
            return allowed_host(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(str(e)) from None

    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME", type=host_arg,
                    help="also answer requests addressed to NAME (repeatable); by default only this Mac's "
                         "own names and addresses are answered")
    args = ap.parse_args()
    if args.new_code:
        raise SystemExit(NEW_CODE_GONE)
    # Any address but loopback lets other devices connect.
    lan = not (args.host.lower() == "localhost" or is_loopback(args.host))
    if args.allow_host and not lan:  # loopback only: another name could only come through a proxy
        ap.error(ALLOW_HOST_NEEDS_LAN)
    if bool(args.cert) != bool(args.key):
        ap.error(CERT_KEY_TOGETHER)
    if args.cert:
        args.cert, args.key = (str(Path(p).expanduser().resolve()) for p in (args.cert, args.key))
        for flag, path in (("--cert", args.cert), ("--key", args.key)):
            if not Path(path).is_file():
                ap.error(f"{flag}: no such file: {path}")
        args.https = True
    if lan and not args.https:
        if not args.insecure_http:
            ap.error(LAN_NEEDS_HTTPS.format(host=args.host))
        print(INSECURE_HTTP_WARNING, file=sys.stderr)
    configure_logging(args.log_file)
    svc = default_services(Paths(data_dir(args.data)))
    tls = {}
    if args.cert:
        tls = {"ssl_certfile": args.cert, "ssl_keyfile": args.key}
    elif args.https:
        try:
            cert, key = ensure_cert(svc.paths.tls, lan_addresses())
        except RuntimeError as e:
            raise SystemExit(f"platescan: {e}") from None
        tls = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
    if args.camera:
        source = camera_source(args.camera)
        # also the camera an earlier start stored with the path as typed: it gets the absolute one
        existing = next((c for c in svc.store.list_cameras() if c["source"] in (source, args.camera)), None)
        if existing:
            svc.store.update_camera(existing["id"], source=source, enabled=True, loop=args.loop)
        else:
            svc.store.add_camera(Path(args.camera).name if not args.camera.isdigit() else f"Camera {args.camera}",
                                 source, loop=args.loop)
    from .models import ModelIntegrityError
    try:
        svc.photo.reader.load()  # load the photo models now, not on the first scan
    except ModelIntegrityError as e:
        raise SystemExit(f"platescan: {e}") from None
    extra = list(args.allow_host)
    if lan and args.host not in ("0.0.0.0", "::"):  # a specific address people will type: answer at it too
        try:
            extra.append(allowed_host(args.host))
        except ValueError as e:
            raise SystemExit(f"platescan: --host {e}") from None
    app = create_app(svc, start=True, lan=lan, https=args.https, allow_hosts=extra)
    scheme = "https" if args.https else "http"
    here = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"platescan running at {scheme}://{here}:{args.port}")
    print(f"data folder: {svc.paths.root}")
    if svc.accounts.needs_setup():
        print(f"Open {scheme}://127.0.0.1:{args.port}/setup on this Mac to create the administrator account")
    if lan:
        print("  everyone signs in with their own account")
        for url in lan_urls(args.https, args.port) or ["(no network address found)"]:
            print(f"  on your network: {url}")
        if not args.https:
            print("  add --https so phone browsers allow the camera, and passwords cross the network encrypted")
    print("vehicle lookup:", provider_name(svc.vehicle_lookup) or "off")
    # Open SSE and MJPEG streams end when shutdown starts (Server); the 3 s timeout is a backstop.
    # proxy_headers off: the client address is always the real TCP peer, never X-Forwarded-For
    # (security.from_this_mac trusts a loopback peer).
    serve(app, host=args.host, port=args.port, log_level="warning", timeout_graceful_shutdown=3,
          proxy_headers=False, **tls)


if __name__ == "__main__":
    main()
