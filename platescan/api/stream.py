"""Server-Sent Events: every bus message, plus a keep-alive comment after 15 s of quiet."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from ..audit import VIEW_DEBOUNCE_S, record
from .deps import VIEWER, SessionWatch, services

router = APIRouter(dependencies=[VIEWER])
PING_S = 15.0
POLL_S = 0.5  # how often the stream looks at the server's shutdown flag between messages


@router.get("/api/stream")
async def stream(request: Request):
    bus = services(request).bus
    stopping = request.app.state.stopping
    watch = SessionWatch(request)
    await run_in_threadpool(lambda: record(request, "stream_open", debounce=VIEW_DEBOUNCE_S))

    async def gen():
        async with bus.subscribe() as q:
            yield ": connected\n\n"
            quiet_since = time.monotonic()
            while not stopping.is_set() and not await request.is_disconnected() and await watch.still_ok():
                try:
                    msg = await asyncio.wait_for(q.get(), POLL_S)
                except asyncio.TimeoutError:
                    if time.monotonic() - quiet_since >= PING_S:
                        quiet_since = time.monotonic()
                        yield ": ping\n\n"
                    continue
                quiet_since = time.monotonic()
                yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'], default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
