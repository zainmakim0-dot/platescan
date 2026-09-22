"""In-process fan-out of small JSON events to Server-Sent Events clients.

Camera threads publish; each browser tab's SSE handler owns an asyncio queue on the server's
event loop. Publishing hops onto that loop with call_soon_threadsafe, so no lock is held
while a client is slow, and a slow client only loses its own oldest messages.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
import time


def _put_drop_oldest(q: asyncio.Queue, msg: dict) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    q.put_nowait(msg)


class Bus:
    def __init__(self) -> None:
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, kind: str, data: dict) -> None:
        msg = {"type": kind, "data": data, "t": time.time()}
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, msg)
            except RuntimeError:  # loop already closed; the handler's finally will unsubscribe
                pass

    @contextlib.asynccontextmanager
    async def subscribe(self, maxsize: int = 200):
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        token = (asyncio.get_running_loop(), q)
        with self._lock:
            self._subs.add(token)
        try:
            yield q
        finally:
            with self._lock:
                self._subs.discard(token)
