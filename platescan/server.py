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
from fastapi.responses import FileResponse, PlainTextResponse

from .engine import PlateRead, Reader

STATIC = Path(__file__).parent / "static"


@dataclass
class Sighting:
    text: str
    confidence: float
    first_seen: float
    last_seen: float
    count: int = 1

    def to_dict(self) -> dict:
        return {
            "text": self.text,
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

    def record(self, reads: list[PlateRead], now: float | None = None) -> None:
        now = time.time() if now is None else now
        for r in reads:
            s = self._rows.get(r.text)
            if s and now - s.last_seen <= self.dedupe_seconds:
                s.last_seen = now
                s.count += 1
                s.confidence = max(s.confidence, r.confidence)
                self._rows.move_to_end(r.text)
            else:
                self._rows.pop(r.text, None)
                self._rows[r.text] = Sighting(r.text, r.confidence, now, now)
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


def create_app(reader: Reader, dedupe_seconds: float = 10.0) -> FastAPI:
    app = FastAPI(title="platescan")
    history = History(dedupe_seconds=dedupe_seconds)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.post("/scan")
    async def scan(image: UploadFile = File(...)):
        img = decode_image(await image.read())
        t0 = time.perf_counter()
        reads = reader.read(img)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        history.record(reads)
        h, w = img.shape[:2]
        return {"plates": [r.to_dict() for r in reads], "ms": ms, "width": w, "height": h}

    @app.get("/history")
    def get_history():
        return [s.to_dict() for s in history.rows()]

    @app.get("/history.csv", response_class=PlainTextResponse)
    def history_csv():
        buf = io.StringIO()
        wr = csv.writer(buf)
        wr.writerow(["plate", "confidence", "first_seen", "last_seen", "count"])
        for s in history.rows():
            wr.writerow([s.text, s.confidence, _iso(s.first_seen), _iso(s.last_seen), s.count])
        return buf.getvalue()

    @app.delete("/history")
    def clear_history():
        history.clear()
        return {"ok": True}

    return app


def default_app() -> FastAPI:
    from .engine import PlateReader

    reader = PlateReader(min_confidence=0.5)
    app = create_app(reader)

    @app.on_event("startup")
    def warm():
        reader.load()

    return app


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser(prog="platescan-web", description="Run the plate scanner web app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    print(f"platescan running at http://{args.host}:{args.port}")
    uvicorn.run(default_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
