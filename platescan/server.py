"""Web app: JSON API under /api, media under /media, and the single-page UI."""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, engine
from .api import cameras, events, manage, scan, stream

STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/", "/scan", "/live", "/cameras", "/plates", "/watchlist", "/settings"]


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
