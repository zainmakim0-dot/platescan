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

STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/", "/scan", "/live", "/cameras", "/plates", "/watchlist", "/settings"]
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEFAULT_PORTS = {"http": 80, "https": 443}
CROSS_SITE = "Another website can't change platescan's data. Open platescan itself and try there."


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


def create_app(services, static_dir: Path = STATIC, start: bool = False) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app):
        if start:
            services.start()
        try:
            yield
        finally:
            if start:
                services.stop()

    app = FastAPI(title="platescan", version=__version__, lifespan=lifespan)
    app.state.services = services
    app.add_middleware(SameOriginWrites)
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

    from .services import default_services

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--camera", help="add (or update) a camera: USB index (0), RTSP/HTTP URL, or a video file")
    ap.add_argument("--loop", action="store_true", help="loop a video file camera (demo)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    svc = default_services()
    if args.camera:
        existing = next((c for c in svc.store.list_cameras() if c["source"] == args.camera), None)
        if existing:
            svc.store.update_camera(existing["id"], enabled=True, loop=args.loop)
        else:
            svc.store.add_camera(Path(args.camera).name if not args.camera.isdigit() else f"Camera {args.camera}",
                                 args.camera, loop=args.loop)
    svc.photo.reader.load()  # load the photo models now, not on the first scan
    app = create_app(svc, start=True)
    print(f"platescan running at http://{args.host}:{args.port}")
    print("vehicle lookup:", type(svc.vehicle_lookup).__name__ if svc.vehicle_lookup else "off")
    # an open SSE or MJPEG stream never ends by itself: after 3 s, shutdown cancels it
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
