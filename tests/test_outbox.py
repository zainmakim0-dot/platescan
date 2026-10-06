"""The webhook outbox: queued in the database, retried with backoff, bounded, never the network."""
import json

import httpx

from platescan.alerts import AlertService, WebhookNotifier
from platescan.outbox import WebhookOutbox, backoff
from platescan.store import DEFAULT_SETTINGS, Store


class Clock:
    def __init__(self, t=1000.0):
        self.t = t
    def __call__(self):
        return self.t


class Sender:
    def __init__(self, answers=()):
        self.answers, self.bodies = list(answers), []
    def __call__(self, body):
        self.bodies.append(json.loads(body))
        return self.answers.pop(0) if self.answers else (True, "")


def outbox(tmp_path, sender, clock, **kw):
    return WebhookOutbox(Store(tmp_path / "o.db"), sender, clock, **kw)


def test_backoff_doubles_from_ten_seconds_to_an_hour():
    assert [backoff(n) for n in (1, 2, 3, 4)] == [10, 20, 40, 80]
    assert backoff(9) == 2560 and backoff(10) == 3600 and backoff(50) == 3600


def test_delivered_rows_go_and_failures_retry_on_schedule(tmp_path):
    clock, send = Clock(), Sender([(False, "Couldn't connect."), (False, "Timed out."), (True, "")])
    ob = outbox(tmp_path, send, clock)
    ob.enqueue("Plate alert: AXJL-595", "Stolen", {"plate": "AXJL595"})
    assert ob.run_once() == 0 and send.bodies[0]["plate"] == "AXJL595" and send.bodies[0]["title"].startswith("Plate")
    assert ob.status() == {"pending": 1, "dead": 0, "dropped": 0, "last_error": "Couldn't connect."}
    clock.t += 9
    ob.run_once()
    assert len(send.bodies) == 1                                # not due for 10 s
    clock.t += 1
    ob.run_once()
    assert len(send.bodies) == 2 and ob.store.outbox_next_at() == clock.t + 20
    clock.t += 20
    assert ob.run_once() == 1
    assert ob.status() == {"pending": 0, "dead": 0, "dropped": 0, "last_error": None}


def test_rows_survive_a_restart(tmp_path):
    clock = Clock()
    ob = outbox(tmp_path, Sender([(False, "Couldn't connect.")]), clock)
    ob.enqueue("t", "b", {"n": 1})
    ob.run_once()
    ob.store.close()
    send = Sender()
    again = WebhookOutbox(Store(tmp_path / "o.db"), send, clock)
    assert again.status()["pending"] == 1 and again.status()["last_error"] == "Couldn't connect."
    clock.t += 10
    assert again.run_once() == 1 and send.bodies == [{"title": "t", "body": "b", "n": 1}]


def test_a_day_of_failures_marks_the_row_dead(tmp_path):
    clock, send = Clock(), Sender([(False, "The webhook answered HTTP 503.")] * 100)
    ob = outbox(tmp_path, send, clock)
    ob.enqueue("t", "b", {})
    while ob.status()["pending"]:
        ob.run_once()
        clock.t = ob.store.outbox_next_at() or clock.t
    assert ob.status() == {"pending": 0, "dead": 1, "dropped": 0, "last_error": "The webhook answered HTTP 503."}
    assert clock.t - 1000.0 >= 24 * 3600 and len(send.bodies) < 40   # an hour apart once backed off
    clock.t += 8 * 86400                                       # dead rows go after a week
    ob.run_once()
    assert ob.status()["dead"] == 0


def test_the_queue_is_bounded_and_drops_are_counted(tmp_path):
    clock, send = Clock(), Sender()
    ob = outbox(tmp_path, send, clock, max_pending=3)
    for i in range(5):
        ob.enqueue("t", "b", {"n": i})
    assert ob.status()["pending"] == 3 and ob.status()["dropped"] == 2
    ob.run_once()
    assert [b["n"] for b in send.bodies] == [2, 3, 4]          # the oldest went
    assert ob.status() == {"pending": 0, "dead": 0, "dropped": 2, "last_error": None}


def test_a_crashing_sender_does_not_spin(tmp_path):
    clock = Clock()
    def boom(body):
        raise RuntimeError("bug")
    ob = outbox(tmp_path, boom, clock)
    ob.enqueue("t", "b", {})
    ob.run_once()
    assert ob.status()["pending"] == 1 and ob.status()["last_error"] == "Delivery failed (RuntimeError)."


def test_the_worker_delivers_in_the_background(tmp_path):
    import threading
    got = threading.Event()
    def send(body):
        got.set()
        return True, ""
    ob = WebhookOutbox(Store(tmp_path / "o.db"), send)
    ob.start()
    try:
        ob.enqueue("t", "b", {})
        assert got.wait(5)
    finally:
        ob.stop()
    assert ob._thread is None


def test_alert_webhooks_are_queued_not_threaded(tmp_path):
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, webhook_url="https://hooks.example/T0KEN", webhook_events="all")
    svc = AlertService(st, None, [], lambda: s)
    calls = []
    svc.webhook._client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(500)))
    ev = st.get_event(st.add_event(plate="AXJL595", display="AXJL-595", source="upload", first_seen=1.0, last_seen=1.0))
    svc.event(ev, "new")
    assert calls == [] and svc.outbox.status()["pending"] == 1  # nothing sent until the worker runs
    svc.outbox.run_once()
    assert len(calls) == 1 and svc.outbox.status()["last_error"] == "The webhook answered HTTP 500."


def test_deliver_says_plain_words_and_never_the_address(tmp_path):
    def handler(request):
        raise httpx.ConnectError("refused 10.1.2.3 T0KEN", request=request)
    s = {"webhook_url": "https://hooks.example/T0KEN"}
    w = WebhookNotifier(lambda: s, httpx.Client(transport=httpx.MockTransport(handler)))
    assert w.deliver("{}") == (False, "Couldn't connect.")
    s["webhook_url"] = ""
    assert w.deliver("{}") == (False, "No webhook address is set.")
