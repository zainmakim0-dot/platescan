"""Local web app: live camera scanning, photo drop, and a log of plates seen."""
from __future__ import annotations

import csv
import io
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response

from .engine import FrameVoter, PlateRead, Reader
from .registry import Registry, default_registry, match_any
from .vehicle import VehicleLookup, default_vehicle_lookup

STATIC = Path(__file__).parent / "static"


@dataclass
class Sighting:
    text: str
    confidence: float
    first_seen: float
    last_seen: float
    count: int = 1
    status: str = "unknown"

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "status": self.status,
            "confidence": self.confidence,
            "first_seen": _iso(self.first_seen),
            "last_seen": _iso(self.last_seen),
            "count": self.count,
        }


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


class History:
    """Recent sightings, newest first. A plate seen again within
    `dedupe_seconds` of its last sighting bumps the count instead of adding a row."""

    def __init__(self, dedupe_seconds: float = 10.0, limit: int = 500) -> None:
        self.dedupe_seconds = dedupe_seconds
        self.limit = limit
        self._rows: OrderedDict[str, Sighting] = OrderedDict()

    def record(self, reads: list[PlateRead], statuses: dict[str, str] | None = None,
               now: float | None = None) -> None:
        now = time.time() if now is None else now
        statuses = statuses or {}
        for r in reads:
            s = self._rows.get(r.text)
            if s and now - s.last_seen <= self.dedupe_seconds:
                s.last_seen = now
                s.count += 1
                s.confidence = max(s.confidence, r.confidence)
                self._rows.move_to_end(r.text)
            else:
                self._rows.pop(r.text, None)
                self._rows[r.text] = Sighting(r.text, r.confidence, now, now,
                                              status=statuses.get(r.text, "unknown"))
        while len(self._rows) > self.limit:
            self._rows.popitem(last=False)

    def rows(self) -> list[Sighting]:
        return list(reversed(self._rows.values()))

    def clear(self) -> None:
        self._rows.clear()


def decode_image(data: bytes) -> np.ndarray:
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Could not decode image. Send a JPEG, PNG, or WebP.")
    return img


def create_app(reader: Reader, registry: Registry | None = None,
               dedupe_seconds: float = 10.0, vehicles: VehicleLookup | None = None,
               watcher=None) -> FastAPI:
    app = FastAPI(title="platescan")
    history = History(dedupe_seconds=dedupe_seconds)
    registry = registry if registry is not None else default_registry()
    app.state.vehicles = vehicles
    app.state.watcher = watcher
    voter = FrameVoter()

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/live")
    def live():
        return FileResponse(STATIC / "live.html")

    @app.get("/lot")
    def lot_page():
        return FileResponse(STATIC / "lot.html")

    @app.get("/lot/state")
    def lot_state():
        w = app.state.watcher
        if w is None:
            return {"enabled": False, "hint": "start with: uv run platescan-web --camera <index|rtsp url|video file>"}
        return {"enabled": True, **w.state()}

    @app.get("/lot/frame.jpg")
    def lot_frame():
        w = app.state.watcher
        if w is None or w.last_jpeg is None:
            raise HTTPException(404, "no frame yet")
        return Response(w.last_jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/lot/sightings.csv", response_class=PlainTextResponse)
    def lot_csv():
        w = app.state.watcher
        buf = io.StringIO()
        wr = csv.writer(buf)
        wr.writerow(["plate", "read", "confidence", "first_seen", "last_seen", "frames", "match", "special_code", "record_id"])
        for s in (w.sightings() if w else []):
            d = s.to_dict()
            wr.writerow([d["plate"], d["read"], d["confidence"], d["first_seen"], d["last_seen"], d["frames"], d["match_kind"], d["special_code"] or "", d["record_id"] or ""])
        return buf.getvalue()

    @app.post("/scan")
    async def scan(image: UploadFile = File(...), tiled: bool = False, robust: bool = True,
                   live: bool = False):
        """Read plates in an uploaded image.

        tiled:  scan overlapping windows too (for wide photos with several cars)
        robust: escalate to enhanced passes when a read is weak (default on)
        live:   this is a camera frame; smooth reads across recent frames
        """
        img = decode_image(await image.read())
        t0 = time.perf_counter()
        try:
            reads = reader.read(img, tiled=tiled, robust=robust, video=live)
        except TypeError:  # readers without tiling/robust support
            reads = reader.read(img)
        if live:
            reads = voter.update(reads)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        t1 = time.perf_counter()
        matches = [match_any(registry, r.text, r.chars) for r in reads]
        lookup_us = round((time.perf_counter() - t1) * 1_000_000, 1)
        records = [m.record if m else None for m in matches]
        statuses = {rec.plate: rec.status for rec in records if rec}
        history.record(reads, statuses)
        h, w = img.shape[:2]
        plates = []
        vehicle_error = None
        for r, m in zip(reads, matches):
            d = r.to_dict()
            d["record"] = m.to_dict() if m else None
            d["vehicle"] = None
            if app.state.vehicles is not None and vehicle_error is None:
                try:
                    v = app.state.vehicles.lookup(m.record.plate if m else r.text)
                    d["vehicle"] = v.to_dict() if v else None
                except PermissionError as e:
                    vehicle_error = str(e)
            plates.append(d)
        out = {"plates": plates, "ms": ms, "lookup_us": lookup_us, "width": w, "height": h,
               "vehicle_lookup": app.state.vehicles is not None}
        if vehicle_error:
            out["vehicle_error"] = vehicle_error
        return out

    @app.get("/lookup/{plate}")
    def lookup(plate: str):
        rec = registry.lookup(plate)
        if rec is None:
            raise HTTPException(404, "No plate text to look up.")
        return rec.to_dict()

    @app.get("/history")
    def get_history():
        return [s.to_dict() for s in history.rows()]

    @app.get("/history.csv", response_class=PlainTextResponse)
    def history_csv():
        buf = io.StringIO()
        wr = csv.writer(buf)
        wr.writerow(["plate", "status", "confidence", "first_seen", "last_seen", "count"])
        for s in history.rows():
            wr.writerow([s.text, s.status, s.confidence, _iso(s.first_seen), _iso(s.last_seen), s.count])
        return buf.getvalue()

    @app.delete("/history")
    def clear_history():
        history.clear()
        return {"ok": True}

    return app


def default_app(camera: str | None = None, loop: bool = False) -> FastAPI:
    from .engine import PlateReader
    from .watch import Watcher

    reader = PlateReader(min_confidence=0.5)
    vehicles = default_vehicle_lookup()
    watcher = None
    if camera:
        watcher = Watcher(camera, PlateReader(min_confidence=0.3), default_registry(),
                          log_path=Path(__file__).resolve().parent.parent / "data" / "sightings.csv", loop=loop)
    app = create_app(reader, vehicles=vehicles, watcher=watcher)

    @app.on_event("startup")
    def warm():
        reader.load()
        if watcher is not None:
            watcher.reader.load()
            watcher.start()

    @app.on_event("shutdown")
    def halt():
        if watcher is not None:
            watcher.stop()

    return app


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--camera", help="watch a camera: USB index (0), RTSP/HTTP URL, or a video file")
    ap.add_argument("--loop", action="store_true", help="loop a video file (demo)")
    args = ap.parse_args()
    app = default_app(camera=args.camera, loop=args.loop)
    print(f"platescan running at http://{args.host}:{args.port}")
    print("vehicle lookup:", "Auto.dev (on)" if app.state.vehicles else "off (no PLATE_API_KEY in .env)")
    print("camera:", args.camera or "none (open /lot for instructions)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
