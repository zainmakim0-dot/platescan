"""Open streams (SSE, MJPEG) end once their session is revoked, not only at connect."""
from __future__ import annotations

import threading
import time

import pytest

from platescan.api import deps
from tests.test_api import SlowStopWatcher, app_svc, live_server  # noqa: F401  (fixtures)


def _revoke(s, how):
    uid = s.store.get_user(username="admin")["id"]
    if how == "end_sessions":
        s.store.delete_user_sessions(uid)
    elif how == "disable":          # the flag alone, without the session rows going
        s.store.update_user(uid, active=False)
    else:
        s.store.update_user(uid, must_change=True)


@pytest.mark.parametrize("how", ["end_sessions", "disable", "must_change"])
def test_sse_stream_ends_when_the_session_is_revoked(live_server, monkeypatch, how):  # noqa: F811
    import httpx

    monkeypatch.setattr(deps, "SESSION_RECHECK_S", 0.2)
    base, s = live_server
    ended, got = threading.Event(), []

    def read():
        with httpx.stream("GET", f"{base}/api/stream", timeout=10) as r:
            for line in r.iter_lines():
                got.append(line)
        ended.set()

    threading.Thread(target=read, daemon=True).start()
    deadline = time.time() + 3
    while ": connected" not in got and time.time() < deadline:
        time.sleep(0.02)
    assert ": connected" in got
    time.sleep(0.3)
    assert not ended.is_set(), "a signed-in stream stays open"
    _revoke(s, how)
    assert ended.wait(3), "the stream should end once the session is gone"
    s.bus.publish("event.new", {"event": {"plate": "AFTER1"}})
    assert not any("AFTER1" in line for line in got)


@pytest.mark.parametrize("how", ["end_sessions", "disable"])
def test_mjpeg_stream_ends_when_the_session_is_revoked(live_server, monkeypatch, how):  # noqa: F811
    import httpx

    from platescan import cameras as cammod
    monkeypatch.setattr(cammod, "Watcher", SlowStopWatcher)
    monkeypatch.setattr(deps, "SESSION_RECHECK_S", 0.2)
    base, s = live_server
    cam = httpx.post(f"{base}/api/cameras", json={"name": "Gate", "source": "rtsp://gate"}, timeout=10).json()
    ended = threading.Event()

    def watch():
        with httpx.stream("GET", f"{base}/api/cameras/{cam['id']}/stream.mjpg", timeout=10) as r:
            for _ in r.iter_bytes():
                pass
        ended.set()

    threading.Thread(target=watch, daemon=True).start()
    time.sleep(0.5)
    assert not ended.is_set()
    _revoke(s, how)
    assert ended.wait(4), "the MJPEG stream should end once the session is gone"
