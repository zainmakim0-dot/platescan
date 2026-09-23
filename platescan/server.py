"""Web app: JSON API under /api, media under /media, and the single-page UI."""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from . import __version__, engine
from .api import cameras, events, manage, scan, stream
from .security import (AccessMiddleware, Guard, LanHosts, LanHostOnly, LoopbackHostOnly, allowed_host,
                       install_login_routes, load_secret)

STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/", "/scan", "/live", "/cameras", "/plates", "/watchlist", "/settings"]
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEFAULT_PORTS = {"http": 80, "https": 443}
CROSS_SITE = "Another website can't change platescan's data. Open platescan itself and try there."
ALLOW_HOST_NEEDS_LAN = "--allow-host needs --host 0.0.0.0 (names outside this Mac must sign in with the access code)"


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


def create_app(services, static_dir: Path = STATIC, start: bool = False, lan: bool = False,
               https: bool = False, allow_hosts=()) -> FastAPI:
    """`lan`: other devices can connect, so everyone but this Mac must sign in with the access
    code, and only requests addressed to this Mac's own names are answered (see security.py);
    otherwise only requests addressed to a loopback name are. `allow_hosts`: more names to
    answer at (--allow-host), LAN mode only: without it nobody signs in, so another name would
    open the app to whoever reaches it. `https`: the server runs with TLS (Secure cookies)."""
    @contextlib.asynccontextmanager
    async def lifespan(app):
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
    app.add_middleware(SameOriginWrites)
    if lan:
        guard = Guard(load_secret(services.paths.tls / "session.key"),
                      lambda: services.settings().get("access_code"), https)
        install_login_routes(app, guard)
        app.add_middleware(AccessMiddleware, guard=guard)  # runs before the CSRF check
        # outermost: a DNS-rebinding page never reaches sign-in (or its shared attempt limit)
        app.state.lan_hosts = LanHosts(allow_hosts)  # looked up now, not on the first request
        app.add_middleware(LanHostOnly, hosts=app.state.lan_hosts)
    else:
        app.add_middleware(LoopbackHostOnly)  # outermost: DNS rebinding never reaches a route
    for r in (scan.router, events.router, manage.router, cameras.router, stream.router):
        app.include_router(r)

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__,
                "models": {"photo": list(engine.PHOTO_MODELS), "frame": list(engine.FRAME_MODELS)},
                "plates_on_list": len(services.registry) if services.registry is not None else None}

    services.paths.media.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=services.paths.media), name="media")
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

    def index():
        f = static_dir / "index.html"
        if not f.exists():
            raise HTTPException(404, "UI not built")
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    for path in SPA_ROUTES:
        app.add_api_route(path, index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/plates/{plate}", lambda plate: index(), methods=["GET"], include_in_schema=False)
    return app


def main() -> None:
    import argparse

    import uvicorn

    from .security import canonical_code, ensure_cert, format_code, is_loopback, lan_addresses, lan_urls, \
        new_access_code
    from .services import default_services
    from .vehicle import provider_name

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--camera", help="add (or update) a camera: USB index (0), RTSP/HTTP URL, or a video file")
    ap.add_argument("--loop", action="store_true", help="loop a video file camera (demo)")
    ap.add_argument("--https", action="store_true",
                    help="serve HTTPS with a self-signed certificate (phone cameras need it)")
    ap.add_argument("--new-code", action="store_true",
                    help="make a new access code for phones and other computers (signs them all out)")

    def host_arg(value: str) -> str:
        try:
            return allowed_host(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(str(e)) from None

    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME", type=host_arg,
                    help="also answer requests addressed to NAME (repeatable); by default only this Mac's "
                         "own names and addresses are answered")
    args = ap.parse_args()
    # Any address but loopback lets other devices connect: they must then sign in.
    lan = not (args.host.lower() == "localhost" or is_loopback(args.host))
    if args.allow_host and not lan:  # no sign-in without LAN mode: another name would be wide open
        ap.error(ALLOW_HOST_NEEDS_LAN)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    svc = default_services()
    tls = {}
    if args.https:
        try:
            cert, key = ensure_cert(svc.paths.tls, lan_addresses())
        except RuntimeError as e:
            raise SystemExit(f"platescan: {e}") from None
        tls = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
    if args.new_code or (lan and canonical_code(svc.settings().get("access_code")) is None):
        svc.update_settings({"access_code": new_access_code()})
        if args.new_code:
            print(f"New access code: {format_code(svc.settings()['access_code'])}")
    if args.camera:
        existing = next((c for c in svc.store.list_cameras() if c["source"] == args.camera), None)
        if existing:
            svc.store.update_camera(existing["id"], enabled=True, loop=args.loop)
        else:
            svc.store.add_camera(Path(args.camera).name if not args.camera.isdigit() else f"Camera {args.camera}",
                                 args.camera, loop=args.loop)
    svc.photo.reader.load()  # load the photo models now, not on the first scan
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
    if lan:
        print(f"Access code: {format_code(svc.settings()['access_code'])}  (phones and other computers need it)")
        for url in lan_urls(args.https, args.port) or ["(no network address found)"]:
            print(f"  on your network: {url}")
        if not args.https:
            print("  add --https so phone browsers allow the camera (they will warn once about the certificate)")
    print("vehicle lookup:", provider_name(svc.vehicle_lookup) or "off")
    # an open SSE or MJPEG stream never ends by itself: after 3 s, shutdown cancels it.
    # proxy_headers off: the client address is always the real TCP peer, never X-Forwarded-For
    # (security.from_this_mac trusts a loopback peer).
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", timeout_graceful_shutdown=3,
                proxy_headers=False, **tls)


if __name__ == "__main__":
    main()
